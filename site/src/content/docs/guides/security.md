---
title: Security and access
description: Who can reach Wirefly, what protects it, and how to put it behind a reverse proxy.
---

**Wirefly has no login yet.** Whoever can reach its port can see, change and run your flows — and a flow
can run commands and read files on the machine. Treat access to Wirefly like access to the machine.

## Keep it on a network you trust

- At home, keep port 1890 on your local network; do not forward it from your router.
- To reach it from outside, use a VPN, or a reverse proxy that asks for a password (Caddy, nginx,
  Traefik…).
- The desktop app listens on your computer only, unless you start it with `--lan`.

## What is built in

- **Requests from other websites' pages are refused.** A request to the API or the WebSocket that carries
  another site's origin is turned away, so an ordinary page you visit cannot drive your Wirefly. It is a
  check of the browser's `Origin` header against the address Wirefly was reached at: it does not stop a
  page that makes its own name point to your Wirefly (*DNS rebinding*). Keeping Wirefly off untrusted
  networks, or behind a proxy that asks for a password, is what protects it. Behind a reverse proxy that
  changes the `Host` header, list the public address: `WIREFLY_ALLOWED_ORIGINS=https://home.example.org`.
- **The MCP server** at `/mcp` gets the same check. Set `WIREFLY_MCP_TOKEN` to require a token from AI
  clients — see [AI and MCP](/wirefly/guides/ai-mcp/).
- **Custom widgets run in an isolated frame**: they cannot read your session, call Wirefly's API or load
  anything from the network. See [Widgets](/wirefly/nodes/widgets/).
- **Secrets stay out of the flow files**: passwords and secret variables go to `secrets.yaml` (mode 600,
  left out of git).
- **Saves are atomic**: a power cut during a save leaves the previous version of the file.

Endpoints you create yourself with **HTTP in** and **WebSocket** nodes are yours: they stay open to other
sites, as you would expect of an API.

## Nodes and packs run with Wirefly's rights

A node — yours, one installed from a file, or a pack from git — is Python code that runs on the server with
the server's rights. Before any install or update, Wirefly shows you the code: install only what you
trust. The same goes for custom widgets.
