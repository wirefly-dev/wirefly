<script lang="ts">
  import { fade, scale } from 'svelte/transition';
  import { FileUp, X, TriangleAlert, Info, CircleCheck, Workflow, Boxes } from '@lucide/svelte';
  import { api } from '../api';
  import { flows, type ClipboardData, type FileSubflow, type ImportResult } from '../stores/flows.svelte';
  import { live } from '../stores/live.svelte';
  import SubflowChoices from './SubflowChoices.svelte';
  import type { Choice } from './reimport';

  let { onclose }: { onclose: () => void } = $props();

  let text = $state('');
  let busy = $state(false);
  let error = $state('');
  let result = $state<ImportResult | null>(null);
  /** a Wirefly flow file (YAML of a project's flows/ or a pack's examples/): added as one new tab */
  let tab = $state<{ title: string; missing: string[]; nodes: number; tab: ClipboardData | null; subflows: FileSubflow[] } | null>(
    null,
  );
  let choices = $state<Record<string, Choice>>({});
  let blocked = $state(false);
  let fileInput = $state<HTMLInputElement>();

  const warnings = $derived(result?.report.filter((r) => r.level === 'warning') ?? []);
  const infos = $derived(result?.report.filter((r) => r.level !== 'warning') ?? []);

  async function convert() {
    error = '';
    result = null;
    let data: unknown = null;
    try {
      data = JSON.parse(text);
    } catch {
      // not JSON: a Wirefly flow file (YAML)
    }
    busy = true;
    try {
      // Node-RED exports a list (or {flows: […]}); anything else is read as a Wirefly flow file
      const nodeRed = Array.isArray(data) || (data !== null && typeof data === 'object' && 'flows' in data);
      if (nodeRed) result = await api.post<ImportResult>('/api/import/node-red', { flows: data, taken: flows.allIds() });
      else tab = await api.post('/api/import/wirefly', { text });
    } catch (e) {
      error = e instanceof Error ? e.message : String(e);
    } finally {
      busy = false;
    }
  }

  async function pick(e: Event) {
    const file = (e.currentTarget as HTMLInputElement).files?.[0];
    if (!file) return;
    text = await file.text();
    await convert();
  }

  function addTab() {
    if (!tab) return;
    flows.addFromFile(tab.title, tab.tab, tab.subflows, choices);
    const what = tab.tab ? 'as a new tab' : 'as a subflow';
    live.toast(`“${tab.title}” added ${what} — check its settings, then Deploy`, tab.missing.length ? 'warning' : 'success', 5);
    onclose();
  }

  function add() {
    if (!result) return;
    flows.importConverted(result);
    live.toast(
      `Imported ${result.stats.nodes} nodes — review the warnings, then Deploy`,
      warnings.length ? 'warning' : 'success',
      5,
    );
    onclose();
  }
</script>

<svelte:window onkeydown={(e) => e.key === 'Escape' && onclose()} />

<div class="overlay" transition:fade={{ duration: 120 }} onclick={onclose} role="presentation"></div>
<div class="dialog" role="dialog" aria-modal="true" aria-label="Import flows" transition:scale={{ start: 0.97, duration: 150 }}>
  <header>
    <FileUp size={18} />
    <h2>Import flows</h2>
    <button class="btn btn-ghost btn-icon" aria-label="Close" onclick={onclose}><X size={16} /></button>
  </header>

  {#if tab}
    <div class="body">
      <div class="stats">
        <div><Workflow size={15} /> <b>{tab.title}</b></div>
        <div><CircleCheck size={15} /> <b>{tab.nodes}</b> nodes</div>
        {#if tab.subflows.length}<div><Boxes size={15} /> <b>{tab.subflows.length}</b> subflow{tab.subflows.length === 1 ? '' : 's'}</div>{/if}
      </div>
      <SubflowChoices tab={tab.tab} subflows={tab.subflows} bind:choices bind:blocked />
      {#if tab.missing.length}
        <p class="error">
          <TriangleAlert size={14} /> Needs node types that are not installed: {tab.missing.join(', ')}. Install their pack
          from Manage palette, or the nodes stay unknown.
        </p>
      {/if}
    </div>
    <footer>
      <button class="btn btn-ghost" onclick={() => (tab = null)}>Back</button>
      <span class="grow"></span>
      <button class="btn btn-ghost" onclick={onclose}>Cancel</button>
      <button class="btn btn-primary" disabled={!tab.nodes || blocked} onclick={addTab}>{tab.tab ? 'Add as a new tab' : 'Import the subflow'}</button>
    </footer>
  {:else if !result}
    <div class="body">
      <p class="hint">
        A <b>Wirefly flow file</b>: a tab's <code>.yaml</code> from a project's <code>flows/</code> folder or a pack's
        <code>examples/</code>. Or <b>Node-RED flows</b>: in Node-RED, <b>Menu → Export</b>, <b>JSON</b>, then copy it here —
        or pick a <code>flows.json</code> file. Nothing is deployed until you press Deploy.
      </p>
      <textarea bind:value={text} placeholder={'[{"id": "…", "type": "tab", …}]'} spellcheck="false"></textarea>
      {#if error}<p class="error">{error}</p>{/if}
    </div>
    <footer>
      <input type="file" accept=".json,.yaml,.yml,application/json" bind:this={fileInput} onchange={pick} hidden />
      <button class="btn" onclick={() => fileInput?.click()}>Choose file…</button>
      <span class="grow"></span>
      <button class="btn btn-ghost" onclick={onclose}>Cancel</button>
      <button class="btn btn-primary" disabled={!text.trim() || busy} onclick={convert}>{busy ? 'Converting…' : 'Convert'}</button>
    </footer>
  {:else}
    <div class="body">
      <div class="stats">
        <div><Workflow size={15} /> <b>{result.stats.tabs}</b> flow{result.stats.tabs === 1 ? '' : 's'}</div>
        <div><Boxes size={15} /> <b>{result.stats.subflows}</b> subflow{result.stats.subflows === 1 ? '' : 's'}</div>
        <div><CircleCheck size={15} /> <b>{result.stats.nodes}</b> nodes</div>
        <div class:warn={warnings.length}><TriangleAlert size={15} /> <b>{warnings.length}</b> to review</div>
      </div>
      <ul class="report">
        {#each warnings as r, i (i)}
          <li class="warning"><TriangleAlert size={13} /><span><b>{r.node}</b> {r.message}</span></li>
        {/each}
        {#each infos as r, i (i)}
          <li><Info size={13} /><span><b>{r.node}</b> {r.message}</span></li>
        {/each}
        {#if !result.report.length}
          <li class="ok"><CircleCheck size={13} /><span>Everything converted to equivalent Wirefly nodes.</span></li>
        {/if}
      </ul>
    </div>
    <footer>
      <button class="btn btn-ghost" onclick={() => (result = null)}>Back</button>
      <span class="grow"></span>
      <button class="btn btn-ghost" onclick={onclose}>Cancel</button>
      <button class="btn btn-primary" disabled={!result.stats.nodes} onclick={add}>Add to project</button>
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
    top: 10vh;
    left: 50%;
    translate: -50% 0;
    width: min(680px, calc(100vw - 32px));
    max-height: 80vh;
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
  .body {
    flex: 1;
    min-height: 0;
    overflow-y: auto;
    padding: var(--space-4);
  }
  .hint {
    margin: 0 0 var(--space-3);
    color: var(--text-2);
    font-size: var(--text-sm);
  }
  code {
    font-family: var(--font-mono);
    font-size: 0.92em;
  }
  textarea {
    width: 100%;
    height: 240px;
    padding: 10px 12px;
    border: 1px solid var(--border);
    border-radius: var(--radius-md);
    background: var(--surface-2);
    color: var(--text);
    font-family: var(--font-mono);
    font-size: var(--text-xs);
    resize: vertical;
  }
  textarea:focus {
    outline: 0;
    border-color: var(--accent);
    box-shadow: 0 0 0 3px var(--accent-soft);
  }
  .error {
    margin: var(--space-2) 0 0;
    color: var(--danger);
    font-size: var(--text-sm);
  }
  footer {
    display: flex;
    align-items: center;
    gap: var(--space-2);
    padding: var(--space-3) var(--space-4);
    border-top: 1px solid var(--border);
  }
  .grow {
    flex: 1;
  }
  .stats {
    display: grid;
    grid-template-columns: repeat(4, 1fr);
    gap: var(--space-2);
    margin-bottom: var(--space-4);
  }
  .stats div {
    display: flex;
    align-items: center;
    gap: 6px;
    padding: 10px 12px;
    border: 1px solid var(--border);
    border-radius: var(--radius-md);
    background: var(--surface-2);
    color: var(--text-2);
    font-size: var(--text-sm);
  }
  .stats b {
    color: var(--text);
  }
  .stats .warn {
    border-color: color-mix(in srgb, var(--warn) 45%, var(--border));
    color: var(--warn);
  }
  .report {
    margin: 0;
    padding: 0;
    list-style: none;
    font-size: var(--text-sm);
  }
  .report li {
    display: flex;
    gap: 8px;
    padding: 7px 4px;
    border-bottom: 1px solid var(--border);
    color: var(--text-2);
  }
  .report li :global(svg) {
    flex: none;
    margin-top: 3px;
    color: var(--text-3);
  }
  .report li.warning :global(svg) {
    color: var(--warn);
  }
  .report li.ok :global(svg) {
    color: var(--ok);
  }
  .report b {
    color: var(--text);
    font-weight: 600;
  }
  @media (max-width: 600px) {
    .stats {
      grid-template-columns: repeat(2, 1fr);
    }
  }
</style>
