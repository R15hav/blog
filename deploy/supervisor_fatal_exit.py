#!/usr/local/bin/python3
"""Supervisor event listener: stop supervisord when a program cannot stay up.

Two failure modes end the container, so /deploy/start.sh can exit non-zero and
the container restart policy can recover it:

- Startup failure. A program that exits before `startsecs`, `startretries`
  times in a row, goes FATAL (STARTING -> BACKOFF -> ... -> FATAL).
- Runtime crash loop. A program that reached RUNNING and then exits is
  restarted by supervisord with a fresh retry count (EXITED -> STARTING ->
  RUNNING), so it never goes FATAL. This listener counts consecutive runs that
  ended within STABLE_SECONDS of reaching RUNNING, and stops supervisord on the
  CRASH_LIMIT-th. A run that lasted STABLE_SECONDS or longer resets the count,
  so an isolated crash, even long after earlier ones, is just restarted.

Requested stops (docker stop, our own shutdown) produce STOPPING/STOPPED, not
EXITED, so they are never counted. Uptime is measured when events are handled
here; delivery lags by a second or two, which is small against the window.

The reason is written to /run/paper-fatal for start.sh to report. stdout is
the supervisor protocol channel: only protocol tokens go there.
"""
import os
import signal
import sys
import time

MARKER = "/run/paper-fatal"
PIDFILE = "/run/supervisord.pid"
STABLE_SECONDS = 60  # a run this long counts as healthy and resets the count
CRASH_LIMIT = 3  # consecutive short-lived runs that end the container

running_since = {}  # program name -> monotonic time it reached RUNNING
rapid_crashes = {}  # program name -> consecutive runs shorter than STABLE_SECONDS


def supervisord_pid():
    try:
        with open(PIDFILE) as f:
            return int(f.read().strip())
    except (OSError, ValueError):
        return os.getppid()


def stop_container(reason):
    if os.path.exists(MARKER):
        return  # already shutting down
    try:
        with open(MARKER, "w") as f:
            f.write(reason + "\n")
    except OSError as exc:
        sys.stderr.write("[fatal_exit] cannot write %s: %s\n" % (MARKER, type(exc).__name__))
    sys.stderr.write("[fatal_exit] %s; stopping supervisord\n" % reason)
    sys.stderr.flush()
    try:
        os.kill(supervisord_pid(), signal.SIGTERM)
    except OSError:
        pass


def handle(eventname, fields, now):
    name = fields.get("processname", "unknown")
    if eventname == "PROCESS_STATE_FATAL":
        stop_container("%s failed to start (FATAL)" % name)
    elif eventname == "PROCESS_STATE_RUNNING":
        running_since[name] = now
    elif eventname == "PROCESS_STATE_EXITED":
        started = running_since.pop(name, None)
        if started is None or now - started >= STABLE_SECONDS:
            # Stable run, or no RUNNING seen (listener restarted): don't count history.
            rapid_crashes[name] = 0
        rapid_crashes[name] = rapid_crashes.get(name, 0) + 1
        if rapid_crashes[name] >= CRASH_LIMIT:
            stop_container(
                "%s crashed %d times in a row, each within %ds of starting"
                % (name, rapid_crashes[name], STABLE_SECONDS)
            )


def parse(text):
    return dict(p.split(":", 1) for p in text.split() if ":" in p)


def main():
    stdin, stdout = sys.stdin.buffer, sys.stdout.buffer
    while True:
        stdout.write(b"READY\n")
        stdout.flush()
        line = stdin.readline()
        if not line:
            return
        headers = parse(line.decode("utf-8", "replace"))
        try:
            length = int(headers["len"])
        except (KeyError, ValueError):
            return
        payload = stdin.read(length).decode("utf-8", "replace")
        handle(headers.get("eventname"), parse(payload), time.monotonic())
        stdout.write(b"RESULT 2\nOK")
        stdout.flush()


if __name__ == "__main__":
    main()
