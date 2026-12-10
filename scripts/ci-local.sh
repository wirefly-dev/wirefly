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
cleanup() {
  git -C "$root" worktree remove --force "$work/src" >/dev/null 2>&1 || true
  rm -rf "$work"
}
trap cleanup EXIT
trap 'exit 130' INT TERM
git -C "$root" worktree add --quiet --detach "$work/src" "$sha"
src=$work/src

echo "ci-local: checking $short in $src"
started=$SECONDS

backend() {
  cd "$src/backend"
  uv sync --frozen
  uv run pytest -q -p no:cacheprovider
}
frontend() {
  cd "$src/frontend"
  npm ci --no-audit --no-fund
  npm run check
  npm test
  npm run build
}

( backend ) >"$work/backend.log" 2>&1 &
backend_pid=$!
( frontend ) >"$work/frontend.log" 2>&1 &
frontend_pid=$!

failed=()
wait "$backend_pid" || failed+=(backend)
wait "$frontend_pid" || failed+=(frontend)

for job in backend frontend; do
  if [[ " ${failed[*]} " == *" $job "* ]]; then
    echo
    echo "==================== $job: FAILED (last 60 lines) ===================="
    tail -n 60 "$work/$job.log"
  else
    echo "ci-local: $job ok — $(grep -E 'passed|Tests ' "$work/$job.log" | tail -n 1 | sed 's/^ *//')"
  fi
done

if [[ ${#failed[@]} -eq 0 && $docker == 1 ]]; then
  echo "ci-local: docker build ($(docker version --format '{{.Server.Os}}/{{.Server.Arch}}' 2>/dev/null || echo 'this platform'))…"
  if ! docker build --quiet -t "wirefly:ci-local" "$src" >"$work/docker.log" 2>&1; then
    failed+=(docker)
    echo
    echo "==================== docker: FAILED (last 60 lines) ===================="
    tail -n 60 "$work/docker.log"
  else
    echo "ci-local: docker ok — image wirefly:ci-local"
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
