#!/usr/bin/env bash
# Run the CI's checks locally on a commit, before pushing it.
#
#   scripts/ci-local.sh [--docker] [REV]
#
# REV (default HEAD) is checked out in a temporary worktree: what is tested is exactly what would be
# pushed, not the working folder (a file left out of the commit fails here as it would in CI).
# Same commands as .github/workflows/ci.yml:
#   backend   uv sync --frozen, pytest
#   frontend  npm ci, npm run check, npm test, npm run build
#   --docker  docker build of the image, for this machine's platform only (CI builds amd64 + arm64)
# Backend and frontend run side by side; their logs are shown when one fails, and kept in
# .git/ci-local-logs/.
#
# WIREFLY_CI_DOCKER=1 is the same as --docker (for the pre-push hook, see .githooks/pre-push).
set -euo pipefail

docker=${WIREFLY_CI_DOCKER:-0}
rev=HEAD
for arg in "$@"; do
  case $arg in
    --docker) docker=1 ;;
    -h|--help) sed -n '2,14p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    -*) echo "ci-local: unknown option $arg" >&2; exit 2 ;;
    *) rev=$arg ;;
  esac
done

root=$(git rev-parse --show-toplevel)
sha=$(git -C "$root" rev-parse --verify "$rev^{commit}")
short=$(git -C "$root" rev-parse --short "$sha")

for tool in uv npm; do
  command -v "$tool" >/dev/null || { echo "ci-local: $tool is missing" >&2; exit 2; }
done
if [[ $docker == 1 ]] && ! command -v docker >/dev/null; then
  echo "ci-local: docker is missing (needed by --docker)" >&2; exit 2
fi
node_major=$(node --version | sed 's/^v\([0-9]*\).*/\1/')
[[ $node_major == 22 ]] || echo "ci-local: note: Node $node_major here, CI uses Node 22"

work=$(mktemp -d "${TMPDIR:-/tmp}/wirefly-ci.XXXXXX")
kill_tree() {  # a process and everything it started
  local child
  for child in $(pgrep -P "$1" || true); do kill_tree "$child"; done
  kill "$1" 2>/dev/null || true
}
cleanup() {
  # interrupted: the jobs still running (pytest, npm, docker build) stop with the script
  local child
  for child in $(pgrep -P $$ || true); do kill_tree "$child"; done
  git -C "$root" worktree remove --force "$work/src" >/dev/null 2>&1 || true
  rm -rf "$work"
}
trap cleanup EXIT
trap 'exit 130' INT TERM
git -C "$root" worktree add --quiet --detach "$work/src" "$sha"
src=$work/src

echo "ci-local: checking $short in $src"
started=$SECONDS

# Each job marks its steps in its log ("@@ step"): the progress line shows where it is.
backend() {
  cd "$src/backend"
  echo "@@ uv sync"
  uv sync --frozen
  echo "@@ pytest"
  uv run pytest -q -p no:cacheprovider
}
frontend() {
  cd "$src/frontend"
  echo "@@ npm ci"
  npm ci --no-audit --no-fund
  echo "@@ check"
  npm run check
  echo "@@ test"
  npm test
  echo "@@ build"
  npm run build
}

# Progress: one line rewritten in place on a terminal; elsewhere (a log, CI), a line when it changes,
# every 15 s at most.
if [[ -t 1 ]]; then tty=1; else tty=0; fi
last_line="" last_print=0

job_state() {  # job → "running step…", "ok" or "FAILED"
  local job=$1 log=$work/$1.log rc step
  if [[ -f $work/$job.rc ]]; then
    rc=$(<"$work/$job.rc")
    [[ $rc == 0 ]] && echo "ok" || echo "FAILED"
    return
  fi
  step=$(grep -E '^@@ ' "$log" 2>/dev/null | tail -n 1 | cut -c4- || true)
  if [[ $step == pytest ]]; then
    # pytest -q prints a dot per test and "[ 42%]" at the end of each line; F and E are failures
    local pct fails
    pct=$(grep -oE '\[ *[0-9]+%\]' "$log" | tail -n 1 | tr -d '[] ' || true)
    fails=$(grep -E '^[.FEsxX]+( +\[ *[0-9]+%\])?$' "$log" | tr -cd 'FE' | wc -c || true)
    step="pytest ${pct:-0%}"
    ((fails > 0)) && step+=" ($fails failed)"
  fi
  echo "${step:-starting}"
}

show() {  # $1: the line
  if ((tty)); then
    printf '\r\033[K%s' "$1"
  elif [[ $1 != "$last_line" ]] && ((SECONDS - last_print >= 15)); then
    echo "$1"
    last_print=$SECONDS
  fi
  last_line=$1
}

run_job() {  # job: runs it, its exit status in $work/<job>.rc
  local rc=0
  ( "$1" ) >"$work/$1.log" 2>&1 || rc=$?
  echo "$rc" >"$work/$1.rc"
}

run_job backend &
run_job frontend &
while [[ ! -f $work/backend.rc || ! -f $work/frontend.rc ]]; do
  show "ci-local: $((SECONDS - started))s — backend: $(job_state backend) · frontend: $(job_state frontend)"
  sleep 1
done
wait
((tty)) && printf '\r\033[K'

failed=()
for job in backend frontend; do
  if [[ $(<"$work/$job.rc") != 0 ]]; then
    failed+=("$job")
    echo
    echo "==================== $job: FAILED (last 60 lines) ===================="
    tail -n 60 "$work/$job.log"
  else
    echo "ci-local: $job ok — $(grep -E 'passed|Tests ' "$work/$job.log" | tail -n 1 | sed 's/^ *//')"
  fi
done

if [[ ${#failed[@]} -eq 0 && $docker == 1 ]]; then
  platform=$(docker version --format '{{.Server.Os}}/{{.Server.Arch}}' 2>/dev/null || echo 'this platform')
  docker_started=$SECONDS
  docker build --progress=plain -t "wirefly:ci-local" "$src" >"$work/docker.log" 2>&1 &
  docker_pid=$!
  last_line="" last_print=0
  while kill -0 "$docker_pid" 2>/dev/null; do
    # BuildKit's plain output: "#9 [ui 4/6] RUN npm ci" — the last step started
    step=$(grep -oE '^#[0-9]+ \[[^]]+\] .*' "$work/docker.log" | tail -n 1 | cut -d' ' -f2- | cut -c1-70 || true)
    show "ci-local: docker build ($platform), $((SECONDS - docker_started))s — ${step:-starting}"
    sleep 1
  done
  ((tty)) && printf '\r\033[K'
  if ! wait "$docker_pid"; then
    failed+=(docker)
    echo
    echo "==================== docker: FAILED (last 60 lines) ===================="
    tail -n 60 "$work/docker.log"
  else
    echo "ci-local: docker ok in $((SECONDS - docker_started))s — image wirefly:ci-local ($platform)"
  fi
fi

elapsed=$((SECONDS - started))
if [[ ${#failed[@]} -gt 0 ]]; then
  logs=$(git -C "$root" rev-parse --path-format=absolute --git-common-dir)/ci-local-logs
  rm -rf "$logs" && mkdir -p "$logs" && cp "$work"/*.log "$logs"/
  echo
  echo "ci-local: $short FAILED (${failed[*]}) after ${elapsed}s — full logs in $logs"
  exit 1
fi
echo "ci-local: $short ok in ${elapsed}s"
