---
title: Subflows
description: Package a group of nodes as one reusable node, with its own ports and parameters.
---

A **subflow** turns a group of nodes into one node you can drop anywhere, as many times as you like.
Change the subflow, and every copy — every **instance** — changes with it.

## Make one

- **From nodes you already have**: select them and press <kbd>Ctrl</kbd> <kbd>Shift</kbd> <kbd>G</kbd>
  (or the group button of the canvas toolbar). The wires entering the selection become the subflow's
  input; each wire leaving it becomes an output.
- **From scratch**: **New subflow** in the palette.

The subflow appears in the palette, under **Subflows**. Double-click an instance to open the subflow and
edit it.

## Ports

Inside a subflow, an [input](/wirefly/reference/subflows/subflow-in/) node is where messages sent
to the instance arrive (one at most), and each [output](/wirefly/reference/subflows/subflow-out/)
node feeds one output of the instance.

## Parameters

Give a subflow **parameters** — text, number or yes/no — and they appear in the form of every instance:
one subflow *Room sensor*, three instances for three rooms. Inside the subflow, read them as `${name}` in
any text setting, and as `env["name"]` in a Function node's code. A parameter value may itself use
`${VAR}`: it refers to the parameters of the flow around it, or to the environment.

The subflow's **Description** (Markdown) is the instance's help in the editor.

## How instances behave

- Each instance has its own `flow` context: two instances do not share their state.
- Catch and Status nodes inside a subflow see only their own instance. An error that nothing catches
  inside goes to the Catch nodes of the flow around the instance.
- At deploy, instances are expanded into their inner nodes: a subflow costs nothing while it runs.

Subflows are saved as `subflows/<id>.yaml` in the project. Node-RED subflows are imported as Wirefly
subflows — see [Coming from Node-RED](/wirefly/guides/from-node-red/).
