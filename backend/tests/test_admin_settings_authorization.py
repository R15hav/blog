"""Regression tests: only active superusers can read or change admin site settings (#59).

GET and PUT /api/v1/admin/settings expose and change site-wide branding. A PUT
can also delete replaced logo files (#88), so an unauthorised request must
neither change the settings nor touch the uploads directory.

Run from backend/:
    uv run python -m unittest tests.test_admin_settings_authorization -v

Uses the shared throwaway SQLite database, fictional example.com accounts and a
temporary uploads directory (app.api.v1.admin.UPLOADS_DIR is patched).
"""
import os
import sys
import tempfile
import unittest
import uuid
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _isolated_db  # noqa: E402,F401  (must run before any app import)

import httpx  # noqa: E402
from sqlalchemy import func, update  # noqa: E402

import app.api.v1.admin as admin_module  # noqa: E402
from app.app import app  # noqa: E402
from app.database.db import User, async_session_maker, create_db_and_tables, engine  # noqa: E402
from app.services.site_settings import get_site_config  # noqa: E402

PASSWORD = "SettingsAuthz-Test-Passw0rd!"
SETTINGS_URL = "/api/v1/admin/settings"
SETTING_FIELDS = ("site_name", "site_description", "site_url", "logo_url", "allow_registration",
                  "og_title", "og_description", "og_image_url")

LOGO = f"logo_{'1' * 32}.png"
OG = f"logo_{'2' * 32}.png"
BASELINE = {
    "site_name": "Authz Baseline Site",
    "site_description": "Baseline description",
    "logo_url": f"/uploads/{LOGO}",
    "og_image_url": f"/uploads/{OG}",
    "allow_registration": True,
}
# What an attacker would send: rename the site, swap the logo for an external
# image and clear the OG image (which, if accepted, would delete both files).
HOSTILE_UPDATE = {
    "site_name": "pwned",
    "logo_url": "https://attacker.example/logo.png",
    "og_image_url": None,
    "allow_registration": False,
}


class AdminSettingsAuthorizationTests(unittest.IsolatedAsyncioTestCase):

    async def asyncSetUp(self):
        await create_db_and_tables()
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = self._tmp.name
        self.patch = mock.patch.object(admin_module, "UPLOADS_DIR", self.tmp)
        self.patch.start()
        self.env = mock.patch.dict(os.environ, {"HCAPTCHA_ENABLED": "false"})
        self.env.start()
        os.environ.pop("FIRST_ADMIN_EMAIL", None)
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")

        async with async_session_maker() as s:
            cfg = await get_site_config(s)
            self._saved = {f: getattr(cfg, f) for f in SETTING_FIELDS}
            for field, value in BASELINE.items():
                setattr(cfg, field, value)
            s.add(cfg)
            await s.commit()
        for name, content in ((LOGO, b"logo-bytes"), (OG, b"og-bytes")):
            with open(os.path.join(self.tmp, name), "wb") as f:
                f.write(content)

        suffix = uuid.uuid4().hex[:8]
        self.emails = {role: f"{role}+{suffix}@example.com" for role in ("admin", "former", "guest", "author")}
        for email in self.emails.values():
            r = await self.client.post("/auth/register", json={"email": email, "password": PASSWORD})
            self.assertEqual(r.status_code, 201, r.text)
        async with async_session_maker() as s:
            for role, email in self.emails.items():
                superuser = role in ("admin", "former")
                await s.execute(update(User).where(func.lower(User.email) == email.lower()).values(
                    is_active=True, is_superuser=superuser,
                    role="admin" if superuser else role))
            await s.commit()
        self.headers = {role: await self._auth(email) for role, email in self.emails.items()}
        self.headers["anonymous"] = {}
        # "former": a superuser deactivated after logging in. The token it already
        # holds must stop working, because the endpoints require an active superuser.
        async with async_session_maker() as s:
            await s.execute(update(User).where(func.lower(User.email) == self.emails["former"].lower())
                            .values(is_active=False))
            await s.commit()

    async def asyncTearDown(self):
        async with async_session_maker() as s:
            cfg = await get_site_config(s)
            for field, value in self._saved.items():
                setattr(cfg, field, value)
            s.add(cfg)
            # Leave no superuser behind for other test modules sharing this database.
            await s.execute(update(User).where(func.lower(User.email).in_(
                [e.lower() for e in self.emails.values()])).values(is_superuser=False))
            await s.commit()
        self.env.stop()
        self.patch.stop()
        await self.client.aclose()
        await engine.dispose()
        self._tmp.cleanup()

    async def _auth(self, email):
        r = await self.client.post("/auth/jwt/login", data={"username": email, "password": PASSWORD})
        self.assertEqual(r.status_code, 200, r.text)
        return {"Authorization": f"Bearer {r.json()['access_token']}"}

    async def _stored_settings(self):
        async with async_session_maker() as s:
            cfg = await get_site_config(s)
            return {f: getattr(cfg, f) for f in SETTING_FIELDS}

    def _upload_snapshot(self):
        """Name -> (bytes, mtime_ns) for every file in the uploads directory."""
        snap = {}
        for name in os.listdir(self.tmp):
            path = os.path.join(self.tmp, name)
            with open(path, "rb") as f:
                snap[name] = (f.read(), os.stat(path).st_mtime_ns)
        return snap

    UNAUTHORISED = (("anonymous", 401), ("former", 401), ("guest", 403), ("author", 403))

    async def test_non_admins_cannot_read_admin_settings(self):
        for who, expected in self.UNAUTHORISED:
            with self.subTest(who=who):
                r = await self.client.get(SETTINGS_URL, headers=self.headers[who])
                self.assertEqual(r.status_code, expected, r.text)
                self.assertEqual(set(r.json()), {"detail"}, r.text)  # only an error, no settings
                for value in (BASELINE["site_name"], LOGO, OG):
                    self.assertNotIn(value, r.text)

    async def test_non_admins_cannot_change_settings_or_touch_uploads(self):
        before_settings = await self._stored_settings()
        before_files = self._upload_snapshot()
        self.assertEqual(set(before_files), {LOGO, OG})
        for who, expected in self.UNAUTHORISED:
            with self.subTest(who=who):
                r = await self.client.put(SETTINGS_URL, json=HOSTILE_UPDATE, headers=self.headers[who])
                self.assertEqual(r.status_code, expected, r.text)
                self.assertEqual(set(r.json()), {"detail"}, r.text)
                self.assertEqual(await self._stored_settings(), before_settings)
                self.assertEqual(self._upload_snapshot(), before_files)

    async def test_public_settings_still_show_the_configured_logo(self):
        for who, _ in self.UNAUTHORISED:
            await self.client.put(SETTINGS_URL, json=HOSTILE_UPDATE, headers=self.headers[who])
        r = await self.client.get("/api/v1/settings")
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["logo_url"], BASELINE["logo_url"])
        self.assertEqual(r.json()["site_name"], BASELINE["site_name"])

    async def test_active_superuser_can_read_and_update_settings(self):
        r = await self.client.get(SETTINGS_URL, headers=self.headers["admin"])
        self.assertEqual(r.status_code, 200, r.text)
        for field, value in BASELINE.items():
            self.assertEqual(r.json()[field], value)

        files_before = self._upload_snapshot()
        update_body = {**BASELINE, "site_name": "Renamed By Admin"}  # logo and OG unchanged
        r = await self.client.put(SETTINGS_URL, json=update_body, headers=self.headers["admin"])
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["site_name"], "Renamed By Admin")
        self.assertEqual((await self._stored_settings())["site_name"], "Renamed By Admin")
        self.assertEqual(self._upload_snapshot(), files_before)  # still-referenced files are kept


if __name__ == "__main__":
    unittest.main()
