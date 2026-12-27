<script lang="ts">
  import { fade, scale } from 'svelte/transition';
  import type { Component } from 'svelte';
  import { LayoutTemplate, X, TriangleAlert, LoaderCircle, Plus } from '@lucide/svelte';
  import { api } from '../api';
  import { resolveIcon, findType } from '../catalog.svelte';
  import { flows } from '../stores/flows.svelte';
  import { ui } from '../stores/ui.svelte';
  import { live } from '../stores/live.svelte';
  import SubflowChoices from './SubflowChoices.svelte';
  import type { Choice } from './reimport';
  import type { ClipboardData, FileSubflow } from '../stores/flows.svelte';

  let { onclose }: { onclose: () => void } = $props();

  interface Summary {
    id: string;
    title: string;
    description: string;
    icon: string;
    tags: string[];
    nodes: number;
    missing: string[];
  }
  interface Template extends Summary {
    /** none in a file holding only a subflow */
    tab: ClipboardData | null;
    /** a pack example's subflows */
    subflows?: FileSubflow[];
  }

  let rows = $state<Summary[] | null>(null);
  let failed = $state('');
  let chosen = $state<string | null>(null);
  let detail = $state<Template | null>(null);
  let busy = $state(false);
  let icons = $state<Record<string, Component>>({});

  async function load() {
    try {
      rows = (await api.get<{ templates: Summary[] }>('/api/flow-templates')).templates;
      for (const r of rows) resolveIcon(r.icon).then((c) => (icons[r.icon] = c));
      if (rows.length) pick(rows[0].id);
    } catch (e) {
      failed = e instanceof Error ? e.message : String(e);
    }
  }
  $effect(() => {
    load();
  });

  async function pick(id: string) {
    chosen = id;
    detail = null;
    try {
      const t = await api.get<Template>(`/api/flow-templates/${encodeURIComponent(id)}`);
      if (chosen === id) detail = t;
    } catch (e) {
      failed = e instanceof Error ? e.message : String(e);
    }
  }

  let choices = $state<Record<string, Choice>>({});
  let blocked = $state(false);

  function create() {
    if (!detail || detail.missing.length || blocked) return;
    busy = true;
    ui.setView('editor');
    flows.addFromFile(detail.title, detail.tab, detail.subflows, choices);
    live.toast(`“${detail.title}” added${detail.tab ? ' as a new tab' : ''}: change its settings, then Deploy`, 'success', 5);
    onclose();
  }

  const label = (type: string) => findType(type)?.label ?? type;

  function keydown(e: KeyboardEvent) {
    if (e.key === 'Escape') onclose();
  }
</script>

<svelte:window onkeydown={keydown} />

<div class="overlay" transition:fade={{ duration: 120 }} onclick={onclose} role="presentation"></div>
<div class="dialog" role="dialog" aria-modal="true" aria-label="New flow from a template" transition:scale={{ start: 0.97, duration: 150 }}>
  <header>
    <LayoutTemplate size={18} />
    <h2>New flow from a template</h2>
    <button class="icon-btn" onclick={onclose} aria-label="Close"><X size={16} /></button>
  </header>

  {#if failed}
    <p class="error"><TriangleAlert size={14} /> {failed}</p>
  {:else if !rows}
    <p class="muted"><LoaderCircle size={14} class="spin" /> Loading…</p>
  {:else if !rows.length}
    <p class="muted">No template.</p>
  {:else}
    <div class="body">
      <ul class="list" role="listbox" aria-label="Templates">
        {#each rows as r (r.id)}
          {@const Icon = icons[r.icon]}
          <li>
            <button
              class="row"
              class:on={chosen === r.id}
              class:dim={r.missing.length > 0}
              role="option"
              aria-selected={chosen === r.id}
              onclick={() => pick(r.id)}
              ondblclick={() => detail?.id === r.id && create()}
            >
              <span class="ic">{#if Icon}<Icon size={16} />{/if}</span>
              <span class="t">{r.title}</span>
              {#if r.missing.length}<span class="needs" title="Needs a pack">pack</span>{/if}
            </button>
          </li>
        {/each}
      </ul>
      <section class="detail">
        {#if detail}
          <h3>{detail.title}</h3>
          <p class="desc">{detail.description}</p>
          {#if detail.tags.length}
            <p class="tags">{#each detail.tags as t}<span>{t}</span>{/each}</p>
          {/if}
          <h4>{detail.nodes} nodes</h4>
          <ul class="nodes">
            {#each [...(detail.tab?.nodes ?? []), ...(detail.subflows ?? []).flatMap((s) => s.graph.nodes)] as n (n.id)}
              <li class:missing={detail.missing.includes(n.type)}>
                <span class="name">{(n.config?.name as string) || label(n.type)}</span>
                <span class="type">{label(n.type)}</span>
              </li>
            {/each}
          </ul>
          {#key detail.id}<SubflowChoices tab={detail.tab} subflows={detail.subflows ?? []} bind:choices bind:blocked />{/key}
          {#if detail.missing.length}
            <p class="warn">
              <TriangleAlert size={14} />
              Needs node types that are not installed: {detail.missing.join(', ')}. Install their pack from Manage palette first.
            </p>
          {/if}
        {:else}
          <p class="muted"><LoaderCircle size={14} class="spin" /> Loading…</p>
        {/if}
      </section>
    </div>
    <footer>
      <span class="hint">The copy opens in a new tab. Nothing runs until you deploy it.</span>
      <button class="primary" disabled={!detail || detail.missing.length > 0 || blocked || busy} onclick={create}>
        <Plus size={14} /> Create tab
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
  .body {
    display: grid;
    grid-template-columns: minmax(180px, 260px) 1fr;
    min-height: 0;
    flex: 1;
    overflow: hidden;
  }
  .list {
    list-style: none;
    margin: 0;
    padding: var(--space-2);
    border-right: 1px solid var(--border);
    overflow: auto;
  }
  .row {
    width: 100%;
    display: flex;
    align-items: center;
    gap: var(--space-2);
    padding: 8px 10px;
    border: 0;
    border-radius: 8px;
    background: none;
    color: var(--text);
    font: inherit;
    text-align: left;
    cursor: pointer;
  }
  .row:hover {
    background: var(--surface-2);
  }
  .row.on {
    background: var(--accent-soft);
  }
  .row.dim .t {
    color: var(--text-2);
  }
  .ic {
    display: flex;
    width: 16px;
    color: var(--accent);
  }
  .t {
    flex: 1;
  }
  .needs {
    font-size: var(--text-xs);
    padding: 1px 6px;
    border-radius: 999px;
    background: var(--surface-3);
    color: var(--text-2);
  }
  .detail {
    padding: var(--space-3) var(--space-4);
    overflow: auto;
  }
  h3 {
    margin: 0 0 var(--space-2);
    font-size: var(--text-md);
  }
  h4 {
    margin: var(--space-3) 0 var(--space-1);
    font-size: var(--text-sm);
    color: var(--text-2);
    font-weight: 600;
  }
  .desc {
    margin: 0;
    color: var(--text-2);
    line-height: 1.5;
    overflow-wrap: anywhere;
  }
  .tags {
    display: flex;
    gap: 6px;
    flex-wrap: wrap;
    margin: var(--space-2) 0 0;
  }
  .tags span {
    font-size: var(--text-xs);
    padding: 1px 8px;
    border-radius: 999px;
    background: var(--surface-3);
    color: var(--text-2);
  }
  .nodes {
    list-style: none;
    margin: 0;
    padding: 0;
  }
  .nodes li {
    display: flex;
    justify-content: space-between;
    gap: var(--space-2);
    padding: 4px 0;
    border-bottom: 1px solid var(--border);
    font-size: var(--text-sm);
  }
  .nodes li.missing .type {
    color: var(--danger);
  }
  .type {
    color: var(--text-2);
    font-family: var(--font-mono);
    font-size: var(--text-xs);
  }
  .warn,
  .error {
    display: flex;
    gap: 6px;
    align-items: flex-start;
    color: var(--danger);
    font-size: var(--text-sm);
  }
  .error,
  .muted {
    padding: var(--space-4);
    margin: 0;
  }
  .muted {
    color: var(--text-2);
    display: flex;
    gap: 6px;
    align-items: center;
  }
  footer {
    display: flex;
    align-items: center;
    gap: var(--space-3);
    padding: var(--space-3) var(--space-4);
    border-top: 1px solid var(--border);
  }
  .hint {
    flex: 1;
    color: var(--text-2);
    font-size: var(--text-sm);
  }
  .primary {
    display: flex;
    align-items: center;
    gap: 6px;
    padding: 6px 14px;
    border: 0;
    border-radius: 8px;
    background: var(--accent);
    color: var(--accent-contrast);
    font: inherit;
    cursor: pointer;
  }
  .primary:disabled {
    opacity: 0.5;
    cursor: default;
  }
  :global(.spin) {
    animation: spin 1s linear infinite;
  }
  @keyframes spin {
    to {
      rotate: 360deg;
    }
  }
  @media (max-width: 600px) {
    .body {
      grid-template-columns: 1fr;
    }
    .list {
      border-right: 0;
      border-bottom: 1px solid var(--border);
      max-height: 30vh;
    }
  }
</style>
