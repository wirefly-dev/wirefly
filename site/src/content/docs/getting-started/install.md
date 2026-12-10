---
title: Install
description: Run Wirefly with Docker, from source, or as a desktop app.
---

Wirefly is one program: a Python runtime that runs your flows and serves the editor, the dashboard and
the MCP server on one port, **1890**. Pick the way to run it that suits you.

## With Docker (recommended)

```bash
docker run -p 1890:1890 -v wirefly-data:/data ghcr.io/wirefly-dev/wirefly
```

Wirefly prints a link to create your first account: `docker logs <container>` shows it (see
[Security and access](/guides/security/)). The image runs on `amd64` and `arm64` (a 64-bit Raspberry Pi works).

Your project — flows, dashboard layout, your own nodes — lives in `/data`. The `-v wirefly-data:/data`
part keeps it in a Docker volume, so it survives updates. To keep it in a folder you can see and back up,
mount that folder instead:

```bash
docker run -p 1890:1890 -v "$PWD/my-home:/data" ghcr.io/wirefly-dev/wirefly
```

:::note
Wirefly runs as user `1000` in the container: the folder must be writable by that user.
:::

Useful options, passed with `-e NAME=value`:

| Variable | What it does |
| --- | --- |
| `WIREFLY_EXAMPLE=1` | Fills an empty project with the example home-automation project. |
| `MQTT_BROKER=host:port` | Read by the example's MQTT nodes (`${MQTT_BROKER:-localhost:1883}`); use the same `${…}` in your own settings. |
| `WIREFLY_PORT` | The port Wirefly listens on inside the container. Default `1890`. |
| `WIREFLY_ALLOWED_ORIGINS` | The public address when Wirefly sits behind a reverse proxy. See [Security and access](/guides/security/). |
| `WIREFLY_AUTH=off` | Starts without accounts and sign-in. See [Security and access](/guides/security/). |
| `WIREFLY_AUTH_FILE` | Where accounts are kept. Default `auth.yaml` in the project. |
| `WIREFLY_MCP_TOKEN` | A fixed token AI clients may send to `/mcp`, besides access tokens. See [AI and MCP](/guides/ai-mcp/). |
| `WIREFLY_HTTP_MAX_BODY` | Largest request body an **HTTP in** endpoint accepts, in bytes; larger ones get `413`. Default 10 MB. |
| `WIREFLY_HTTP_MAX_PENDING` | Most requests **HTTP in** endpoints hold at once; more get `503`. Default `256`. |

To update: `docker pull ghcr.io/wirefly-dev/wirefly` and start the container again. Each release also has
its own tag (`ghcr.io/wirefly-dev/wirefly:0.6.0`) if you prefer to choose when you upgrade.

## With Docker Compose, MQTT broker included

The repository has a Compose file that starts Wirefly with a [Mosquitto](https://mosquitto.org/) broker,
and the example project:

```bash
git clone https://github.com/wirefly-dev/wirefly.git
cd wirefly
docker compose up --build
```

Wirefly is on `http://localhost:1890`, the broker on port **1883**.

**Apple Home.** To pair Wirefly with the Home app (HomeKit), Wirefly must be on your
network directly, not behind Docker's bridge. Add the override file:

```bash
docker compose -f docker-compose.yml -f docker-compose.apple-home.yml up --build
```

More in [Apple Home](/guides/apple-home/).

## Without Docker

You need **Python 3.13** or later with [uv](https://docs.astral.sh/uv/), and **Node.js 20** or later
to build the interface once.

```bash
git clone https://github.com/wirefly-dev/wirefly.git
cd wirefly/frontend && npm install && npm run build && cd ..
cd backend && uv run wirefly run ~/my-home
```

`wirefly run` takes the project folder; an empty or new folder becomes a new project. Options:
`--port` (default 1890, or `WIREFLY_PORT`), `--host` (default `0.0.0.0`: every network interface).
To try the example project: `uv run wirefly run ../examples/home`.

## Desktop app

The same Wirefly in its own window, with no Docker and no browser. It listens on your computer only,
keeps running in the system tray when you close the window, and adds a **Desktop** category to the
palette: global shortcuts, notifications, clipboard, media control, idle and power events…

Download it from the [latest release](https://github.com/wirefly-dev/wirefly/releases/latest):

| System | File | To start it |
| --- | --- | --- |
| **Linux** (x86_64, glibc 2.35 or later: Ubuntu 22.04+, Debian 12+, Fedora, Arch…) | `Wirefly-x86_64.AppImage` | `chmod +x Wirefly-x86_64.AppImage`, then run it. The first start adds Wirefly to your applications menu. |
| **Windows** 10 and 11 (x64) | `Wirefly-Setup-x64.exe` | Run the installer: it installs for you only, no administrator rights, with a Start menu entry and an uninstaller. |
| **macOS** 11 or later, Apple Silicon | `Wirefly-macos-arm64.zip` | Unzip, move `Wirefly.app` to Applications. |
| **macOS** 11 or later, Intel | `Wirefly-macos-x86_64.zip` | The same. |

`SHA256SUMS`, next to them, lets you check a download: `sha256sum -c SHA256SUMS --ignore-missing`.

:::caution[The app is not signed yet]
The first time, your system warns about an unknown publisher. **Windows**: *More info › Run anyway*.
**macOS**: right-click the app › *Open*, then *Open*.
:::

- **Closing the window** keeps Wirefly running in the system tray (menu bar on macOS), flows and shortcuts
  included; *Quit Wirefly* in its menu stops it. Start it with `--no-tray` to quit with the window.
- **The log**, when you need it: on Windows, `wirefly.log` in `%APPDATA%\Wirefly`; on Linux and macOS,
  start the app from a terminal and it prints its log there (`./Wirefly-x86_64.AppImage`,
  `/Applications/Wirefly.app/Contents/MacOS/Wirefly`).
- **Some Linux systems** — Ubuntu 24.04 and later, kernels with user namespaces turned off — block what the web
  engine's sandbox needs inside an AppImage: Wirefly sees it and turns that sandbox off (it says so in the
  log). Elsewhere the sandbox stays on.
- **Starting Wirefly again** while it runs (from the menu, or the AppImage once more) brings its window back.
- **Windows** needs the Microsoft Edge WebView2 Runtime, which Windows 10 and 11 have; the installer tells
  you if it is missing.

To run the desktop app from a clone of the repository instead, see
[Running the tests](/contributing/tests/#the-desktop-app).

The **Desktop** category, in the desktop app only:

| Node | What it does |
| --- | --- |
| **Hotkey** | A global keyboard shortcut starts a flow (Linux: the GlobalShortcuts portal — KDE, GNOME 48+, Hyprland; macOS and Windows: pynput). |
| **Notification** | A desktop notification, with up to three buttons whose clicks come back into the flow. |
| **Clipboard** / **Clipboard watch** | Write or read the clipboard; a message each time text is copied. |
| **Ask** | Asks a question in a small window (buttons, optional text field); the answer goes on in the flow. |
| **Session** | Screen locked or unlocked, computer going to sleep or waking up. |
| **Open** | Opens a URL, a file or a folder with its default application. |
| **Keep awake** | Prevents sleep (and optionally the screen saver) while on. |
| **Active app** | The application in front changed (Hyprland, X11, macOS). |
| **Idle** | Nobody used the computer for N minutes, then back. |
| **Power** | Mains or battery, and the battery level. |
| **Media control** / **Now playing** | Play, pause, next…; what is playing (MPRIS players on Linux). |

The example project has a **Desktop** tab that uses each of them. A flow with these nodes still loads on a
server, where they show *desktop app only*.

The desktop app is experimental: expect rough edges, and tell us about them in the
[issues](https://github.com/wirefly-dev/wirefly/issues).

## Coming from BlueNode

Wirefly was called BlueNode until 0.6. What BlueNode left on your machine carries over:

- **Projects.** A project's `bluenode.yaml` becomes `wirefly.yaml` the first time Wirefly opens it.
  Nothing else in the folder changes.
- **Desktop app.** On its first start, Wirefly moves BlueNode's data folder (its default project and the
  window's storage) to its own name. On Linux it also removes BlueNode's launcher entry. On Windows the
  installer updates BlueNode in place and replaces its shortcuts. On macOS, delete `BlueNode.app` yourself.
- **Settings.** `BLUENODE_*` environment variables still work, and Wirefly logs a warning for each one.
  Rename them to `WIREFLY_*` when you can.
- **Dashboard widgets.** A UI HTML node that shows `bluenode/clock` (or another built-in widget) still
  shows it. New ones are named `wirefly/clock`.
- **Docker.** The image is now `ghcr.io/wirefly-dev/wirefly`. Mount the volume you already had, so the
  same project opens: `-v bluenode-data:/data`.

**Node packs** need one change. `import bluenode` becomes `import wirefly`, the dependency `bluenode`
becomes `wirefly`, and the entry point group `bluenode.nodes` becomes `wirefly.nodes`.

## Before you open it to your network

Anyone with an account can change and run your flows, and flows run with the machine's rights. Keep
Wirefly on a network you trust, or behind a reverse proxy with HTTPS, and turn on two-factor
authentication or passkeys. Read [Security and access](/guides/security/) before you expose it.

**Next:** [build your first flow](/getting-started/first-flow/).
