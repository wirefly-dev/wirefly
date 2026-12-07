---
title: The Node API
description: Everything a node class can declare and use — metadata, settings, lifecycle, messages, state, widgets and servers.
---

Everything here comes from `wirefly.node`. A first tour is in
[Writing a node by hand](/wirefly/nodes/by-hand/).

## Metadata

Class attributes, read by the palette and the editor:

| Attribute | Default | Meaning |
| --- | --- | --- |
| `type` | — | The node's identifier in the flow files. Required, lowercase, unique. |
| `label` | `type` | Its name in the palette and on the canvas. |
| `category` | `"common"` | Its palette category: `common`, `function`, `logic`, `network`, `home`, `parser`, `sequence`, `dashboard`, `storage`, `desktop`, `voice`, `servers`. |
| `icon` | `"box"` | A [Lucide](https://lucide.dev/icons/) icon name, kebab-case. |
| `description` | first line of the help | The short description of the palette. |
| `help` | the class docstring | The Help panel, in Markdown. |
| `inputs` | `1` | `0` or `1` input port. |
| `outputs` | `1` | The number of output ports. |
| `output_labels` | `[]` | A name per output, shown on hover. |
| `widget` | `None` | A dashboard widget: `"html:<name>"` for a [custom widget](/wirefly/nodes/widgets/). |
| `uses` | `{}` | The servers the node needs, by service port: `{"broker": "mqtt"}`. |

## Settings

The nested `Config` class, a [Pydantic](https://docs.pydantic.dev) model, holds the settings; the node reads
them as `self.config.<field>`. Inherit from `Node.Config` to keep the `name` setting. The editor builds the
form from the model: `title` is the label, the default the initial value, and `ge`, `le`, `min_length`,
`max_length` the limits it enforces. A `Literal[...]` or an `Enum` becomes a choice.

| Helper | What it gives |
| --- | --- |
| `Field(..., check=…, regex=…, hint=…)` | A text field that checks itself — see [the rules](/wirefly/nodes/by-hand/#settings-that-check-themselves). |
| `text_field(default, title)` | A multi-line text field. |
| `Field(..., json_schema_extra=show_if(mode="interval"))` | A field shown only when another field has this value (a list means any of them). |
| `show_if_any({...}, {...})` | Shown when any of the conditions holds. |
| `node_list_field(title)` | A list of nodes of the same flow, picked in the editor. |

Any setting can hold `${NAME}`: the node gets the value of the [variable](/wirefly/guides/variables/).

## Lifecycle

| Method | Called |
| --- | --- |
| `async on_start(self)` | Once, at deploy, before any message. Open connections, start timers. |
| `async on_message(self, msg, send)` | For each message, one at a time, in order. |
| `async on_widget(self, value, send)` | When someone uses the node's dashboard widget. |
| `async on_stop(self)` | When the node is removed or redeployed. Release what `on_start` took. |

## Messages

- A message is a `dict` of JSON-like values (`str`, numbers, `bool`, `None`, lists, dicts) and `bytes`;
  `payload` and `topic` by convention.
- `await send(msg)` / `await self.send(msg)` → output 0; `send(msg, 1)` → output 1;
  `send([a, None, b])` → one message per output.
- `self.new_message(payload, topic="", **extra)` makes a new message with a fresh `_msgid`.
- `self.complete(msg)` tells the runtime the node is done with a message (for **Complete** nodes). It is
  called for you when `on_message` returns; a node that keeps messages for later sets
  `defers_completion = True` and calls it itself.

## Status, logs and errors

- `self.status(color, text)` — a status under the node: `green`, `blue`, `yellow`, `red` or `grey`.
  `self.clear_status()` removes it.
- `self.log` — a standard `logging` logger, to the server log.
- Raise an exception to report an error: a [Catch](/wirefly/reference/common/catch/) node gets it, and the
  node goes on with the next message.

## State

| | Shared by |
| --- | --- |
| `self.context` | This node only. |
| `self.flow` | Every node of the same flow tab (inside a subflow: the instance). |
| `self.global_` | Every node. |

Each has `get(key, default=None)`, `set(key, value)`, `delete(key)` and `keys()`. They live in memory. For
files that must survive a restart — pairing keys, caches — `self.data_dir("name")` returns the project folder
`name/`, created and left out of git.

`self.env` holds the parameters of the [subflow](/wirefly/guides/subflows/) instance the node runs in.

## Background work

`self.create_task(coro)` starts a task that Wirefly cancels when the node stops; an exception in it is
reported as an error of the node.

## Dashboard widget

For a node with a `widget`, `self.ui` drives it on every open dashboard:

| | |
| --- | --- |
| `self.ui.set(value)` / `self.ui.value` | The value the widget shows. |
| `self.ui.append(value, keep=50, series=None)` | Add a point to a chart-like widget. |
| `self.ui.toast(text, level="info")` | A notification on every dashboard. |

What a user does on the widget arrives in `on_widget`. See [Widgets](/wirefly/nodes/widgets/).

## Servers

A connection several nodes share is a **server**: a class that inherits from `Server`, sets `provides`
(the kind of service, such as `"mqtt"`), and opens and closes its connection in `on_start` / `on_stop`. A
node that needs it declares `uses = {"broker": "mqtt"}`: it gets a service port named `broker`, and
`self.server("broker")` returns the running server wired to it (or `None`). Servers start before the nodes
that use them, and those nodes restart when their server changes. See
[Server nodes](/wirefly/guides/server-nodes/).
