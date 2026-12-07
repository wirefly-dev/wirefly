---
title: Architecture
description: How Wirefly is put together — the runtime, the server, the UI, and how a message travels.
---

Wirefly is one Python process that runs the flows and serves a single-page app.

```
browser ── HTTP + WebSocket ──▶  server.py (FastAPI)  ──▶  runtime.py  ──▶  nodes (asyncio)
  editor · dashboard · Studio        REST API, /mcp            deploy, routing     one task per node
                                                                    │
                                                    project.py: the project folder (YAML, .py)
```

## The pieces

| Path | What it holds |
| --- | --- |
| `backend/src/wirefly/node.py` | The [Node API](/wirefly/nodes/node-api/): `Node`, `Server`, contexts, field helpers. |
| `backend/src/wirefly/runtime.py` | Deploy (start, stop, rewire only what changed), message routing, statuses, errors. |
| `backend/src/wirefly/server.py` | The REST API and the WebSocket the UI talks to; serves the built UI. |
| `backend/src/wirefly/project.py` | Reads and writes the project folder: `wirefly.yaml`, `flows/*.yaml`, Function code as `.py` files, atomically. |
| `backend/src/wirefly/nodes/` | The built-in nodes. |
| `backend/src/wirefly/subflows.py` | Subflow definitions, and their expansion into plain nodes at deploy. |
| `backend/src/wirefly/ai/` | The MCP server and the AI's own workspace (its tabs, undo). |
| `backend/src/wirefly/studio/` | The Node Studio's back end: the sandboxed test bench, test cases, export. |
| `backend/src/wirefly/importers/` | The Node-RED import. |
| `backend/src/wirefly/charts/` | The Chart node's data shapes. |
| `frontend/` | The editor, the dashboard and the Studio: Svelte 5, Svelte Flow, Monaco, ECharts. |
| `desktop/` | The desktop app's packaging (PyInstaller). |
| `examples/home/` | The example project. |
| `examples/tests/` | The test project, generated: one self-checking flow per node behaviour. |
| `site/` | This site: Astro + Starlight; the node reference is generated from the code. |

## How a message travels

- A message is a Python `dict`. Inside the runtime it moves **in memory, never serialized**; it is turned
  into JSON only at the edges — the console, the dashboard, the API.
- Each node has a queue and a task: messages are handled one at a time, in order, and a slow node does
  not block the others.
- When an output feeds several nodes, the first gets the message and the others a copy, so a node that
  changes its message never surprises another. `bytes` are immutable, so they are shared, never copied.

## Deploy

A deploy compares the new flows with the running ones: new nodes start, removed nodes stop, changed nodes
restart, and nodes whose only change is their wires are rewired without a restart. Subflow instances are
expanded into their inner nodes first, so the runtime only ever runs plain nodes.

## Why these choices

- **Python and asyncio** for the runtime: simple to read and extend, and fast enough for home automation
  and IoT loads.
- **Pydantic** for the settings: one declaration gives the validation and the editor's form.
- **Svelte** for the UI: light enough for a modest tablet on a wall.
- **One Docker container**, with a project that is a plain folder of YAML and Python files you can keep
  in git.
