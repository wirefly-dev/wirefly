---
title: Apple Home
description: Make Wirefly a HomeKit bridge, and its nodes accessories of the Home app.
---

With the **Apple Home** pack, Wirefly becomes a bridge in the Home app: each accessory node of your flows
is an accessory you see in Home, control with Siri and use in Home automations. Your home hub (Apple TV,
HomePod or iPad) keeps it reachable when you are away.

## Install the pack

In Wirefly: **Manage palette › Install › From git**, and give the pack's address:

```
https://github.com/wirefly-dev/wirefly-apple-home
```

Check the preview — the code, and the Python packages it installs (HAP-python and what it needs) — then
**Install**. The nodes appear in the palette's **Home** category. More on packs in
[Packs and Manage palette](/wirefly/nodes/packs/).

## Network

The Home app finds the bridge through mDNS on your local network:

- Wirefly and the iPhone must be on the **same network** (same Wi-Fi or VLAN, multicast allowed);
- with Docker, run Wirefly on the **host network**, with the override file:

  ```bash
  docker compose -f docker-compose.yml -f docker-compose.apple-home.yml up --build
  ```

## Pair

1. Drop a **HomeKit bridge** node and accessory nodes. Wire each accessory's **bridge** port (top) to the
   bridge's service port (bottom). Deploy.
2. The status under the bridge shows `not paired — code 123-45-678`.
3. In the Home app: **+ › Add Accessory › More options…**, pick the bridge, type the code. Accept the
   *uncertified accessory* warning (every home-made bridge gets it).
4. Put the accessories in their rooms. The bridge's status turns green: `paired — N accessories`.

The pairing is kept in the project's `homekit/` folder (left out of git): rooms, names and automations
survive restarts and redeploys.

## The accessories

Switch, Outlet, Light (brightness, colour), Button (single, double, long press), Temperature, Humidity,
Light level, Motion, Occupancy, Leak, Smoke, Contact, Window covering, Thermostat, Lock, Garage door, Fan —
and a generic **HomeKit accessory** node for any other HomeKit service. A message sets the accessory's
state; a change made in the Home app comes out of the node, so your flow can act on it.

The pack's [README](https://github.com/wirefly-dev/wirefly-apple-home#nodes) lists what each node reads and
sends, and has an example tab with every accessory.

## When it does not show up

- **The bridge is not in the Home app**: same network? Docker on the host network? A firewall letting TCP
  51826 and mDNS (UDP 5353) in?
- **Status `port 51826 in use`**: another bridge, or another program, uses the port: change it in the
  bridge node.
- **Start again from scratch**: remove the bridge in the Home app, delete `homekit/<bridge node id>.*` in
  the project, restart Wirefly and pair again.
