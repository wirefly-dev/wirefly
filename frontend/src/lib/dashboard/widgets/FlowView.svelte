<script lang="ts">
  // A flow tab drawn read-only inside a dashboard cell: live statuses and wire pulses, tap to use.
  import { SvelteFlow, useSvelteFlow, type NodeTypes, type EdgeTypes, type Node, type Edge } from '@xyflow/svelte';
  import { onDestroy, untrack } from 'svelte';
  import { X } from '@lucide/svelte';
  import Wirefly from '../../editor/Wirefly.svelte';
  import PulseEdge from '../../editor/PulseEdge.svelte';
  import ServiceEdge from '../../editor/ServiceEdge.svelte';
  import JsonTree from '../../editor/JsonTree.svelte';
  import { flows } from '../../stores/flows.svelte';
  import { live } from '../../stores/live.svelte';
  import { ui } from '../../stores/ui.svelte';
  import { typeOf } from '../../catalog.svelte';

  let { tabId, interactive, self }: { tabId: string | null; interactive: boolean; self: string } = $props();

  const nodeTypes: NodeTypes = { bn: Wirefly as NodeTypes[string] };
  const edgeTypes: EdgeTypes = { pulse: PulseEdge, service: ServiceEdge };
  const { fitView } = useSvelteFlow();

  /** node types a tap acts on (when interactive) */
  const ACTIONS: Record<string, string> = { inject: 'Inject', 'ui-button': 'Press', 'ui-switch': 'Toggle' };

  const tab = $derived(flows.tabs.find((t) => t.id === tabId));

  let nodes = $state.raw<Node[]>([]);
  let edges = $state.raw<Edge[]>([]);
  $effect(() => {
    const t = tab;
    const canAct = interactive;
    nodes = (t?.nodes ?? [])
      .filter((n) => n.id !== self) // the view does not show its own node
      .map((n) => ({
      ...n,
      selected: false,
      draggable: false,
      selectable: false,
      connectable: false,
      class: canAct && n.data.type in ACTIONS ? 'tappable' : '',
    }));
    edges = (t?.edges ?? [])
      .filter((e) => e.source !== self && e.target !== self)
      .map((e) => ({ ...e, type: e.type === 'service' ? 'service' : 'pulse', selected: false, selectable: false }));
    untrack(scheduleRefit);
  });

  let width = $state(0);
  let height = $state(0);
  // zoom to fit once the cell is laid out; a pending frame must not outlive the view
  let frame = 0;
  function scheduleRefit() {
    cancelAnimationFrame(frame);
    frame = requestAnimationFrame(() => fitView({ padding: 0.08, maxZoom: 1.4, duration: 0 }).catch(() => {}));
  }
  onDestroy(() => cancelAnimationFrame(frame));
  $effect(() => {
    if (width && height) untrack(scheduleRefit);
  });

  // ---- tap: act on the node, or show what it last did
  let info = $state<{ id: string; x: number; y: number; w: number } | null>(null);
  let infoTimer: ReturnType<typeof setTimeout> | undefined;
  let wrapper: HTMLDivElement;

  function act(id: string, type: string): boolean {
    if (!interactive) return false;
    if (type === 'inject') live.inject(id);
    else if (type === 'ui-button') live.widgetInput(id, true);
    else if (type === 'ui-switch') live.widgetInput(id, !live.values.get(id));
    else return false;
    return true;
  }

  function onnodeclick({ node, event }: { node: Node; event: MouseEvent | TouchEvent }) {
    const target = event.target as Element | null;
    if (target?.closest('.inject')) return; // the node's own inject button already did it
    const type = String((node.data as { type: string }).type);
    if (act(node.id, type)) {
      flashTapped(node.id);
      return;
    }
    const box = wrapper.getBoundingClientRect();
    const el = target?.closest('.svelte-flow__node')?.getBoundingClientRect();
    const w = Math.min(320, box.width * 0.9);
    const center = el ? el.left + el.width / 2 - box.left : box.width / 2;
    const below = el ? el.bottom - box.top + 6 : box.height / 2;
    // keep the bubble inside the cell: below the node, or above it near the bottom
    const top = below + 120 > box.height && el ? Math.max(4, el.top - box.top - 126) : below;
    info = { id: node.id, x: Math.max(4, Math.min(box.width - w - 4, center - w / 2)), y: top, w };
    clearTimeout(infoTimer);
    infoTimer = setTimeout(() => (info = null), 8000);
  }

  /** brief press feedback on the tapped node */
  function flashTapped(id: string) {
    const mark = (on: boolean) =>
      (nodes = nodes.map((n) =>
        n.id === id ? { ...n, class: on ? `${n.class ?? ''} tapped` : String(n.class ?? '').replace(' tapped', '') } : n,
      ));
    mark(true);
    setTimeout(() => mark(false), 220);
  }

  const infoNode = $derived(info ? tab?.nodes.find((n) => n.id === info!.id) : undefined);
  const infoStatus = $derived(info ? live.status.get(info.id) : undefined);
  /** the last message the node sent (most recent pulse on its outgoing wires), else the last it received */
  function lastOn(id: string, side: 'source' | 'target') {
    let best: { t: number; edge: string } | null = null;
    for (const e of tab?.edges ?? []) {
      if (e[side] !== id) continue;
      const t = live.pulses.get(e.id) ?? 0;
      if (t && (!best || t > best.t)) best = { t, edge: e.id };
    }
    return best ? live.lastMsg.get(best.edge) : undefined;
  }
  const infoMsg = $derived.by(() => {
    if (!info) return undefined;
    const sent = lastOn(info.id, 'source');
    if (sent !== undefined) return { label: 'Last message sent', msg: sent };
    const received = lastOn(info.id, 'target');
    return received !== undefined ? { label: 'Last message received', msg: received } : undefined;
  });
</script>

<div
  class="flowview"
  class:interactive
  bind:this={wrapper}
  bind:clientWidth={width}
  bind:clientHeight={height}
  ondblclickcapture={(e) => e.stopPropagation()}
  role="presentation"
>
  {#if !tab}
    <div class="empty">Flow not found — pick one in the node's settings</div>
  {:else}
    <SvelteFlow
      bind:nodes
      bind:edges
      {nodeTypes}
      {edgeTypes}
      colorMode={ui.theme}
      fitView
      fitViewOptions={{ padding: 0.08, maxZoom: 1.4 }}
      minZoom={0.05}
      maxZoom={2}
      nodesDraggable={false}
      nodesConnectable={false}
      elementsSelectable={false}
      panOnDrag={false}
      zoomOnScroll={false}
      zoomOnPinch={false}
      zoomOnDoubleClick={false}
      panOnScroll={false}
      preventScrolling={false}
      proOptions={{ hideAttribution: true }}
      {onnodeclick}
      onpaneclick={() => (info = null)}
    />
  {/if}

  {#if info && infoNode}
    {@const t = typeOf(infoNode.data.type)}
    <div class="info" style="left:{info.x}px; top:{info.y}px; width:{info.w}px">
      <header>
        <span class="icon" style="--cat: var(--cat-{t.category}, var(--cat-pack))"><t.icon size={13} /></span>
        <strong>{infoNode.data.config.name || t.label}</strong>
        <button aria-label="Close" onclick={() => (info = null)}><X size={13} /></button>
      </header>
      {#if infoStatus}
        <div class="status"><span class="dot {infoStatus.color}"></span>{infoStatus.text || infoStatus.color}</div>
      {/if}
      {#if infoMsg}
        <div class="label">{infoMsg.label}</div>
        <div class="msg"><JsonTree value={infoMsg.msg} /></div>
      {:else}
        <div class="none">No message yet</div>
      {/if}
    </div>
  {/if}
</div>

<style>
  .flowview {
    position: relative;
    width: 100%;
    height: 100%;
    min-height: 60px;
    border-radius: var(--radius-sm, 8px);
    overflow: hidden;
  }
  .flowview :global(.svelte-flow) {
    background: transparent;
  }
  /* editing marks have no meaning here */
  .flowview :global(.out-label),
  .flowview :global(.changed),
  .flowview :global(.widget) {
    visibility: hidden;
  }
  /* ports stay visible (wires end on them) but can't be dragged */
  .flowview :global(.svelte-flow__handle) {
    pointer-events: none;
  }
  .flowview:not(.interactive) :global(.inject) {
    pointer-events: none;
    opacity: 0.4;
  }
  .flowview :global(.svelte-flow__node) {
    cursor: default;
  }
  .flowview :global(.svelte-flow__node.tappable) {
    cursor: pointer;
  }
  .flowview :global(.svelte-flow__node.tappable .node) {
    box-shadow:
      0 0 0 2px color-mix(in srgb, var(--accent) 45%, transparent),
      var(--shadow-sm, none);
    transition: transform 120ms var(--ease);
  }
  .flowview :global(.svelte-flow__node.tapped .node) {
    transform: scale(0.93);
  }
  .empty {
    display: grid;
    place-items: center;
    height: 100%;
    color: var(--text-3);
    font-size: 12px;
    text-align: center;
    padding: 8px;
  }
  .info {
    position: absolute;
    z-index: 10;
    max-height: calc(100% - 8px);
    overflow: auto;
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: 10px;
    box-shadow: var(--shadow-lg, 0 8px 24px rgb(0 0 0 / 0.25));
    padding: 8px 10px;
    font-size: 12px;
  }
  .info header {
    display: flex;
    align-items: center;
    gap: 6px;
    margin-bottom: 4px;
  }
  .info header strong {
    flex: 1;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  .info header button {
    background: none;
    border: 0;
    color: var(--text-3);
    cursor: pointer;
    display: grid;
    padding: 2px;
  }
  .info .icon {
    color: var(--cat);
    display: grid;
  }
  .status {
    display: flex;
    align-items: center;
    gap: 6px;
    color: var(--text-2);
    margin-bottom: 4px;
  }
  .dot {
    width: 8px;
    height: 8px;
    border-radius: 50%;
    background: var(--text-3);
  }
  .dot.green {
    background: #22c55e;
  }
  .dot.red {
    background: #ef4444;
  }
  .dot.yellow {
    background: #eab308;
  }
  .dot.blue {
    background: #3b82f6;
  }
  .label {
    color: var(--text-3);
    font-size: 11px;
    margin: 2px 0;
  }
  .none {
    color: var(--text-3);
  }
</style>
