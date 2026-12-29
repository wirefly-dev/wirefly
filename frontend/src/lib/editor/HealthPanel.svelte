<script lang="ts">
  // The Health tab: the nodes that fail, and when each node last had a message. Read every 5 seconds while open.
  import { onMount } from 'svelte';
  import { CircleCheck } from '@lucide/svelte';
  import { api } from '../api';
  import { typeOf } from '../catalog.svelte';
  import { flows } from '../stores/flows.svelte';
  import { live } from '../stores/live.svelte';
  import { canvas } from './canvas';
  import { healthRows, since, type Health, type Row } from './health';

  let h = $state.raw<Health | null>(null);
  let failed = $state('');
  let match = $state('');

  const lists = $derived(h ? healthRows(h, match) : null);
  const errors = $derived(Object.values(h?.nodes ?? {}).some((n) => n.error));

  async function load() {
    try {
      h = await api.get<Health>('/api/node-health');
      failed = '';
    } catch (e) {
      failed = String((e as Error)?.message ?? e);
    }
  }
  onMount(() => {
    void load();
    const timer = setInterval(() => void load(), 5000);
    return () => clearInterval(timer);
  });

  async function clear() {
    try {
      h = await api.post<Health>('/api/node-health/clear');
    } catch (e) {
      live.toast(String((e as Error)?.message ?? e), 'error');
    }
  }

  const tabOf = (id: string) => flows.tabs.find((t) => t.nodes.some((n) => n.id === id.split('~')[0]));
  /** inside a subflow: its instance, on its tab */
  function reveal(id: string) {
    const tab = tabOf(id);
    if (!tab) return;
    flows.activeId = tab.id;
    requestAnimationFrame(() => canvas.focusNode(id.split('~')[0]));
  }
  const ago = (t: number) => {
    const s = since(h!.now - t);
    return s === 'now' ? s : `${s} ago`;
  };
  const date = (t: number | null) => (t === null ? 'none' : new Date(t * 1000).toLocaleString());
</script>

{#snippet head(r: Row, right: string)}
  <span class="line"><b>{r.name}</b><span class="when">{right}</span></span>
  <span class="muted">{typeOf(r.type).label} · {tabOf(r.id)?.label ?? 'deleted, not deployed yet'}</span>
{/snippet}

<div class="panel">
  <div class="bar">
    <input type="search" placeholder="Search a node" aria-label="Search a node" bind:value={match} />
    {#if errors}<button class="btn btn-sm" onclick={clear} title="Forget these errors: what fails again comes back">Clear errors</button>{/if}
  </div>
  {#if failed}<p class="failed" role="alert">Could not read the health of the flows: {failed}</p>{/if}
  {#if h && lists}
    <h3>To look at {#if lists.wrong.length}<span class="count">{lists.wrong.length}</span>{/if}</h3>
    {#each lists.wrong as r (r.id)}
      <button class="row" onclick={() => reveal(r.id)}>
        {@render head(r, r.error ? ago(r.error.last) : '')}
        {#if r.error}
          <span class="error">{r.error.text}</span>
          {#if r.error.count > 1}<span class="muted">{r.error.count} errors since {date(r.error.first)}</span>{/if}
        {/if}
        {#if r.status?.color === 'red' && r.status.text && r.status.text !== r.error?.text}<span class="error">{r.status.text}</span>{/if}
      </button>
    {:else}
      <p class="fine"><CircleCheck size={14} /> No error since {date(h.since)}, or since you cleared them.</p>
    {/each}
    <h3 title="In or out, since Wirefly started. The quietest nodes first">Last message</h3>
    {#each lists.all as r (r.id)}
      <button class="row" onclick={() => reveal(r.id)} title={`Last in: ${date(r.received)}\nLast out: ${date(r.sent)}`}>
        {@render head(r, r.last === null ? 'none yet' : ago(r.last))}
      </button>
    {/each}
    <p class="muted tip">To be told when a sensor stops sending, wire it to a <b>Silence</b> node, then to <b>Notify</b>.</p>
  {/if}
</div>

<style>
  .panel { height: 100%; overflow-y: auto; font-size: 12.5px; }
  .bar { display: flex; gap: 8px; padding: 10px 12px; border-bottom: 1px solid var(--border); }
  input { flex: 1; min-width: 0; padding: 6px 10px; border: 1px solid var(--border); border-radius: var(--radius-sm); background: var(--surface-2); color: var(--text); font: inherit; }
  h3 { margin: 14px 12px 4px; font-size: 12px; color: var(--text-2); }
  .count { color: var(--danger); }
  .row { display: flex; flex-direction: column; gap: 2px; width: 100%; padding: 7px 12px; border: 0; border-bottom: 1px solid var(--border); background: none; color: var(--text); font: inherit; text-align: left; cursor: pointer; }
  .row:hover { background: var(--surface-2); }
  .line { display: flex; gap: 8px; }
  .line b { flex: 1; min-width: 0; overflow: hidden; font-weight: 600; text-overflow: ellipsis; white-space: nowrap; }
  .when { color: var(--text-2); white-space: nowrap; font-variant-numeric: tabular-nums; }
  .muted { color: var(--text-3); font-size: 11.5px; }
  .error, .failed { color: var(--danger); overflow-wrap: anywhere; }
  .failed, .tip { margin: 10px 12px; }
  .fine { display: flex; align-items: center; gap: 6px; margin: 6px 12px; color: var(--text-2); }
</style>
