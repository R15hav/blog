#!/usr/bin/env bash
# Docker smoke test for container health and fail-fast behaviour (issue #74)
# and the image's PostgreSQL-only DATABASE_URL requirement (issue #120).
# Run from the repo root:  tests/docker/health-smoke.sh   (SKIP_BUILD=1 reuses the image)
# Creates only resources named paper-health-smoke* / image paper:health-74.
# No host ports are published.
set -euo pipefail

cd "$(dirname "$0")/../.."
IMAGE=paper:health-74
PROJECT="paper-health-smoke-$RANDOM"
FATAL_NAME="paper-health-smoke-fatal-$RANDOM"
LOOP_NAME="paper-health-smoke-loop-$RANDOM"
CFG_PREFIX="paper-health-smoke-cfg-$RANDOM"
CFG_NAMES=("$CFG_PREFIX-missing" "$CFG_PREFIX-sqlite" "$CFG_PREFIX-nodb" "$CFG_PREFIX-down" "$CFG_PREFIX-auth")
LEAK="SmokeLeakPw$RANDOM"  # a password that must never appear in container output
# The Compose database, reached over the project network by standalone containers.
NET="${PROJECT}_default"
PG_URL="postgresql+asyncpg://blog_user:blog_pass@db:5432/blog_db?sslmode=disable"
TMP="$(mktemp -d)"
SECRET_VALUE="$(python3 -c 'import secrets;print(secrets.token_hex(32))')"
FAILED=0
RESULTS=()

printf 'SECRET=%s\n' "$SECRET_VALUE" > "$TMP/env"
cat > "$TMP/override.yml" <<YML
services:
  app:
    image: $IMAGE
    pull_policy: never
    ports: !reset []
YML

dc() { docker compose -p "$PROJECT" --env-file "$TMP/env" -f docker-compose.yml -f "$TMP/override.yml" "$@"; }

cleanup() {
    dc down -v --remove-orphans >/dev/null 2>&1 || true
    docker rm -f "$FATAL_NAME" "$LOOP_NAME" "${CFG_NAMES[@]}" >/dev/null 2>&1 || true
    rm -rf "$TMP"
}
trap cleanup EXIT

record() { # name status detail
    RESULTS+=("$2  $1  $3")
    [ "$2" = PASS ] || FAILED=1
    echo "[$2] $1 $3"
}

app_cid() { dc ps -a -q app; }
health() { docker inspect -f '{{.State.Health.Status}}' "$(app_cid)" 2>/dev/null || echo none; }
running() { docker inspect -f '{{.State.Running}}' "$(app_cid)" 2>/dev/null || echo false; }
wait_for() { # timeout cmd...
    local deadline=$((SECONDS + $1)); shift
    while [ $SECONDS -lt $deadline ]; do
        if "$@"; then return 0; fi
        sleep 2
    done
    return 1
}
is_healthy() { [ "$(health)" = healthy ]; }
is_unhealthy() { [ "$(health)" = unhealthy ]; }
http_code() { dc exec -T app curl -s -o /dev/null -w '%{http_code}' --max-time 8 "http://127.0.0.1:8080/healthz" 2>/dev/null || true; }
code_is_503() { [ "$(http_code)" = 503 ]; }
node_pids() { # pids of the Next.js server (it renames itself to next-server)
    dc exec -T app sh -c 'for d in /proc/[0-9]*; do
        c=$(tr "\0" " " < $d/cmdline 2>/dev/null) || continue
        case "$c" in "next-server"*) echo "${d#/proc/}";; esac
    done' 2>/dev/null | tr -d '\r' | sort | tr '\n' ' '
}

if [ "${SKIP_BUILD:-0}" != 1 ]; then
    echo "Building $IMAGE ..."
    docker build -t "$IMAGE" .
fi

# ---- Scenario 1: healthy -------------------------------------------------
dc up -d --wait --wait-timeout 180 >/dev/null
body="$(dc exec -T app curl -s http://127.0.0.1:8080/healthz || true)"
sqlite_file="$(dc exec -T app sh -c 'test -e /app/backend/test.db && echo present || echo absent' | tr -d '\r')"
if [ "$(health)" = healthy ] && [ "$body" = '{"status":"ok"}' ] && [ "$sqlite_file" = absent ]; then
    record "1  healthy" PASS "(health=healthy body=$body sqlite file $sqlite_file)"
else
    record "1  healthy" FAIL "(health=$(health) body=$body sqlite file $sqlite_file)"
fi

# ---- Scenario 1b: brief crash is restarted in place ----------------------
t0=$SECONDS
before="$(node_pids)"
pid="${before%% *}"
if [ -z "$pid" ]; then
    record "1b crash restart" FAIL "(no server.js pid found)"
else
    dc exec -T app sh -c "kill $pid"
    ok=0
    newpid_seen() { local n; n="$(node_pids)"; [ -n "$n" ] && [ "$n" != "$before" ]; }
    if wait_for 60 newpid_seen && wait_for 60 is_healthy && [ "$(running)" = true ]; then ok=1; fi
    if [ "$ok" = 1 ]; then
        record "1b crash restart" PASS "(pid $pid -> $(node_pids), healthy again, $((SECONDS - t0))s)"
    else
        record "1b crash restart" FAIL "(before=$before after=$(node_pids) health=$(health) running=$(running))"
    fi
fi

# ---- Scenario 1c: stale crash history is forgotten after a stable run -------
# 1b left one short-lived run on the count. Crash once more right away (count 2,
# one below the limit of 3), let the restarted server run for over 60s, then
# crash it again: that run was stable, so the count resets and the container
# must stay up instead of exiting on a third "consecutive" crash.
t0=$SECONDS
ok=1; detail=""
new_server() { # wait for a next-server pid different from $1; prints it
    local n deadline=$((SECONDS + 60))
    while [ $SECONDS -lt $deadline ]; do
        n="$(node_pids)"; n="${n%% *}"
        if [ -n "$n" ] && [ "$n" != "$1" ]; then echo "$n"; return 0; fi
        sleep 1
    done
    return 1
}
p1="$(node_pids)"; p1="${p1%% *}"
dc exec -T app sh -c "kill $p1"
p2="$(new_server "$p1")" || { ok=0; detail+="no restart after 2nd crash "; }
sleep 65
[ "$(running)" = true ] || { ok=0; detail+="exited before 3rd crash "; }
dc exec -T app sh -c "kill $p2" 2>/dev/null || true
p3="$(new_server "$p2")" || { ok=0; detail+="no restart after 3rd crash "; }
sleep 15
[ "$(running)" = true ] || { ok=0; detail+="container exited on stale history "; }
wait_for 60 is_healthy || { ok=0; detail+="not healthy again (health=$(health)) "; }
if [ "$ok" = 1 ]; then
    record "1c stale history" PASS "(pids $p1 -> $p2 -> $p3, still running and healthy, $((SECONDS - t0))s)"
else
    record "1c stale history" FAIL "($detail)"
fi

# ---- Scenario 2: DB down -------------------------------------------------
t0=$SECONDS
dc stop db >/dev/null 2>&1
ok=1; detail=""
wait_for 30 code_is_503 || { ok=0; detail="no 503 (last=$(http_code)) "; }
t503=$((SECONDS - t0))
wait_for 120 is_unhealthy || { ok=0; detail+="never unhealthy (health=$(health)) "; }
tunh=$((SECONDS - t0))
[ "$(running)" = true ] || { ok=0; detail+="container exited "; }
dc start db >/dev/null 2>&1
t1=$SECONDS
wait_for 120 is_healthy || { ok=0; detail+="did not recover (health=$(health)) "; }
if [ "$ok" = 1 ]; then
    record "2  DB down/recover" PASS "(503 after ${t503}s, unhealthy after ${tunh}s, recovered in $((SECONDS - t1))s)"
else
    record "2  DB down/recover" FAIL "($detail)"
fi

# ---- Scenario 3: graceful stop -------------------------------------------
t0=$SECONDS
dc stop -t 20 app >/dev/null 2>&1
code="$(docker inspect -f '{{.State.ExitCode}}' "$(app_cid)" 2>/dev/null || echo '?')"
el=$((SECONDS - t0))
if [ "$code" = 0 ] && [ "$el" -lt 20 ]; then
    record "3  graceful stop" PASS "(exit=$code in ${el}s)"
else
    record "3  graceful stop" FAIL "(exit=$code in ${el}s)"
fi

# ---- Scenario 4: permanent frontend failure ------------------------------
docker run -d --name "$FATAL_NAME" -e "SECRET=$SECRET_VALUE" --network "$NET" -e "DATABASE_URL=$PG_URL" \
    -e NODE_OPTIONS=--paper-invalid-option "$IMAGE" >/dev/null
t0=$SECONDS
exited() { [ "$(docker inspect -f '{{.State.Running}}' "$FATAL_NAME")" = false ]; }
if wait_for 90 exited; then
    el=$((SECONDS - t0))
    code="$(docker inspect -f '{{.State.ExitCode}}' "$FATAL_NAME")"
    if [ "$code" = 1 ] && docker logs "$FATAL_NAME" 2>&1 | grep -q '\[start.sh\] FATAL: frontend failed to start'; then
        record "4  fatal frontend exits" PASS "(exit=$code after ${el}s)"
    else
        record "4  fatal frontend exits" FAIL "(exit=$code after ${el}s, FATAL log missing?)"
    fi
else
    record "4  fatal frontend exits" FAIL "(still running after 90s)"
fi

# ---- Scenario 5: runtime crash loop -------------------------------------
# The Next.js server reaches RUNNING, then exits 4s later, every time (a real
# runtime crash, not a startup failure, so supervisord never marks it FATAL).
# The listener must stop the container after 3 such consecutive runs.
printf 'setTimeout(() => process.exit(1), 4000);\n' > "$TMP/crash-after-4s.js"
chmod 0755 "$TMP"; chmod 0644 "$TMP/crash-after-4s.js"
docker run -d --name "$LOOP_NAME" -e "SECRET=$SECRET_VALUE" --network "$NET" -e "DATABASE_URL=$PG_URL" -v "$TMP/crash-after-4s.js:/smoke/crash.js:ro" \
    -e NODE_OPTIONS=--require=/smoke/crash.js "$IMAGE" >/dev/null
t0=$SECONDS
loop_exited() { [ "$(docker inspect -f '{{.State.Running}}' "$LOOP_NAME")" = false ]; }
if wait_for 120 loop_exited; then
    el=$((SECONDS - t0))
    code="$(docker inspect -f '{{.State.ExitCode}}' "$LOOP_NAME")"
    logs="$(docker logs "$LOOP_NAME" 2>&1)"
    runs="$(printf '%s\n' "$logs" | grep -c "success: frontend entered RUNNING state" || true)"
    if [ "$code" = 1 ] && printf '%s\n' "$logs" | grep -q '\[start.sh\] FATAL: frontend crashed 3 times in a row'; then
        record "5  runtime crash loop exits" PASS "(exit=$code after ${el}s, frontend reached RUNNING ${runs}x)"
    else
        record "5  runtime crash loop exits" FAIL "(exit=$code after ${el}s, runs=$runs, crash-loop line missing?)"
    fi
else
    record "5  runtime crash loop exits" FAIL "(still running after 120s)"
fi

# ---- Scenarios 6-10: DATABASE_URL must be PostgreSQL (#120) ---------------
# Each container must exit non-zero without falling back to SQLite: invalid
# configuration before migrations, an unusable database during migrations, and
# never with services started, a SQLite file written, or credentials printed.
stopped() { [ "$(docker inspect -f '{{.State.Running}}' "$1" 2>/dev/null)" = false ]; }
db_case() { # label name expect_text migrations_expected(0|1) docker-run-args...
    local label="$1" name="$2" expect="$3" want_mig="$4"; shift 4
    local t0=$SECONDS
    docker run -d --name "$name" -e "SECRET=$SECRET_VALUE" "$@" "$IMAGE" >/dev/null
    if ! wait_for 90 stopped "$name"; then
        record "$label" FAIL "(still running after 90s)"; return
    fi
    local el=$((SECONDS - t0)) code logs mig svc leak sqlite=absent
    code="$(docker inspect -f '{{.State.ExitCode}}' "$name")"
    logs="$(docker logs "$name" 2>&1)"
    mig="$(printf '%s\n' "$logs" | grep -c 'Running alembic migrations' || true)"
    svc="$(printf '%s\n' "$logs" | grep -c 'Starting supervisord' || true)"
    leak="$(printf '%s\n' "$logs" | grep -c -e "$LEAK" -e smokeuser || true)"
    docker cp "$name:/app/backend/test.db" "$TMP/probe.db" >/dev/null 2>&1 && sqlite=present
    local detail="exit=$code after ${el}s, migrations=$mig, services=$svc, sqlite file $sqlite, leaks=$leak"
    if [ "$code" != 0 ] && [ "$mig" = "$want_mig" ] && [ "$svc" = 0 ] && [ "$sqlite" = absent ] \
        && [ "$leak" = 0 ] && printf '%s\n' "$logs" | grep -q -e "$expect"; then
        record "$label" PASS "($detail)"
    else
        record "$label" FAIL "($detail; expected text: $expect)"
    fi
}
db_case "6  DATABASE_URL missing" "${CFG_NAMES[0]}" "DATABASE_URL is not set" 0
db_case "7  explicit SQLite URL" "${CFG_NAMES[1]}" "DATABASE_URL points to SQLite" 0 \
    -e "DATABASE_URL=sqlite+aiosqlite:///./test.db"
db_case "8  URL without database" "${CFG_NAMES[2]}" "DATABASE_URL does not name a database" 0 \
    -e "DATABASE_URL=postgresql://smokeuser:$LEAK@db:5432/"
db_case "9  PostgreSQL unreachable" "${CFG_NAMES[3]}" "Connect call failed\|ConnectionRefusedError" 1 \
    --network "$NET" -e "DATABASE_URL=postgresql+asyncpg://smokeuser:$LEAK@db:5999/blog_db?sslmode=disable"
db_case "10 wrong credentials" "${CFG_NAMES[4]}" "password authentication failed" 1 \
    --network "$NET" -e "DATABASE_URL=postgresql+asyncpg://blog_user:$LEAK@db:5432/blog_db?sslmode=disable"

echo
echo "==== Summary ===="
printf '%s\n' "${RESULTS[@]}"
exit "$FAILED"
