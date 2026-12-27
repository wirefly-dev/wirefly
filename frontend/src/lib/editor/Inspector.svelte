<script lang="ts">
  import { debug } from '../stores/debugger.svelte';
  import { MousePointer2, LayoutDashboard, Copy, Trash2, ScrollText, BookOpen, Boxes, Pencil, Play, Plus, Power, PowerOff, CirclePause, Disc } from '@lucide/svelte';
  import { recordings } from '../stores/recordings.svelte';
  import { live } from '../stores/live.svelte';
  import { consoleFilter } from '../stores/console.svelte';
  import { flows, canDisable } from '../stores/flows.svelte';
  import { ui } from '../stores/ui.svelte';
  import { outputCount, typeOf } from '../catalog.svelte';
  import AddAfter from './AddAfter.svelte';
  import SchemaForm from './SchemaForm.svelte';
  import SubflowPanel from './SubflowPanel.svelte';
  import { inlineMd } from './inlinemd';

  const node = $derived(flows.selected);
  const t = $derived(node ? typeOf(node.data.type) : null);
  const sub = $derived(node ? flows.subflowOfType(node.data.type) : undefined);
  /** the node whose "Add after" list is open (a phone) */
  let addingFrom = $state<string | null>(null);
  const selectedCount = $derived(flows.active?.nodes.filter((n) => n.selected).length ?? 0);

  async function record(id: string) {
    try {
      await recordings.start([id]);
      ui.sideTab = 'recordings';
    } catch (e) {
      live.toast(e instanceof Error ? e.message : String(e), 'error');
    }
  }

  function remove() {
    if (!node) return;
    const id = node.id;
    flows.checkpoint();
    flows.active.nodes = flows.active.nodes.filter((n) => n.id !== id);
    flows.active.edges = flows.active.edges.filter((e) => e.source !== id && e.target !== id);
    flows.selectedId = null;
    flows.markStructureChanged();
  }

  function duplicate() {
    if (!node) return;
    flows.addNode(node.data.type, { x: node.position.x + 30, y: node.position.y + 70 }, structuredClone($state.snapshot(node.data.config)));
  }
</script>

{#if node && t}
  <header class="head" style="--cat: var(--cat-{t.category}, var(--cat-pack))">
    <div class="icon"><t.icon size={20} strokeWidth={1.9} /></div>
    <div class="meta">
      <div class="title">{node.data.config.name || t.label}</div>
      <div class="sub">
        <span class="kind">{t.label}</span>
        <span class="id mono" title="Node id">{node.id}</span>
      </div>
    </div>
  </header>
  <div class="toolbar">
    <button class="tool" title="Help" onclick={() => ui.showHelp(node.data.type)}><BookOpen size={14} /> Help</button>
    <button class="tool" title="Show this node's messages" onclick={() => consoleFilter.only(node.id)}>
      <ScrollText size={14} /> Messages
    </button>
    {#if node.data.type === 'inject' && !node.data.disabled}
      <button class="tool" title="Inject now" onclick={() => live.inject(node.id)}><Play size={14} /> Inject now</button>
    {/if}
    {#if !node.data.disabled && flows.active.kind === 'flow' && !ui.phone}
      <button
        class="tool"
        class:on={debug.breakpoints.has(node.id)}
        title={debug.breakpoints.has(node.id) ? 'Remove the breakpoint (F9)' : 'Breakpoint: hold the messages arriving here, to look at them and step (F9)'}
        onclick={() => debug.toggle(node.id).catch((e) => live.toast(`Breakpoint: ${e instanceof Error ? e.message : e}`, 'error'))}
      >
        <CirclePause size={14} /> {debug.breakpoints.has(node.id) ? 'Breakpoint on' : 'Breakpoint'}
      </button>
    {/if}
    {#if !node.data.disabled && flows.active.kind === 'flow' && t.inputs && !recordings.current}
      <button class="tool" title="Keep the messages that reach this node, to replay them after a change" onclick={() => record(node.id)}>
        <Disc size={14} /> Record
      </button>
    {/if}
    {#if canDisable(node.data.type)}
      {#if node.data.disabled}
        <button class="tool on" title="Enable: started at the next deploy" onclick={() => flows.setDisabled([node.id], false)}>
          <Power size={14} /> Enable
        </button>
      {:else}
        <button class="tool" title="Disable: kept, not started; a message sent to it stops there" onclick={() => flows.setDisabled([node.id], true)}>
          <PowerOff size={14} /> Disable
        </button>
      {/if}
    {/if}
    <!-- a phone adjusts the settings, and can add a node after this one; the rest is for a wider screen -->
    {#if ui.phone && outputCount(t, node.data.config) > 0 && addingFrom !== node.id}
      <button class="tool" title="Add a node after this one" onclick={() => (addingFrom = node.id)}><Plus size={14} /> Add after</button>
    {/if}
    {#if !ui.phone}
      <button class="tool" title="Duplicate" onclick={duplicate}><Copy size={14} /> Duplicate</button>
      <button class="tool danger" title="Delete" aria-label="Delete" onclick={remove}><Trash2 size={14} /></button>
    {/if}
  </div>
  {#if ui.phone && addingFrom === node.id}
    <AddAfter from={node.id} onclose={() => (addingFrom = null)} />
  {/if}
  {#if node.data.disabled}
    <p class="off-note">
      <PowerOff size={14} /> Disabled: kept in the flow, not started. A message sent to it stops here.
    </p>
  {/if}
  {#if t.description}
    <!-- eslint-disable-next-line svelte/no-at-html-tags -- inlineMd escapes the text first -->
    <p class="desc">{@html inlineMd(t.description)}</p>
  {/if}

  {#if t.widget}
    <button class="widget-link" onclick={() => ui.setView('dashboard')}>
      <LayoutDashboard size={15} />
      <span>Shown on dashboard page <b>{node.data.config.group ?? 'Living room'}</b></span>
      <span class="go">Open →</span>
    </button>
  {/if}

  {#if sub}
    <button class="widget-link sub" onclick={() => flows.openSubflow(sub.id)}>
      <Pencil size={15} />
      <span>Instance of subflow <b>{sub.label}</b></span>
      <span class="go">Edit →</span>
    </button>
  {/if}

  {#if selectedCount > 1 && !ui.phone}
    <button class="widget-link sub" onclick={() => flows.selectionToSubflow()}>
      <Boxes size={15} />
      <span>{selectedCount} nodes selected</span>
      <span class="go">Group into subflow</span>
    </button>
  {/if}

  {#key node.id}
    <SchemaForm
      nodeId={node.id}
      schema={t.config}
      values={node.data.config}
      serverErrors={flows.configErrors[node.id]}
      onchange={(k, v) => {
        flows.updateConfig(node.id, k, v);
        flows.validateSelected();
      }}
    />
  {/key}
{:else if flows.active?.kind === 'subflow'}
  <SubflowPanel sf={flows.active} />
{:else}
  <div class="none">
    <MousePointer2 size={28} strokeWidth={1.5} />
    <p class="t">No node selected</p>
    <p>{ui.phone ? 'Tap a node' : 'Select a node on the canvas'} to edit its configuration.</p>
  </div>
{/if}

<style>
  .head {
    display: flex;
    align-items: center;
    gap: var(--space-3);
  }
  .icon {
    flex: none;
    display: grid;
    place-items: center;
    width: 42px;
    height: 42px;
    border-radius: 12px;
    color: var(--cat);
    background: linear-gradient(
      150deg,
      color-mix(in srgb, var(--cat) 22%, transparent),
      color-mix(in srgb, var(--cat) 8%, transparent)
    );
    box-shadow: inset 0 0 0 1px color-mix(in srgb, var(--cat) 22%, transparent);
  }
  .meta {
    flex: 1;
    min-width: 0;
  }
  .title {
    font-weight: 650;
    font-size: var(--text-lg);
    letter-spacing: -0.01em;
    line-height: 1.25;
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }
  .sub {
    display: flex;
    align-items: center;
    gap: 6px;
    margin-top: 3px;
    min-width: 0;
  }
  .kind {
    flex: none;
    padding: 1px 7px;
    border-radius: 999px;
    background: color-mix(in srgb, var(--cat) 12%, transparent);
    color: color-mix(in srgb, var(--cat) 75%, var(--text));
    font-size: 10.5px;
    font-weight: 600;
  }
  .id {
    min-width: 0;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
    color: var(--text-3);
    font-size: 10.5px;
    user-select: all;
  }
  .toolbar {
    display: flex;
    flex-wrap: wrap;
    gap: 4px;
    margin-top: var(--space-3);
  }
  .tool {
    display: inline-flex;
    align-items: center;
    gap: 5px;
    height: 28px;
    padding: 0 10px;
    border: 1px solid var(--border);
    border-radius: 8px;
    background: var(--surface);
    color: var(--text-2);
    font-size: var(--text-xs);
    font-weight: 550;
    transition:
      background var(--dur-fast) var(--ease),
      color var(--dur-fast) var(--ease),
      border-color var(--dur-fast) var(--ease);
  }
  .tool:hover {
    background: var(--surface-hover);
    color: var(--text);
    border-color: var(--border-strong);
  }
  .tool.danger {
    margin-left: auto;
    width: 28px;
    padding: 0;
    justify-content: center;
  }
  .tool.danger:hover {
    color: var(--danger);
    border-color: color-mix(in srgb, var(--danger) 40%, var(--border));
    background: color-mix(in srgb, var(--danger) 8%, transparent);
  }
  .desc {
    margin: var(--space-4) 0 var(--space-4);
    padding-bottom: var(--space-4);
    border-bottom: 1px solid var(--border);
    color: var(--text-2);
    font-size: var(--text-sm);
    line-height: 1.55;
  }
  .desc :global(code) {
    padding: 1px 5px;
    border-radius: 5px;
    background: var(--surface-3);
    color: var(--text);
    font-family: var(--font-mono);
    font-size: 0.92em;
  }
  .widget-link {
    display: flex;
    align-items: center;
    gap: var(--space-2);
    width: 100%;
    margin-bottom: var(--space-4);
    padding: 10px 12px;
    border: 1px solid color-mix(in srgb, var(--accent) 30%, var(--border));
    border-radius: var(--radius-md);
    background: var(--accent-soft);
    color: var(--text);
    font-size: var(--text-sm);
    text-align: left;
  }
  .widget-link :global(svg) {
    color: var(--accent);
  }
  .widget-link.sub {
    border-color: color-mix(in srgb, var(--cat-subflows) 35%, var(--border));
    background: color-mix(in srgb, var(--cat-subflows) 8%, transparent);
  }
  .widget-link.sub :global(svg),
  .sub .go {
    color: var(--cat-subflows);
  }
  .go {
    margin-left: auto;
    color: var(--accent);
    font-weight: 600;
  }
  .none {
    display: flex;
    flex-direction: column;
    align-items: center;
    padding: 60px var(--space-4);
    text-align: center;
    color: var(--text-3);
    font-size: var(--text-sm);
  }
  .none p {
    margin: 4px 0;
  }
  .none .t {
    margin-top: var(--space-3);
    color: var(--text-2);
    font-weight: 600;
    font-size: var(--text-md);
  }
  .tool.on {
    border-color: var(--accent);
    color: var(--accent);
  }
  .off-note {
    display: flex;
    align-items: center;
    gap: 8px;
    margin: var(--space-3) 0 0;
    padding: 8px 10px;
    border: 1px dashed var(--border-strong);
    border-radius: var(--radius-sm);
    color: var(--text-2);
    font-size: var(--text-sm);
  }
</style>
