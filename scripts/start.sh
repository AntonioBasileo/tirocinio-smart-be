#!/bin/sh
# Starts the back end, on port 8080, and logs when it starts and how it ends. Everything is
# configured by the environment (README), and this script prints none of it. It does not run
# `migrate`: that is done once, before the copies start.
# Arguments are passed to uvicorn, and win over the options below.
set -eu

CDPATH= cd -- "$(dirname -- "$0")/.."

# The format of the application's logs (config/settings.py), without milliseconds.
log() {
    echo "$(date '+%Y-%m-%d %H:%M:%S') $1 start.sh: $2" >&2
}

# The script stays alive to log the end, so it must pass the signals on: as the first process of a
# container it is the only one that receives them. Both ask uvicorn to stop with SIGTERM: a shell
# starts a background process with SIGINT ignored, and a second SIGINT (Ctrl+C in a terminal also
# reaches the server by itself) would make uvicorn drop the requests under way.
server=
requested=
interrupted=
# The signal is sent again while the server is alive: one that reaches it between its launch and
# its `exec` is taken by the trap it still shares with this shell, and lost. SIGTERM can be repeated:
# uvicorn goes on finishing the requests under way. `kill -0` fails once `sleep` has let the shell
# collect the server, so nothing is sent to a pid that is free again.
stop() {
    requested=$1
    interrupted=yes
    [ -n "$server" ] || return 0
    while kill -0 "$server" 2>/dev/null; do
        kill -TERM "$server" 2>/dev/null || :
        sleep 1 || :  # A signal to the whole group ends `sleep` too.
    done
}
trap 'stop SIGTERM' TERM
trap 'stop SIGINT' INT

log INFO "Application starting"

uvicorn config.asgi:app --host 0.0.0.0 --port 8080 \
    --timeout-graceful-shutdown 25 "$@" &
server=$!
# A signal that arrived before the line above has not been passed on yet.
[ -z "$requested" ] || stop "$requested"

# A signal ends `wait` while the server is still finishing: wait again, until its own status.
status=
while :; do
    interrupted=
    code=0
    wait "$server" || code=$?
    # 127: the previous `wait` had already collected the server.
    if [ "$code" -eq 127 ] && [ -n "$status" ]; then
        break
    fi
    status=$code
    [ -n "$interrupted" ] || break
done
server=

# 143 is the status of a server that ended its shutdown after SIGTERM.
if [ -z "$requested" ]; then
    if [ "$status" -eq 0 ]; then
        log INFO "Application ended without a stop request, exit status 0"
    else
        log ERROR "Application ended with an error, exit status $status"
    fi
elif [ "$status" -eq 0 ] || [ "$status" -eq 143 ]; then
    log INFO "Application stopped on request ($requested), exit status $status"
else
    log ERROR "Application stopped on request ($requested) with an error, exit status $status"
fi
exit "$status"
