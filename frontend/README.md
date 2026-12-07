# Wirefly — frontend

Editor + dashboard (Svelte 5 + Svelte Flow), talking to the Python runtime.

```bash
npm install
npm run dev        # http://localhost:5173 — /api is proxied to the runtime on :1890
npm run check      # type-check
npm run build      # static build in dist/, served by the runtime
```

## Layout

| Path | Content |
| --- | --- |
| `src/app.css` | Design tokens (light/dark). Every component — and future plugin widgets — uses only these variables. |
| `src/lib/api.ts`, `catalog.ts`, `types.ts` | REST client, node catalog (from `/api/node-types`), shared types. |
| `src/lib/stores/` | `flows` (load/deploy), `live` (WebSocket: wires, statuses, console, widget values), `dashboard` (layout, saved to the project), `ui`, `console`. |
| `src/lib/editor/` | Flow editor: palette, canvas, node & animated edge, inspector (form generated from the node's JSON Schema + Monaco), console, Ctrl+K. |
| `src/lib/dashboard/` | Dashboard: snapping grid with edit mode, widget card, widgets. |
