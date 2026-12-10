<script lang="ts">
  import { tick } from 'svelte';
  import { fly } from 'svelte/transition';
  import { Trash2, Pause, Play, Search, Crosshair, ChevronDown, X, Bug, Filter, Check, ArrowUpToLine, ArrowDownToLine } from '@lucide/svelte';
  import { live, type DebugEntry } from '../stores/live.svelte';
  import { flows } from '../stores/flows.svelte';
  import { consoleFilter as f } from '../stores/console.svelte';
  import { typeOf } from '../catalog.svelte';
  import { canvas } from './canvas';
  import JsonTree from './JsonTree.svelte';

  let paused = $state(false);
  let frozen = $state<DebugEntry[]>([]);
  let expanded = $state<Record<number, boolean>>({});
  let pickerOpen = $state(false);
  let pickerQuery = $state('');
  let list: HTMLDivElement | undefined = $state();

  const source = $derived(paused ? frozen : live.debug);
  const entries = $derived(f.ordered(source.filter((d) => f.matches(d, flows.activeId))));

  function togglePause() {
    paused = !paused;
    if (paused) frozen = live.debug;
  }

  // stick to the newest end when new messages arrive (unless the user scrolled away from it)
  $effect(() => {
    entries.length;
    if (!list) return;
    if (f.newestFirst) {
      if (list.scrollTop < 80) queueMicrotask(() => list && (list.scrollTop = 0));
      return;
    }
    const nearBottom = list.scrollHeight - list.scrollTop - list.clientHeight < 80;
    if (nearBottom) queueMicrotask(() => list && (list.scrollTop = list.scrollHeight));
  });

  // switching the order shows the newest message
  async function toggleOrder() {
    f.newestFirst = !f.newestFirst;
    await tick();
    if (list) list.scrollTop = f.newestFirst ? 0 : list.scrollHeight;
  }

  const time = (d: Date) =>
    d.toLocaleTimeString('en-GB', { hour12: false }) + '.' + String(d.getMilliseconds()).padStart(3, '0');

  function preview(v: unknown): string {
    if (v === undefined) return 'undefined';
    const s = typeof v === 'string' ? JSON.stringify(v) : JSON.stringify(v);
    return s.length > 90 ? s.slice(0, 90) + '…' : s;
  }

  // node picker: every wired node, grouped by flow
  const pickerGroups = $derived(
    flows.tabs
      .map((t) => ({
        tab: t,
        nodes: t.nodes.filter(
          (n) =>
            n.data.type !== 'comment' &&
            (!pickerQuery || String(n.data.config.name || n.data.type).toLowerCase().includes(pickerQuery.toLowerCase())),
        ),
      }))
      .filter((g) => g.nodes.length),
  );

  function toggleNode(id: string) {
    if (f.nodes.has(id)) f.nodes.delete(id);
    else f.nodes.add(id);
  }

  const nodeLabel = (id: string) => {
    const n = flows.findNode(id);
    return n ? String(n.data.config.name || typeOf(n.data.type).label) : id;
  };
</script>

<svelte:window onclick={() => (pickerOpen = false)} />

<div class="console">
  <div class="bar">
    <div class="search">
      <Search size={13} />
      <input placeholder="Search name, topic or payload" bind:value={f.text} />
      {#if f.text}<button class="x" onclick={() => (f.text = '')} aria-label="Clear search"><X size={12} /></button>{/if}
    </div>
    <button class="icon-btn" class:on={f.currentFlowOnly} title="Current flow only" onclick={() => (f.currentFlowOnly = !f.currentFlowOnly)}>
      <Crosshair size={15} />
    </button>
    <button
      class="icon-btn"
      title={f.newestFirst ? 'Newest on top: show it at the bottom' : 'Newest at the bottom: show it on top'}
      aria-label={f.newestFirst ? 'Newest messages on top' : 'Newest messages at the bottom'}
      onclick={toggleOrder}
    >
      {#if f.newestFirst}<ArrowUpToLine size={15} />{:else}<ArrowDownToLine size={15} />{/if}
    </button>
    <button class="icon-btn" class:on={paused} title={paused ? 'Resume' : 'Pause'} onclick={togglePause}>
      {#if paused}<Play size={15} />{:else}<Pause size={15} />{/if}
    </button>
    <button class="icon-btn" title="Clear console" onclick={() => ((frozen = []), live.clearDebug())}><Trash2 size={15} /></button>
  </div>

  <div class="bar second">
    <div class="seg">
      <button class:active={f.source === 'all'} onclick={() => (f.source = 'all')}>All outputs</button>
      <button class:active={f.source === 'debug'} onclick={() => (f.source = 'debug')}><Bug size={12} /> Debug nodes</button>
    </div>

    <div class="picker-wrap">
      <button
        class="picker-btn"
        class:on={f.nodes.size > 0}
        onclick={(e) => {
          e.stopPropagation();
          pickerOpen = !pickerOpen;
        }}
      >
        <Filter size={12} />
        {f.nodes.size === 0 ? 'All nodes' : `${f.nodes.size} node${f.nodes.size > 1 ? 's' : ''}`}
        <ChevronDown size={12} />
      </button>
      {#if pickerOpen}
        <!-- svelte-ignore a11y_click_events_have_key_events, a11y_no_static_element_interactions -->
        <div class="picker" transition:fly={{ y: -4, duration: 120 }} onclick={(e) => e.stopPropagation()}>
          <input class="input" placeholder="Find a node" bind:value={pickerQuery} />
          <div class="picker-list">
            {#each pickerGroups as g (g.tab.id)}
              <div class="label grp">{g.tab.label}</div>
              {#each g.nodes as n (n.id)}
                {@const t = typeOf(n.data.type)}
                <button class="opt" onclick={() => toggleNode(n.id)}>
                  <span class="check" class:on={f.nodes.has(n.id)}>{#if f.nodes.has(n.id)}<Check size={11} strokeWidth={3} />{/if}</span>
                  <span class="dot" style="background: var(--cat-{t.category}, var(--cat-pack))"></span>
                  <span class="nm">{n.data.config.name || t.label}</span>
                  <span class="ty">{t.label}</span>
                </button>
              {/each}
            {/each}
          </div>
          <div class="picker-foot">
            <button onclick={() => f.nodes.clear()}>Show all</button>
            <button onclick={() => (pickerOpen = false)}>Done</button>
          </div>
        </div>
      {/if}
    </div>

    <span class="count">{entries.length}<span>/{source.length}</span></span>
  </div>

  {#if f.nodes.size || f.active}
    <div class="chips">
      {#each [...f.nodes] as id (id)}
        <span class="chip">{nodeLabel(id)}<button onclick={() => f.nodes.delete(id)} aria-label="Remove filter"><X size={11} /></button></span>
      {/each}
      {#if f.active}<button class="reset" onclick={() => f.reset()}>Reset filters</button>{/if}
    </div>
  {/if}

  <div class="list" bind:this={list}>
    {#each entries as d (d.id)}
      {@const t = typeOf(d.nodeType)}
      <article class="row" class:debug={d.kind === 'debug'} class:error={d.kind === 'error'} class:open={expanded[d.id]} style="--cat: var(--cat-{t?.category ?? 'common'}, var(--cat-pack))">
        <button class="line" onclick={() => (expanded[d.id] = !expanded[d.id])}>
          <span class="ic">{#if t}<t.icon size={12} />{/if}</span>
          <span class="name">{d.nodeName}</span>
          {#if d.output > 0 || (t && t.outputs > 1)}<span class="port">out {d.output + 1}</span>{/if}
          {#if d.kind === 'debug'}<span class="tag"><Bug size={10} /></span>{/if}
          <span class="time mono">{time(d.time)}</span>
        </button>
        <div class="payload mono">
          {#if d.topic}<span class="topic">{d.topic}</span>{/if}
          <span class="pv">{d.kind === 'error' ? (d.value.error as { message: string })?.message : preview(d.value.payload)}</span>
        </div>
        <div class="row-tools">
          <button title="Only this node" onclick={() => f.only(d.nodeId)}><Filter size={12} /></button>
          <button title="Reveal in flow" onclick={() => canvas.focusNode(d.nodeId)}><Crosshair size={12} /></button>
        </div>
        {#if expanded[d.id]}
          <div class="tree"><JsonTree value={d.value} /></div>
        {/if}
      </article>
    {:else}
      <div class="empty">
        {#if source.length}No message matches the current filters.{:else}Messages from your flows appear here.{/if}
      </div>
    {/each}
  </div>
  {#if paused}<div class="paused">Paused · {Math.max(0, (live.debug.at(-1)?.id ?? 0) - (frozen.at(-1)?.id ?? 0))} new</div>{/if}
</div>

<style>
  .console {
    position: relative;
    display: flex;
    flex-direction: column;
    height: 100%;
    min-height: 0;
  }
  .bar {
    display: flex;
    align-items: center;
    gap: 2px;
    padding: var(--space-2) var(--space-3) 0;
  }
  .bar.second {
    gap: var(--space-2);
    padding-bottom: var(--space-2);
    border-bottom: 1px solid var(--border);
  }
  .search {
    flex: 1;
    display: flex;
    align-items: center;
    gap: 6px;
    height: 30px;
    padding: 0 8px;
    margin-right: 4px;
    border: 1px solid transparent;
    border-radius: var(--radius-sm);
    background: var(--surface-2);
    color: var(--text-3);
  }
  .search:focus-within {
    border-color: var(--accent);
  }
  .search input {
    flex: 1;
    min-width: 0;
    border: 0;
    outline: 0;
    background: none;
    font-size: var(--text-sm);
  }
  .x {
    display: flex;
    padding: 2px;
    border: 0;
    border-radius: 4px;
    background: none;
    color: var(--text-3);
  }
  .icon-btn {
    display: grid;
    place-items: center;
    width: 30px;
    height: 30px;
    border: 0;
    border-radius: var(--radius-sm);
    background: none;
    color: var(--text-2);
  }
  .icon-btn:hover {
    background: var(--surface-hover);
    color: var(--text);
  }
  .icon-btn.on {
    color: var(--accent);
    background: var(--accent-soft);
  }

  .seg {
    display: flex;
    padding: 2px;
    border-radius: var(--radius-sm);
    background: var(--surface-3);
  }
  .seg button {
    display: flex;
    align-items: center;
    gap: 4px;
    height: 24px;
    padding: 0 8px;
    border: 0;
    border-radius: 5px;
    background: none;
    color: var(--text-2);
    font-size: var(--text-xs);
    font-weight: 550;
    white-space: nowrap;
  }
  .seg button.active {
    background: var(--surface);
    color: var(--text);
    box-shadow: var(--shadow-sm);
  }

  .picker-wrap {
    position: relative;
  }
  .picker-btn {
    display: flex;
    align-items: center;
    gap: 5px;
    height: 28px;
    padding: 0 8px;
    border: 1px solid var(--border);
    border-radius: var(--radius-sm);
    background: var(--surface);
    color: var(--text-2);
    font-size: var(--text-xs);
    font-weight: 550;
    white-space: nowrap;
  }
  .picker-btn.on {
    border-color: color-mix(in srgb, var(--accent) 50%, var(--border));
    color: var(--accent);
    background: var(--accent-soft);
  }
  .picker {
    position: absolute;
    top: calc(100% + 6px);
    left: 0;
    z-index: 20;
    width: 280px;
    padding: var(--space-2);
    border: 1px solid var(--border);
    border-radius: var(--radius-md);
    background: var(--surface);
    box-shadow: var(--shadow-lg);
  }
  .picker .input {
    height: 30px;
  }
  .picker-list {
    max-height: 300px;
    overflow-y: auto;
    margin: 6px -4px 0;
    padding: 0 4px;
  }
  .grp {
    padding: 8px 6px 4px;
  }
  .opt {
    display: flex;
    align-items: center;
    gap: 8px;
    width: 100%;
    height: 30px;
    padding: 0 6px;
    border: 0;
    border-radius: 6px;
    background: none;
    font-size: var(--text-sm);
    text-align: left;
  }
  .opt:hover {
    background: var(--surface-hover);
  }
  .check {
    display: grid;
    place-items: center;
    width: 15px;
    height: 15px;
    border: 1.5px solid var(--border-strong);
    border-radius: 4px;
    color: var(--accent-contrast);
  }
  .check.on {
    background: var(--accent);
    border-color: var(--accent);
  }
  .opt .dot {
    width: 7px;
    height: 7px;
    border-radius: 2px;
  }
  .nm {
    flex: 1;
    min-width: 0;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  .ty {
    color: var(--text-3);
    font-size: var(--text-xs);
  }
  .picker-foot {
    display: flex;
    justify-content: space-between;
    margin-top: 6px;
    padding-top: 6px;
    border-top: 1px solid var(--border);
  }
  .picker-foot button {
    padding: 4px 8px;
    border: 0;
    border-radius: 5px;
    background: none;
    color: var(--accent);
    font-size: var(--text-sm);
    font-weight: 550;
  }
  .picker-foot button:hover {
    background: var(--accent-soft);
  }

  .count {
    margin-left: auto;
    font-size: var(--text-xs);
    font-weight: 600;
    color: var(--text-2);
    font-variant-numeric: tabular-nums;
  }
  .count span {
    color: var(--text-3);
    font-weight: 400;
  }

  .chips {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 6px;
    padding: var(--space-2) var(--space-3);
    border-bottom: 1px solid var(--border);
  }
  .chip {
    display: inline-flex;
    align-items: center;
    gap: 4px;
    height: 22px;
    padding: 0 4px 0 8px;
    border-radius: 999px;
    background: var(--accent-soft);
    color: var(--accent);
    font-size: var(--text-xs);
    font-weight: 600;
  }
  .chip button {
    display: flex;
    padding: 2px;
    border: 0;
    border-radius: 50%;
    background: none;
    color: inherit;
  }
  .reset {
    margin-left: auto;
    border: 0;
    background: none;
    color: var(--text-3);
    font-size: var(--text-xs);
  }
  .reset:hover {
    color: var(--text);
    text-decoration: underline;
  }

  .list {
    flex: 1;
    overflow-y: auto;
    padding: 4px 0;
  }
  .row {
    position: relative;
    padding: 5px var(--space-3) 6px 14px;
    border-left: 2px solid transparent;
  }
  .row + .row {
    border-top: 1px solid color-mix(in srgb, var(--border) 60%, transparent);
  }
  .row:hover {
    background: var(--surface-2);
  }
  .row.debug {
    border-left-color: var(--accent);
  }
  .row.error {
    border-left-color: var(--danger);
    background: color-mix(in srgb, var(--danger) 6%, transparent);
  }
  .row.error .pv {
    color: var(--danger);
  }
  .row.open {
    background: var(--surface-2);
  }
  .line {
    display: flex;
    align-items: center;
    gap: 6px;
    width: 100%;
    padding: 0;
    border: 0;
    background: none;
    text-align: left;
  }
  .ic {
    display: grid;
    place-items: center;
    width: 18px;
    height: 18px;
    border-radius: 5px;
    color: var(--cat);
    background: color-mix(in srgb, var(--cat) 14%, transparent);
  }
  .name {
    font-size: var(--text-sm);
    font-weight: 600;
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }
  .port {
    padding: 0 5px;
    border-radius: 4px;
    background: var(--surface-3);
    color: var(--text-2);
    font-size: 10px;
    font-weight: 600;
  }
  .tag {
    display: flex;
    color: var(--accent);
  }
  .time {
    margin-left: auto;
    font-size: 10.5px;
    color: var(--text-3);
  }
  .payload {
    display: flex;
    gap: 8px;
    padding-left: 24px;
    font-size: 11.5px;
    white-space: nowrap;
    overflow: hidden;
  }
  .topic {
    color: var(--accent);
    flex: none;
    max-width: 50%;
    overflow: hidden;
    text-overflow: ellipsis;
  }
  .pv {
    color: var(--text);
    overflow: hidden;
    text-overflow: ellipsis;
  }
  .row-tools {
    position: absolute;
    top: 4px;
    right: 96px;
    display: none;
    gap: 2px;
  }
  .row:hover .row-tools {
    display: flex;
  }
  .row-tools button {
    display: grid;
    place-items: center;
    width: 22px;
    height: 20px;
    border: 1px solid var(--border);
    border-radius: 5px;
    background: var(--surface);
    color: var(--text-2);
  }
  .row-tools button:hover {
    color: var(--accent);
    border-color: var(--accent);
  }
  .tree {
    margin: 6px 0 2px 20px;
    padding: 6px 8px;
    border-radius: var(--radius-sm);
    background: var(--surface);
    border: 1px solid var(--border);
  }
  .empty {
    padding: 40px var(--space-3);
    text-align: center;
    color: var(--text-3);
    font-size: var(--text-sm);
  }
  .paused {
    position: absolute;
    left: 50%;
    bottom: 12px;
    translate: -50% 0;
    padding: 4px 12px;
    border-radius: 999px;
    background: var(--warn);
    color: #1a1300;
    font-size: var(--text-xs);
    font-weight: 600;
    box-shadow: var(--shadow-md);
  }
</style>
