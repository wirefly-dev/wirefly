---
title: Packs and Manage palette
description: Install nodes from a file or a git repository, update them, and shape the palette.
---

**Manage palette**, under the palette, opens a dialog to get more nodes and shape the palette.

## Install

- **A node from a `.py` file** — a Node Studio file someone shared. It goes to the project's `nodes/`
  folder, like the nodes you write.
- **A pack from a git repository** — an `https://` or `ssh://` address, optionally a branch or a tag. The
  node files at the root of the repository go to `nodes/packs/<pack>/`. **Update** fetches the new commit
  and shows what changes, including the node types it removes; **Remove** takes the pack away. The server
  needs `git` (the Docker image has it).

Before any install or update, you see the code and the nodes it holds. **That code runs on the Wirefly
server with the server's rights**: install only what you trust.

Installed nodes live in the project: copy the project, and they follow.

Packs to try: [Apple Home](https://github.com/wirefly-dev/wirefly-apple-home) (HomeKit — see the
[guide](/wirefly/guides/apple-home/)) and [Voice](https://github.com/wirefly-dev/wirefly-voice) (microphone,
speech to text, text to speech, voice activity).

## Shape the palette

- **Duplicate a node** — right-click it in the palette, or use its Help panel. Any node, built-in included,
  becomes a project node with a new name, opened in the [Node Studio](/wirefly/nodes/node-studio/). The
  original stays as it is.
- **Show or hide categories** — remembered by your browser. The nodes of a hidden category keep working
  in your flows.

## Make a pack

A pack is a git repository with node files at its root — the same files as in a project's `nodes/` folder.
It can also have:

- a **`requirements.txt`** — the Python packages it needs, named with versions only (`HAP-python>=4.9,<5`;
  no `-r`, `-e`, options, URLs or paths). They are shown in the install preview and installed into the
  project (`nodes/packs/.deps/`, left out of git) as ready-made binaries only — nothing of a package runs
  while it installs — never into Wirefly's own environment, whose packages always win. A package that
  would clash with Wirefly's or another pack's is refused in the preview. The server needs `uv` or `pip`
  (the Docker image has `uv`).
- **one Python package** — a folder with an `__init__.py`, which its node files import. Its name must not
  be one an installed module already uses.
- a **`widgets/`** folder — [custom widgets](/wirefly/nodes/widgets/) for its nodes.

### Dependencies on another machine

Copy a project to a Raspberry Pi, or a new Python: Wirefly installs the packs' dependencies for it in the
background at start-up, then starts the nodes that were waiting for them. Without network, the Packs tab
says why, with a **Retry** button. An update that changes the dependencies of packages in use, or the
removal of such a pack, finishes at the next restart.

The standalone desktop app uses the `uv` it ships: the first time a pack needs dependencies, it downloads
a Python 3.13 (about 30 MB) into the app's data folder, unless the machine already has one.
