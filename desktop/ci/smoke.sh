#!/usr/bin/env bash
# Smoke test of a packaged desktop app, the same on macOS, Linux (and its containers) and Windows (Git Bash).
#
#   desktop/ci/smoke.sh <log file> <project> <command...>
#
# Starts `<command> --no-tray <project>`, waits for the server on 127.0.0.1:1890, checks the Studio sandbox
# and the 13 desktop node types, asks the app to stop the way a user's system would (SIGTERM; on Windows its
# main window is closed), and checks that it stopped the flows. <log file> is where the app logs: its
# stdout/stderr on macOS and Linux, data_dir()/wirefly.log on Windows (a windowed exe has no console).
# Needs only bash, curl and grep.
set -u
log=$1 project=$2
shift 2
out=$(mktemp)
fail() { echo "SMOKE FAILED: $1"; echo "---- log"; cat "$log" "$out" 2>/dev/null; exit 1; }

"$@" --no-tray "$project" >"$out" 2>&1 &
pid=$!

up=""
for _ in $(seq 1 120); do
  curl -sf http://127.0.0.1:1890/api/info >/dev/null && { up=1; break; }
  kill -0 "$pid" 2>/dev/null || fail "the app exited before serving"
  sleep 1
done
[ -n "$up" ] || fail "no server on 127.0.0.1:1890 after 120 s"
curl -s http://127.0.0.1:1890/api/info; echo
# Windows: the app's own PID, read once it runs (right after `&` it may still be Git Bash's child)
[ -n "${WINDIR:-}" ] && [ -r "/proc/$pid/winpid" ] && winpid=$(cat "/proc/$pid/winpid")

report=$(curl -sf -X POST http://127.0.0.1:1890/api/studio/nodes -H 'content-type: application/json' \
  -d '{"name":"probe_node","template":"basic"}') || fail "Studio: creating a node failed"
echo "$report" | grep -q '"ok":true' || fail "Studio sandbox: $report"

desktop=$(curl -sf http://127.0.0.1:1890/api/node-types | grep -o '"category":"desktop"' | wc -l)
[ "$desktop" -ge 13 ] || fail "$desktop desktop node types, 13 expected"
echo "desktop node types: $desktop"

if [ -n "${winpid:-}" ]; then
  # close the main window, as a click on its close button does (taskkill without /F cannot: the app
  # has no console); with --no-tray the app quits
  "$(command -v python || command -v python3)" "$(dirname "$0")/close_window.py" "$(basename "$project")" 60
else
  kill -TERM "$pid"
fi
for _ in $(seq 1 30); do kill -0 "$pid" 2>/dev/null || break; sleep 1; done
kill -0 "$pid" 2>/dev/null && { [ -n "${winpid:-}" ] && taskkill //F //PID "$winpid"; kill -9 "$pid"; fail "the app did not quit in 30 s"; }
grep -q "flows stopped" "$log" "$out" 2>/dev/null || fail "no 'flows stopped' in the log"
echo "smoke test passed"
