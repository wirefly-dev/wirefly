<script lang="ts">
  import { onMount, onDestroy } from 'svelte';
  import { fade, scale } from 'svelte/transition';
  import { Package, X, Trash2, Copy, ExternalLink, FileUp, GitBranch, RefreshCw } from '@lucide/svelte';
  import { ApiError } from '../api';
  import { allTypes, categories, type NodeType } from '../catalog.svelte';
  import { live } from '../stores/live.svelte';
  import { studio } from '../stores/studio.svelte';
  import { ui } from '../stores/ui.svelte';
  import PalettePreview from './PalettePreview.svelte';
  import DuplicateForm from './DuplicateForm.svelte';
  import { palette, afterChange, openInStudio, studioFileOf, type Pack, type Preview } from './paletteactions';
  import { depsLabel } from './packdeps';
  import { blockedLabel, packHeading } from './packchecks';

  let { onclose }: { onclose: () => void } = $props();

  type Tab = 'nodes' | 'install' | 'packs' | 'categories';
  const tabs: { id: Tab; label: string }[] = [
    { id: 'nodes', label: 'Nodes' },
    { id: 'install', label: 'Install' },
    { id: 'packs', label: 'Packs' },
    { id: 'categories', label: 'Categories' },
  ];

  let tab = $state<Tab>('nodes');
  let busy = $state(false);
  let error = $state('');
  let dialogEl: HTMLDivElement | undefined = $state();
  let fileInput: HTMLInputElement | undefined = $state();

  // Nodes
  /** type whose Duplicate form is open */
  let dupOf = $state<string | null>(null);
  /** what asks for a second click to remove: `node:<type>` or `pack:<pack>` */
  let confirming = $state<string | null>(null);

  // Install and updates
  /** the preview waiting for the user's confirmation (an install, or an update of `updatePack`) */
  let preview = $state<Preview | null>(null);
  let updatePack = $state('');
  let gitUrl = $state('');
  let gitRef = $state('');

  // Packs
  let packs = $state<Pack[]>([]);

  const msg = (e: unknown) => (e instanceof Error ? e.message : String(e));
  const sourceText = (t: NodeType) => (t.source === 'pack' ? `pack ${t.pack ?? ''}`.trim() : (t.source ?? 'built-in'));
  const nodes = $derived(allTypes().filter((t) => t.source !== 'subflow'));
  const groups = $derived(categories.map((c) => ({ ...c, items: nodes.filter((t) => t.category === c.id) })).filter((g) => g.items.length));

  onMount(() => {
    studio.refresh().catch(() => {});
    loadPacks();
    dialogEl?.focus();
  });

  // while a pack's dependencies install (at start-up, or a retry), its state is refreshed
  let polling: ReturnType<typeof setTimeout> | null = null;
  onDestroy(() => {
    if (polling) clearTimeout(polling);
  });

  async function loadPacks() {
    try {
      const before = packs.filter((p) => p.deps === 'installing').length;
      packs = await palette.packs();
      if (before && !packs.some((p) => p.deps === 'installing')) await afterChange(); // their nodes appeared
    } catch (e) {
      error = msg(e);
    }
    if (polling) clearTimeout(polling);
    polling = packs.some((p) => p.deps === 'installing') ? setTimeout(loadPacks, 2000) : null;
  }

  function restartToast(restart: boolean | undefined) {
    if (restart) live.toast('Restart Wirefly to finish: dependencies in use were changed', 'warning', 6);
  }

  async function retryDeps(pack: string) {
    await run(async () => {
      const p = await palette.retryDeps(pack);
      await afterChange();
      if (p.deps === 'installed') live.toast(`Dependencies of “${pack}” installed`, 'success', 3);
      await loadPacks();
    });
  }

  function setTab(t: Tab) {
    tab = t;
    preview = null;
    error = '';
    confirming = null;
    dupOf = null;
    if (t === 'packs') loadPacks();
  }

  function toggleDup(type: string) {
    dupOf = dupOf === type ? null : type;
  }

  async function openNode(type: string) {
    const name = studioFileOf(type);
    if (!name) return;
    try {
      await openInStudio(name);
    } catch (e) {
      error = msg(e);
    }
  }

  // ---------------------------------------------------------------- install, update, remove

  async function run(work: () => Promise<void>) {
    busy = true;
    error = '';
    try {
      await work();
    } catch (e) {
      error = msg(e);
    } finally {
      busy = false;
    }
  }

  async function pickFile(e: Event) {
    const input = e.currentTarget as HTMLInputElement;
    const file = input.files?.[0];
    input.value = ''; // the same file can be picked again later
    if (!file) return;
    await run(async () => {
      preview = await palette.previewFile(file.name, await file.text());
    });
  }

  async function previewGit(e: Event) {
    e.preventDefault();
    if (!gitUrl.trim()) return;
    await run(async () => {
      preview = await palette.previewGit(gitUrl.trim(), gitRef);
    });
  }

  async function startUpdate(pack: string) {
    await run(async () => {
      preview = await palette.previewUpdate(pack);
      updatePack = pack;
    });
  }

  /** Install or update exactly what the preview showed (its token is single use). */
  async function confirmPreview() {
    const p = preview;
    if (!p) return;
    await run(async () => {
      try {
        if (p.kind === 'file') {
          const r = await palette.installFile(p.token);
          await afterChange();
          live.toast(`Installed “${r.name}” — ${r.types.length} node${r.types.length === 1 ? '' : 's'}`, 'success', 4);
        } else if (p.kind === 'git') {
          const r = await palette.installGit(p.token);
          await afterChange();
          live.toast(`Installed the pack “${r.pack}” — ${r.types.length} node${r.types.length === 1 ? '' : 's'}`, 'success', 4);
        } else {
          const r = await palette.update(updatePack, p.token);
          await afterChange();
          live.toast(`Pack “${r.pack}” updated to ${r.commit.slice(0, 7)}`, 'success', 4);
          restartToast(r.restart);
        }
        preview = null;
        gitUrl = '';
        gitRef = '';
        await loadPacks();
      } catch (e) {
        // a stale preview (409): the user has to preview again
        if (e instanceof ApiError && e.status === 409) preview = null;
        throw e;
      }
    });
  }

  async function removePack(pack: string) {
    await run(async () => {
      const r = await palette.removePack(pack);
      await afterChange();
      confirming = null;
      live.toast(`Pack “${pack}” removed`, 'success', 3);
      restartToast(r.restart);
      await loadPacks();
    });
  }

  const confirmLabel = $derived(preview?.kind === 'update' ? 'Update' : 'Install');
  const problemCount = (p: Pack) => Object.values(p.problems ?? {}).reduce((n, list) => n + list.length, 0);
  const shortDate = (seconds: number) => new Date(seconds * 1000).toLocaleDateString();

  // ---------------------------------------------------------------- categories

  const count = (id: string) => nodes.filter((t) => t.category === id).length;
  const isShown = (id: string) => !ui.hiddenCategories.includes(id);

  function setShown(id: string, shown: boolean) {
    const rest = ui.hiddenCategories.filter((x) => x !== id);
    ui.hiddenCategories = shown ? rest : [...rest, id];
  }
</script>

<svelte:window onkeydown={(e) => e.key === 'Escape' && onclose()} />

<div class="overlay" transition:fade={{ duration: 120 }} onclick={onclose} role="presentation"></div>
<div
  class="dialog"
  role="dialog"
  aria-modal="true"
  aria-label="Manage palette"
  tabindex="-1"
  bind:this={dialogEl}
  transition:scale={{ start: 0.97, duration: 150 }}
>
  <header>
    <Package size={18} />
    <h2>Manage palette</h2>
    <button class="btn btn-ghost btn-icon" aria-label="Close" onclick={onclose}><X size={16} /></button>
  </header>

  <div class="tabs" role="tablist">
    {#each tabs as t (t.id)}
      <button role="tab" aria-selected={tab === t.id} class:active={tab === t.id} onclick={() => setTab(t.id)}>{t.label}</button>
    {/each}
  </div>

  <div class="body">
    {#if error}<p class="error" role="alert">{error}</p>{/if}

    {#if preview}
      <PalettePreview preview={preview} {confirmLabel} {busy} onconfirm={confirmPreview} oncancel={() => (preview = null)} />
    {:else if tab === 'nodes'}
      {#each groups as g (g.id)}
        <section>
          <h3><span class="swatch" style="background: var(--cat-{g.id})"></span>{g.label} <span class="count">{g.items.length}</span></h3>
          <ul class="rows">
            {#each g.items as t (t.type)}
              <li>
                <div class="row">
                  <span class="icon" style="--cat: var(--cat-{t.category})"><t.icon size={14} strokeWidth={2.1} /></span>
                  <span class="name">{t.label}</span>
                  <span class="mono type">{t.type}</span>
                  <span class="badge {t.source}">{sourceText(t)}</span>
                  <span class="acts">
                    <button class="btn btn-ghost btn-sm" onclick={() => toggleDup(t.type)}><Copy size={13} /> Duplicate</button>
                    {#if t.source === 'project'}
                      <button
                        class="btn btn-ghost btn-sm"
                        disabled={!studioFileOf(t.type)}
                        title={studioFileOf(t.type) ? 'Open this node in the Node Studio' : 'Not in the Studio file list'}
                        onclick={() => openNode(t.type)}><ExternalLink size={13} /> Open in Studio</button
                      >
                    {/if}
                    {#if t.source === 'pack' && t.pack}
                      {#if confirming === `node:${t.type}`}
                        <span class="ask">Remove pack “{t.pack}”?</span>
                        <button class="btn btn-danger btn-sm" disabled={busy} onclick={() => removePack(t.pack!)}>Remove</button>
                        <button class="btn btn-ghost btn-sm" onclick={() => (confirming = null)}>Cancel</button>
                      {:else}
                        <button class="btn btn-ghost btn-sm" onclick={() => (confirming = `node:${t.type}`)}><Trash2 size={13} /> Remove pack</button>
                      {/if}
                    {/if}
                  </span>
                </div>
                {#if dupOf === t.type}
                  <div class="dupbox">
                    <DuplicateForm type={t.type} label={t.label} onclose={() => (dupOf = null)} />
                  </div>
                {/if}
              </li>
            {/each}
          </ul>
        </section>
      {:else}
        <p class="none">No node yet.</p>
      {/each}
    {:else if tab === 'install'}
      <div class="cards">
        <div class="card">
          <h3><FileUp size={16} /> From a file</h3>
          <p>A node file (<span class="mono">.py</span>). It is checked and shown before it is saved as a project node.</p>
          <input type="file" accept=".py,text/x-python" hidden bind:this={fileInput} onchange={pickFile} />
          <button class="btn btn-primary" disabled={busy} onclick={() => fileInput?.click()}>Choose file…</button>
        </div>

        <form class="card" onsubmit={previewGit}>
          <h3><GitBranch size={16} /> From git</h3>
          <p>
            A git repository of node files at its root. It is installed as a pack: it can be updated and removed later. The
            server's <span class="mono">git</span> must reach the address (https or ssh).
          </p>
          <label>
            <span>URL</span>
            <input class="input mono" bind:value={gitUrl} placeholder="https://… or ssh://…" spellcheck="false" />
          </label>
          <label>
            <span>Branch or tag (optional)</span>
            <input class="input mono" bind:value={gitRef} placeholder="main" spellcheck="false" />
          </label>
          <button type="submit" class="btn btn-primary" disabled={!gitUrl.trim() || busy}>{busy ? 'Reading…' : 'Preview'}</button>
        </form>
      </div>
    {:else if tab === 'packs'}
      {#if !packs.length}
        <p class="none">No pack installed. A pack is a git repository of node files: install one from the Install tab.</p>
      {/if}
      <ul class="packs">
        {#each packs as p (p.pack)}
          {@const h = packHeading(p.pack, p.manifest)}
          <li>
            <div class="head">
              <span class="name">{h.title}</span>
              {#if h.version}<span class="mono muted">{h.version}</span>{/if}
              {#if h.license}<span class="badge">{h.license}</span>{/if}
              {#if p.manifest?.tests}<span class="badge" title="It ships test flows: {p.manifest.tests.flows}">tests</span>{/if}
              {#if p.ref}<span class="badge">{p.ref}</span>{/if}
              <span class="mono muted">{p.commit.slice(0, 7)}</span>
              <span class="muted">installed {shortDate(p.installed)}</span>
            </div>
            {#if p.manifest}<div class="desc">{p.manifest.pack.description}</div>{/if}
            <div class="mono url" title={p.url}>{p.url}</div>
            {#if blockedLabel(p)}<p class="blocked">{blockedLabel(p)}</p>{/if}
            <div class="types">
              {#each p.types as ty (ty)}<span class="chip mono">{ty}</span>{:else}<span class="muted">no node</span>{/each}
            </div>
            {#if depsLabel(p)}
              {@const d = depsLabel(p)!}
              <div class="deps">
                <span class="dep-state {d.tone}">{d.text}</span>
                {#if p.requirements.length}<span class="mono muted">{p.requirements.join(' · ')}</span>{/if}
                {#if p.deps === 'failed'}
                  <button class="btn btn-ghost btn-sm" disabled={busy} onclick={() => retryDeps(p.pack)}><RefreshCw size={13} /> Retry</button>
                {/if}
              </div>
            {/if}
            {#if problemCount(p) && p.deps !== 'installing' && p.deps !== 'failed'}
              <p class="warn">{problemCount(p)} problem{problemCount(p) === 1 ? '' : 's'} in this pack; its nodes may not load.</p>
            {/if}
            <div class="acts">
              <button class="btn btn-ghost btn-sm" disabled={busy} onclick={() => startUpdate(p.pack)}><RefreshCw size={13} /> Update…</button>
              {#if confirming === `pack:${p.pack}`}
                <span class="ask">Remove “{p.pack}” and its {p.types.length} node{p.types.length === 1 ? '' : 's'}?</span>
                <button class="btn btn-danger btn-sm" disabled={busy} onclick={() => removePack(p.pack)}>Remove</button>
                <button class="btn btn-ghost btn-sm" onclick={() => (confirming = null)}>Cancel</button>
              {:else}
                <button class="btn btn-ghost btn-sm" disabled={busy} onclick={() => (confirming = `pack:${p.pack}`)}><Trash2 size={13} /> Remove</button>
              {/if}
            </div>
          </li>
        {/each}
      </ul>
    {:else}
      <p class="intro">
        A hidden category is left out of the palette and of Ctrl+K → Add node. Nodes already in flows keep working. The choice is
        remembered in this browser.
      </p>
      <ul class="cats">
        {#each categories as c (c.id)}
          <li>
            <label>
              <input type="checkbox" checked={isShown(c.id)} onchange={(e) => setShown(c.id, e.currentTarget.checked)} />
              <span class="swatch" style="background: var(--cat-{c.id})"></span>
              <span class="name">{c.label}</span>
              <span class="muted">{count(c.id)} node{count(c.id) === 1 ? '' : 's'}</span>
            </label>
          </li>
        {/each}
      </ul>
      <div class="showall">
        <button class="btn btn-ghost btn-sm" disabled={!ui.hiddenCategories.length} onclick={() => (ui.hiddenCategories = [])}>Show all</button>
      </div>
    {/if}
  </div>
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
    width: min(760px, calc(100vw - 32px));
    max-height: 84vh;
    display: flex;
    flex-direction: column;
    border: 1px solid var(--border);
    border-radius: var(--radius-lg);
    background: var(--surface);
    box-shadow: var(--shadow-lg);
    z-index: 51;
    outline: 0;
  }
  header {
    display: flex;
    align-items: center;
    gap: var(--space-2);
    padding: var(--space-3) var(--space-3) var(--space-3) var(--space-4);
    border-bottom: 1px solid var(--border);
  }
  header :global(svg:first-child) {
    color: var(--accent);
  }
  h2 {
    flex: 1;
    margin: 0;
    font-size: var(--text-md);
  }
  .tabs {
    display: flex;
    gap: var(--space-1);
    padding: 0 var(--space-3);
    border-bottom: 1px solid var(--border);
  }
  .tabs button {
    padding: 10px 12px 9px;
    border: 0;
    border-bottom: 2px solid transparent;
    background: none;
    color: var(--text-3);
    font-size: var(--text-sm);
    font-weight: 500;
  }
  .tabs button:hover {
    color: var(--text);
  }
  .tabs button.active {
    border-bottom-color: var(--accent);
    color: var(--text);
  }
  .body {
    flex: 1;
    min-height: 0;
    overflow-y: auto;
    padding: var(--space-4);
  }
  .error {
    margin: 0 0 var(--space-3);
    padding: var(--space-2) var(--space-3);
    border-radius: var(--radius-md);
    background: color-mix(in srgb, var(--danger) 10%, transparent);
    color: var(--danger);
    font-size: var(--text-sm);
  }
  .none,
  .intro,
  .muted {
    color: var(--text-3);
    font-size: var(--text-sm);
  }
  .intro {
    margin: 0 0 var(--space-3);
  }
  .mono {
    font-family: var(--font-mono);
    font-size: var(--text-xs);
  }
  section + section {
    margin-top: var(--space-4);
  }
  h3 {
    display: flex;
    align-items: center;
    gap: var(--space-2);
    margin: 0 0 var(--space-2);
    font-size: var(--text-sm);
    font-weight: 600;
  }
  .swatch {
    width: 8px;
    height: 8px;
    border-radius: 3px;
    flex: none;
  }
  .count {
    font-weight: 400;
    color: var(--text-3);
    font-size: var(--text-xs);
  }
  ul {
    margin: 0;
    padding: 0;
    list-style: none;
  }
  .rows li + li {
    border-top: 1px solid var(--border);
  }
  .row {
    display: flex;
    align-items: center;
    gap: var(--space-2);
    padding: 6px 0;
    font-size: var(--text-sm);
    min-width: 0;
  }
  .icon {
    display: grid;
    place-items: center;
    flex: none;
    width: 24px;
    height: 24px;
    border-radius: 7px;
    color: var(--cat);
    background: color-mix(in srgb, var(--cat) 14%, transparent);
  }
  .name {
    font-weight: 500;
    white-space: nowrap;
  }
  .type {
    min-width: 0;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
    color: var(--text-3);
  }
  .badge {
    flex: none;
    padding: 1px 7px;
    border-radius: 999px;
    background: var(--surface-2);
    border: 1px solid var(--border);
    color: var(--text-2);
    font-size: 10.5px;
    white-space: nowrap;
  }
  .badge.project {
    color: var(--ok);
    border-color: color-mix(in srgb, var(--ok) 40%, var(--border));
  }
  .badge.pack {
    color: var(--accent);
    border-color: color-mix(in srgb, var(--accent) 40%, var(--border));
  }
  .acts {
    display: flex;
    align-items: center;
    flex-wrap: wrap;
    gap: var(--space-2);
    margin-left: auto;
    flex: none;
  }
  .ask {
    font-size: var(--text-xs);
    color: var(--text-2);
  }
  .dupbox {
    margin: 0 0 var(--space-2) 32px;
  }
  .cards {
    display: grid;
    grid-template-columns: repeat(2, minmax(0, 1fr));
    gap: var(--space-3);
  }
  .card {
    display: flex;
    flex-direction: column;
    gap: var(--space-2);
    padding: var(--space-4);
    border: 1px solid var(--border);
    border-radius: var(--radius-md);
    background: var(--surface-2);
    font-size: var(--text-sm);
    color: var(--text-2);
  }
  .card h3 {
    color: var(--text);
    font-size: var(--text-md);
  }
  .card p {
    margin: 0 0 var(--space-1);
    line-height: 1.5;
  }
  .card label {
    display: flex;
    flex-direction: column;
    gap: 4px;
  }
  .card .btn {
    align-self: flex-start;
    margin-top: auto;
  }
  .packs {
    display: flex;
    flex-direction: column;
    gap: var(--space-3);
  }
  .packs li {
    display: flex;
    flex-direction: column;
    gap: 6px;
    padding: var(--space-3);
    border: 1px solid var(--border);
    border-radius: var(--radius-md);
    font-size: var(--text-sm);
  }
  .head {
    display: flex;
    align-items: center;
    flex-wrap: wrap;
    gap: var(--space-2);
  }
  .head .name {
    font-weight: 600;
  }
  .url {
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
    color: var(--text-3);
  }
  .types {
    display: flex;
    flex-wrap: wrap;
    gap: 4px;
  }
  .chip {
    padding: 1px 7px;
    border-radius: var(--radius-sm);
    background: var(--surface-2);
    border: 1px solid var(--border);
    color: var(--text-2);
  }
  .deps {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: var(--space-2);
    font-size: var(--text-xs);
  }
  .dep-state.ok {
    color: var(--text-2);
  }
  .dep-state.busy {
    color: var(--accent);
  }
  .dep-state.error {
    color: var(--danger);
  }
  .dep-state.warn {
    color: var(--warn);
  }
  .desc {
    color: var(--text-2);
  }
  .blocked {
    margin: 0;
    color: var(--danger);
    font-size: var(--text-xs);
  }
  .warn {
    margin: 0;
    color: var(--warn);
    font-size: var(--text-xs);
  }
  .packs .acts {
    margin-left: 0;
  }
  .cats li label {
    display: flex;
    align-items: center;
    gap: var(--space-2);
    padding: 6px 4px;
    border-radius: var(--radius-sm);
    font-size: var(--text-sm);
    cursor: pointer;
  }
  .cats li label:hover {
    background: var(--surface-hover);
  }
  .cats .name {
    flex: 1;
  }
  .showall {
    margin-top: var(--space-3);
  }
</style>
