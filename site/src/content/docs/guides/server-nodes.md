---
title: Server nodes
description: Shared connections, such as an MQTT broker, as nodes of their own.
---

A connection several nodes share — an MQTT broker today — is a node of its own, a **server node**, in the
palette's **Servers** category. Nodes that need it are wired to it with a **service wire**.

## Connect MQTT nodes to a broker

1. Drop an [MQTT broker](/wirefly/reference/servers/mqtt-broker/) node and set its address
   (`localhost:1883`, or `${MQTT_BROKER:-localhost:1883}` to take it from a [variable](/wirefly/guides/variables/)).
2. Drop [MQTT in](/wirefly/reference/network/mqtt-in/) nodes (subscribe to a topic) and
   [MQTT out](/wirefly/reference/network/mqtt-out/) nodes (publish).
3. Wire each MQTT node's **broker** port — the diamond at its top — to the broker's diamond, at its
   bottom. The dashed wire says, on the canvas, which node uses which server. Deploy.

The broker's status shows under it (*connected*, *connecting…*), and each MQTT node's too.

- One connection per server node, shared by every node wired to it. Changing the server restarts it and
  the nodes using it, nothing else.
- The editor lets you wire only a server of the right kind, and one per port.

## Use a server of another tab

Service wires stay within a tab. To use a broker that lives in another tab, drop its **shortcut**
(palette › Servers › the server's name) and wire the shortcut: the nodes get the same server, the same
connection.

## Passwords

A server's passwords are not written in the flow files: they go to `secrets.yaml` in the project (mode 600,
added to the project's `.gitignore`). `${VAR}` as the value reads it from the environment instead.

## Older flows

Flows written before server nodes existed (MQTT nodes with a `broker` setting) are migrated when the
project loads: one broker node per address, shortcuts in the other tabs, wires added. The Node-RED import
does the same with Node-RED's `mqtt-broker` configuration nodes.
