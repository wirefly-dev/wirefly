# Wirefly

![Wirefly — visual flows, Python inside](docs/assets/wirefly-banner.svg)

**Flow-based programming, in Python.** Wire nodes in a modern editor, watch them live on a built-in
dashboard, write your own nodes in Python — or ask an AI to build the flow for you. Made for home
automation and MQTT, ready for anything.

> Wirefly was called **BlueNode** until 0.6. Your projects, desktop app data and `BLUENODE_*` settings
> carry over: see [Coming from BlueNode](https://wirefly.dev/getting-started/install/#coming-from-bluenode).

- **A modern editor** — drag, wire, deploy; a live console, statuses on every node, `Ctrl+K` for any command.
- **100 % Python** — the runtime and your nodes; settings declared with Pydantic, forms generated.
- **Node Studio, built in** — write, preview and test a node without leaving Wirefly.
- **Dashboard, built in** — gauges, controls, custom HTML widgets, and one Chart node for 24 kinds of charts.
- **MCP server, built in** — an AI client builds, deploys and tests flows in its own tabs, every change undoable.

Coming from Node-RED? Your flows import, and `msg.payload` is still `msg["payload"]`.

## Quick start

```bash
docker run -p 1890:1890 -v wirefly-data:/data ghcr.io/wirefly-dev/wirefly
```

Then open `http://localhost:1890`. Without Docker (Python ≥ 3.13 with [uv](https://docs.astral.sh/uv/),
Node.js ≥ 20):

```bash
cd frontend && npm install && npm run build && cd ..
cd backend && uv run wirefly run ~/my-home
```

Or install the **desktop app** — Linux (AppImage), Windows (installer), macOS — from the
[latest release](https://github.com/wirefly-dev/wirefly/releases/latest).

Sign-in is on by default: at first start, Wirefly prints a one-time link to create the first
account. Accounts can add TOTP or passkeys, and admin, dashboard and read-only dashboard roles
keep viewers out of the editor
([Security and access](https://wirefly.dev/guides/security/)).

## Documentation

**[wirefly.dev](https://wirefly.dev/)**

- [Install](https://wirefly.dev/getting-started/install/) and
  [your first flow](https://wirefly.dev/getting-started/first-flow/)
- [Guides](https://wirefly.dev/guides/dashboard/): dashboard, charts, subflows, variables,
  server nodes, Apple Home, AI and MCP, coming from Node-RED
- [Writing nodes](https://wirefly.dev/nodes/node-studio/) and the
  [Node API](https://wirefly.dev/nodes/node-api/)
- [Node reference](https://wirefly.dev/reference/) — every built-in node, generated from the code
- [Contributing](https://wirefly.dev/contributing/architecture/): architecture, tests, git flow

The site has its own repository: [wirefly-dev/wirefly.dev](https://github.com/wirefly-dev/wirefly.dev).

## Contributing

Work happens on `feature/*` branches from `develop`; open pull requests against `develop`.

### Running the tests

Everything the CI runs, in one command, on the last commit (in a clean worktree, so a file left out of the
commit fails here as it would in CI):

```bash
scripts/ci-local.sh             # backend + frontend, side by side (~3 min)
scripts/ci-local.sh --docker    # the same, plus the Docker image for this machine
```

To run it on every `git push`: `git config core.hooksPath .githooks`.

Or one part at a time, on the working folder:

```bash
# backend: the runtime, every node, the API (fuzz tests included, 20 examples each)
cd backend && uv run pytest -q
cd backend && uv run pytest -q -k "not fuzz"            # quicker: without the fuzz tests
cd backend && FUZZ_EXAMPLES=500 uv run pytest tests/fuzz  # a deep fuzz campaign (long)

# frontend: types, then unit tests, then the build
cd frontend && npm run check && npm test && npm run build
```

More in [Running the tests](https://wirefly.dev/contributing/tests/).

## License

[Apache License 2.0](LICENSE). Redistributions and forks must keep the [NOTICE](NOTICE) file, which credits
the original project.
