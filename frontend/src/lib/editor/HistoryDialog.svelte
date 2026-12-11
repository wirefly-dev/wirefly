<script lang="ts">
  import { fade, scale } from 'svelte/transition';
  import { History, RotateCcw, X, TriangleAlert } from '@lucide/svelte';
  import { api } from '../api';
  import { flows } from '../stores/flows.svelte';
  import { live } from '../stores/live.svelte';
  import { flowDiff, isEmpty, type Flows } from './flowdiff';

  let { onclose }: { onclose: () => void } = $props();

  interface Entry {
    id: string;
    time: number;
    by: string;
    rev: number;
    note: string;
    tabs: number;
    nodes: number;
    changes: { added: number; removed: number; changed: number } | null;
  }

  let entries = $state<Entry[] | null>(null);
  let failed = $state('');
  let chosen = $state<string | null>(null);
  let kept = $state<Flows | null>(null);
  // what runs now, as the server keeps it (the editor fills in defaults: it would show changes that are none)
  let running = $state<Flows | null>(null);
  let confirming = $state(false);
  let restoring = $state(false);

  const entry = $derived(entries?.find((e) => e.id === chosen) ?? null);
  // what restoring would change in what runs now
  const diff = $derived(kept && running ? flowDiff(running, kept) : null);

  $effect(() => {
    api
      .get<Flows>('/api/flows')
      .then((r) => (running = r))
      .catch((e) => (failed = String(e?.message ?? e)));
    api
      .get<{ entries: Entry[] }>('/api/history')
      .then((r) => {
        entries = r.entries;
        if (r.entries.length > 1) void choose(r.entries[1].id); // the deploy before the current one
        else if (r.entries.length) void choose(r.entries[0].id);
      })
      .catch((e) => (failed = String(e?.message ?? e)));
  });

  async function choose(id: string) {
    chosen = id;
    kept = null;
    confirming = false;
    try {
      const r = await api.get<{ flows: Flows }>(`/api/history/${id}`);
      if (chosen === id) kept = r.flows;
    } catch (e) {
      failed = String((e as Error)?.message ?? e);
    }
  }

  async function restore() {
    if (!entry) return;
    if (flows.dirty && !confirming) {
      confirming = true;
      return;
    }
    restoring = true;
    try {
      await api.post(`/api/history/${entry.id}/restore`);
      await flows.reload();
      live.toast(`Deployed again: the flows of ${when(entry.time)}`, 'success');
      onclose();
    } catch (e) {
      live.toast(`Not restored: ${(e as Error)?.message ?? e}`, 'error');
    } finally {
      restoring = false;
    }
  }

  const fmt = new Intl.DateTimeFormat(undefined, { dateStyle: 'medium', timeStyle: 'short' });
  const when = (t: number) => fmt.format(new Date(t * 1000));
  const plural = (n: number, word: string) => `${n} ${word}${n === 1 ? '' : 's'}`;
</script>

<svelte:window onkeydown={(e) => e.key === 'Escape' && onclose()} />

<div class="overlay" transition:fade={{ duration: 120 }} onclick={onclose} role="presentation"></div>
<div class="dialog" role="dialog" aria-modal="true" aria-label="Deploy history" transition:scale={{ start: 0.97, duration: 150 }}>
  <header>
    <History size={18} />
    <h2>Deploy history</h2>
    <button class="icon-btn" onclick={onclose} aria-label="Close"><X size={16} /></button>
  </header>
  {#if failed}
    <p class="empty">Could not read the history: {failed}</p>
  {:else if entries === null}
    <p class="empty">Loading…</p>
  {:else if !entries.length}
    <p class="empty">Nothing kept yet: each deploy is kept here from now on, with the last 30.</p>
  {:else}
    <div class="body">
      <ul class="list" aria-label="Deploys">
        {#each entries as e, i (e.id)}
          <li>
            <button class="entry" class:on={e.id === chosen} onclick={() => choose(e.id)}>
              <span class="when">{when(e.time)}{#if i === 0}<span class="now">deployed now</span>{/if}</span>
              <span class="meta">
                {e.by}{e.by && e.note ? ' · ' : ''}{e.note}
              </span>
              <span class="counts">
                {#if e.changes}
                  {#if e.changes.added}<span class="add">+{e.changes.added}</span>{/if}
                  {#if e.changes.removed}<span class="del">−{e.changes.removed}</span>{/if}
                  {#if e.changes.changed}<span class="chg">~{e.changes.changed}</span>{/if}
                  {#if !e.changes.added && !e.changes.removed && !e.changes.changed}<span>tabs or layout</span>{/if}
                {:else}
                  <span>{plural(e.nodes, 'node')}</span>
                {/if}
              </span>
            </button>
          </li>
        {/each}
      </ul>
      <section class="detail">
        {#if entry}
          <h3>{when(entry.time)}</h3>
          <p class="sub">{plural(entry.tabs, 'tab')}, {plural(entry.nodes, 'node')}{entry.by ? ` · deployed by ${entry.by}` : ''}</p>
          {#if !diff}
            <p class="sub">Loading…</p>
          {:else if isEmpty(diff)}
            <p class="same">These flows run now: restoring changes nothing.</p>
          {:else}
            <p class="lead">Restoring it, compared with what runs now:</p>
            <ul class="changes">
              {#each diff.tabsRemoved as t (t)}<li class="del">− tab <b>{t}</b></li>{/each}
              {#each diff.tabsAdded as t (t)}<li class="add">+ tab <b>{t}</b></li>{/each}
              {#each diff.tabsRenamed as t (t.from)}<li class="chg">~ tab <b>{t.from}</b> named <b>{t.to}</b> again</li>{/each}
              {#each diff.nodes as n (n.id)}
                <li class={n.kind === 'added' ? 'add' : n.kind === 'removed' ? 'del' : 'chg'}>
                  {n.kind === 'added' ? '+' : n.kind === 'removed' ? '−' : '~'}
                  <b>{n.name}</b>
                  <span class="tab">{n.tab}</span>
                  {#if n.what.length}<span class="what">{n.what.join(', ')}</span>{/if}
                </li>
              {/each}
            </ul>
          {/if}
        {/if}
      </section>
    </div>
    <footer>
      {#if confirming}
        <p class="warn"><TriangleAlert size={16} /> The changes not deployed in the editor are lost.</p>
      {/if}
      <button class="btn btn-ghost" onclick={onclose}>Close</button>
      <button
        class="btn btn-primary"
        disabled={!entry || !diff || isEmpty(diff) || restoring}
        onclick={restore}
      >
        <RotateCcw size={15} />
        {confirming ? 'Restore anyway' : 'Restore and deploy'}
      </button>
    </footer>
  {/if}
</div>

<style>
  .overlay {
    position: fixed;
    inset: 0;
    background: var(--overlay);
    backdrop-filter: blur(2px);
    z-index: 50;
  }
  .dialog {
    position: fixed;
    top: 8vh;
    left: 50%;
    translate: -50% 0;
    width: min(860px, calc(100vw - 24px));
    max-height: 84vh;
    display: flex;
    flex-direction: column;
    border: 1px solid var(--border);
    border-radius: var(--radius-lg);
    background: var(--surface);
    box-shadow: var(--shadow-lg);
    z-index: 51;
  }
  header {
    display: flex;
    align-items: center;
    gap: var(--space-2);
    padding: var(--space-3) var(--space-4);
    border-bottom: 1px solid var(--border);
    color: var(--accent);
  }
  h2 {
    flex: 1;
    margin: 0;
    font-size: var(--text-md);
    font-weight: 600;
    color: var(--text);
  }
  .icon-btn {
    border: 0;
    background: none;
    color: var(--text-2);
    cursor: pointer;
    padding: 4px;
    border-radius: 6px;
  }
  .icon-btn:hover {
    background: var(--surface-2);
  }
  .empty {
    padding: var(--space-4);
    margin: 0;
    color: var(--text-2);
    font-size: var(--text-sm);
  }
  .body {
    display: grid;
    grid-template-columns: minmax(220px, 300px) 1fr;
    min-height: 0;
    flex: 1;
  }
  .list {
    list-style: none;
    margin: 0;
    padding: var(--space-2);
    overflow: auto;
    border-right: 1px solid var(--border);
  }
  .entry {
    display: flex;
    flex-direction: column;
    gap: 2px;
    width: 100%;
    text-align: left;
    padding: var(--space-2) var(--space-3);
    border: 0;
    border-radius: var(--radius-md);
    background: none;
    color: var(--text);
    cursor: pointer;
    font-size: var(--text-sm);
  }
  .entry:hover {
    background: var(--surface-2);
  }
  .entry.on {
    background: color-mix(in srgb, var(--accent) 14%, transparent);
  }
  .when {
    font-weight: 600;
    display: flex;
    gap: var(--space-2);
    align-items: center;
  }
  .now {
    font-size: 11px;
    font-weight: 500;
    color: var(--accent);
  }
  .meta,
  .counts {
    color: var(--text-2);
    font-size: 12px;
    overflow-wrap: anywhere;
  }
  .counts {
    display: flex;
    gap: var(--space-2);
  }
  .meta:empty {
    display: none;
  }
  .add {
    color: var(--ok);
  }
  .del {
    color: var(--danger);
  }
  .chg {
    color: var(--warn);
  }
  .detail {
    padding: var(--space-4);
    overflow: auto;
    font-size: var(--text-sm);
  }
  h3 {
    margin: 0;
    font-size: var(--text-md);
  }
  .sub,
  .same,
  .lead {
    margin: var(--space-1) 0 var(--space-3);
    color: var(--text-2);
  }
  .changes {
    list-style: none;
    margin: 0;
    padding: 0;
    display: flex;
    flex-direction: column;
    gap: 4px;
  }
  .changes li {
    display: flex;
    flex-wrap: wrap;
    gap: var(--space-2);
    align-items: baseline;
  }
  .changes b {
    color: var(--text);
    font-weight: 600;
  }
  .tab,
  .what {
    color: var(--text-2);
    font-size: 12px;
  }
  .what {
    font-family: var(--font-mono);
  }
  footer {
    display: flex;
    justify-content: flex-end;
    align-items: center;
    gap: var(--space-2);
    padding: var(--space-3) var(--space-4);
    border-top: 1px solid var(--border);
  }
  .warn {
    margin: 0 auto 0 0;
    display: flex;
    gap: var(--space-2);
    align-items: center;
    color: var(--danger);
    font-size: var(--text-sm);
  }
  @media (max-width: 640px) {
    .body {
      grid-template-columns: 1fr;
      grid-template-rows: minmax(120px, 34vh) 1fr;
    }
    .list {
      border-right: 0;
      border-bottom: 1px solid var(--border);
    }
    footer {
      flex-wrap: wrap;
    }
  }
</style>
