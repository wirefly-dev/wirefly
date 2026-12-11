<script lang="ts">
  import { onMount } from 'svelte';
  import { Save, Download, Trash2, Code2, Circle, LayoutTemplate, Lock, Pencil, TriangleAlert } from '@lucide/svelte';
  import { imageToSnippet } from './imagedrop';
  import { studio } from '../stores/studio.svelte';
  import CodeEditor from '../editor/CodeEditor.svelte';
  import FileList from './FileList.svelte';
  import Preview from './Preview.svelte';
  import TestBench from './TestBench.svelte';
  import { ui } from '../stores/ui.svelte';
  import { htmlWidgets } from '../stores/htmlwidgets.svelte';

  let confirmDelete = $state(false);
  let renaming = $state<string | null>(null);
  const WARN_BYTES = 500 * 1024;
  const htmlBytes = $derived(studio.mode === 'widget' ? new Blob([studio.html]).size : 0);
  const widgetPath = $derived.by(() => {
    const [pack, name] = studio.widget?.includes('/') ? studio.widget.split('/') : [null, studio.widget];
    return pack ? `nodes/packs/${pack}/widgets/${name}.html` : `widgets/${name}.html`;
  });

  async function rename() {
    const to = renaming?.trim();
    renaming = null;
    if (to) await studio.renameWidget(to).catch((e) => alert(e instanceof Error ? e.message : e));
  }

  onMount(async () => {
    htmlWidgets.refreshList();
    await studio.refresh();
    if (!studio.current && studio.files.length) await studio.open(studio.files[0].name);
  });

  const markers = $derived(
    (studio.report?.problems ?? [])
      .filter((p) => p.line)
      .map((p) => ({ line: p.line!, column: p.column, message: p.message, severity: p.kind === 'warning' ? ('warning' as const) : ('error' as const) })),
  );
  // runtime errors from the last test run are underlined too
  const runMarkers = $derived(
    (studio.result?.events ?? [])
      .filter((e) => e.kind === 'error' && e.line)
      .map((e) => {
        const err = e as { line: number; message: string };
        return { line: err.line, message: `test run: ${err.message}`, severity: 'error' as const };
      }),
  );
</script>

{#if ui.phone}
  <!-- On a phone the studio only shows code: writing a node needs a keyboard and a wide screen. -->
  <div class="studio-phone">
    <div class="toolbar">
      <select
        class="input pick"
        aria-label="File"
        value={studio.mode === 'widget' ? `w:${studio.widget ?? ''}` : `n:${studio.current ?? ''}`}
        onchange={(e) => {
          const v = e.currentTarget.value;
          if (v.startsWith('w:')) studio.openWidget(v.slice(2));
          else studio.open(v.slice(2));
        }}
      >
        {#if studio.files.length}
          <optgroup label="Nodes">
            {#each studio.files as f (f.name)}
              <option value="n:{f.name}">nodes/{f.name}.py</option>
            {/each}
          </optgroup>
        {/if}
        {#if htmlWidgets.list.length}
          <optgroup label="Widgets">
            {#each htmlWidgets.list as w (w.name)}
              <option value="w:{w.name}">{w.name}.html</option>
            {/each}
          </optgroup>
        {/if}
      </select>
      <span class="ro"><Lock size={13} /> read-only</span>
    </div>
    <div class="editor">
      {#if studio.mode === 'widget' && studio.widget}
        {#key studio.widget}
          <CodeEditor value={studio.html} format="html" onchange={() => {}} readonly height="100%" />
        {/key}
      {:else if studio.current}
        {#key studio.current}
          <CodeEditor value={studio.code} onchange={() => {}} readonly {markers} height="100%" />
        {/key}
      {:else}
        <div class="welcome">
          <Code2 size={34} strokeWidth={1.4} />
          <h2>Node Studio</h2>
          <p>No custom node yet. Nodes and widgets are written on a computer; here you can read them.</p>
        </div>
      {/if}
    </div>
  </div>
{:else}
<div class="studio" class:widget-mode={studio.mode === 'widget'}>
  <FileList />

  <div class="center">
    {#if studio.mode === 'widget' && studio.widget}
      <div class="toolbar">
        <LayoutTemplate size={15} />
        {#if renaming !== null}
          <!-- svelte-ignore a11y_autofocus -->
          <input
            class="input mono rename"
            bind:value={renaming}
            autofocus
            onkeydown={(e) => (e.key === 'Enter' ? rename() : e.key === 'Escape' && (renaming = null))}
            onblur={rename}
          />
        {:else}
          <span class="file mono">{widgetPath}</span>
        {/if}
        {#if studio.htmlDirty}<span class="dirty" title="Unsaved changes"><Circle size={8} fill="currentColor" /></span>{/if}
        {#if htmlBytes > WARN_BYTES}
          <span class="size" title="Widgets are refused above 2 MB: prefer SVG, or smaller images">
            <TriangleAlert size={13} /> {(htmlBytes / 1024).toFixed(0)} KB
          </span>
        {/if}
        <span class="spacer"></span>
        {#if studio.widgetReadonly}
          <span class="ro"><Lock size={13} /> from a pack, read-only</span>
        {:else}
          <button class="btn btn-ghost btn-icon" title="Rename" onclick={() => (renaming = studio.widget)}><Pencil size={14} /></button>
          {#if confirmDelete}
            <button class="btn danger" onclick={() => ((confirmDelete = false), studio.removeWidget())}>Delete widget?</button>
            <button class="btn btn-ghost" onclick={() => (confirmDelete = false)}>Cancel</button>
          {:else}
            <button class="btn btn-ghost btn-icon" title="Delete widget" onclick={() => (confirmDelete = true)}><Trash2 size={14} /></button>
          {/if}
          <button class="btn" class:btn-primary={studio.htmlDirty} disabled={studio.saving} onclick={() => studio.saveWidget()} title="Save (Ctrl+S)">
            <Save size={14} /> Save
          </button>
        {/if}
      </div>
      <div class="editor">
        {#key studio.widget}
          <CodeEditor
            value={studio.html}
            format="html"
            onchange={(v) => (studio.html = v)}
            onsave={() => studio.saveWidget()}
            readonly={studio.widgetReadonly}
            ondropfile={imageToSnippet}
            height="100%"
          />
        {/key}
      </div>
    {:else if studio.current}
      <div class="toolbar">
        <Code2 size={15} />
        <span class="file mono">nodes/{studio.current}.py</span>
        {#if studio.dirty}<span class="dirty" title="Unsaved changes"><Circle size={8} fill="currentColor" /></span>{/if}
        <span class="spacer"></span>
        <a class="btn btn-ghost" href="/api/studio/nodes/{studio.current}/export" download title="Download a pip-installable plugin (zip)">
          <Download size={14} /> Export as plugin
        </a>
        {#if confirmDelete}
          <button class="btn danger" onclick={() => ((confirmDelete = false), studio.remove())}>Delete file?</button>
          <button class="btn btn-ghost" onclick={() => (confirmDelete = false)}>Cancel</button>
        {:else}
          <button class="btn btn-ghost btn-icon" title="Delete node file" onclick={() => (confirmDelete = true)}><Trash2 size={14} /></button>
        {/if}
        <button class="btn" class:btn-primary={studio.dirty} disabled={studio.saving} onclick={() => studio.save()} title="Save (Ctrl+S)">
          <Save size={14} /> Save
        </button>
      </div>
      <div class="editor">
        {#key studio.current}
          <CodeEditor
            value={studio.code}
            onchange={(v) => studio.setCode(v)}
            onsave={() => studio.save()}
            markers={[...markers, ...runMarkers]}
            reveal={studio.reveal}
            height="100%"
          />
        {/key}
      </div>
    {:else}
      <div class="welcome">
        <Code2 size={34} strokeWidth={1.4} />
        <h2>Node Studio</h2>
        <p>
          Write your own nodes in Python, see them as they will appear in the editor, and test them —
          without leaving Wirefly. Nodes are saved in the project's <code>nodes/</code> folder and appear in the
          palette as soon as they are valid.
        </p>
        <p class="sub">Create one with <b>+</b> in the left panel.</p>
      </div>
    {/if}
  </div>

  <Preview />

  {#if studio.mode !== 'widget'}
    <div class="bottom">
      <TestBench />
    </div>
  {/if}
</div>
{/if}

<style>
  .studio-phone {
    display: flex;
    flex-direction: column;
    height: 100%;
    background: var(--bg);
    padding-bottom: env(safe-area-inset-bottom);
  }
  .studio-phone .pick {
    flex: 1;
    min-width: 0;
    height: 32px;
  }
  .studio {
    display: grid;
    grid-template-columns: 220px minmax(0, 1fr) 340px;
    grid-template-rows: minmax(0, 1fr) minmax(220px, 38%);
    height: 100%;
    background: var(--bg);
  }
  .studio > :global(.files) {
    grid-row: 1 / 3;
  }
  .studio.widget-mode > .center,
  .studio.widget-mode > :global(.preview) {
    grid-row: 1 / 3;
  }
  .rename {
    height: 28px;
    width: 220px;
  }
  .size,
  .ro {
    display: inline-flex;
    align-items: center;
    gap: 4px;
    font-size: var(--text-xs);
  }
  .size {
    color: var(--warn);
  }
  .ro {
    color: var(--text-3);
  }
  .center {
    display: flex;
    flex-direction: column;
    min-width: 0;
    min-height: 0;
  }
  .bottom {
    grid-column: 2 / 4;
    display: grid;
    min-height: 0;
  }
  .toolbar {
    display: flex;
    align-items: center;
    gap: var(--space-2);
    height: 44px;
    padding: 0 var(--space-3);
    border-bottom: 1px solid var(--border);
    background: var(--surface);
    color: var(--text-2);
  }
  .file {
    font-size: 12.5px;
    color: var(--text);
  }
  .dirty {
    display: flex;
    color: var(--accent);
  }
  .spacer {
    flex: 1;
  }
  a.btn {
    text-decoration: none;
  }
  .danger {
    border-color: var(--danger);
    color: var(--danger);
  }
  .editor {
    flex: 1;
    min-height: 0;
    padding: var(--space-2);
  }
  .editor :global(.code) {
    border-radius: var(--radius-md);
  }
  .welcome {
    display: flex;
    flex-direction: column;
    align-items: center;
    justify-content: center;
    gap: var(--space-2);
    height: 100%;
    max-width: 520px;
    margin: 0 auto;
    padding: var(--space-5);
    text-align: center;
    color: var(--text-2);
  }
  .welcome h2 {
    margin: var(--space-2) 0 0;
    color: var(--text);
  }
  .welcome p {
    margin: 0;
    font-size: var(--text-sm);
    line-height: 1.6;
  }
  .welcome .sub {
    color: var(--text-3);
  }
  code {
    font-family: var(--font-mono);
    font-size: 12px;
  }
</style>
