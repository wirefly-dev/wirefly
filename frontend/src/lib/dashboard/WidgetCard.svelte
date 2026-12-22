<script lang="ts">
  import type { Component } from 'svelte';
  import { GripVertical, X } from '@lucide/svelte';
  import { flows } from '../stores/flows.svelte';
  import { auth } from '../stores/auth.svelte';
  import { typeOf } from '../catalog.svelte';
  import ButtonWidget from './widgets/ButtonWidget.svelte';
  import SwitchWidget from './widgets/SwitchWidget.svelte';
  import SliderWidget from './widgets/SliderWidget.svelte';
  import TextWidget from './widgets/TextWidget.svelte';
  import GaugeWidget from './widgets/GaugeWidget.svelte';
  import EnergyFlowWidget from './widgets/EnergyFlowWidget.svelte';
  import TableWidget from './widgets/TableWidget.svelte';
  import MapWidget from './widgets/MapWidget.svelte';
  import ImageWidget from './widgets/ImageWidget.svelte';
  import FileWidget from './widgets/FileWidget.svelte';
  import ChartWidget from './widgets/ChartWidget.svelte';
  import FlowWidget from './widgets/FlowWidget.svelte';
  import LightWidget from './widgets/LightWidget.svelte';
  import HtmlWidget from './widgets/HtmlWidget.svelte';

  type WidgetProps = { nodeId: string; config: Record<string, unknown> };
  // by widget kind, so a Studio node with `widget = "gauge"` shows a gauge; `html`, `html:<name>`: its own file
  const widgets: Record<string, Component<WidgetProps>> = {
    button: ButtonWidget,
    switch: SwitchWidget,
    slider: SliderWidget,
    text: TextWidget,
    gauge: GaugeWidget,
    'energy-flow': EnergyFlowWidget,
    table: TableWidget,
    map: MapWidget,
    image: ImageWidget,
    file: FileWidget,
    chart: ChartWidget,
    flow: FlowWidget,
    light: LightWidget,
    html: HtmlWidget,
  };
  // widgets a read-only account still handles: what it does there changes nothing in the flows
  const LOOK_ONLY = new Set(['chart', 'table', 'map', 'image']);
  function widgetFor(kind: string | null | undefined): Component<WidgetProps> | null {
    if (!kind) return null;
    return widgets[kind.startsWith('html') ? 'html' : kind] ?? null;
  }

  let {
    nodeId,
    editing,
    compact,
    ondragstart,
    onresizestart,
    onremove,
  }: {
    nodeId: string;
    editing: boolean;
    compact: boolean;
    ondragstart: (e: PointerEvent) => void;
    onresizestart: (e: PointerEvent) => void;
    onremove: () => void;
  } = $props();

  const node = $derived(flows.findNode(nodeId));
  const t = $derived(node ? typeOf(node.data.type) : null);
  const Widget = $derived(node ? widgetFor(t?.widget) : null);
  const title = $derived.by(() => {
    const c = node?.data.config;
    if (c?.label || c?.name) return String(c.label || c.name);
    if (node?.data.type !== 'ui-flow') return '';
    const tab = c?.flow ? flows.tabs.find((t) => t.id === c.flow) : flows.tabs.find((t) => t.nodes.some((n) => n.id === nodeId));
    return tab?.label ?? '';
  });
</script>

<div class="card" class:editing class:compact>
  {#if node && t && Widget}
    <!-- svelte-ignore a11y_no_static_element_interactions -->
    <header
      class:draggable={editing}
      onpointerdown={(e) => editing && !(e.target as Element).closest('.rm') && ondragstart(e)}
    >
      {#if editing}
        <span class="grip"><GripVertical size={14} /></span>
      {/if}
      <span class="icon"><t.icon size={13} /></span>
      <span class="title">{title}</span>
      {#if editing}
        <button class="rm" onclick={onremove} aria-label="Remove from page"><X size={14} /></button>
      {/if}
    </header>
    <!-- read only: the controls do nothing (a chart keeps its hover, a table its sort and search, a map its moves) -->
    <div class="body" inert={editing || (!auth.canAct && !LOOK_ONLY.has(t.widget ?? ''))}>
      {#if node.data.disabled || flows.tabOf(nodeId)?.disabled}
        <div class="missing">This widget's node is disabled</div>
      {:else if t.widget === 'flow' && !auth.admin}
        <div class="missing">The live view of a flow is for admin accounts</div>
      {:else}
        <Widget {nodeId} config={node.data.config} />
      {/if}
    </div>
    {#if editing}
      <div class="resize" onpointerdown={onresizestart} role="presentation" title="Resize">
        <svg viewBox="0 0 12 12" width="12" height="12" aria-hidden="true">
          <circle cx="10" cy="10" r="1.3" /><circle cx="10" cy="5.5" r="1.3" /><circle cx="5.5" cy="10" r="1.3" />
          <circle cx="10" cy="1" r="1.3" /><circle cx="5.5" cy="5.5" r="1.3" /><circle cx="1" cy="10" r="1.3" />
        </svg>
      </div>
    {/if}
  {:else}
    <div class="missing">Widget node deleted</div>
  {/if}
</div>

<style>
  .card {
    position: relative;
    display: flex;
    flex-direction: column;
    width: 100%;
    height: 100%;
    padding: 12px 14px 14px;
    border: 1px solid var(--border);
    border-radius: var(--radius-lg);
    background: var(--surface);
    box-shadow: var(--shadow-sm);
    transition:
      box-shadow var(--dur) var(--ease),
      border-color var(--dur) var(--ease);
    overflow: hidden;
  }
  .card:hover {
    box-shadow: var(--shadow-md);
  }
  .card.editing {
    border-style: dashed;
    border-color: var(--border-strong);
  }
  header {
    display: flex;
    align-items: center;
    gap: 7px;
    height: 22px;
    margin-bottom: 6px;
    flex: none;
  }
  .icon {
    display: flex;
    color: var(--text-3);
  }
  .title {
    flex: 1;
    min-width: 0;
    font-size: var(--text-sm);
    font-weight: 600;
    color: var(--text-2);
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }
  .grip,
  .rm {
    display: grid;
    place-items: center;
    width: 22px;
    height: 22px;
    padding: 0;
    border: 0;
    border-radius: 6px;
    background: var(--surface-3);
    color: var(--text-2);
  }
  header.draggable {
    cursor: grab;
    touch-action: none;
    user-select: none;
    margin: -12px -14px 6px;
    padding: 12px 14px 0;
    height: 34px;
  }
  header.draggable:active {
    cursor: grabbing;
  }
  header.draggable:hover .grip {
    background: var(--accent-soft);
    color: var(--accent);
  }
  .rm:hover {
    background: color-mix(in srgb, var(--danger) 15%, transparent);
    color: var(--danger);
  }
  .body {
    flex: 1;
    min-height: 0;
    display: flex;
  }
  .editing .body {
    opacity: 0.75;
  }
  .resize {
    position: absolute;
    right: 0;
    bottom: 0;
    display: grid;
    place-items: center;
    width: 26px;
    height: 26px;
    cursor: nwse-resize;
    touch-action: none;
    color: var(--text-3);
    transition: color var(--dur-fast) var(--ease);
  }
  .resize svg {
    fill: currentColor;
    translate: -3px -3px;
  }
  .resize:hover {
    color: var(--accent);
  }
  .missing {
    margin: auto;
    padding: 0 var(--space-3);
    text-align: center;
    color: var(--text-3);
    font-size: var(--text-sm);
  }
</style>
