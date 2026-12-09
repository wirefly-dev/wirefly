---
title: Security and access
description: Who can reach Wirefly, what protects it, and how to put it behind a reverse proxy.
---

Whoever can use Wirefly can see, change and run your flows — and a flow can run commands and read files
on the machine. So Wirefly asks you to sign in, and access to it is worth guarding like access to the machine.

## Signing in

**The first account.** A new Wirefly has no account. At start it prints a link with a one-time *setup
code*:

```
Wirefly — project /data — http://localhost:1890
No account yet: create the first one at http://localhost:1890/#/setup?code=K7QM-2XPA-9TRD
```

Open it (with Docker: `docker logs <container>` shows it) and choose a name and a password. Only someone
who can read Wirefly's console can create that first account. The code changes at each start.

**More accounts.** In **Settings → Users**, add an account with a first password; its owner chooses their
own at first sign-in. Each account has a role:

| Role | What it can do |
| --- | --- |
| **Admin** | Everything: flows, dashboard, Studio, packs, settings, accounts, access tokens. |
| **Dashboard** | The dashboard only, and its buttons, switches and sliders work: a tablet in the kitchen. |
| **Read only** | The dashboard only, to look at: a wall screen, a guest. |

A dashboard account sees every page of the dashboard, not the flows, and cannot change the layout. The
server holds it to that: it gets the widgets' values and charts, not the flows' code, the debug messages or
the messages on the wires. The **Flow** widget, which shows a whole flow, stays empty for it. It manages its
own password, two-factor authentication, passkeys and sessions, but gets no access tokens. There is always at
least one admin.

**Your account**, in **Settings → Account** (or from your avatar, top right):

- **Password**: at least 10 characters.
- **Two-factor authentication**: scan the QR code with an authenticator app (Google Authenticator,
  1Password, Aegis, Bitwarden…). Keep the ten recovery codes: each works once, when your phone is not at
  hand.
- **Passkeys**: sign in with your fingerprint, face or device PIN, without a password. A passkey also
  serves as the second step after your password. A browser offers passkeys only over HTTPS or on
  `localhost`, and a passkey works at the address it was made on.
- **Sessions**: where you are signed in; end any of them.
- **Access tokens** for scripts and AI clients: send `Authorization: Bearer wfy_…` to the API or to `/mcp`.
  A token acts as your account; it is shown once.

Sessions last 30 days when you tick *Keep me signed in*, otherwise until you close the browser (and 12 hours
idle at most). Repeated wrong passwords slow down further attempts, for that account and that address.

**Locked out?** From the machine, with the `wirefly` command:

```bash
wirefly user list [PROJECT]
wirefly user password NAME [PROJECT]    # set a new password
wirefly user reset-2fa NAME [PROJECT]   # turn off two-factor, remove passkeys
wirefly user add NAME [PROJECT] [--role admin|dashboard|view]
wirefly user role NAME admin|dashboard|view [PROJECT]
wirefly user remove NAME [PROJECT]
```

With Docker: `docker exec -it <container> wirefly user password NAME /data`.

Accounts and sessions are kept in `auth.yaml` in the project (mode 600, left out of git); passwords and
codes are stored hashed. `WIREFLY_AUTH_FILE=/path/auth.yaml` keeps it elsewhere.

**The desktop app** opens its own window signed in: it trusts requests from your own computer. Devices on
your network (with `--lan`) must sign in.

**Turning sign-in off.** `WIREFLY_AUTH=off` starts Wirefly without accounts, as in earlier versions — only behind a
proxy that asks for a password, or on a machine nobody else reaches.

## Keep it on a network you trust

- At home, keep port 1890 on your local network; do not forward it from your router.
- To reach it from outside, use a VPN, or a reverse proxy with HTTPS (Caddy, nginx, Traefik…). Over plain
  HTTP your password crosses the network readable.

## What is built in

- **Everything but the flows' own endpoints asks for an account**: the editor's API, the WebSocket and the
  MCP server. The page itself loads, then asks you to sign in.

- **Requests from other websites' pages are refused.** A request to the API or the WebSocket that carries
  another site's origin is turned away, so an ordinary page you visit cannot drive your Wirefly. It is a
  check of the browser's `Origin` header against the address Wirefly was reached at: it does not stop a
  page that makes its own name point to your Wirefly (*DNS rebinding*). Keeping Wirefly off untrusted
  networks, or behind a proxy that asks for a password, is what protects it. Behind a reverse proxy that
  changes the `Host` header, list the public address: `WIREFLY_ALLOWED_ORIGINS=https://home.example.org`.
- **The MCP server** at `/mcp` gets the same check, and needs an access token — see
  [AI and MCP](/guides/ai-mcp/).
- **Custom widgets run in an isolated frame**: they cannot read your session, call Wirefly's API or load
  anything from the network. See [Widgets](/nodes/widgets/).
- **Secrets stay out of the flow files**: passwords and secret variables go to `secrets.yaml` (mode 600,
  left out of git).
- **Saves are atomic**: a power cut during a save leaves the previous version of the file.

Endpoints you create yourself with **HTTP in** and **WebSocket** nodes are yours: they need no account
and stay open to other sites, as you would expect of an API. Guard them in the flow if they need it.

## Nodes and packs run with Wirefly's rights

A node — yours, one installed from a file, or a pack from git — is Python code that runs on the server with
the server's rights. Before any install or update, Wirefly shows you the code: install only what you
trust. The same goes for custom widgets.
