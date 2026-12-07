---
title: Variables
description: The Env node — variables, secrets and scopes, read as ${NAME} in any setting.
---

Settings often share values: a broker address, a room name, an API key. Put them in variables, once,
with an [Env](/wirefly/reference/servers/env/) node (palette › Servers), and use them anywhere:

- `${NAME}` in any setting of any node;
- `env["NAME"]` in a Function node's code;
- `${NAME:-default}` for a value used when the variable is not set.

Variables also come from the **environment** Wirefly runs in: `docker run -e MQTT_BROKER=…` makes
`${MQTT_BROKER}` available everywhere. A setting keeps the `${…}` placeholder in the project; it is
resolved when the node starts.

## Who sees an Env node's variables

The **Scope** of an Env node says which nodes see its variables:

| Scope | The nodes that see them |
| --- | --- |
| **Wired nodes** | The nodes you wire it to. Drag a wire from its diamond: an *env* diamond shows on every node while you drag; drop it on the nodes that need the variables. A node can take several Env nodes. |
| **Their flow** | The nodes connected by message wires to a node it is wired to (Link nodes end the group). |
| **This page** | Every node of its tab, with no wire (inside a subflow: the subflow's nodes). |
| **Pages** | Every node of the chosen tabs — of all tabs when none is chosen — with no wire. |

When two scopes give a node the same variable, the narrowest wins: Wired nodes, then Their flow, This
page, Pages (a list of tabs before *all tabs*), then the environment. Inside a subflow, the instance's
parameters win over everything. Two Env nodes of the *same* scope giving one node the same variable
stop that node with an error, rather than picking one silently.

A value may use `${OTHER}` from a wider scope. Changing a value restarts only the nodes that see it.

## Secrets

Mark a variable **Secret** and its value goes to `secrets.yaml` in the project (mode 600, left out of
git), not to the flow files. Or set the value to `${VAR}` to read it from the environment, and keep it out
of the project altogether.

## Servers and other tabs

A [server node](/wirefly/guides/server-nodes/) (an MQTT broker…) gets the variables of the Env nodes wired
to it and of the This page / Pages scopes of its own tab. To use an Env node of another tab, drop its
**shortcut** (palette › Servers › its name).

## And AI clients

An Env node in a tab made by an AI client reaches only the AI's tabs. Your secret variables never reach
them, and an AI reading your tabs sees secrets and passwords empty. See [AI and MCP](/wirefly/guides/ai-mcp/).
