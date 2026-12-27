<script lang="ts">
  import HeldBar from './HeldBar.svelte';
  import { debug } from '../stores/debugger.svelte';
  import {
    SvelteFlow,
    Background,
    BackgroundVariant,
    MiniMap,
    Panel,
    type NodeTypes,
    type EdgeTypes,
    type Node,
  } from '@xyflow/svelte';
  import { Plus, ZoomIn, ZoomOut, Maximize, Wand2, Map as MapIcon, Undo2, Redo2, Boxes, X, FileUp, FileDown, Pencil, Trash2, UserCheck, Power, PowerOff, MousePointer2, Ungroup, Gauge } from '@lucide/svelte';
  import { live } from '../stores/live.svelte';
  import type { ClipboardData } from '../stores/flows.svelte';
  import Wirefly from './Wirefly.svelte';
  import { exportFlow } from './exportflow';
  import DeleteFlowDialog from './DeleteFlowDialog.svelte';
  import CanvasApi, { type FlowApi } from './CanvasApi.svelte';
  import { nodeCornerAt } from './dropposition';
  import { wireFor } from './connection';
  import { selectionTracker } from './selection';
  import PulseEdge from './PulseEdge.svelte';
  import ServiceEdge from './ServiceEdge.svelte';
  import LinkLines from './LinkLines.svelte';
  import { flows } from '../stores/flows.svelte';
  import { ui } from '../stores/ui.svelte';
  import { findType } from '../catalog.svelte';
  import { SERVICE_OUT, slotOf, type BNData } from '../types';
  import { ENV_SLOT, canLinkEnv } from './connection';
  import { envDrag } from './envdrag.svelte';
  import type { Connection } from '@xyflow/svelte';
  import { canvas } from './canvas';
  import { autoLayout } from './layout';
  import ProfilePanel from './ProfilePanel.svelte';
  import { profiler } from '../stores/profiler.svelte';
  import EdgePeek from './EdgePeek.svelte';
  import GroupFrames from './GroupFrames.svelte';
  import { peek } from './peek.svelte';

  let { onselect, onpaneclick }: { onselect: () => void; onpaneclick?: () => void } = $props();
  const selectionChanged = selectionTracker();

  /** the kind of service a node provides: its own, or (a shortcut) its server's */
  function provided(nodeId: string): string | null {
    const n = flows.findNode(nodeId);
    if (!n) return null;
    if (n.data.type === 'server-ref') {
      const target = flows.findNode(String(n.data.config.server ?? ''));
      return target ? (findType(target.data.type)?.provides ?? null) : null;
    }
    return findType(n.data.type)?.provides ?? null;
  }

  /** the scope of an Env node, or of the Env node a shortcut points to */
  function envScope(nodeId: string): unknown {
    let n = flows.findNode(nodeId);
    if (n?.data.type === 'server-ref') n = flows.findNode(String(n.data.config.server ?? ''));
    return n?.data.type === 'env' ? (n.data.config.scope ?? 'page') : undefined;
  }

  /** message ports connect to message ports; a server only to a service port of its kind */
  function isValidConnection(c: Connection | { source: string; target: string; sourceHandle?: string | null; targetHandle?: string | null }) {
    const slot = slotOf(c.targetHandle);
    const fromServer = c.sourceHandle === SERVICE_OUT;
    if (fromServer !== (slot !== null)) return false;
    if (!fromServer) return true;
    const target = flows.findNode(c.target);
    if (slot === ENV_SLOT) return !!target && canLinkEnv(provided(c.source), envScope(c.source), target.data.type, false);
    const kind = target ? findType(target.data.type)?.uses?.[slot!] : undefined;
    return !!kind && provided(c.source) === kind;
  }

  const nodeTypes: NodeTypes = { bn: Wirefly as NodeTypes[string] };
  const edgeTypes: EdgeTypes = { pulse: PulseEdge, service: ServiceEdge };

  // The helpers of the <SvelteFlow> on screen, handed over by <CanvasApi> from inside it (see there
  // why they can't be taken here). The canvas is re-created on each tab change: the new instance
  // registers before the old one leaves, so only the registered one may unregister.
  let flowApi: FlowApi | null = null;
  const registerFlow = (api: FlowApi) => (flowApi = api);
  const unregisterFlow = (api: FlowApi) => {
    if (flowApi === api) flowApi = null;
  };
  const GRID = 10;
  /** A screen point (mouse, viewport center) in flow units, unsnapped. */
  const toFlow = (p: { x: number; y: number }) => flowApi?.screenToFlowPosition(p, { snapToGrid: false }) ?? null;
  const fitView: FlowApi['fitView'] = (o) => flowApi?.fitView(o) ?? Promise.resolve(false);
  const zoomIn: FlowApi['zoomIn'] = (o) => flowApi?.zoomIn(o) ?? Promise.resolve(false);
  const zoomOut: FlowApi['zoomOut'] = (o) => flowApi?.zoomOut(o) ?? Promise.resolve(false);
  const setCenter: FlowApi['setCenter'] = (x, y, o) => flowApi?.setCenter(x, y, o) ?? Promise.resolve(false);
  const currentZoom = () => flowApi?.getViewport().zoom ?? 1;
  let wrapper: HTMLDivElement;
  let showMinimap = $state(true);
  let dragOver = $state(false);
  let pointer: { x: number; y: number } | null = null; // last mouse position over the canvas
  let memoryClipboard: ClipboardData | null = null;
  let dragBefore: ReturnType<typeof flows.begin> | null = null;

  /** Keyboard shortcuts only apply when typing isn't happening somewhere else. */
  function typingIn(target: EventTarget | null): boolean {
    const el = target as HTMLElement | null;
    return !!el?.closest?.('input, textarea, select, [contenteditable="true"], .monaco-editor, [role="dialog"]');
  }

  /** The right-click menu of a flow tab (Rename / Delete…), at the mouse. */
  let tabMenu = $state<{ id: string; x: number; y: number } | null>(null);
  /** The right-click menu of a group's title (Rename / colour / Select / Ungroup), at the mouse. */
  let groupMenu = $state<{ id: string; x: number; y: number } | null>(null);
  let renamingGroup = $state<string | null>(null);
  const GROUP_COLORS = ['', '#3f93cf', '#3fadb5', '#5fb35f', '#e0a526', '#e5604f', '#a377e0'];

  /** The right-click menu of a message wire (Disable / Delete), at the mouse. */
  let edgeMenu = $state<{ id: string; x: number; y: number } | null>(null);

  function deleteEdge(id: string) {
    flows.checkpoint();
    flows.active.edges = flows.active.edges.filter((e) => e.id !== id);
    flows.markStructureChanged();
  }

  /** The tab's name field gets the focus with its text selected: typing replaces the name. */
  function focusSelect(el: HTMLInputElement) {
    el.focus();
    el.select();
  }

  function onkeydown(e: KeyboardEvent) {
    if (e.key === 'Escape' && (tabMenu || edgeMenu || groupMenu)) {
      tabMenu = null;
      edgeMenu = null;
      groupMenu = null;
      return;
    }
    if (e.key === 'F9' && !typingIn(e.target) && flows.selected && flows.active.kind === 'flow') {
      e.preventDefault();
      debug.toggle(flows.selected.id).catch((err) => live.toast(`Breakpoint: ${err instanceof Error ? err.message : err}`, 'error'));
      return;
    }
    if (typingIn(e.target) || !(e.ctrlKey || e.metaKey)) return;
    const k = e.key.toLowerCase();
    if (k === 'z' && !e.shiftKey) {
      e.preventDefault();
      flows.undo();
    } else if ((k === 'z' && e.shiftKey) || k === 'y') {
      e.preventDefault();
      flows.redo();
    } else if (k === 'g' && e.shiftKey) {
      e.preventDefault();
      canvas.groupSelection();
    } else if (k === 'g' && !ui.phone) {
      e.preventDefault();
      if (!flows.groupSelection()) live.toast('Select the nodes to frame first', 'info', 2);
    } else if (k === 'a') {
      e.preventDefault();
      flows.active.nodes = flows.active.nodes.map((n) => ({ ...n, selected: true }));
    }
  }

  function oncopy(e: ClipboardEvent, cut = false) {
    if (typingIn(e.target) || window.getSelection()?.toString()) return;
    const data = flows.copySelection();
    if (!data) return;
    e.preventDefault();
    memoryClipboard = data;
    e.clipboardData?.setData('text/plain', JSON.stringify(data, null, 2));
    if (cut) flows.deleteSelection();
    const n = data.nodes.length;
    live.toast(`${cut ? 'Cut' : 'Copied'} ${n} node${n > 1 ? 's' : ''}`, 'info', 1.6);
  }

  function onpaste(e: ClipboardEvent) {
    if (typingIn(e.target)) return;
    let data: ClipboardData | null = memoryClipboard;
    const text = e.clipboardData?.getData('text/plain');
    if (text) {
      try {
        const parsed = JSON.parse(text);
        if (parsed?.wirefly === 1 && Array.isArray(parsed.nodes)) data = parsed;
      } catch {
        // not ours: ignore
      }
    }
    if (!data) return;
    e.preventDefault();
    // a subflow cannot contain itself: its instances are left out of a paste into it
    const refused = data.nodes.filter((n) => {
      const sf = flows.subflowOfType(n.type);
      return sf && !flows.canPlace(sf.id);
    });
    if (refused.length) {
      const ids = new Set(refused.map((n) => n.id));
      data = { ...data, nodes: data.nodes.filter((n) => !ids.has(n.id)) };
      live.toast('A subflow cannot contain itself: its instance was not pasted', 'warning', 4);
    }
    const at = (pointer && toFlow(pointer)) || undefined;
    flows.paste(data, at);
  }

  canvas.addAtCenter = (type, config) => {
    const sf = flows.subflowOfType(type);
    if (sf && !flows.canPlace(sf.id)) {
      live.toast('A subflow cannot contain itself', 'warning', 3);
      return;
    }
    const r = wrapper.getBoundingClientRect();
    const center = toFlow({ x: r.left + r.width / 2, y: r.top + r.height / 2 });
    if (!center) return;
    flows.addNode(type, nodeCornerAt(center, GRID), config);
    onselect();
  };
  canvas.fitView = () => fitView({ padding: 0.2, maxZoom: 1.2, duration: 400 });
  canvas.autoLayout = () => {
    flows.checkpoint();
    flows.active.nodes = autoLayout(flows.active.nodes, flows.active.edges);
    flows.markStructureChanged();
    setTimeout(() => fitView({ padding: 0.2, maxZoom: 1.2, duration: 500 }), 30);
  };
  canvas.focusNode = (id) => {
    // a node inside a subflow instance runs as "<instance>~<inner>": reveal the instance
    id = id.split('~')[0];
    const tab = flows.tabOf(id);
    if (!tab) return;
    if (tab.kind === 'subflow') flows.openSubflow(tab.id);
    flows.activeId = tab.id;
    flows.selectedId = id;
    tab.nodes = tab.nodes.map((n) => ({ ...n, selected: n.id === id }));
    setTimeout(() => {
      const n = tab.nodes.find((x) => x.id === id);
      if (n) setCenter(n.position.x + 90, n.position.y + 24, { zoom: Math.max(currentZoom(), 1.1), duration: 500 });
    }, 60);
    onselect();
  };

  // `#/editor?node=<id>`: a link to a node opens its tab, selects and centres it, then the address is plain again
  $effect(() => {
    const id = ui.routeNode;
    if (!id) return;
    ui.routeNode = null;
    history.replaceState(null, '', '#/editor');
    if (flows.tabOf(id.split('~')[0])) setTimeout(() => canvas.focusNode(id), 120);
    else live.toast(`No node “${id}” in these flows`, 'warning', 5);
  });

  canvas.groupSelection = () => {
    // service wires cannot cross a subflow's boundary: say which ones grouping cuts
    const picked = new Set(flows.active.nodes.filter((n) => n.selected).map((n) => n.id));
    const cut = flows.active.edges.filter((e) => e.type === 'service' && picked.has(e.source) !== picked.has(e.target)).length;
    const sf = flows.selectionToSubflow();
    if (sf && cut)
      live.toast(
        `Created subflow “${sf.label}” — ${cut} service wire${cut > 1 ? 's' : ''} to a server outside the selection removed: put the server in the subflow, or a shortcut to it`,
        'warning',
        8,
      );
    else if (sf) live.toast(`Created subflow “${sf.label}” — double-click the new node to edit it`, 'success', 4);
    else live.toast('Select the nodes to group first', 'info', 2);
  };

  /** A phone: the tapped node in the middle of what the sheet leaves of the canvas (its top 38 %). */
  function revealAboveSheet(n: Node) {
    const r = wrapper.getBoundingClientRect();
    const zoom = Math.max(currentZoom(), 1);
    const visibleMiddle = (r.top + window.innerHeight * 0.38) / 2;
    const shift = (r.top + r.height / 2 - visibleMiddle) / zoom;
    const w = n.measured?.width ?? 180;
    const h = n.measured?.height ?? 48;
    setCenter(n.position.x + w / 2, n.position.y + h / 2 + shift, { zoom, duration: 300 });
  }

  function ondrop(e: DragEvent) {
    e.preventDefault();
    dragOver = false;
    const type = e.dataTransfer?.getData('application/wirefly');
    if (!type) return;
    const sf = flows.subflowOfType(type);
    if (sf && !flows.canPlace(sf.id)) {
      live.toast(`A subflow cannot contain itself`, 'warning', 3);
      return;
    }
    // the node's center lands under the mouse, whatever the zoom
    const center = toFlow({ x: e.clientX, y: e.clientY });
    if (!center) return;
    const p = nodeCornerAt(center, GRID);
    let config: Record<string, unknown> | undefined;
    try {
      config = JSON.parse(e.dataTransfer?.getData('application/wirefly-config') || 'null') ?? undefined;
    } catch {
      config = undefined;
    }
    flows.addNode(type, p, config);
    onselect();
  }

  function ondragover(e: DragEvent) {
    if (!e.dataTransfer?.types.includes('application/wirefly')) return;
    e.preventDefault();
    e.dataTransfer.dropEffect = 'move';
    dragOver = true;
  }

  function minimapClass(n: Node) {
    return `mm mm-${findType((n.data as BNData).type)?.category ?? 'common'}`;
  }
</script>

<svelte:window {onkeydown} />
<svelte:document oncopy={(e) => oncopy(e)} oncut={(e) => oncopy(e, true)} {onpaste} />

{#if tabMenu}
  {@const menu = tabMenu}
  <div class="menu-catcher" role="presentation" onclick={() => (tabMenu = null)} oncontextmenu={(e) => (e.preventDefault(), (tabMenu = null))}></div>
  <div class="tab-menu" role="menu" style:left="{menu.x}px" style:top="{menu.y}px">
    <button role="menuitem" onclick={() => ((flows.activeId = menu.id), (flows.renamingId = menu.id), (tabMenu = null))}>
      <Pencil size={14} /> Rename
    </button>
    {#if flows.tabs.find((t) => t.id === menu.id)?.owner === 'ai'}
      <button role="menuitem" onclick={() => (flows.keepTab(menu.id), (tabMenu = null))}>
        <UserCheck size={14} /> Keep as my flow
      </button>
    {/if}
    {#if flows.tabs.find((t) => t.id === menu.id)?.disabled}
      <button role="menuitem" onclick={() => (flows.setTabDisabled(menu.id, false), (tabMenu = null))}>
        <Power size={14} /> Enable flow
      </button>
    {:else}
      <button role="menuitem" onclick={() => (flows.setTabDisabled(menu.id, true), (tabMenu = null))}>
        <PowerOff size={14} /> Disable flow
      </button>
    {/if}
    <button role="menuitem" onclick={() => (exportFlow(menu.id), (tabMenu = null))}>
      <FileDown size={14} /> Export…
    </button>
    <button role="menuitem" class="danger" onclick={() => ((flows.deletingId = menu.id), (tabMenu = null))}>
      <Trash2 size={14} /> Delete…
    </button>
  </div>
{/if}
{#if groupMenu}
  {@const menu = groupMenu}
  {@const group = flows.active.groups.find((g) => g.id === menu.id)}
  <div class="menu-catcher" role="presentation" onclick={() => (groupMenu = null)} oncontextmenu={(e) => (e.preventDefault(), (groupMenu = null))}></div>
  <div class="tab-menu" role="menu" style:left="{menu.x}px" style:top="{menu.y}px">
    <button role="menuitem" onclick={() => ((renamingGroup = menu.id), (groupMenu = null))}><Pencil size={14} /> Rename</button>
    <div class="swatches" role="group" aria-label="Colour">
      {#each GROUP_COLORS as c (c)}
        <button
          class="swatch"
          class:on={(group?.color ?? '') === c}
          style:--c={c || 'var(--text-3)'}
          title={c || 'Default colour'}
          aria-label={c || 'Default colour'}
          onclick={() => (flows.editGroup(menu.id, { color: c }), (groupMenu = null))}
        ></button>
      {/each}
    </div>
    <button role="menuitem" onclick={() => (flows.selectGroup(menu.id), (groupMenu = null))}><MousePointer2 size={14} /> Select its nodes</button>
    <button role="menuitem" class="danger" onclick={() => (flows.ungroup(menu.id), (groupMenu = null))}><Ungroup size={14} /> Ungroup</button>
  </div>
{/if}
{#if edgeMenu}
  {@const menu = edgeMenu}
  {@const off = !!flows.active.edges.find((e) => e.id === menu.id)?.data?.disabled}
  <div class="menu-catcher" role="presentation" onclick={() => (edgeMenu = null)} oncontextmenu={(e) => (e.preventDefault(), (edgeMenu = null))}></div>
  <div class="tab-menu" role="menu" style:left="{menu.x}px" style:top="{menu.y}px">
    <button role="menuitem" onclick={() => (flows.setEdgesDisabled([menu.id], !off), (edgeMenu = null))}>
      {#if off}<Power size={14} /> Enable wire{:else}<PowerOff size={14} /> Disable wire{/if}
    </button>
    <button role="menuitem" class="danger" onclick={() => (deleteEdge(menu.id), (edgeMenu = null))}>
      <Trash2 size={14} /> Delete wire
    </button>
  </div>
{/if}
{#if flows.deletingId}
  <DeleteFlowDialog id={flows.deletingId} onclose={() => (flows.deletingId = null)} />
{/if}

<div class="canvas-wrap" class:phone={ui.phone}>
  {#if ui.phone}
    <!-- a phone: the flows in a menu; no new flow, no import (the structure is edited on a wider screen) -->
    <div class="tabs pick">
      <select
        class="input"
        aria-label="Flow"
        value={flows.activeId}
        onchange={(e) => ((flows.activeId = e.currentTarget.value), (flows.selectedId = null), (peek.edgeId = null))}
      >
        {#each flows.tabs as tab (tab.id)}
          <option value={tab.id}>{tab.label} · {tab.nodes.length}{tab.disabled ? ' · disabled' : ''}</option>
        {/each}
        {#each flows.openSubflows as sid (sid)}
          {@const sf = flows.subflow(sid)}
          {#if sf}<option value={sf.id}>Subflow: {sf.label}</option>{/if}
        {/each}
      </select>
    </div>
  {:else}
  <div class="tabs">
    {#each flows.tabs as tab (tab.id)}
      {#if flows.renamingId === tab.id}
        <input
          class="tab rename"
          class:active={tab.id === flows.activeId}
          value={tab.label}
          aria-label="Flow name"
          maxlength="80"
          use:focusSelect
          onkeydown={(e) => {
            e.stopPropagation(); // no canvas shortcut (Delete, Ctrl+Z…) while typing a name
            if (e.key === 'Enter') e.currentTarget.blur();
            if (e.key === 'Escape') flows.renamingId = null;
          }}
          onblur={(e) => {
            if (flows.renamingId === tab.id) flows.renameTab(tab.id, e.currentTarget.value);
            flows.renamingId = null;
          }}
        />
      {:else}
        <button
          class="tab"
          class:active={tab.id === flows.activeId}
          class:off={tab.disabled}
          title={tab.disabled ? 'Disabled: none of its nodes run · double-click to rename' : 'Double-click to rename'}
          onclick={() => ((flows.activeId = tab.id), (peek.edgeId = null))}
          ondblclick={() => ((flows.activeId = tab.id), (flows.renamingId = tab.id))}
          oncontextmenu={(e) => {
            e.preventDefault();
            tabMenu = { id: tab.id, x: e.clientX, y: e.clientY };
          }}
        >
          {tab.label}
          {#if tab.owner === 'ai'}<span class="ai" title="Made by an AI client: it may change this tab. Right-click → Keep as my flow to take it back.">AI</span>{/if}
          <span class="n">{tab.nodes.length}</span>
        </button>
      {/if}
    {/each}
    <button class="tab add" onclick={() => flows.addTab()} aria-label="Add flow" title="New flow"><Plus size={14} /></button>
    <button class="tab add" onclick={() => (ui.importOpen = true)} aria-label="Import flows" title="Import flows (Wirefly or Node-RED)">
      <FileUp size={14} />
    </button>
    {#each flows.openSubflows as sid (sid)}
      {@const sf = flows.subflow(sid)}
      {#if sf}
        <div
          class="tab subflow"
          class:active={sf.id === flows.activeId}
          role="button"
          tabindex="0"
          title="Subflow — edits apply to every instance"
          onclick={() => ((flows.activeId = sf.id), (flows.selectedId = null), (peek.edgeId = null))}
          onkeydown={(e) => e.key === 'Enter' && (flows.activeId = sf.id)}
        >
          <sf.iconComponent size={13} />
          {sf.label}
          <button class="close" aria-label="Close subflow" onclick={(e) => (e.stopPropagation(), flows.closeSubflow(sf.id))}>
            <X size={12} />
          </button>
        </div>
      {/if}
    {/each}
  </div>
  {/if}

  <div
    class="canvas"
    class:drag-over={dragOver}
    bind:this={wrapper}
    {ondrop}
    {ondragover}
    ondragleave={() => (dragOver = false)}
    onpointermove={(e) => (pointer = { x: e.clientX, y: e.clientY })}
    onpointerleave={() => (pointer = null)}
    role="application"
  >
    {#key flows.activeId}
      <SvelteFlow
        bind:nodes={flows.active.nodes}
        bind:edges={flows.active.edges}
        {nodeTypes}
        {edgeTypes}
        colorMode={ui.theme}
        defaultEdgeOptions={{ type: 'pulse' }}
        fitView
        fitViewOptions={{ padding: 0.25, maxZoom: 1 }}
        initialViewport={{ x: 80, y: 80, zoom: 1 }}
        snapGrid={[GRID, GRID]}
        minZoom={0.2}
        maxZoom={2.5}
        deleteKey={ui.phone ? null : ['Backspace', 'Delete']}
        nodesDraggable={!ui.phone}
        nodesConnectable={!ui.phone}
        edgesFocusable={!ui.phone}
        onpaneclick={() => onpaneclick?.()}
        multiSelectionKey={['Shift', 'Control', 'Meta']}
        proOptions={{ hideAttribution: true }}
        {isValidConnection}
        onconnectstart={(_event, params) => {
          envDrag.active = params.handleId === SERVICE_OUT && provided(params.nodeId ?? '') === ENV_SLOT;
        }}
        onconnectend={() => (envDrag.active = false)}
        onbeforeconnect={(connection) => {
          flows.checkpoint();
          const wire = wireFor(connection);
          if (wire.type === 'service' && slotOf(connection.targetHandle) !== ENV_SLOT) {
            // one server per service port: a new wire replaces the old one (a node may take several Env nodes)
            flows.active.edges = flows.active.edges.filter(
              (e) => !(e.target === connection.target && e.targetHandle === connection.targetHandle),
            );
          }
          return wire;
        }}
        onbeforedelete={async () => {
          flows.checkpoint();
          return true;
        }}
        onnodedragstart={() => (dragBefore = flows.begin())}
        onconnect={() => flows.markStructureChanged()}
        onedgecontextmenu={({ edge, event }) => {
          if (ui.phone || edge.type !== 'pulse') return;
          event.preventDefault();
          edgeMenu = { id: edge.id, x: Math.min(event.clientX, window.innerWidth - 200), y: Math.min(event.clientY, window.innerHeight - 100) };
        }}
        ondelete={() => flows.markStructureChanged()}
        onnodedragstop={({ nodes }) => {
          flows.regroup(nodes.map((n) => n.id)); // before the commit: the same undo step
          const moved = dragBefore ? flows.commit(dragBefore) : true;
          dragBefore = null;
          if (moved) nodes.forEach((n) => flows.changed.add(n.id));
        }}
        onselectionchange={({ nodes }) => {
          if (!selectionChanged(nodes)) return; // the same selection, sent again because the nodes changed
          flows.selectedId = nodes[0]?.id ?? null;
          if (nodes.length) onselect();
          if (ui.phone && nodes.length === 1) revealAboveSheet(nodes[0]);
        }}
      >
        <CanvasApi register={registerFlow} unregister={unregisterFlow} />
        <GroupFrames bind:renaming={renamingGroup} onmenu={(id, x, y) => (groupMenu = { id, x: Math.min(x, window.innerWidth - 240), y: Math.min(y, window.innerHeight - 200) })} />
        <LinkLines />
        <Background variant={BackgroundVariant.Dots} gap={22} size={1.6} />
        {#if showMinimap && !ui.phone}
          <MiniMap
            nodeClass={minimapClass}
            nodeBorderRadius={6}
            pannable
            zoomable
            position="bottom-right"
            width={180}
            height={110}
          />
        {/if}
        <Panel position="top-right"><ProfilePanel /></Panel>
        <Panel position="bottom-left">
          <div class="toolbar">
            <button onclick={() => zoomIn({ duration: 200 })} title="Zoom in"><ZoomIn size={15} /></button>
            <button onclick={() => zoomOut({ duration: 200 })} title="Zoom out"><ZoomOut size={15} /></button>
            <button onclick={() => canvas.fitView()} title="Fit view"><Maximize size={15} /></button>
            {#if !ui.phone}
            <span class="sep"></span>
            <button onclick={() => canvas.autoLayout()} title="Auto-arrange"><Wand2 size={15} /></button>
            <button onclick={() => canvas.groupSelection()} title="Group selection into a subflow (Ctrl+Shift+G)"><Boxes size={15} /></button>
            <span class="sep"></span>
            <button onclick={() => flows.undo()} disabled={!flows.canUndo} title="Undo (Ctrl+Z)"><Undo2 size={15} /></button>
            <button onclick={() => flows.redo()} disabled={!flows.canRedo} title="Redo (Ctrl+Shift+Z)"><Redo2 size={15} /></button>
            <button class:on={showMinimap} onclick={() => (showMinimap = !showMinimap)} title="Minimap">
              <MapIcon size={15} />
            </button>
            <button class:on={profiler.shown} onclick={() => profiler.toggle().catch((e) => live.toast(String(e?.message ?? e), 'error'))} title="Profiling: the time each node takes" aria-label="Profiling">
              <Gauge size={15} />
            </button>
            {/if}
          </div>
        </Panel>
      </SvelteFlow>
    {/key}

    <EdgePeek />

    {#if flows.active.kind === 'flow' && flows.active.disabled}
      <div class="off-banner">
        <PowerOff size={13} /> This flow is disabled: none of its nodes run
        <button onclick={() => flows.setTabDisabled(flows.activeId, false)}>Enable</button>
      </div>
    {/if}
    {#if flows.active.kind === 'subflow'}
      <div class="subflow-banner">
        <Boxes size={13} /> Editing subflow <b>{flows.active.label}</b> — changes apply to all its instances
      </div>
    {/if}

    {#if flows.active.nodes.length === 0}
      <div class="empty">
        <p class="title">This flow is empty</p>
        {#if ui.phone}
          <p>Add nodes on a wider screen.</p>
        {:else}
          <p>Drag a node from the palette, or press <span class="kbd">Ctrl K</span> to add one.</p>
        {/if}
      </div>
    {/if}
    <HeldBar />
  </div>
</div>

<style>
  .canvas-wrap {
    display: flex;
    flex-direction: column;
    min-width: 0;
    min-height: 0;
    background: var(--bg-canvas);
  }
  .tabs {
    display: flex;
    align-items: flex-end;
    gap: 2px;
    height: 40px;
    padding: 0 var(--space-3);
    border-bottom: 1px solid var(--border);
    background: var(--surface);
    overflow-x: auto;
  }
  .tabs.pick {
    align-items: center;
    padding: 0 var(--space-2);
  }
  .tabs.pick select {
    width: 100%;
    height: 32px;
  }
  .phone :global(.svelte-flow__panel.bottom) {
    margin-bottom: calc(15px + env(safe-area-inset-bottom));
  }
  .phone .toolbar button {
    width: 40px;
    height: 40px;
  }
  .tab {
    position: relative;
    display: flex;
    align-items: center;
    gap: 8px;
    height: 32px;
    padding: 0 var(--space-3);
    border: 0;
    border-radius: 8px 8px 0 0;
    background: none;
    color: var(--text-2);
    font-size: var(--text-sm);
    font-weight: 500;
    white-space: nowrap;
  }
  .tab:hover {
    color: var(--text);
    background: var(--surface-hover);
  }
  .menu-catcher {
    position: fixed;
    inset: 0;
    z-index: 40;
  }
  .tab-menu {
    position: fixed;
    z-index: 41;
    min-width: 150px;
    padding: 4px;
    border: 1px solid var(--border);
    border-radius: 8px;
    background: var(--surface);
    box-shadow: var(--shadow-lg);
  }
  .tab-menu button {
    display: flex;
    align-items: center;
    gap: 8px;
    width: 100%;
    padding: 6px 10px;
    border: 0;
    border-radius: 6px;
    background: none;
    color: var(--text);
    font-size: var(--text-sm);
    text-align: left;
  }
  .tab-menu button:hover {
    background: var(--surface-hover);
  }
  .tab-menu button.danger {
    color: var(--danger);
  }
  .swatches {
    display: flex;
    gap: 6px;
    padding: 6px 10px;
  }
  .tab-menu .swatch {
    width: 18px;
    height: 18px;
    padding: 0;
    border: 2px solid transparent;
    border-radius: 50%;
    background: var(--c);
    cursor: pointer;
  }
  .tab-menu .swatch:hover {
    background: var(--c);
    transform: scale(1.15);
  }
  .tab-menu .swatch.on {
    border-color: var(--surface);
    outline: 2px solid var(--c);
  }
  .tab.rename {
    width: 16ch;
    color: var(--text);
    background: var(--surface);
    outline: 2px solid var(--accent);
    outline-offset: -2px;
    font: inherit;
    font-size: var(--text-sm);
    font-weight: 500;
  }
  .tab.active {
    color: var(--text);
  }
  .tab.off {
    text-decoration: line-through;
    opacity: 0.6;
  }
  .off-banner {
    position: absolute;
    top: 10px;
    left: 50%;
    transform: translateX(-50%);
    z-index: 5;
    display: flex;
    align-items: center;
    gap: 8px;
    padding: 4px 4px 4px 12px;
    border: 1px dashed var(--border-strong);
    border-radius: 999px;
    background: var(--surface);
    color: var(--text-2);
    font-size: var(--text-xs);
    white-space: nowrap;
  }
  .off-banner button {
    padding: 3px 10px;
    border: 0;
    border-radius: 999px;
    background: var(--accent);
    color: var(--accent-contrast);
    font-size: var(--text-xs);
    font-weight: 600;
  }
  .tab.active::after {
    content: '';
    position: absolute;
    left: 10px;
    right: 10px;
    bottom: -1px;
    height: 2px;
    border-radius: 2px;
    background: var(--accent);
  }
  .tab .n {
    padding: 0 6px;
    border-radius: 999px;
    background: var(--surface-3);
    color: var(--text-3);
    font-size: 10.5px;
  }
  .tab .ai {
    padding: 0 5px;
    border-radius: 4px;
    background: var(--accent-soft);
    color: var(--accent);
    font-size: 9.5px;
    font-weight: 700;
    letter-spacing: 0.04em;
  }
  .tab.subflow {
    cursor: pointer;
    color: color-mix(in srgb, var(--cat-subflows) 70%, var(--text-2));
  }
  .tab.subflow.active::after {
    background: var(--cat-subflows);
  }
  .tab.subflow :global(svg) {
    color: var(--cat-subflows);
  }
  .tab .close {
    display: grid;
    place-items: center;
    width: 18px;
    height: 18px;
    margin-right: -6px;
    padding: 0;
    border: 0;
    border-radius: 5px;
    background: none;
    color: var(--text-3);
  }
  .tab .close:hover {
    background: var(--surface-3);
    color: var(--text);
  }
  .subflow-banner {
    position: absolute;
    top: 10px;
    left: 50%;
    transform: translateX(-50%);
    display: flex;
    align-items: center;
    gap: 6px;
    padding: 5px 12px;
    border: 1px solid color-mix(in srgb, var(--cat-subflows) 35%, var(--border));
    border-radius: 999px;
    background: color-mix(in srgb, var(--cat-subflows) 10%, var(--surface));
    color: var(--text-2);
    font-size: var(--text-xs);
    pointer-events: none;
    z-index: 5;
  }
  .subflow-banner :global(svg) {
    color: var(--cat-subflows);
  }
  .tab.add {
    width: 32px;
    justify-content: center;
    padding: 0;
  }

  .canvas {
    position: relative;
    flex: 1;
    min-height: 0;
  }
  .canvas.drag-over {
    outline: 2px dashed var(--accent);
    outline-offset: -8px;
  }

  .toolbar {
    display: flex;
    align-items: center;
    gap: 2px;
    padding: 4px;
    border: 1px solid var(--border);
    border-radius: var(--radius-md);
    background: var(--surface);
    box-shadow: var(--shadow-md);
  }
  .toolbar button {
    display: grid;
    place-items: center;
    width: 30px;
    height: 30px;
    border: 0;
    border-radius: 7px;
    background: none;
    color: var(--text-2);
  }
  .toolbar button:hover {
    background: var(--surface-hover);
    color: var(--text);
  }
  .toolbar button:disabled {
    opacity: 0.35;
    cursor: default;
    background: none;
  }
  .toolbar button.on {
    color: var(--accent);
  }
  .sep {
    width: 1px;
    height: 18px;
    margin: 0 3px;
    background: var(--border);
  }

  .empty {
    position: absolute;
    inset: 0;
    display: grid;
    place-content: center;
    text-align: center;
    color: var(--text-3);
    pointer-events: none;
  }
  .empty p {
    margin: 4px;
  }
  .empty .title {
    color: var(--text-2);
    font-weight: 600;
    font-size: var(--text-lg);
  }

  /* Svelte Flow theming */
  .canvas :global(.svelte-flow) {
    --xy-background-color: var(--bg-canvas);
    --xy-background-pattern-color: var(--grid-dot);
    --xy-selection-background-color: var(--accent-soft);
    --xy-selection-border: 1px solid var(--accent);
    --xy-connectionline-stroke: var(--accent);
    --xy-connectionline-stroke-width: 2;
    --xy-minimap-background-color: var(--surface);
    --xy-minimap-mask-background-color: color-mix(in srgb, var(--bg) 70%, transparent);
    --xy-edge-label-background-color: transparent;
    background: var(--bg-canvas);
  }
  .canvas :global(.svelte-flow__minimap) {
    border: 1px solid var(--border);
    border-radius: var(--radius-md);
    overflow: hidden;
    box-shadow: var(--shadow-md);
  }
  .canvas :global(.mm) {
    fill: var(--cat-common);
  }
  .canvas :global(.mm-function) {
    fill: var(--cat-function);
  }
  .canvas :global(.mm-logic) {
    fill: var(--cat-logic);
  }
  .canvas :global(.mm-network) {
    fill: var(--cat-network);
  }
  .canvas :global(.mm-dashboard) {
    fill: var(--cat-dashboard);
  }
  .canvas :global(.mm-storage) {
    fill: var(--cat-storage);
  }
  .canvas :global(.mm-subflows) {
    fill: var(--cat-subflows);
  }
  .canvas :global(.svelte-flow__node) {
    border: 0;
    background: none;
    padding: 0;
    box-shadow: none;
  }
  .canvas :global(.svelte-flow__edge-label) {
    background: none;
    padding: 0;
    z-index: 20;
  }
</style>
