<script lang="ts">
  import { onDestroy } from 'svelte';
  import type * as Leaflet from 'leaflet';
  import { live } from '../../stores/live.svelte';
  import { readTheme } from '../charts/theme';
  import { ago, bounds, isOsm, markers, type Marker } from './mapView';

  // Value sent by the ui-map node: { markers: { name: { pos, trace, label?, t? } } }
  let { nodeId, config }: { nodeId: string; config: Record<string, unknown> } = $props();

  const ms = $derived(markers(live.values.get(nodeId)));
  const zoom = $derived(typeof config.zoom === 'number' ? config.zoom : 15);
  const follow = $derived(config.follow !== false);
  const tiles = $derived(typeof config.tiles === 'string' && config.tiles.trim() ? config.tiles.trim() : 'https://tile.openstreetmap.org/{z}/{x}/{y}.png');
  const attribution = $derived(typeof config.attribution === 'string' ? config.attribution : '');

  let el: HTMLDivElement;
  let L = $state<typeof Leaflet | null>(null);
  let map = $state<Leaflet.Map | null>(null);
  let failed = $state('');
  let tileLayer: Leaflet.TileLayer | null = null;
  let drawn = new Map<string, { dot: Leaflet.CircleMarker; line: Leaflet.Polyline }>();
  let fitted = false;
  let resize: ResizeObserver | null = null;

  // Leaflet is loaded with the first map shown, not with the dashboard
  import('leaflet')
    .then(async (mod) => {
      await import('leaflet/dist/leaflet.css');
      L = (mod.default ?? mod) as typeof Leaflet;
    })
    .catch((e) => (failed = `Map not loaded: ${e?.message ?? e}`));

  $effect(() => {
    if (!L || !el || map) return;
    const m = L.map(el, { zoomControl: true, attributionControl: true, worldCopyJump: true }).setView([46.6, 2.4], 5);
    m.attributionControl.setPrefix(false);
    resize = new ResizeObserver(() => m.invalidateSize());
    resize.observe(el);
    map = m;
  });

  $effect(() => {
    if (!L || !map) return;
    tileLayer?.remove();
    tileLayer = L.tileLayer(tiles, { maxZoom: 19, attribution }).addTo(map);
  });

  function tip(m: Marker): string {
    const when = ago(m.t);
    const name = m.label ? `${m.label} (${m.name})` : m.name;
    return `<b>${escape(name)}</b><br>${m.pos[0].toFixed(5)}, ${m.pos[1].toFixed(5)}${when ? `<br>${when}` : ''}`;
  }
  function escape(s: string): string {
    return s.replace(/[&<>"']/g, (c) => `&#${c.charCodeAt(0)};`);
  }

  $effect(() => {
    if (!L || !map) return;
    const { palette, surface } = readTheme(el);
    const names = new Set(ms.map((m) => m.name));
    for (const [name, d] of drawn) {
      if (!names.has(name)) {
        d.dot.remove();
        d.line.remove();
        drawn.delete(name);
      }
    }
    ms.forEach((m, i) => {
      const color = palette[i % palette.length];
      let d = drawn.get(m.name);
      if (!d) {
        const line = L!.polyline([], { color, weight: 3, opacity: 0.65, interactive: false }).addTo(map!);
        const dot = L!.circleMarker(m.pos, { radius: 7, color: surface, weight: 2, fillColor: color, fillOpacity: 1 }).addTo(map!);
        d = { dot, line };
        drawn.set(m.name, d);
      }
      d.line.setLatLngs(m.trace).setStyle({ color });
      d.dot.setLatLng(m.pos).setStyle({ fillColor: color, color: surface });
      d.dot.unbindTooltip();
      const label = m.label ?? (ms.length > 1 ? m.name : '');
      if (label) d.dot.bindTooltip(escape(label), { permanent: true, direction: 'right', offset: [8, 0], className: 'wf-map-label' });
      d.dot.unbindPopup().bindPopup(tip(m));
    });
    place();
  });

  /** First data: fit the markers and their traces. Then, with Follow: keep the markers in view. */
  function place() {
    if (!map || !L) return;
    const b = bounds(ms, !fitted);
    if (!b) {
      fitted = false;
      return;
    }
    if (fitted && !follow) return;
    const single = b[0][0] === b[1][0] && b[0][1] === b[1][1];
    if (single) {
      map.setView(b[0], fitted ? map.getZoom() : zoom, { animate: fitted });
    } else if (!fitted || !map.getBounds().pad(-0.1).contains(L.latLngBounds(b))) {
      map.fitBounds(b, { padding: [24, 24], maxZoom: zoom, animate: fitted });
    }
    fitted = true;
  }

  onDestroy(() => {
    resize?.disconnect();
    map?.remove();
  });
</script>

<div class="map-wrap">
  <div class="map" class:osm={isOsm(config.tiles)} bind:this={el}></div>
  {#if failed}
    <div class="hint">{failed}</div>
  {:else if L && ms.length === 0}
    <div class="hint">Waiting for a position…</div>
  {/if}
</div>

<style>
  .map-wrap {
    position: relative;
    isolation: isolate; /* Leaflet's panes and controls (z-index up to 1000) stay under the dashboard's menus */
    width: 100%;
    min-height: 0;
    border-radius: var(--radius-md);
    overflow: hidden;
  }
  .map {
    position: absolute;
    inset: 0;
    background: var(--surface-2);
    font-family: var(--font-sans);
  }
  :global([data-theme='dark']) .map.osm :global(.leaflet-tile-pane) {
    filter: invert(1) hue-rotate(180deg) brightness(0.95) contrast(0.9);
  }
  .map :global(.leaflet-control-attribution) {
    font-size: 10px;
    background: color-mix(in srgb, var(--surface) 80%, transparent);
    color: var(--text-3);
  }
  .map :global(.leaflet-control-attribution a) {
    color: var(--text-2);
  }
  .map :global(.leaflet-bar) {
    border: 1px solid var(--border);
    box-shadow: var(--shadow-sm);
  }
  .map :global(.leaflet-bar a) {
    background: var(--surface);
    color: var(--text);
    border-bottom-color: var(--border);
  }
  .map :global(.leaflet-bar a:hover) {
    background: var(--surface-hover);
  }
  .map :global(.leaflet-popup-content-wrapper),
  .map :global(.leaflet-popup-tip) {
    background: var(--surface);
    color: var(--text);
  }
  .map :global(.wf-map-label) {
    padding: 1px 6px;
    border: 0;
    border-radius: var(--radius-sm);
    background: var(--surface);
    color: var(--text);
    box-shadow: var(--shadow-sm);
    font-size: var(--text-xs);
    font-weight: 600;
  }
  .map :global(.wf-map-label::before) {
    display: none;
  }
  .hint {
    position: absolute;
    inset: auto 0 8px;
    z-index: 500;
    text-align: center;
    font-size: var(--text-xs);
    color: var(--text-2);
    pointer-events: none;
  }
</style>
