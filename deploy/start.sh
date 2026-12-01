#!/usr/bin/env bash
#
# Container entrypoint for the consolidated blog-app image.
#
#   1. Render nginx.conf.template -> /etc/nginx/nginx.conf (substituting $PORT)
#   2. Ensure uploads dir exists
#   3. Validate configuration (SECRET, then DATABASE_URL must be PostgreSQL)
#      -- exit non-zero before migrations or any service starts
#   4. Run alembic migrations (loud failure if they break)
#   5. Run supervisord (backend + frontend + nginx) as a child; this script stays
#      PID 1, forwards TERM/INT/QUIT to it, and exits 1 if a program went FATAL
#      at startup or crash-looped at runtime (marker /run/paper-fatal, see
#      supervisor_fatal_exit.py) so the restart
#      policy can recover the container
#
# Required env at runtime:
#   - DATABASE_URL  (PostgreSQL URL; the container exits if it is missing,
#                    malformed or not PostgreSQL. SQLite is for local development
#                    only: in the image its file would live inside the container)
#   - SECRET        (JWT signing secret: at least 32 characters, not a
#                    placeholder; the container exits otherwise.
#                    Generate with: openssl rand -hex 32)
# Optional:
#   - PORT             (default 8080, set by Dockerfile)
#   - FIRST_ADMIN_EMAIL + FIRST_ADMIN_PASSWORD  (both required to create the
#                       first administrator on startup when none exists)
#   - FRONTEND_URL     (CORS allow-origin -- in single-image mode this is
#                       the public URL of the container itself)

set -euo pipefail

PORT="${PORT:-8080}"
export PORT

echo "[start.sh] Rendering nginx config (PORT=${PORT})..."
# Restrict envsubst to $PORT only so nginx-native variables ($host, etc.)
# are left intact in the final config.
envsubst '$PORT' < /deploy/nginx.conf.template > /etc/nginx/nginx.conf

# Validate the rendered config early -- supervisord would otherwise crash-
# loop nginx silently if the template was broken.
nginx -t -c /etc/nginx/nginx.conf

echo "[start.sh] Ensuring uploads directory exists..."
mkdir -p /app/backend/uploads
chmod 0755 /app/backend/uploads

echo "[start.sh] Validating configuration..."
(cd /app/backend && /app/backend/.venv/bin/python -m app.core.secret)
(cd /app/backend && /app/backend/.venv/bin/python -m app.database.url_check)

echo "[start.sh] Running alembic migrations..."
# Loud failure: if migrations break (including an unreachable database or
# wrong credentials), the container must NOT proceed -- serving an app against
# an out-of-date schema corrupts data.
cd /app/backend
uv run --no-sync alembic upgrade head
cd /app

echo "[start.sh] Starting supervisord..."
rm -f /run/paper-fatal
/usr/bin/supervisord -c /deploy/supervisord.conf &
SUPERVISOR_PID=$!

trap 'kill -TERM "$SUPERVISOR_PID" 2>/dev/null || true' TERM INT
trap 'kill -QUIT "$SUPERVISOR_PID" 2>/dev/null || true' QUIT

set +e
STATUS=0
# A trapped signal interrupts `wait`, so loop until supervisord is really gone.
while kill -0 "$SUPERVISOR_PID" 2>/dev/null; do
    wait "$SUPERVISOR_PID"
    STATUS=$?
done

if [ -f /run/paper-fatal ]; then
    echo "[start.sh] FATAL: $(cat /run/paper-fatal); exiting so the restart policy can recover the container" >&2
    exit 1
fi
exit "$STATUS"
