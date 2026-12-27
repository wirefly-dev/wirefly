<script lang="ts">
  import { Handle, Position, type NodeProps } from '@xyflow/svelte';
  import { LayoutDashboard, Play } from '@lucide/svelte';
  import { typeOf, outputCount } from '../catalog.svelte';
  import { flows } from '../stores/flows.svelte';
  import { live } from '../stores/live.svelte';
  import { links } from './linkstate.svelte';
  import { serviceIn, SERVICE_OUT, type BNNode } from '../types';
  import { ENV_SLOT, dropEnvWiresOf, envHandleShown } from './connection';
  import { profiler } from '../stores/profiler.svelte';
  import { LONG_BLOCK, ms, pct, rate, share, statOf } from './profile';
  import { envDrag } from './envdrag.svelte';
  import { debug } from '../stores/debugger.svelte';

  let { id, data, selected }: NodeProps<BNNode> = $props();

  const t = $derived(typeOf(data.type));
  const outs = $derived(outputCount(t, data.config));
  // a shortcut shows its server's current name and kind
  const refTarget = $derived(data.type === 'server-ref' ? flows.findNode(String(data.config.server ?? '')) : undefined);
  // an unnamed link node shows its channel: that is what tells two of them apart
  const linkChannel = $derived(
    ['link-in', 'link-out', 'link-call'].includes(data.type) ? String(data.config.channel ?? '').trim() : '',
  );
  const name = $derived(
    data.type === 'server-ref'
      ? String(refTarget?.data.config.name || (refTarget ? typeOf(refTarget.data.type).label : 'Server deleted'))
      : String(data.config.name || linkChannel || t.label),
  );
  const sub = $derived(flows.subflowOfType(data.type));
  // an instance shows its own status, else the first status of a node inside it (an error…)
  const status = $derived.by(() => {
    const own = live.status.get(id);
    if (own || !sub) return own;
    const prefix = `${id}~`;
    let found: ReturnType<typeof live.status.get>;
    for (const [k, v] of live.status) {
      if (!k.startsWith(prefix)) continue;
      if (v.color === 'red') return v;
      found ??= v;
    }
    return found;
  });
  const portNo = $derived(data.type === 'subflow-out' ? Number(data.config.port) || 1 : null);
  const changed = $derived(flows.changed.has(id));
  // a link out or link call: the other tabs its channel reaches, or no link in at all
  const remote = $derived(links.map.remote[id] ?? []);
  const orphan = $derived(links.map.orphans.has(id));

  const stat = $derived(profiler.shown && profiler.report ? statOf(profiler.report.nodes, id, !!sub) : null);
  const seconds = $derived(profiler.report?.seconds ?? 0);

  // flash when a message leaves this node
  let flash = $state(false);
  let lastPulse = 0;
  $effect(() => {
    let latest = 0;
    for (const e of flows.allEdges) if (e.source === id) latest = Math.max(latest, live.pulses.get(e.id) ?? 0);
    if (latest > lastPulse) {
      lastPulse = latest;
      flash = true;
      setTimeout(() => (flash = false), 300);
    }
  });

  // service ports: the servers this node uses (top edge), the service a server provides (bottom edge)
  const slots = $derived(Object.entries(t.uses ?? {}));
  const wiredSlots = $derived(
    new Set(flows.allEdges.filter((e) => e.target === id && e.type === 'service').map((e) => e.targetHandle)),
  );
  // Env nodes: the env diamond (while a wire is dragged from an Env node, or once linked); an Env node of
  // scope page / pages has no wires, so no service port, and loses the wires it had
  const envHandle = serviceIn(ENV_SLOT);
  const isEnvLike = $derived(data.type === 'env' || data.type === 'server-ref');
  const showEnv = $derived(!isEnvLike && envHandleShown(envDrag.active, wiredSlots.has(envHandle)));
  const wireless = $derived(data.type === 'env' && ['page', 'pages'].includes(String(data.config.scope ?? 'page')));
  $effect(() => {
    if (wireless && flows.active.edges.some((e) => e.source === id && e.targetHandle === envHandle)) {
      flows.active.edges = dropEnvWiresOf(flows.active.edges, id);
      flows.markStructureChanged();
    }
  });

  function svcLeft(i: number, count: number) {
    return `${((i + 1) / (count + 1)) * 100}%`;
  }

  function outTop(i: number, count: number) {
    return `${((i + 1) / (count + 1)) * 100}%`;
  }
</script>

{#if data.type === 'comment'}
  <div class="comment" class:selected>{name}</div>
{:else}
  <div
    class="node"
    class:selected
    class:flash
    class:instance={sub}
    class:port={data.type === 'subflow-in' || data.type === 'subflow-out'}
    class:off={data.disabled}
    class:held={debug.heldAt(id) > 0}
    style="--cat: var(--cat-{t.category}, var(--cat-pack))"
    role="presentation"
    ondblclick={() => sub && flows.openSubflow(sub.id)}
    title={sub ? 'Double-click to edit the subflow' : undefined}
  >
    {#if debug.breakpoints.has(id)}
      <span class="bp" title="Breakpoint: messages arriving here are held (F9 to remove)" aria-label="Breakpoint"></span>
    {/if}
    {#if debug.heldAt(id) > 1}<span class="held-count" title="Messages held here">{debug.heldAt(id)}</span>{/if}
    {#if data.type === 'inject'}
      <!-- the click stops here: injecting must not select the node (the Console stays open on its messages) -->
      <button
        class="inject nodrag"
        title="Inject now"
        onclick={(e) => {
          e.stopPropagation();
          live.inject(id);
        }}
        ondblclick={(e) => e.stopPropagation()}
      >
        <Play size={10} fill="currentColor" />
      </button>
    {/if}

    <div class="icon"><t.icon size={16} strokeWidth={2.1} /></div>
    <div class="text">
      <div class="name">{name}</div>
      {#if data.type === 'server-ref'}
        <div class="kind">↪ {refTarget ? `${typeOf(refTarget.data.type).label} shortcut` : 'shortcut'}</div>
      {:else if name !== t.label}<div class="kind">{t.label}</div>{/if}
      {#if portNo !== null}<div class="kind">port {portNo}</div>{/if}
      {#if remote.length}
        <button
          class="kind link nodrag"
          title="Go to {remote.map((r) => r.label).join(', ')}"
          onclick={(e) => (e.stopPropagation(), (flows.activeId = remote[0].id))}
        >
          → {remote.length === 1 ? remote[0].label : `${remote.length} tabs`}
        </button>
      {:else if orphan}
        <div class="kind warn">no link in</div>
      {/if}
    </div>
    {#if t.widget}
      <span class="widget" title="Has a dashboard widget"><LayoutDashboard size={12} /></span>
    {/if}
    {#if changed}<span class="changed" title="Modified — not deployed"></span>{/if}

    {#if t.inputs > 0}
      <Handle type="target" position={Position.Left} id="in" />
    {/if}
    {#each Array(outs) as _, i}
      <Handle
        type="source"
        position={Position.Right}
        id="out-{i}"
        style="top: {outTop(i, outs)}"
        title={t.outputLabels?.[i]}
      />
      {#if t.outputLabels && outs > 1}
        <span class="out-label" style="top: {outTop(i, outs)}">{t.outputLabels[i]}</span>
      {/if}
    {/each}

    {#each slots as [slot, kind], i (slot)}
      <Handle
        type="target"
        position={Position.Top}
        id={serviceIn(slot)}
        class="svc"
        style="left: {svcLeft(i, slots.length)}"
        title="{slot}: wire a {kind} server here"
      />
      <span class="svc-label" class:missing={!wiredSlots.has(serviceIn(slot))} style="left: {svcLeft(i, slots.length)}">
        {slot}
      </span>
    {/each}
    {#if !isEnvLike}
      <!-- always rendered, so the canvas knows where it is when a drag starts; shown only while an Env
           wire is dragged, or once linked -->
      <Handle
        type="target"
        position={Position.Top}
        id={envHandle}
        class="svc env {showEnv ? 'shown' : ''}"
        style="left: {svcLeft(slots.length, slots.length + 1)}"
        title="env: link an Env node here"
      />
      {#if showEnv}<span class="svc-label" style="left: {svcLeft(slots.length, slots.length + 1)}">env</span>{/if}
    {/if}
    {#if t.provides && !wireless}
      <Handle
        type="source"
        position={Position.Bottom}
        id={SERVICE_OUT}
        class="svc"
        title="Wire to the nodes that use this server"
      />
    {/if}

    {#if stat}
      <span
        class="stat"
        class:slow={stat.block >= LONG_BLOCK || stat.waiting > 0}
        title={sub
          ? `Its nodes hold Wirefly ${pct(share(stat.busy, seconds))} of the time\nLongest time holding the other nodes: ${ms(stat.block)}\n${stat.errors} errors, ${stat.waiting} messages waiting\nOpen the subflow to see each node`
          : stat.count
          ? `${stat.count} messages in, ${stat.sent} out, ${stat.errors} errors\nPer message: ${ms(stat.total / stat.count)}, of which ${ms(stat.busy / stat.count)} running code\nLongest message: ${ms(stat.longest)}\nLongest time holding the other nodes: ${ms(stat.block)}\nWaiting: ${stat.waiting} now, ${stat.queue} at most`
          : `${stat.sent} messages out, ${stat.errors} errors`}
      >
        {#if sub}{pct(share(stat.busy, seconds))} busy{:else if stat.count}{ms(stat.total / stat.count)} · {rate(stat.count, seconds)}{:else}{rate(stat.sent, seconds)}{/if}{#if stat.waiting}&nbsp;· {stat.waiting} waiting{/if}
      </span>
    {/if}

    {#if data.disabled}
      <div class="status">
        <span class="dot grey"></span>disabled
      </div>
    {:else if status}
      <div class="status">
        <span class="dot {status.color}"></span>{status.text}
      </div>
    {/if}
  </div>
{/if}

<style>
  .stat {
    position: absolute;
    top: -11px;
    left: 10px;
    z-index: 2;
    padding: 1px 7px;
    border: 1px solid var(--border);
    border-radius: 9px;
    background: var(--surface);
    color: var(--text-2);
    font-size: 10.5px;
    font-variant-numeric: tabular-nums;
    white-space: nowrap;
  }
  .stat.slow {
    border-color: var(--danger);
    color: var(--danger);
  }
  .node {
    position: relative;
    display: flex;
    align-items: center;
    gap: 10px;
    min-width: 170px;
    max-width: 240px;
    height: 48px;
    padding: 0 14px 0 6px;
    border: 1px solid var(--border);
    border-radius: 12px;
    background: var(--surface);
    box-shadow: var(--shadow-sm);
    transition:
      box-shadow var(--dur) var(--ease),
      border-color var(--dur) var(--ease);
  }
  .node::before {
    content: '';
    position: absolute;
    inset: -1px;
    border-radius: 12px;
    pointer-events: none;
    box-shadow: 0 0 0 0 color-mix(in srgb, var(--cat) 60%, transparent);
    transition: box-shadow 300ms var(--ease);
  }
  /* a subflow instance looks like a stack of nodes */
  .node.instance {
    box-shadow:
      4px 4px 0 -1px var(--surface),
      4px 4px 0 0 color-mix(in srgb, var(--cat) 45%, var(--border)),
      var(--shadow-sm);
  }
  .node.port {
    min-width: 120px;
    border-style: dashed;
    border-color: color-mix(in srgb, var(--cat) 55%, var(--border));
  }
  .node.flash::before {
    box-shadow: 0 0 0 4px color-mix(in srgb, var(--cat) 22%, transparent);
  }
  .node:hover {
    box-shadow: var(--shadow-md);
    border-color: var(--border-strong);
  }
  .node.selected {
    border-color: var(--accent);
    box-shadow:
      0 0 0 3px var(--accent-soft),
      var(--shadow-md);
  }

  .icon {
    flex: none;
    display: grid;
    place-items: center;
    width: 34px;
    height: 34px;
    border-radius: 9px;
    color: var(--cat);
    background: color-mix(in srgb, var(--cat) 14%, transparent);
  }
  .text {
    min-width: 0;
    line-height: 1.2;
  }
  .name {
    font-size: 13px;
    font-weight: 600;
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }
  .kind {
    font-size: 11px;
    color: var(--text-3);
  }
  .kind.link {
    display: block;
    padding: 0;
    border: 0;
    background: none;
    font: inherit;
    font-size: 11px;
    text-align: left;
    cursor: pointer;
  }
  .kind.link:hover {
    color: var(--accent);
  }
  .kind.warn {
    color: var(--warn);
  }
  .widget {
    margin-left: auto;
    padding-left: 6px;
    color: var(--text-3);
    display: flex;
  }
  .changed {
    position: absolute;
    top: -4px;
    right: -4px;
    width: 10px;
    height: 10px;
    border-radius: 50%;
    background: var(--accent);
    border: 2px solid var(--bg-canvas);
  }

  .inject {
    position: absolute;
    left: -30px;
    top: 50%;
    translate: 0 -50%;
    display: grid;
    place-items: center;
    width: 22px;
    height: 22px;
    border: 1px solid var(--border);
    border-radius: 7px;
    background: var(--surface);
    color: var(--cat-common);
    box-shadow: var(--shadow-sm);
    transition: all var(--dur-fast) var(--ease);
  }
  .inject:hover {
    color: var(--accent);
    border-color: var(--accent);
  }
  .inject:active {
    scale: 0.9;
  }

  .out-label {
    position: absolute;
    left: calc(100% + 10px);
    translate: 0 -120%;
    font-size: 10px;
    color: var(--text-3);
    white-space: nowrap;
    pointer-events: none;
  }

  .status {
    position: absolute;
    top: calc(100% + 5px);
    left: 8px;
    display: flex;
    align-items: center;
    gap: 5px;
    font-size: 10.5px;
    color: var(--text-2);
    white-space: nowrap;
  }
  .dot {
    width: 7px;
    height: 7px;
    border-radius: 50%;
  }
  .dot.green {
    background: var(--ok);
  }
  .dot.blue {
    background: var(--accent);
  }
  .dot.yellow {
    background: var(--warn);
  }
  .dot.red {
    background: var(--danger);
  }
  .dot.grey {
    background: var(--text-3);
  }

  .comment {
    max-width: 420px;
    padding: 4px 8px;
    border-radius: var(--radius-sm);
    color: var(--text-3);
    font-size: 12.5px;
    font-weight: 500;
    font-style: italic;
  }
  .comment.selected {
    outline: 1px dashed var(--accent);
  }

  /* Handles */
  .node :global(.svelte-flow__handle) {
    width: 11px;
    height: 11px;
    border: 2px solid var(--surface);
    background: var(--border-strong);
    transition:
      background var(--dur-fast) var(--ease),
      scale var(--dur-fast) var(--ease);
  }
  .node :global(.svelte-flow__handle:hover) {
    background: var(--accent);
    scale: 1.3;
  }
  .node :global(.svelte-flow__handle-left) {
    left: -6px;
  }
  .node :global(.svelte-flow__handle-right) {
    right: -6px;
  }
  /* service ports: diamonds in the servers' color */
  .node :global(.svelte-flow__handle.svc) {
    width: 10px;
    height: 10px;
    border-radius: 2px;
    rotate: 45deg;
    background: var(--cat-servers);
  }
  .node :global(.svelte-flow__handle-top.svc) {
    top: -6px;
  }
  .node :global(.svelte-flow__handle-bottom.svc) {
    bottom: -6px;
  }
  .svc-label {
    position: absolute;
    top: -21px;
    translate: -50% 0;
    font-size: 9.5px;
    line-height: 1;
    letter-spacing: 0.02em;
    color: var(--cat-servers);
    pointer-events: none;
    white-space: nowrap;
  }
  .svc-label.missing {
    color: var(--danger, #ef4444);
  }
  :global(.svelte-flow__handle.env:not(.shown)) { opacity: 0; pointer-events: none; }
  /* disabled: kept, not started */
  .node.off {
    opacity: 0.5;
    border-style: dashed;
  }
  .node.off .icon {
    filter: grayscale(1);
  }
  .bp {
    position: absolute;
    top: -5px;
    left: -5px;
    width: 12px;
    height: 12px;
    border: 2px solid var(--surface);
    border-radius: 50%;
    background: var(--danger);
    z-index: 2;
  }
  .held-count {
    position: absolute;
    top: -8px;
    right: -8px;
    min-width: 18px;
    padding: 0 5px;
    border-radius: 999px;
    background: #d18b00;
    color: #fff;
    font-size: 10px;
    font-weight: 700;
    line-height: 18px;
    text-align: center;
    z-index: 2;
  }
  .node.held {
    outline: 2px dashed #d18b00;
    outline-offset: 3px;
  }
</style>
