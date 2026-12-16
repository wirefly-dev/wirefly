<script lang="ts">
  import { ChevronRight, Pencil, Plus, RotateCw, Trash2, HardDriveDownload, MemoryStick } from '@lucide/svelte';
  import { api, ApiError } from '../api';
  import { live } from '../stores/live.svelte';
  import JsonTree from './JsonTree.svelte';
  import { contextPath, formatValue, parseValue, type ContextRow, type ContextScope } from './contextvalue';

  let { scope, id = '', title, subtitle = '' }: { scope: ContextScope; id?: string; title: string; subtitle?: string } = $props();

  let open = $state(true);
  let rows = $state<ContextRow[]>([]);
  /** null: read; otherwise why it could not be (a node not deployed yet…) */
  let problem = $state<string | null>(null);
  let loading = $state(false);

  // one edit at a time: an existing key (its name), or a new one ('' + adding)
  let editing = $state<string | null>(null);
  let adding = $state(false);
  let newKey = $state('');
  let draft = $state('');
  let error = $state('');
  let saving = $state(false);
  // a delete (or "clear all") asks once more: the key it is armed for, '*' for every key
  let armed = $state<string | null>(null);
  let disarm: ReturnType<typeof setTimeout> | undefined;

  const rev = $derived(live.contextRev.get(`${scope}:${scope === 'global' ? '' : id}`) ?? 0);

  async function load() {
    loading = true;
    try {
      rows = (await api.get<{ values: ContextRow[] }>(contextPath(scope, id))).values;
      problem = null;
    } catch (e) {
      rows = [];
      problem = e instanceof ApiError && e.status === 404 ? 'Not deployed yet: deploy to see what it keeps.' : `Could not read it: ${e instanceof Error ? e.message : e}`;
    } finally {
      loading = false;
    }
  }

  $effect(() => {
    void rev;
    void scope;
    void id;
    load();
  });

  // another node, another tab: whatever was being typed belonged to the previous one
  $effect.pre(() => {
    void id;
    cancel();
  });

  function startEdit(row: ContextRow) {
    adding = false;
    editing = row.key;
    draft = formatValue(row.value);
    error = '';
  }

  function startAdd() {
    editing = null;
    adding = true;
    open = true;
    newKey = '';
    draft = '';
    error = '';
  }

  function cancel() {
    editing = null;
    adding = false;
    error = '';
  }

  async function save() {
    const key = adding ? newKey.trim() : editing;
    if (!key) {
      error = 'Give the key a name';
      return;
    }
    if (adding && rows.some((r) => r.key === key)) {
      error = `“${key}” exists already: edit it instead`;
      return;
    }
    const parsed = parseValue(draft);
    if (!parsed.ok) {
      error = parsed.error;
      return;
    }
    saving = true;
    try {
      rows = (await api.put<{ values: ContextRow[] }>(contextPath(scope, id, key), { value: parsed.value })).values;
      cancel();
    } catch (e) {
      error = e instanceof Error ? e.message : String(e);
    } finally {
      saving = false;
    }
  }

  function arm(what: string) {
    clearTimeout(disarm);
    armed = what;
    disarm = setTimeout(() => (armed = null), 3000);
  }

  async function remove(key: string | null) {
    const what = key ?? '*';
    if (armed !== what) {
      arm(what);
      return;
    }
    armed = null;
    try {
      rows = (await api.del<{ values: ContextRow[] }>(contextPath(scope, id, key ?? undefined))).values;
      if (editing === key || key === null) cancel();
    } catch (e) {
      live.toast(`Could not delete: ${e instanceof Error ? e.message : e}`, 'error');
    }
  }

  function keydown(e: KeyboardEvent) {
    if (e.key === 'Escape') {
      e.preventDefault();
      cancel();
    } else if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) {
      e.preventDefault();
      save();
    }
  }
</script>

{#snippet editor()}
  <!-- svelte-ignore a11y_no_static_element_interactions -->
  <div class="edit" onkeydown={keydown}>
    {#if adding}
      <!-- svelte-ignore a11y_autofocus -->
      <input class="key-input" placeholder="Key" bind:value={newKey} autofocus aria-label="Key" />
    {/if}
    <!-- svelte-ignore a11y_autofocus -->
    <textarea
      bind:value={draft}
      rows={Math.min(12, Math.max(2, draft.split('\n').length))}
      placeholder={'JSON, or text: 42, true, [1, 2], {"on": true}, hello'}
      aria-label="Value"
      spellcheck="false"
      autofocus={!adding}
    ></textarea>
    {#if error}<div class="error">{error}</div>{/if}
    <div class="edit-bar">
      <span class="hint">JSON, or text · Ctrl+Enter</span>
      <button class="btn" onclick={cancel}>Cancel</button>
      <button class="btn primary" onclick={save} disabled={saving}>{adding ? 'Add' : 'Save'}</button>
    </div>
  </div>
{/snippet}

<section class="section">
  <header>
    <button class="title" onclick={() => (open = !open)} aria-expanded={open}>
      <span class="caret" class:open><ChevronRight size={13} /></span>
      <span class="name">{title}</span>
      {#if subtitle}<span class="sub" title={subtitle}>{subtitle}</span>{/if}
      {#if !problem}<span class="count">{rows.length}</span>{/if}
    </button>
    {#if !problem}
      <button class="icon-btn" title="Add a key" aria-label="Add a key to {title}" onclick={startAdd}><Plus size={14} /></button>
      <button class="icon-btn" class:spin={loading} title="Read again" aria-label="Read {title} again" onclick={load}><RotateCw size={13} /></button>
      {#if rows.length}
        <button
          class="icon-btn danger"
          class:armed={armed === '*'}
          title={armed === '*' ? 'Click again to delete every key' : 'Delete every key'}
          aria-label="Delete every key of {title}"
          onclick={() => remove(null)}
        >
          {#if armed === '*'}<span class="armed-text">Clear all?</span>{:else}<Trash2 size={13} />{/if}
        </button>
      {/if}
    {/if}
  </header>

  {#if open}
    <div class="body">
      {#if problem}
        <p class="empty">{problem}</p>
      {:else}
        {#if adding}{@render editor()}{/if}
        {#each rows as row (row.key)}
          <div class="row" class:editing={editing === row.key}>
            <div class="row-head">
              <span class="key" title={row.key}>{row.key}</span>
              <span
                class="where"
                title={row.stored ? 'Saved: kept when Wirefly restarts' : 'Not JSON: kept in memory only, gone when Wirefly restarts'}
              >
                {#if row.stored}<HardDriveDownload size={12} />{:else}<MemoryStick size={12} />{/if}
              </span>
              <span class="spacer"></span>
              {#if row.editable}
                <button class="icon-btn small" title="Edit" aria-label="Edit {row.key}" onclick={() => startEdit(row)}><Pencil size={12} /></button>
              {/if}
              <button
                class="icon-btn small danger"
                class:armed={armed === row.key}
                title={armed === row.key ? 'Click again to delete' : 'Delete'}
                aria-label="Delete {row.key}"
                onclick={() => remove(row.key)}
              >
                {#if armed === row.key}<span class="armed-text">Delete?</span>{:else}<Trash2 size={12} />{/if}
              </button>
            </div>
            {#if editing === row.key}
              {@render editor()}
            {:else}
              <div class="value" class:memory={!row.stored}><JsonTree value={row.value} /></div>
            {/if}
          </div>
        {:else}
          {#if !adding}<p class="empty">Nothing kept yet.</p>{/if}
        {/each}
      {/if}
    </div>
  {/if}
</section>

<style>
  .section {
    border-bottom: 1px solid var(--border);
  }
  header {
    display: flex;
    align-items: center;
    gap: 2px;
    padding: var(--space-2) var(--space-2) var(--space-2) var(--space-3);
  }
  .title {
    flex: 1;
    min-width: 0;
    display: flex;
    align-items: center;
    gap: 6px;
    padding: 0;
    border: 0;
    background: none;
    color: var(--text);
    font-size: var(--text-sm);
    font-weight: 600;
    text-align: left;
  }
  .caret {
    display: flex;
    color: var(--text-3);
    transition: rotate var(--dur-fast) var(--ease);
  }
  .caret.open {
    rotate: 90deg;
  }
  .name {
    white-space: nowrap;
  }
  .sub {
    min-width: 0;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
    color: var(--text-3);
    font-weight: 450;
  }
  .count {
    padding: 0 6px;
    border-radius: 999px;
    background: var(--surface-3);
    color: var(--text-2);
    font-size: var(--text-xs);
    font-weight: 550;
  }
  .icon-btn {
    display: grid;
    place-items: center;
    min-width: 26px;
    height: 26px;
    padding: 0 4px;
    border: 0;
    border-radius: var(--radius-sm);
    background: none;
    color: var(--text-2);
  }
  .icon-btn.small {
    min-width: 22px;
    height: 22px;
  }
  .icon-btn:hover {
    background: var(--surface-hover);
    color: var(--text);
  }
  .icon-btn.danger:hover,
  .icon-btn.armed {
    color: var(--danger);
  }
  .icon-btn.armed {
    background: color-mix(in srgb, var(--danger) 12%, transparent);
  }
  .armed-text {
    font-size: var(--text-xs);
    font-weight: 600;
    white-space: nowrap;
  }
  .spin :global(svg) {
    animation: spin 0.8s linear infinite;
  }
  @keyframes spin {
    to {
      rotate: 360deg;
    }
  }
  .body {
    padding: 0 var(--space-3) var(--space-3);
  }
  .empty {
    margin: 0;
    color: var(--text-3);
    font-size: var(--text-sm);
  }
  .row {
    padding: 4px 0;
    border-top: 1px solid color-mix(in srgb, var(--border) 60%, transparent);
  }
  .row:first-child {
    border-top: 0;
  }
  .row-head {
    display: flex;
    align-items: center;
    gap: 6px;
    min-height: 22px;
  }
  .key {
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
    font-family: var(--font-mono);
    font-size: 12px;
    font-weight: 600;
  }
  .where {
    display: flex;
    color: var(--text-3);
  }
  .spacer {
    flex: 1;
  }
  .value {
    overflow-x: auto;
  }
  /* not JSON: what is shown is a description of the object, not a text it holds */
  .value.memory {
    font-style: italic;
    opacity: 0.75;
  }
  .edit {
    display: flex;
    flex-direction: column;
    gap: 6px;
    padding: 4px 0;
  }
  .key-input,
  textarea {
    width: 100%;
    box-sizing: border-box;
    padding: 6px 8px;
    border: 1px solid var(--border);
    border-radius: var(--radius-sm);
    background: var(--surface);
    color: var(--text);
    font-family: var(--font-mono);
    font-size: 12px;
  }
  textarea {
    resize: vertical;
  }
  .key-input:focus,
  textarea:focus {
    outline: 0;
    border-color: var(--accent);
  }
  .error {
    color: var(--danger);
    font-size: var(--text-xs);
  }
  .edit-bar {
    display: flex;
    align-items: center;
    gap: 6px;
  }
  .hint {
    flex: 1;
    color: var(--text-3);
    font-size: var(--text-xs);
  }
  .btn {
    height: 26px;
    padding: 0 10px;
    border: 1px solid var(--border);
    border-radius: var(--radius-sm);
    background: var(--surface);
    color: var(--text);
    font-size: var(--text-xs);
    font-weight: 550;
  }
  .btn.primary {
    border-color: var(--accent);
    background: var(--accent);
    color: var(--accent-contrast);
  }
  .btn:disabled {
    opacity: 0.6;
  }
</style>
