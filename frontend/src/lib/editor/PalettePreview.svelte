<script lang="ts">
  import { TriangleAlert, CircleCheck, CircleX, CircleMinus, ExternalLink } from '@lucide/svelte';
  import CodeEditor from './CodeEditor.svelte';
  import { CHECK_WORDS, checkHelp, detailLines, packHeading, updateChanges } from './packchecks';
  import type { Preview } from './paletteactions';

  let {
    preview,
    confirmLabel,
    busy = false,
    onconfirm,
    oncancel,
  }: {
    preview: Preview;
    confirmLabel: string;
    busy?: boolean;
    onconfirm: () => void;
    oncancel: () => void;
  } = $props();

  const source = $derived(
    preview.kind === 'file'
      ? preview.name
      : [preview.url, preview.ref ? `@ ${preview.ref}` : '', preview.commit ? `· ${preview.commit.slice(0, 10)}` : ''].filter(Boolean).join(' '),
  );
  const heading = $derived(preview.manifest ? packHeading(preview.name, preview.manifest) : null);
  const changes = $derived(preview.kind === 'update' ? updateChanges(preview) : []);
</script>

<div class="preview">
  <div class="meta">
    <span class="kind">{preview.kind === 'file' ? 'File' : preview.kind === 'git' ? 'Repository' : 'Update'}</span>
    <span class="mono src" title={source}>{source}</span>
  </div>

  {#if heading && preview.manifest}
    <header class="pack">
      <div class="title">
        <span class="pack-title">{heading.title}</span>
        <span class="mono muted">{heading.version}</span>
        <span class="badge">{heading.license}</span>
        {#if preview.manifest.pack.homepage}
          <a class="home" href={preview.manifest.pack.homepage} target="_blank" rel="noopener noreferrer"><ExternalLink size={12} /> homepage</a>
        {/if}
      </div>
      <p class="desc">{preview.manifest.pack.description}</p>
      {#if preview.manifest.pack.authors.length}<p class="muted">by {preview.manifest.pack.authors.join(', ')}</p>{/if}
      {#each changes as c (c)}<p class="change">{c}</p>{/each}
    </header>
  {/if}

  <p class="warning"><TriangleAlert size={15} /><span>{preview.warning}</span></p>

  {#if preview.checks?.length}
    <ul class="checks" aria-label="Checks">
      {#each preview.checks as c (c.id)}
        <li class="state-{c.state}">
          <span class="icon" title={CHECK_WORDS[c.state]}>
            {#if c.state === 'ok'}<CircleCheck size={14} />{:else if c.state === 'warning'}<TriangleAlert size={14} />{:else if c.state === 'error'}<CircleX size={14} />{:else}<CircleMinus size={14} />{/if}
            <span class="sr">{CHECK_WORDS[c.state]}</span>
          </span>
          <div class="check-body">
            <span class="check-label">{c.label}</span>
            {#each detailLines(c.detail) as line, i (i)}<span class="check-detail">{line}</span>{/each}
            {#if checkHelp(c)}<a class="check-help" href={checkHelp(c)} target="_blank" rel="noopener noreferrer">How to fix it</a>{/if}
          </div>
        </li>
      {/each}
    </ul>
  {/if}

  {#if preview.manifest?.downloads.length}
    <div class="changed">
      <span class="label">Downloaded later by its nodes</span>
      <ul>
        {#each preview.manifest.downloads as d (d.what)}<li>{d.what} <span class="kb">{d.size}</span>{#if d.when}<span class="kb">· {d.when}</span>{/if}</li>{/each}
      </ul>
    </div>
  {/if}

  {#if preview.widgets?.length}
    <div class="changed">
      <span class="label">Dashboard widgets, shown in isolated frames</span>
      <ul>
        {#each preview.widgets as w (w.name)}<li class="mono">{w.name}.html <span class="kb">{Math.max(1, Math.round(w.size / 1024))} KB</span></li>{/each}
      </ul>
    </div>
  {/if}
  {#if preview.requirements?.length || preview.restart}
    <div class="changed">
      {#if preview.requirements?.length}
        <span class="label">
          Python dependencies{preview.kind === 'update' && !preview.requirements_changed ? ' (unchanged)' : ''}, installed into the project
        </span>
        <ul>
          {#each preview.requirements as r (r)}<li class="mono">{r}</li>{/each}
        </ul>
      {/if}
      {#if preview.restart}
        <p class="removed">
          <TriangleAlert size={14} />
          <span>Its dependencies change while the old ones are in use: restart Wirefly after the update to finish it.</span>
        </p>
      {/if}
    </div>
  {/if}

  {#if preview.kind === 'update'}
    <div class="changed">
      <span class="label">Changed files</span>
      {#if preview.changed?.length}
        <ul>
          {#each preview.changed as f (f)}<li class="mono">{f}</li>{/each}
        </ul>
      {:else}
        <p class="none">No file changed.</p>
      {/if}
      {#if preview.removed_types?.length}
        <p class="removed">
          <TriangleAlert size={14} />
          <span>
            The update removes {preview.removed_types.length === 1 ? 'the node type' : 'the node types'}
            <b class="mono">{preview.removed_types.join(', ')}</b>: flows that use {preview.removed_types.length === 1 ? 'it' : 'them'}
            will show {preview.removed_types.length === 1 ? 'it' : 'them'} as unknown.
          </span>
        </p>
      {/if}
    </div>
  {/if}

  {#each preview.files as f (f.file)}
    <section class="file">
      <header>
        <span class="mono name">{f.file}</span>
        {#if f.ok}<span class="ok"><CircleCheck size={13} /> ok</span>{:else}<span class="bad"><CircleX size={13} /> refused</span>{/if}
      </header>

      {#if f.nodes.length}
        <ul class="nodes">
          {#each f.nodes as n (n.type)}
            <li><span>{n.label}</span> <span class="mono muted">{n.type}</span> <span class="muted">{n.category}</span></li>
          {/each}
        </ul>
      {:else}
        <p class="none">No node in this file.</p>
      {/if}

      {#if f.problems.length}
        <ul class="problems">
          {#each f.problems as p, i (i)}
            <li class={p.kind}>
              <TriangleAlert size={13} />
              <span>{p.line ? `line ${p.line}: ` : ''}{p.message}</span>
            </li>
          {/each}
        </ul>
      {/if}

      <CodeEditor value={f.code} onchange={() => {}} height={220} readonly />
    </section>
  {:else}
    {#if !preview.checks}<p class="none">Nothing to install: no node file found.</p>{/if}
  {/each}

  {#if !preview.ok && !preview.summary}
    <p class="refused">Not installable as it is: fix the problems in the repository or file first.</p>
  {/if}

  <div class="actions">
    {#if preview.summary}<span class="summary" class:refused={!preview.ok}>{preview.summary}</span>{/if}
    <button class="btn btn-ghost" onclick={oncancel} disabled={busy}>Cancel</button>
    <button class="btn btn-primary" onclick={onconfirm} disabled={!preview.ok || busy}>{busy ? 'Working…' : confirmLabel}</button>
  </div>
</div>

<style>
  .preview {
    display: flex;
    flex-direction: column;
    gap: var(--space-3);
    font-size: var(--text-sm);
  }
  .meta {
    display: flex;
    align-items: baseline;
    gap: var(--space-2);
    min-width: 0;
  }
  .kind {
    flex: none;
    font-size: var(--text-xs);
    font-weight: 700;
    letter-spacing: 0.04em;
    text-transform: uppercase;
    color: var(--accent);
  }
  .src {
    min-width: 0;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
    color: var(--text-2);
    font-size: var(--text-xs);
  }
  .warning {
    display: flex;
    gap: var(--space-2);
    align-items: flex-start;
    margin: 0;
    padding: var(--space-2) var(--space-3);
    border-radius: var(--radius-md);
    background: color-mix(in srgb, var(--warn) 12%, transparent);
    color: var(--text);
    line-height: 1.5;
  }
  .removed {
    display: flex;
    gap: 6px;
    align-items: flex-start;
    margin: 6px 0 0;
    color: var(--text);
    font-size: var(--text-sm);
  }
  .removed :global(svg) {
    flex: none;
    margin-top: 2px;
    color: var(--warn);
  }
  .warning :global(svg) {
    flex: none;
    margin-top: 2px;
    color: var(--warn);
  }
  .changed ul,
  .nodes,
  .problems {
    margin: 4px 0 0;
    padding: 0;
    list-style: none;
  }
  .changed .label {
    font-size: var(--text-xs);
    color: var(--text-3);
  }
  .changed li {
    font-size: var(--text-xs);
    color: var(--text-2);
  }
  .file {
    display: flex;
    flex-direction: column;
    gap: var(--space-2);
    padding: var(--space-3);
    border: 1px solid var(--border);
    border-radius: var(--radius-md);
  }
  .file header {
    display: flex;
    align-items: center;
    gap: var(--space-2);
  }
  .name {
    flex: 1;
    min-width: 0;
    overflow: hidden;
    text-overflow: ellipsis;
    font-weight: 600;
  }
  .ok,
  .bad {
    display: inline-flex;
    align-items: center;
    gap: 4px;
    font-size: var(--text-xs);
  }
  .ok {
    color: var(--ok);
  }
  .bad {
    color: var(--danger);
  }
  .nodes li {
    padding: 2px 0;
    color: var(--text-2);
  }
  .muted {
    color: var(--text-3);
    font-size: var(--text-xs);
  }
  .problems li {
    display: flex;
    gap: 6px;
    align-items: flex-start;
    padding: 2px 0;
    color: var(--danger);
  }
  .problems li.warning {
    color: var(--warn);
  }
  .problems li :global(svg) {
    flex: none;
    margin-top: 2px;
  }
  .none {
    margin: 0;
    color: var(--text-3);
  }
  .refused {
    margin: 0;
    color: var(--danger);
  }
  .actions {
    display: flex;
    justify-content: flex-end;
    align-items: center;
    gap: var(--space-2);
  }
  .summary {
    margin-right: auto;
    color: var(--ok);
    font-weight: 600;
  }
  .summary.refused {
    color: var(--danger);
  }
  .pack {
    display: flex;
    flex-direction: column;
    gap: 2px;
  }
  .pack .title {
    display: flex;
    align-items: baseline;
    flex-wrap: wrap;
    gap: var(--space-2);
  }
  .pack-title {
    font-size: var(--text-md, 1rem);
    font-weight: 700;
  }
  .badge {
    padding: 0 6px;
    border-radius: var(--radius-sm);
    border: 1px solid var(--border);
    font-size: var(--text-xs);
    color: var(--text-2);
  }
  .home {
    display: inline-flex;
    align-items: center;
    gap: 3px;
    font-size: var(--text-xs);
    color: var(--accent);
  }
  .desc,
  .change,
  .pack .muted {
    margin: 0;
  }
  .desc {
    color: var(--text-2);
  }
  .change {
    font-size: var(--text-xs);
    color: var(--text-2);
  }
  .checks {
    display: flex;
    flex-direction: column;
    gap: 2px;
    margin: 0;
    padding: var(--space-2) var(--space-3);
    list-style: none;
    border: 1px solid var(--border);
    border-radius: var(--radius-md);
  }
  .checks li {
    display: flex;
    gap: var(--space-2);
    align-items: flex-start;
    padding: 2px 0;
  }
  .checks .icon {
    flex: none;
    display: inline-flex;
    margin-top: 2px;
  }
  .checks li.state-ok .icon {
    color: var(--ok);
  }
  .checks li.state-warning .icon {
    color: var(--warn);
  }
  .checks li.state-error .icon {
    color: var(--danger);
  }
  .checks li.state-skipped {
    color: var(--text-3);
  }
  .check-label {
    color: var(--text);
  }
  .checks li.state-skipped .check-label {
    color: var(--text-3);
  }
  .check-body {
    display: flex;
    flex-direction: column;
    min-width: 0;
  }
  .check-detail {
    font-size: var(--text-xs);
    color: var(--text-2);
    overflow-wrap: anywhere;
  }
  .check-help {
    width: fit-content;
    font-size: var(--text-xs);
    color: var(--accent);
  }
  .checks li.state-error .check-detail {
    color: var(--danger);
  }
  .sr {
    position: absolute;
    width: 1px;
    height: 1px;
    overflow: hidden;
    clip: rect(0 0 0 0);
  }
  .kb {
    color: var(--text-3);
    margin-left: 4px;
  }
</style>
