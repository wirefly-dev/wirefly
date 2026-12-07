---
title: Widgets
description: Custom dashboard widgets in HTML — how they get their value, send events, follow the theme, and what they may not do.
---

A **custom widget** is a dashboard widget with the look you want: one HTML file in the project's
`widgets/` folder — HTML, CSS and JavaScript inline, an SVG pasted in, images as `data:` URLs, 2 MB at most.
Make it in the [Node Studio](/wirefly/nodes/node-studio/) (templates, live preview, a sample value to drive
it), by hand, or ask an [AI client](/wirefly/guides/ai-mcp/) to write it.

## Show it

Drop a [Custom widget](/wirefly/reference/dashboard/ui-html/) node and pick the widget. The node keeps one
value per message topic — a message with `topic` `salon` and `payload` `{"on": true}` — and hands the widget
an object: `{"salon": {"on": true}, …}`. A message without a topic replaces it all; `msg.reset` clears it.
What the user does on the widget comes out of the node.

## The widget's side

```html
<div id="lamp">Living room</div>
<script>
  const lamp = document.getElementById('lamp');
  wirefly.onValue((value) => {
    lamp.classList.toggle('on', value?.salon?.on === true);
  });
  lamp.addEventListener('click', () => wirefly.send({ room: 'salon', toggle: true }));
</script>
<style>
  #lamp { padding: 12px; border-radius: 10px; background: var(--bn-surface); color: var(--bn-text); }
  #lamp.on { background: var(--bn-accent); color: white; }
</style>
```

| | |
| --- | --- |
| `wirefly.onValue(fn)` | Called with the value, now and on every change. |
| `wirefly.send(value)` | Sends an event out of the node: a click for the flow to act on. |
| `wirefly.set(topic, value)` | Changes the widget's own state — a mode, a choice: the node keeps it and every screen shows it, but nothing goes out. `wirefly.set(value)` replaces it all. |
| `wirefly.config` | The node's settings (never its passwords). |

The CSS variables `--bn-bg`, `--bn-surface`, `--bn-text`, `--bn-muted`, `--bn-border`, `--bn-accent`,
`--bn-ok`, `--bn-warn`, `--bn-danger` and `--bn-font` follow the light or dark theme.

## A node with its own widget

A node of yours can have a widget of its own: `widget = "html:<name>"` in its class shows
`widgets/<name>.html`. The node sets the value with `self.ui.set(…)`, and receives what the widget sends in
`on_widget(value, send)`. Exporting the node as a plugin puts its widget in the package; a
[pack](/wirefly/nodes/packs/) may ship widgets in its own `widgets/` folder (named `<pack>/<name>`,
read-only).

## What a widget may not do

A widget runs in an **isolated frame**: it cannot read your session, call Wirefly's API, touch the page
around it or load anything from the network; one that tries to leave its frame is stopped. It can still,
once, send what it shows to another address by trying to leave: install widgets you trust, as for nodes.
