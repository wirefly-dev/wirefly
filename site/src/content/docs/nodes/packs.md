---
title: Packs and Manage palette
description: Install nodes from a file or a git repository, update them, and shape the palette.
---

**Manage palette**, under the palette, opens a dialog to get more nodes and shape the palette.

## Install

- **A node from a `.py` file** — a Node Studio file someone shared. It goes to the project's `nodes/`
  folder, like the nodes you write.
- **A pack from a git repository** — an `https://` or `ssh://` address, optionally a branch or a tag. The
  pack goes to `nodes/packs/<name>/`. **Update** fetches the new commit and shows what changes: its
  version, a licence change, the node types it removes; **Remove** takes the pack away. The server needs
  `git` (the Docker image has it).

Before any install or update, you see the pack's title, version, licence and description, then **every
check Wirefly made**, passed (✓), with a warning (⚠, installable but read it) or failed (✗, not
installable): its manifest, its name, the Wirefly and the system it runs on, symbolic links, its node files,
its Python package and dependencies, its widgets, what it needs on this computer (PortAudio, espeak-ng…,
found or missing, with the command that installs them), its example and test flows. One line by the
**Install** button sums them up. Then the code of each node file. **That code runs on the Wirefly server
with the server's rights**: install only what you trust.

A pack that cannot run here is not loaded, and the **Packs** tab says why: a pack installed before
manifests (update it), or one that needs a newer Wirefly.

Installed nodes live in the project: copy the project, and they follow.

### Updates

Wirefly asks each pack's repository whether its branch (or tag) has a newer commit: at start, then once a
day. It only asks (`git ls-remote`): nothing is downloaded or installed. A pack with a newer commit shows
**Update available** in the **Packs** tab, a count on **Manage palette**, and a toast once per new commit
in each browser. **Check now** asks at once. A pack installed at a commit id is never offered an update.

The interval is a setting of the project (the gear in the top bar, **Settings**): every hour, 6 hours,
day or week, or never. It is kept in `wirefly.yaml`:

```yaml
settings:
  pack_updates: 1d   # off, 1h, 6h, 1d or 7d
```

Packs to try: [Apple Home](https://github.com/wirefly-dev/wirefly-apple-home) (HomeKit — see the
[guide](/guides/apple-home/)) and [Voice](https://github.com/wirefly-dev/wirefly-voice) (microphone,
speech to text, text to speech, voice activity).

## Shape the palette

- **Duplicate a node** — right-click it in the palette, or use its Help panel. Any node, built-in included,
  becomes a project node with a new name, opened in the [Node Studio](/nodes/node-studio/). The
  original stays as it is.
- **Show or hide categories** — remembered by your browser. The nodes of a hidden category keep working
  in your flows.

## Make a pack

A pack is a git repository with a manifest, **`wirefly-pack.toml`**, at its root, and node files — the same
files as in a project's `nodes/` folder:

```toml
[pack]
name = "voice"                 # its identity: nodes/packs/voice/, widgets voice/<name>
title = "Voice"                # optional, shown in the palette
version = "0.2.0"              # PEP 440
description = "Microphone, speech to text, text to speech, voice activity"
license = "MIT"                # an SPDX expression
authors = ["Ann"]              # optional
homepage = "https://github.com/you/voice"   # optional
wirefly = ">=0.7"              # the Wirefly versions it runs on
platforms = ["linux", "macos", "windows"]   # optional, all three by default

[python]                       # optional
package = "wirefly_voice"      # a folder with an __init__.py that its node files import
requires = ["numpy>=2", "sounddevice>=0.5"]

[nodes]
files = ["voice_nodes.py"]     # the node files, at the root; another *.py is not loaded

[[system]]                     # optional: what the user installs by hand (shown, never run)
name = "espeak-ng"
why = "local text to speech"
platforms = ["linux"]
binary = "espeak-ng"           # looked for on the server: found or missing
install = { arch = "espeak-ng", debian = "espeak-ng", fedora = "espeak-ng" }   # also brew, winget

[[system]]
name = "PortAudio"
why = "the microphone"
platforms = ["linux"]
library = "portaudio"          # a shared library, as the linker names it (libportaudio.so.2): found or missing
install = { arch = "portaudio", debian = "libportaudio2", fedora = "portaudio" }

[[downloads]]                  # optional: what its nodes download later
what = "Whisper model"
size = "75 MB to 3 GB"
when = "the first time a Speech to text node runs"

[examples]                     # optional
flows = ["examples/voice.yaml"]

[tests]                        # optional: a Wirefly project of test flows
flows = "examples/tests"
```

An unknown key is refused, so a typo shows in the preview. More about each part:

- **`requires`** — the Python packages it needs, named with versions only (`HAP-python>=4.9,<5`; no `-r`,
  `-e`, options, URLs or paths). They are installed into the project (`nodes/packs/.deps/`, left out of
  git) as ready-made binaries only — nothing of a package runs while it installs — never into Wirefly's own
  environment, whose packages always win. A package that would clash with Wirefly's or another pack's is
  refused in the preview. The server needs `uv` or `pip` (the Docker image has `uv`).
- **`package`** — the one Python package it ships; its name must not be one an installed module already
  uses, and no other root folder may be a package.
- a **`widgets/`** folder — [custom widgets](/nodes/widgets/) for its nodes.
- **`binary`, `library`** — how the preview tells whether a `[[system]]` need is there: a command on the
  `PATH`, a shared library where the system's linker finds it (Python's `ctypes.util.find_library`: on macOS,
  the standard folders only, not Homebrew's). With both, both must be found; with neither, the preview shows
  the install command only.
- **`[tests]`** — test flows: small flows that check the nodes for real (an inject, the nodes, a Function
  comparing the result, a light on a Tests page). Every pack should ship some. Once the pack is installed,
  **Manage palette › Packs** lists its test tabs with the text of their first comment: **Import** adds one
  to the project and deploys it, with the tabs it uses (a node of theirs named in its settings) and its
  widgets on their dashboard page. A tab id or node id the project already uses is refused, never renamed;
  importing a tab again replaces it.

### Dependencies on another machine

Copy a project to a Raspberry Pi, or a new Python: Wirefly installs the packs' dependencies for it in the
background at start-up, then starts the nodes that were waiting for them. Without network, the Packs tab
says why, with a **Retry** button. An update that changes the dependencies of packages in use, or the
removal of such a pack, finishes at the next restart.

The standalone desktop app uses the `uv` it ships: the first time a pack needs dependencies, it downloads
a Python 3.13 (about 30 MB) into the app's data folder, unless the machine already has one.
