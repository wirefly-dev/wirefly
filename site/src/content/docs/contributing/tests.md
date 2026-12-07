---
title: Running the tests
description: The backend and frontend tests, the self-checking test project, and the nightly fuzzing.
---

```bash
cd backend && uv run pytest        # the runtime and every node
cd frontend && npm run check       # type-check the UI
cd frontend && npm test             # the UI's unit tests
cd site && npm run build           # the site: node reference, links, base path
```

## Develop the UI

Run Wirefly as usual, then the UI's dev server, which reloads as you edit and sends the API calls to it:

```bash
cd backend && uv run wirefly run ../examples/home
cd frontend && npm run dev          # http://localhost:5173, API proxied to :1890
```

## The checklist

Every node is tested against a checklist — `backend/tests/README.md` — of the behaviours each must have.

## The test project

`examples/tests` checks every node end to end, in real flows: about 190 checks, one per behaviour, each a
row *inject → node(s) under test → check → Light*. Open it with:

```bash
cd backend && uv run python scripts/node_tests/run.py   # --build to regenerate it first
```

It starts a small MQTT broker on `localhost:1883` when none runs there, then the project. The dashboard
page **Tests** has one Light per check and a summary; the page **Charts**, one chart of each kind.
`backend/tests/test_example_tests.py` runs it for real and requires every check to be green.

The project is generated: add a case to `backend/scripts/node_tests/cases.py`, then
`uv run python scripts/node_tests/build.py` in `backend/`.

## The desktop app

Run it from the repository:

```bash
cd frontend && npm run build && cd ..
cd backend && uv sync --extra desktop
uv run wirefly-desktop            # your own project, in your user data folder
uv run wirefly-desktop ~/my-home  # or any project folder
```

The Linux release is built in Ubuntu 22.04 so that it runs on older systems; build it the same way from any
machine with Docker:

```bash
docker run --rm -v "$PWD":/src:ro -v /tmp/bn-linux:/out -e OWNER="$(id -u):$(id -g)" \
  ubuntu:22.04 bash /src/desktop/linux/build-in-container.sh
```

A standalone build — one folder, no Python needed on the target:

```bash
uv run --project backend --extra desktop --with pyinstaller --with uv pyinstaller desktop/wirefly.spec
dist/Wirefly/Wirefly
```

## Continuous integration

GitHub Actions runs the backend tests and the UI type check on every push to `main` and `develop` and on pull
requests, builds the Docker image for `amd64` and `arm64`, builds this site, and runs a deep fuzzing
campaign (Hypothesis) every night.
