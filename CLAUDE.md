# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

Full-stack blog app: FastAPI backend ([backend/](backend/)) + Next.js 16 frontend ([frontend/](frontend/)). Backend on port 8000, frontend on port 3000. Single-container production build via the root [Dockerfile](Dockerfile) (nginx + supervisord), or split via [docker-compose.yml](docker-compose.yml) with Postgres.

## Commands

### Backend

```bash
# Run dev server — MUST be run from backend/, not the repo root
cd backend
uv run python main.py
# or
uv run uvicorn app.app:app --reload --host 0.0.0.0 --port 8000
```

`uv run` from the repo root fails with `ModuleNotFoundError: No module named 'uvicorn'` because [backend/pyproject.toml](backend/pyproject.toml) defines the `uv` project root. Python 3.12+ required.

### Database migrations (Alembic)

Alembic is configured ([backend/alembic.ini](backend/alembic.ini), [backend/alembic/env.py](backend/alembic/env.py)) and imports `DATABASE_SETTINGS` from `app.database.db`, so it uses exactly the same URL and `connect_args` as the app (see `app/database/connection.py` below). Run from `backend/`:

```bash
uv run alembic revision --autogenerate -m "description"
uv run alembic upgrade head
uv run alembic downgrade -1
```

Note: [app.py](backend/app/app.py) also calls `create_db_and_tables()` (`metadata.create_all`) on startup as a safety net for fresh SQLite installs. For schema changes against an existing DB, write a migration — `create_all` will not alter existing tables.

### Frontend

```bash
cd frontend
npm run dev       # next dev (Turbopack)
npm run build     # production build (output: "standalone")
npm run lint      # eslint
```

Use Node 24 LTS, which CI and the Docker image use (Next.js 16 itself requires Node ≥ 20.9.0, and `@editorjs/embed` declares ≥ 24). Use [nvm](https://github.com/nvm-sh/nvm); the system Node on Debian/Ubuntu is often too old and will refuse to start.

## Architecture

### Backend ([backend/app/](backend/app/))

Layered FastAPI app: `api/v1/*` (routes) → `services/*` (business logic) → `database/db.py` (SQLAlchemy models). Routes are thin handlers that call services; services own all transactions, ownership checks, and date parsing.

- **[app/app.py](backend/app/app.py)** — entry point. Mounts `fastapi-users` routers (`/auth/*`, `/users/*`), application routers under `/api/v1/`, and serves uploaded files at `/uploads/`. Lifespan handler runs `create_db_and_tables()` and calls `bootstrap_first_admin()` ([services/bootstrap.py](backend/app/services/bootstrap.py)): only when no superuser exists and both `FIRST_ADMIN_EMAIL` and `FIRST_ADMIN_PASSWORD` are set, it creates that address as a **new** active superuser account. If the email already belongs to an account, it refuses and logs an error; it never promotes or activates an existing account. Once any superuser exists it is a no-op (recover a lost sole admin with SQL).
- **[app/api/v1/](backend/app/api/v1/)** — `articles.py` (CRUD + likes + comments), `admin.py` (users, themes, stats, site settings, logo upload — all gated by `current_superuser`), `author.py` (author dashboard), `profile.py` (user profile, experience, qualifications, school education).
- **[app/services/](backend/app/services/)** — `articles.py`, `admin.py`, `theme.py`, `site_settings.py`, `profile.py`. Service functions take an `AsyncSession` and return dicts or ORM instances.
- **[app/database/db.py](backend/app/database/db.py)** — all SQLAlchemy models (`User`, `Post`, `Like`, `Comment`, `UserProfile`, `Experience`, `Qualification`, `SchoolEducation`, `ThemeConfig`, `SiteConfig`), async engine, and `get_async_session` dependency. The engine is built from `DATABASE_SETTINGS` produced by **[app/database/connection.py](backend/app/database/connection.py)**, which rewrites Postgres URL schemes to `postgresql+asyncpg://`, removes `sslmode`/`ssl` from the query and translates them into asyncpg's `ssl` connect argument (`disable` → `False`, `require` or absent → mandatory unverified TLS, `allow`/`prefer`/`verify-ca`/`verify-full` → passed to asyncpg), and adds a 10s connect timeout to avoid silent 60s hangs. Unknown, repeated or conflicting values raise `ValueError`.
- **[app/core/users.py](backend/app/core/users.py)** — `fastapi-users` wiring. Defines `current_active_user`, `current_optional_user`, and `current_author_or_admin` (custom dependency that 403s unless `is_superuser` or `role in ("author", "admin")`). There is no `on_after_register` override: `User.is_active` in `db.py` defaults to `False`, so new self-registrations are inserted inactive and require admin approval. Role taxonomy: `guest` (default after activation — like, comment, and profile only), `author` (write access to articles and author dashboard), `admin` (`is_superuser=True` — full access). `PATCH /api/v1/admin/users/{id}/role` accepts only `guest` or `author`; the endpoint rejects self-changes and rejects changes to superuser rows. Granting `admin` (superuser) is done by the `FIRST_ADMIN_EMAIL` + `FIRST_ADMIN_PASSWORD` bootstrap (first admin only) or a direct DB update.

Auth: `POST /auth/jwt/login`, `POST /auth/jwt/logout`, `POST /auth/register`, plus `fastapi-users` reset-password and verify routers under `/auth`. JWT lifetime is 1 hour, secret from the required `SECRET` env var (validated by [app/core/secret.py](backend/app/core/secret.py): at least 32 characters, not a placeholder; the app will not import without it). Note: `/auth/jwt/login`, `/auth/jwt/logout`, and `/auth/register` are all **custom routes** ([app/api/v1/login.py](backend/app/api/v1/login.py), [app/api/v1/register.py](backend/app/api/v1/register.py)) — the built-in fastapi-users `get_auth_router(...)` is not mounted. The login route runs `verify_hcaptcha` before credential authentication; the register route does the same before user creation. The reset-password and verify routers remain the unmodified fastapi-users built-ins.

### Frontend ([frontend/app/](frontend/app/))

Next.js App Router with three route groups:

- **[(auth)/](frontend/app/(auth)/)** — login, register, forgot-password
- **[(blog)/](frontend/app/(blog)/)** — public feed, article view, search, plus authenticated `create-article`, `update-article/[articleId]`, `dashboard`, `profile`. The blog layout dynamically injects the active theme stylesheet and generates metadata (OpenGraph/Twitter) from the backend's `/api/v1/settings`.
- **[(admin)/](frontend/app/(admin)/)** — admin panel (articles, comments, users, theme, site settings). Wrapped by [AdminGuard.js](frontend/app/(admin)/AdminGuard.js), which redirects to `/login` unless the user is a superuser, admin, or author. Admin-only nav items (`Users`, `Theme`) are hidden from non-superusers.

Shared:
- **[app/_lib/api_callout.js](frontend/app/_lib/api_callout.js)** — fetch wrappers for every backend endpoint. API base from `NEXT_PUBLIC_API_URL` env (defaults to empty string in this file but `http://localhost:8000` elsewhere — keep an eye on this when deploying).
- **[app/_lib/theme.ts](frontend/app/_lib/theme.ts)** — server-side fetchers for active theme URL and public site config; cached with `next: { revalidate: 60 }`.
- **[app/_lib/utility.js](frontend/app/_lib/utility.js)** — `getTokenFromLocalStorage()` decodes JWT payload to extract `owner_id`; `getCurrentFormattedDate()` produces the `"%Y-%m-%d %H:%M:%S"` string the backend expects.
- **[app/context/AuthContext.tsx](frontend/app/context/AuthContext.tsx)** — auth state. On mount, reads `access_token` from localStorage and verifies via `GET /users/me`; clears the token on failure.
- **[app/sitemap.js](frontend/app/sitemap.js) / [app/robots.js](frontend/app/robots.js)** — fetch site URL and published article list from the backend at build/request time.

### Themes & Site Settings

Admins can register external CSS URLs as `ThemeConfig` rows and activate one at a time. The active stylesheet is injected via `<link>` in [(blog)/layout.tsx](frontend/app/(blog)/layout.tsx). Site-wide config (name, description, logo, OG metadata, `allow_registration` flag) lives in a singleton `SiteConfig` row, exposed publicly at `/api/v1/settings` and editable via `/api/v1/admin/settings`. Logo uploads go to `backend/uploads/` (served at `/uploads/`).

## Configuration

| Variable              | Default                          | Where it's read                              |
|-----------------------|----------------------------------|----------------------------------------------|
| `DATABASE_URL`        | `sqlite+aiosqlite:///./test.db`  | [db.py](backend/app/database/db.py), [alembic/env.py](backend/alembic/env.py) — the default is for local dev and tests; the Docker image requires a PostgreSQL URL ([database/url_check.py](backend/app/database/url_check.py), run by `deploy/start.sh`) |
| `SECRET`              | (required, no default)           | [core/users.py](backend/app/core/users.py) via [core/secret.py](backend/app/core/secret.py) — startup fails if missing, a known placeholder, under 32 chars, low-variety or a repeated pattern (sanity checks, not an entropy test); `deploy/start.sh` checks it before migrations |
| `FRONTEND_URL`        | `http://localhost:3000`          | [app.py](backend/app/app.py) (CORS allow-origin) |
| `FIRST_ADMIN_EMAIL`   | (unset)                          | [services/bootstrap.py](backend/app/services/bootstrap.py) — with `FIRST_ADMIN_PASSWORD`, creates the first admin as a new account only while no superuser exists; refuses if the email already has an account |
| `FIRST_ADMIN_PASSWORD`| (unset)                          | [services/bootstrap.py](backend/app/services/bootstrap.py) — at least 12 chars; remove after first start |
| `NEXT_PUBLIC_API_URL` | varies (`""` or `http://localhost:8000`) | frontend fetchers                    |
| `NEXT_PUBLIC_APP_URL` | `http://localhost:3000`          | [robots.js](frontend/app/robots.js), [sitemap.js](frontend/app/sitemap.js) |
| `HCAPTCHA_ENABLED`    | `"false"`                        | [services/captcha.py](backend/app/services/captcha.py) — set `true`/`1`/`yes` (case-insensitive) to enable |
| `HCAPTCHA_SECRET`     | (unset)                          | [services/captcha.py](backend/app/services/captcha.py) — required when `HCAPTCHA_ENABLED=true` |
| `HCAPTCHA_VERIFY_URL` | `https://api.hcaptcha.com/siteverify` | [services/captcha.py](backend/app/services/captcha.py) — overrides the verify endpoint (tests and private mirrors) |
| `NEXT_PUBLIC_HCAPTCHA_SITE_KEY` | (unset)              | [RegisterForm.js](frontend/app/(auth)/register/RegisterForm.js) — **build-time** (Next.js `NEXT_PUBLIC_*`); changing it requires a rebuild, not just a restart |

The backend does **not** load `backend/.env` automatically (`python-dotenv` is a dependency but is never imported). Pass it explicitly: `uv run --env-file .env uvicorn app.app:app --reload --port 8000`.

## Key Gotchas

- **Run backend from `backend/`, not the repo root** — `uv` won't find `pyproject.toml` otherwise.
- **`Post.published` is a `String`** (`"true"`/`"false"`), not a boolean. Services call `str(post.published).lower()` before saving and compare with `Post.published == "true"`. The frontend handles both `"true"` and `true` (see [sitemap.js:30](frontend/app/sitemap.js#L30)).
- **`ArticleBase.created_date`** is a string in `"%Y-%m-%d %H:%M:%S"` format. The service layer calls `datetime.strptime` with this exact format and 400s on mismatch. Use [getCurrentFormattedDate()](frontend/app/_lib/utility.js#L24) on the frontend.
- **`fastapi_users_db_sqlalchemy.generics.GUID`** is used for all UUID PKs/FKs (cross-dialect: native UUID on Postgres; on SQLite `GUID` declares `CHAR(36)`, while the initial migration created these columns as `CHAR(32)`, a length SQLite doesn't enforce). Don't replace with `UUID(as_uuid=True)`.
- **`alembic/env.py`** ignores the SQLite-only `CHAR(32)`/`GUID` length difference so `alembic check` is usable on SQLite.
- **New registrations are inactive by default** — the `User.is_active` model default is `False`, so the initial INSERT is already inactive (no post-registration hook). Registration has no first-admin exception; the first administrator is created by the server (see `bootstrap_first_admin()`). An admin must activate via `PATCH /api/v1/admin/users/{id}/activate` before the user can log in.
- **Email uniqueness is case-insensitive in the database** — `User.email` overrides the fastapi-users column (no case-sensitive unique index); a unique index `ix_users_email_lower` on `lower(email)` enforces one account per address on PostgreSQL and SQLite (migration `e7b2c4d9a1f0`, which refuses to run if existing accounts differ only by case). Emails are stored as typed; lookups use `lower(email)`. Live PostgreSQL tests create throwaway databases via `tests/_pg_temp.py`.
- **`reactStrictMode: false`** in [next.config.ts](frontend/next.config.ts) is intentional — Editor.js double-init breaks under Strict Mode. Don't re-enable.
- **Postgres SSL**: asyncpg doesn't accept `sslmode` in the URL, so `app/database/connection.py` removes it and passes the translated `ssl` value via `connect_args`. **A Postgres URL without `sslmode` requires SSL**; plain-text databases must say `?sslmode=disable` (Compose does). `PGSSLMODE` is never consulted. If switching engines, replicate this.
- **Write access** uses three layers: `current_active_user` (logged-in), `current_author_or_admin` (role gate for create/update articles), `current_superuser` (admin-only routes). Ownership is then re-checked inside services (`if not user.is_superuser and obj.owner_id != user.id: 403`).
- **`SECRET`** for JWT has no default: it must be set or the backend (and the container, and `docker compose`) refuses to start. [core/secret.py](backend/app/core/secret.py) rejects obviously unsafe values (at least 32 characters, not a placeholder or a repeated pattern); these are sanity checks, not an entropy guarantee — generate with `openssl rand -hex 32`. Changing it invalidates all existing tokens. Tests get a fixed value from `tests/_isolated_db.py`.
- **`NEXT_PUBLIC_HCAPTCHA_SITE_KEY`** is consumed at Next.js build time, not runtime — changing it requires a rebuild, not just a restart. On Render this means a fresh deploy.
- **When `HCAPTCHA_ENABLED=true` but `HCAPTCHA_SECRET` is missing**, registration and login return 500 (misconfigured) — fail-loud rather than silently letting users through.
- **Local-dev env split**: `HCAPTCHA_ENABLED` and `HCAPTCHA_SECRET` go in `backend/.env`; `NEXT_PUBLIC_HCAPTCHA_SITE_KEY` goes in `frontend/.env.local` (copy from `frontend/.env.example`). A root-level `.env` is read by `docker compose` only — `uv run --env-file .env` (from `backend/`) reads `backend/.env` and `next dev` looks at `frontend/.env.local`. After editing the frontend file, restart `next dev`.

## Deployment Notes

The production artifact is the **single-container** root [Dockerfile](Dockerfile): one image runs FastAPI (`127.0.0.1:8000`), Next.js standalone (`127.0.0.1:3000`), and nginx (`$PORT`, default 8080) under supervisord. **Only the nginx port is exposed publicly**; backend and frontend are loopback-only.

- [Dockerfile](Dockerfile) — three-stage build: `frontend-builder` (node:24-alpine, no `NEXT_PUBLIC_API_URL` baked), `backend-builder` (python:3.12-slim + uv, `uv sync --frozen --no-dev`), `runtime` (python:3.12-slim + nginx + supervisor + Node 24). HEALTHCHECK runs [deploy/healthcheck.sh](deploy/healthcheck.sh) (nginx `/healthz` plus a static file served by Next.js).
- [deploy/nginx.conf.template](deploy/nginx.conf.template) — rendered by `envsubst '$PORT'` at startup. Routes `/api/v1/`, `/auth/`, `/users/`, `/uploads/`, `= /docs`, `= /openapi.json` → backend; everything else → frontend (Next.js); `= /healthz` proxies to the backend's `GET /api/v1/health` (`SELECT 1`; 503 when the DB is unreachable).
- [deploy/supervisord.conf](deploy/supervisord.conf) — supervises `backend` (uvicorn), `frontend` (`node /app/frontend/server.js`), and `nginx` (`daemon off;`), plus an event listener ([deploy/supervisor_fatal_exit.py](deploy/supervisor_fatal_exit.py)) that stops supervisord when a program goes FATAL at startup or crash-loops at runtime (3 consecutive runs each ending within 60s of reaching RUNNING; a 60s+ run resets the count).
- [deploy/start.sh](deploy/start.sh) — renders nginx config, validates `SECRET` and `DATABASE_URL` (must be PostgreSQL: `python -m app.database.url_check`; exits before migrations otherwise), runs `alembic upgrade head`, then runs supervisord as a child while staying PID 1 (forwards TERM/INT/QUIT; exits 1 when the listener stopped it, so the restart policy recovers the container).
- [render.yaml](render.yaml) — one `blog-app` web service (`env: docker`, `dockerfilePath: ./Dockerfile`) + one managed `blog-db` Postgres + a `uploads` Render Disk mounted at `/app/backend/uploads`. `healthCheckPath: /healthz`.
- [docker-compose.yml](docker-compose.yml) — two services: `db` (Postgres, no published port) + `app` (builds root Dockerfile, only `8080:8080` published, named `uploads` volume).
- [render-deploy.md](render-deploy.md) — operator guide for the consolidated deploy.

### Single-image gotchas

- **Browser uses relative URLs**: `frontend/app/_lib/api_callout.js` defaults `NEXT_PUBLIC_API_URL` to `""`. The root Dockerfile **does not** pass `NEXT_PUBLIC_API_URL` as a build arg, so the client bundle hits `/api/v1/...` same-origin and nginx proxies internally. **Don't** set `NEXT_PUBLIC_API_URL` in `render.yaml` or `docker-compose.yml`.
- **Server-side fetches** in `frontend/app/_lib/theme.ts` and `(blog)/layout.tsx` default to `http://localhost:8000`, which is correct loopback for the consolidated container.
- **Uploads persistence**: backend writes to `/app/backend/uploads`. On Render this is a 1 GB disk; in compose it's the `uploads` named volume. Loss-on-redeploy is fixed.
- **Single-stage `backend/Dockerfile` and two-stage `frontend/Dockerfile` still exist** for split-mode dev experimentation, but they are **not used** by the production deploy — the root Dockerfile is.
- **`FRONTEND_URL`** is now same-origin in production (the public service URL). CORS still applies to it; set it via `sync: false` on Render after the first deploy.
