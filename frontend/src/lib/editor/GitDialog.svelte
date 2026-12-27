<script lang="ts">
  import { fade, scale } from 'svelte/transition';
  import { Workflow, FolderGit2, X, GitCommitHorizontal, ArrowUp, ArrowDown, TriangleAlert, GitBranch, LoaderCircle, KeyRound, Copy } from '@lucide/svelte';
  import { api } from '../api';
  import { flows } from '../stores/flows.svelte';
  import { live } from '../stores/live.svelte';
  import GitDiff from './GitDiff.svelte';
  import { ago, changeMark, overSsh, type GitStatus } from './git';

  let { onclose }: { onclose: () => void } = $props();

  let st = $state<GitStatus | null>(null);
  let failed = $state('');
  let error = $state('');
  let busy = $state<'' | 'init' | 'commit' | 'push' | 'pull' | 'remote' | 'key'>('');
  let message = $state('');
  let remote = $state('');
  let editingRemote = $state(false);
  let comparing = $state<'' | 'commit' | 'pull'>('');

  async function load() {
    try {
      st = await api.get<GitStatus>('/api/git');
      remote = st.remote ?? '';
      failed = '';
    } catch (e) {
      failed = e instanceof Error ? e.message : String(e);
    }
  }
  $effect(() => {
    load();
  });

  async function act(what: typeof busy, run: () => Promise<unknown>, done?: string) {
    busy = what;
    error = '';
    try {
      await run();
      if (done) live.toast(done, 'success', 3);
      await load();
    } catch (e) {
      error = e instanceof Error ? e.message : String(e);
    } finally {
      busy = '';
    }
  }

  const commit = () =>
    act('commit', async () => {
      await api.post('/api/git/commit', { message });
      message = '';
    }, 'Committed');
  const saveRemote = () =>
    act('remote', async () => {
      await api.put('/api/git/remote', { url: remote });
      editingRemote = false;
    });
  const push = () => act('push', () => api.post('/api/git/push'), 'Pushed');
  const pull = () =>
    act('pull', async () => {
      const r = await api.post<{ deploy?: { rev: number } }>('/api/git/pull');
      live.toast(r.deploy ? 'Pulled, and the new flows deployed' : 'Already up to date', 'success', 4);
    });
  const makeKey = () => act('key', () => api.post('/api/git/ssh-key'));
  const copyKey = () =>
    navigator.clipboard?.writeText(st?.ssh_key ?? '').then(
      () => live.toast('Public key copied', 'success', 2),
      () => {},
    );
  const init = () => act('init', () => api.post('/api/git/init'), 'Repository created');

  function keydown(e: KeyboardEvent) {
    if (e.key === 'Escape') onclose();
  }
</script>

<svelte:window onkeydown={keydown} />

<div class="overlay" transition:fade={{ duration: 120 }} onclick={onclose} role="presentation"></div>
<div class="dialog" role="dialog" aria-modal="true" aria-label="Version control" transition:scale={{ start: 0.97, duration: 150 }}>
  <header>
    <FolderGit2 size={18} />
    <h2>Version control</h2>
    {#if st?.repository && st.branch}<span class="branch"><GitBranch size={13} /> {st.branch}</span>{/if}
    <button class="icon-btn" onclick={onclose} aria-label="Close"><X size={16} /></button>
  </header>

  {#if failed}
    <p class="empty">Could not read the repository: {failed}</p>
  {:else if !st}
    <p class="empty">Loading…</p>
  {:else if !st.available}
    <p class="empty">git is not installed on the server running Wirefly: install it to keep the project in a repository.</p>
  {:else if !st.repository}
    <div class="intro">
      <p>
        Keep this project in a <b>git repository</b>: each commit is a version of the flows, the dashboard and the code files,
        that you can push to GitHub, GitLab or any server, and pull on another Wirefly.
      </p>
      <p class="muted">Passwords (<code>secrets.yaml</code>) and accounts (<code>auth.yaml</code>) stay out of it.</p>
      {#if error}<p class="error" role="alert">{error}</p>{/if}
      <button class="btn btn-primary" onclick={init} disabled={!!busy}>
        {#if busy === 'init'}<LoaderCircle size={15} class="spin" />{:else}<FolderGit2 size={15} />{/if} Create a repository
      </button>
    </div>
  {:else}
    <div class="body">
      <section class="left">
        {#if !st.own}
          <p class="note">The project is a folder of the repository <code>{st.toplevel}</code>: only its own files are committed.</p>
        {/if}
        {#if st.tracked_secrets.length}
          <p class="note warn">
            <TriangleAlert size={14} /> git tracks <code>{st.tracked_secrets.join(', ')}</code>, which hold passwords: remove it
            from the repository before committing.
          </p>
        {/if}

        <div class="remote">
          <span class="label">Remote</span>
          {#if editingRemote || !st.remote}
            <input
              class="input"
              bind:value={remote}
              placeholder="git@github.com:me/my-flows.git"
              aria-label="Remote URL"
              onkeydown={(e) => e.key === 'Enter' && saveRemote()}
            />
            <button class="btn btn-sm" onclick={saveRemote} disabled={busy === 'remote'}>Save</button>
            {#if st.remote}<button class="btn btn-ghost btn-sm" onclick={() => ((editingRemote = false), (remote = st?.remote ?? ''))}>Cancel</button>{/if}
          {:else}
            <code class="url" title={st.remote}>{st.remote}</code>
            <button class="btn btn-ghost btn-sm" onclick={() => (editingRemote = true)}>Change</button>
          {/if}
        </div>
        {#if st.remote && overSsh(st.remote)}
          <div class="key">
            {#if !st.ssh}
              <p class="note warn"><TriangleAlert size={14} /> This remote is reached over SSH, and ssh is not installed on the server running Wirefly.</p>
            {:else if st.ssh_key}
              <span class="label">Deploy key</span>
              <code class="url" title={st.ssh_key}>{st.ssh_key}</code>
              <button class="btn btn-ghost btn-sm" onclick={copyKey}><Copy size={13} /> Copy</button>
              <p class="muted hint">
                Add this public key to the repository as a deploy key <b>with write access</b> (GitHub: Settings › Deploy keys;
                GitLab: Settings › Repository › Deploy keys).
              </p>
            {:else}
              <span class="label">Deploy key</span>
              <span class="muted grow">The project has no SSH key yet: make one, then give its public half to the git server.</span>
              <button class="btn btn-sm" onclick={makeKey} disabled={!!busy}>
                {#if busy === 'key'}<LoaderCircle size={13} class="spin" />{:else}<KeyRound size={13} />{/if} Create a key
              </button>
            {/if}
          </div>
        {/if}
        {#if st.remote}
          <div class="sync">
            <span class="muted">
              {#if !st.upstream}Not pushed yet
              {:else if !st.ahead && !st.behind}Up to date with the remote
              {:else}{st.ahead ? `${st.ahead} to push` : ''}{st.ahead && st.behind ? ' · ' : ''}{st.behind ? `${st.behind} to pull` : ''}{/if}
            </span>
            <button class="btn btn-ghost btn-sm" onclick={() => (comparing = 'pull')} disabled={!!busy || !st.commits} title="Ask the remote for its new commits and show them on the canvas, without bringing them">See what’s new</button>
            <button class="btn btn-sm" onclick={pull} disabled={!!busy || st.changes.length > 0} title={st.changes.length ? 'Commit the changes first' : 'Bring the remote’s commits, and deploy them'}>
              {#if busy === 'pull'}<LoaderCircle size={13} class="spin" />{:else}<ArrowDown size={13} />{/if} Pull
            </button>
            <button class="btn btn-sm" onclick={push} disabled={!!busy || !st.commits}>
              {#if busy === 'push'}<LoaderCircle size={13} class="spin" />{:else}<ArrowUp size={13} />{/if} Push
            </button>
          </div>
        {/if}

        <h3>Changes <span class="count">{st.changes.length}</span></h3>
        {#if flows.dirty}
          <p class="note">The editor has changes not deployed: they are not in the files yet. Deploy to commit them.</p>
        {/if}
        {#if st.changes.length}
          <button class="btn btn-sm" onclick={() => (comparing = 'commit')}><Workflow size={13} /> See them on the canvas</button>
          <ul class="files">
            {#each st.changes as c (c.path)}
              <li><span class="mark {c.change}">{changeMark(c.change)}</span> {c.path}</li>
            {/each}
          </ul>
          <textarea
            class="input"
            rows="3"
            bind:value={message}
            placeholder="What changed, and why"
            aria-label="Commit message"
            onkeydown={(e) => e.key === 'Enter' && (e.ctrlKey || e.metaKey) && message.trim() && commit()}
          ></textarea>
          <button class="btn btn-primary" onclick={commit} disabled={!!busy || !message.trim() || st.tracked_secrets.length > 0}>
            {#if busy === 'commit'}<LoaderCircle size={15} class="spin" />{:else}<GitCommitHorizontal size={15} />{/if} Commit
          </button>
        {:else}
          <p class="muted">Nothing to commit: the project is as in the last commit.</p>
        {/if}
        {#if error}<p class="error" role="alert">{error}</p>{/if}
      </section>

      <section class="right">
        <h3>History</h3>
        {#if !st.log.length}
          <p class="muted">No commit yet.</p>
        {:else}
          <ul class="log">
            {#each st.log as c (c.sha)}
              <li>
                <span class="subject">{c.subject}</span>
                <span class="meta"><code>{c.short}</code> · {c.author} · {ago(c.time)}</span>
              </li>
            {/each}
          </ul>
        {/if}
      </section>
    </div>
  {/if}
</div>

{#if comparing}
  <GitDiff
    incoming={comparing === 'pull'}
    blocked={st?.changes.length ? 'Commit the changes first' : ''}
    onclose={() => ((comparing = ''), void load())}
    onpull={() => ((comparing = ''), void pull())}
  />
{/if}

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
  .branch {
    display: flex;
    align-items: center;
    gap: 4px;
    padding: 2px 8px;
    border-radius: 999px;
    background: var(--surface-3);
    color: var(--text-2);
    font-family: var(--font-mono);
    font-size: var(--text-xs);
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
  .empty,
  .intro {
    padding: var(--space-4);
    margin: 0;
    color: var(--text-2);
    font-size: var(--text-sm);
    line-height: 1.55;
  }
  .intro p {
    margin: 0 0 var(--space-3);
  }
  .body {
    display: grid;
    grid-template-columns: 1fr minmax(240px, 320px);
    min-height: 0;
    flex: 1;
    overflow: hidden;
  }
  section {
    display: flex;
    flex-direction: column;
    gap: var(--space-2);
    padding: var(--space-3) var(--space-4);
    overflow-y: auto;
    min-height: 0;
  }
  .right {
    border-left: 1px solid var(--border);
    background: var(--surface-2);
  }
  h3 {
    display: flex;
    align-items: center;
    gap: 6px;
    margin: var(--space-2) 0 0;
    font-size: var(--text-sm);
    font-weight: 600;
  }
  .count {
    padding: 0 6px;
    border-radius: 999px;
    background: var(--surface-3);
    color: var(--text-2);
    font-size: var(--text-xs);
  }
  .remote,
  .sync {
    display: flex;
    align-items: center;
    gap: 6px;
  }
  .key {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 6px;
  }
  .key .note {
    flex: 1;
  }
  .grow {
    flex: 1;
    min-width: 0;
  }
  .hint {
    flex-basis: 100%;
    margin: 0;
    padding-left: 62px;
    font-size: var(--text-xs);
  }
  .remote .input {
    flex: 1;
    min-width: 0;
  }
  .label {
    width: 56px;
    color: var(--text-2);
    font-size: var(--text-xs);
    font-weight: 600;
  }
  .url {
    flex: 1;
    min-width: 0;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
    font-size: 12px;
  }
  .sync .muted {
    flex: 1;
    padding-left: 62px;
  }
  .muted {
    color: var(--text-3);
    font-size: var(--text-sm);
  }
  .note {
    margin: 0;
    padding: 6px 8px;
    border-radius: var(--radius-sm);
    background: var(--surface-2);
    color: var(--text-2);
    font-size: var(--text-xs);
    line-height: 1.5;
  }
  .note.warn {
    display: flex;
    gap: 6px;
    background: color-mix(in srgb, var(--danger) 10%, transparent);
    color: var(--danger);
  }
  .files {
    list-style: none;
    margin: 0;
    padding: 0;
    max-height: 180px;
    overflow-y: auto;
    font-family: var(--font-mono);
    font-size: 12px;
  }
  .files li {
    padding: 2px 0;
    word-break: break-all;
  }
  .mark {
    display: inline-block;
    width: 14px;
    font-weight: 700;
  }
  .mark.added {
    color: var(--ok);
  }
  .mark.deleted {
    color: var(--danger);
  }
  .mark.modified,
  .mark.renamed {
    color: var(--accent);
  }
  textarea {
    resize: vertical;
    font: inherit;
    font-size: var(--text-sm);
  }
  section > .btn {
    align-self: flex-end;
  }
  .error {
    margin: 0;
    color: var(--danger);
    font-size: var(--text-sm);
    white-space: pre-wrap;
  }
  .log {
    list-style: none;
    margin: 0;
    padding: 0;
  }
  .log li {
    display: flex;
    flex-direction: column;
    padding: 6px 0;
    border-bottom: 1px solid var(--border);
  }
  .subject {
    font-size: var(--text-sm);
    font-weight: 550;
  }
  .meta {
    color: var(--text-3);
    font-size: var(--text-xs);
  }
  code {
    font-family: var(--font-mono);
  }
  .dialog :global(.spin) {
    animation: spin 0.9s linear infinite;
  }
  @keyframes spin {
    to {
      rotate: 360deg;
    }
  }
  @media (max-width: 700px) {
    .body {
      grid-template-columns: 1fr;
      overflow-y: auto;
    }
    .right {
      border-left: 0;
      border-top: 1px solid var(--border);
    }
  }
</style>
