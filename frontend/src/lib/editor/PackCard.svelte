<script lang="ts">
  import { slide } from 'svelte/transition';
  import { Package, Trash2, RefreshCw, ChevronRight, FlaskConical, Download, ArrowRight, Lightbulb } from '@lucide/svelte';
  import { allTypes } from '../catalog.svelte';
  import { flows } from '../stores/flows.svelte';
  import { live } from '../stores/live.svelte';
  import { palette, type Pack, type PackTest } from './paletteactions';
  import type { PackUpdate } from '../stores/packupdates';
  import { depsLabel } from './packdeps';
  import { blockedLabel, packHeading } from './packchecks';
  import { importedText, needState, shortSource, sourceHref, testsSummary } from './packview';

  let {
    p,
    busy,
    update,
    onupdate,
    onremove,
    onretry,
    onopen,
  }: {
    p: Pack;
    busy: boolean;
    /** what the last check of its repository found */
    update?: PackUpdate;
    onupdate: () => void;
    onremove: () => void;
    onretry: () => void;
    /** a test tab was opened: the dialog closes */
    onopen: () => void;
  } = $props();

  const h = $derived(packHeading(p.pack, p.manifest));
  const href = $derived(sourceHref(p.url));
  const deps = $derived(depsLabel(p));
  const problems = $derived(Object.values(p.problems ?? {}).reduce((n, list) => n + list.length, 0));
  const nodeTypes = $derived(
    p.types.map((ty) => {
      const t = allTypes().find((x) => x.type === ty);
      return { type: ty, label: t?.label ?? ty, icon: t?.icon ?? null, category: t?.category ?? 'common' };
    }),
  );
  const shortDate = (seconds: number) => new Date(seconds * 1000).toLocaleDateString();

  let confirming = $state(false);

  // test flows: loaded the first time they are shown
  let showTests = $state(false);
  let tests = $state<PackTest[] | null>(null);
  let testsError = $state('');
  let importing = $state<string | null>(null);

  async function loadTests() {
    try {
      tests = (await palette.tests(p.pack)).tabs;
      testsError = '';
    } catch (e) {
      testsError = e instanceof Error ? e.message : String(e);
    }
  }

  function toggleTests() {
    showTests = !showTests;
    if (showTests) loadTests();
  }

  async function importTest(t: PackTest) {
    importing = t.id;
    testsError = '';
    try {
      const r = await palette.importTest(p.pack, t.id);
      await flows.reload();
      const failed = Object.keys(r.errors ?? {}).length;
      live.toast(importedText(t, r.tabs), failed ? 'warning' : 'success', 4);
      if (failed) live.toast(`${failed} node${failed === 1 ? '' : 's'} failed to start: see the flow`, 'warning', 6);
      await loadTests();
    } catch (e) {
      testsError = e instanceof Error ? e.message : String(e);
    } finally {
      importing = null;
    }
  }

  function openTab(id: string) {
    flows.activeId = id;
    onopen();
  }
</script>

<li class="card">
  <div class="top">
    <span class="tile"><Package size={18} /></span>
    <div class="title">
      <div class="nameline">
        <span class="name">{h.title}</span>
        {#if h.version}<span class="version mono">v{h.version}</span>{/if}
      </div>
      {#if p.manifest?.pack.description}<p class="desc">{p.manifest.pack.description}</p>{/if}
    </div>
    <div class="acts">
      {#if confirming}
        <span class="ask">Remove “{p.pack}” and its {p.types.length} node{p.types.length === 1 ? '' : 's'}?</span>
        <button class="btn btn-danger btn-sm" disabled={busy} onclick={onremove}>Remove</button>
        <button class="btn btn-ghost btn-sm" onclick={() => (confirming = false)}>Cancel</button>
      {:else}
        <button class="btn btn-ghost btn-sm" disabled={busy} onclick={onupdate}><RefreshCw size={13} /> Update…</button>
        <button class="btn btn-ghost btn-sm" disabled={busy} onclick={() => (confirming = true)}><Trash2 size={13} /> Remove</button>
      {/if}
    </div>
  </div>

  {#if update?.available}
    <div class="callout update">
      <span>Update available: <span class="mono">{update.installed.slice(0, 7)} → {update.latest?.slice(0, 7)}</span></span>
      <button class="btn btn-primary btn-sm" disabled={busy} onclick={onupdate}><RefreshCw size={13} /> See the update…</button>
    </div>
  {:else if update?.error}
    <p class="callout warn" title={update.error}>Could not check for updates: {update.error}</p>
  {/if}
  {#if blockedLabel(p)}<p class="callout error">{blockedLabel(p)}</p>{/if}
  {#if problems && p.deps !== 'installing' && p.deps !== 'failed'}
    <p class="callout warn">{problems} problem{problems === 1 ? '' : 's'} in this pack; its nodes may not load.</p>
  {/if}

  <dl class="facts">
    {#if h.license}<div><dt>Licence</dt><dd>{h.license}</dd></div>{/if}
    <div>
      <dt>Source</dt>
      <dd class="mono" title={p.url}>
        {#if href}<a href={href} target="_blank" rel="noreferrer">{shortSource(p.url)}</a>{:else}{shortSource(p.url)}{/if}
        {#if p.ref}<span class="ref">@{p.ref}</span>{/if}
      </dd>
    </div>
    <div><dt>Commit</dt><dd class="mono">{p.commit.slice(0, 7)}</dd></div>
    <div><dt>Installed</dt><dd>{shortDate(p.installed)}</dd></div>
  </dl>

  <section>
    <h4>Nodes <span class="count">{p.types.length}</span></h4>
    <div class="chips">
      {#each nodeTypes as t (t.type)}
        <span class="chip" title={t.type}>
          {#if t.icon}<span class="icon" style="--cat: var(--cat-{t.category}, var(--cat-pack))"><t.icon size={12} strokeWidth={2.1} /></span>{/if}
          {t.label}
        </span>
      {:else}
        <span class="muted">No node</span>
      {/each}
    </div>
  </section>

  {#if deps || p.requirements.length}
    <section>
      <h4>Python dependencies</h4>
      <div class="deps">
        {#if deps}<span class="dep-state {deps.tone}">{deps.text}</span>{/if}
        {#if p.deps === 'failed'}
          <button class="btn btn-ghost btn-sm" disabled={busy} onclick={onretry}><RefreshCw size={13} /> Retry</button>
        {/if}
      </div>
      {#if p.requirements.length}
        <div class="chips">
          {#each p.requirements as r (r)}<span class="chip mono">{r}</span>{/each}
        </div>
      {/if}
    </section>
  {/if}

  {#if p.manifest?.system.length}
    <section>
      <h4>On this computer</h4>
      <ul class="needs">
        {#each p.manifest.system as n (n.name)}
          {@const s = needState(n)}
          <li>
            <span class="dot {s.state}" title={s.text}></span>
            <div>
              <div><span class="need-name">{n.name}</span> <span class="muted">— {n.why}</span></div>
              <div class="muted small">{s.text}</div>
              {#if s.state === 'missing' && n.command}<code class="cmd">{n.command}</code>{/if}
            </div>
          </li>
        {/each}
      </ul>
    </section>
  {/if}

  {#if p.manifest?.tests}
    <section>
      <button class="disclosure" aria-expanded={showTests} onclick={toggleTests}>
        <span class="chev" class:open={showTests}><ChevronRight size={14} /></span>
        <FlaskConical size={14} />
        <h4>Test flows</h4>
        {#if tests}<span class="muted small">{testsSummary(tests)}</span>{/if}
      </button>
      {#if showTests}
        <div class="tests" transition:slide={{ duration: 150 }}>
          {#if testsError}<p class="callout error">{testsError}</p>{/if}
          {#if flows.dirty}
            <p class="callout info">Deploy or discard your changes first: importing a test tab deploys the flows.</p>
          {/if}
          {#if tests === null && !testsError}
            <p class="muted small">Loading…</p>
          {:else if tests}
            <ul class="testlist">
              {#each tests as t (t.id)}
                <li>
                  <div class="trow">
                    <div class="tmain">
                      <div class="tname">
                        <span class="name">{t.label}</span>
                        {#if t.checks}
                          <span class="badge" title="The lights this tab sets"><Lightbulb size={11} /> {t.checks} check{t.checks === 1 ? '' : 's'}</span>
                        {/if}
                        {#if t.state === 'imported'}<span class="badge ok">In the project</span>{/if}
                      </div>
                      {#if t.description}<p class="tdesc" title={t.description}>{t.description}</p>{/if}
                      {#if t.uses.length}
                        <div class="uses muted small">Imports with it: {t.uses.map((u) => u.label).join(', ')}</div>
                      {/if}
                      {#if t.state === 'taken'}<p class="callout warn">{t.detail}</p>{/if}
                    </div>
                    <div class="tacts">
                      {#if t.state === 'imported'}
                        <button class="btn btn-ghost btn-sm" onclick={() => openTab(t.id)}><ArrowRight size={13} /> Open</button>
                        <button
                          class="btn btn-ghost btn-sm"
                          disabled={!!importing || flows.dirty}
                          title="Replace the tab with the pack's version"
                          onclick={() => importTest(t)}><RefreshCw size={13} /> {importing === t.id ? 'Importing…' : 'Re-import'}</button
                        >
                      {:else if t.state === 'new'}
                        <button class="btn btn-primary btn-sm" disabled={!!importing || flows.dirty} onclick={() => importTest(t)}
                          ><Download size={13} /> {importing === t.id ? 'Importing…' : 'Import'}</button
                        >
                      {/if}
                    </div>
                  </div>
                </li>
              {:else}
                <li class="muted small">This pack's test project has no tab.</li>
              {/each}
            </ul>
          {/if}
        </div>
      {/if}
    </section>
  {/if}
</li>

<style>
  .card {
    flex: none;
    display: flex;
    flex-direction: column;
    gap: var(--space-3);
    padding: var(--space-4);
    border: 1px solid var(--border);
    border-radius: var(--radius-lg);
    background: var(--surface);
    font-size: var(--text-sm);
  }
  .top {
    display: flex;
    align-items: flex-start;
    gap: var(--space-3);
  }
  .tile {
    flex: none;
    display: grid;
    place-items: center;
    width: 36px;
    height: 36px;
    border-radius: var(--radius-md);
    background: var(--accent-soft);
    color: var(--accent);
  }
  .title {
    flex: 1;
    min-width: 0;
  }
  .nameline {
    display: flex;
    align-items: baseline;
    gap: var(--space-2);
  }
  .name {
    font-weight: 600;
  }
  .top .name {
    font-size: var(--text-md);
  }
  .version {
    color: var(--text-3);
    font-size: var(--text-xs);
  }
  .desc {
    margin: 2px 0 0;
    color: var(--text-2);
    line-height: 1.45;
  }
  .acts {
    display: flex;
    align-items: center;
    flex-wrap: wrap;
    justify-content: flex-end;
    gap: var(--space-1);
    flex: none;
    max-width: 50%;
  }
  .ask {
    font-size: var(--text-xs);
    color: var(--text-2);
  }
  .facts {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(120px, auto));
    gap: var(--space-2) var(--space-5);
    margin: 0;
    padding: var(--space-2) var(--space-3);
    border-radius: var(--radius-md);
    background: var(--surface-2);
  }
  .facts div {
    min-width: 0;
  }
  dt {
    font-size: 10.5px;
    text-transform: uppercase;
    letter-spacing: 0.04em;
    color: var(--text-3);
  }
  dd {
    margin: 1px 0 0;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
    font-size: var(--text-xs);
  }
  dd a {
    color: var(--accent);
    text-decoration: none;
  }
  dd a:hover {
    text-decoration: underline;
  }
  .ref {
    color: var(--text-3);
  }
  section {
    display: flex;
    flex-direction: column;
    gap: 6px;
  }
  h4 {
    margin: 0;
    font-size: var(--text-xs);
    font-weight: 600;
    color: var(--text-2);
  }
  .count {
    color: var(--text-3);
    font-weight: 400;
  }
  .chips {
    display: flex;
    flex-wrap: wrap;
    gap: 5px;
  }
  .chip {
    display: inline-flex;
    align-items: center;
    gap: 5px;
    padding: 2px 8px;
    border-radius: 999px;
    background: var(--surface-2);
    border: 1px solid var(--border);
    color: var(--text-2);
    font-size: var(--text-xs);
  }
  .chip .icon {
    display: grid;
    place-items: center;
    color: var(--cat);
  }
  .deps {
    display: flex;
    align-items: center;
    gap: var(--space-2);
    font-size: var(--text-xs);
  }
  .dep-state.ok {
    color: var(--ok);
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
  .needs,
  .testlist {
    margin: 0;
    padding: 0;
    list-style: none;
  }
  .needs {
    display: flex;
    flex-direction: column;
    gap: var(--space-2);
  }
  .needs li {
    display: flex;
    gap: var(--space-2);
    align-items: flex-start;
  }
  .dot {
    flex: none;
    width: 8px;
    height: 8px;
    margin-top: 6px;
    border-radius: 50%;
    background: var(--text-3);
  }
  .dot.found {
    background: var(--ok);
  }
  .dot.missing {
    background: var(--danger);
  }
  .need-name {
    font-weight: 500;
  }
  .cmd {
    display: inline-block;
    margin-top: 4px;
    padding: 2px 6px;
    border-radius: var(--radius-sm);
    background: var(--surface-2);
    font-family: var(--font-mono);
    font-size: var(--text-xs);
    user-select: all;
  }
  .small {
    font-size: var(--text-xs);
  }
  .muted {
    color: var(--text-3);
  }
  .callout {
    margin: 0;
    padding: 6px 10px;
    border-radius: var(--radius-sm);
    font-size: var(--text-xs);
    border-left: 3px solid var(--c);
    background: color-mix(in srgb, var(--c) 9%, transparent);
    color: var(--text);
  }
  .callout.error {
    --c: var(--danger);
  }
  .callout.warn {
    --c: var(--warn);
  }
  .callout.update {
    --c: var(--accent);
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: var(--space-2);
  }
  .callout.info {
    --c: var(--info);
  }
  .disclosure {
    display: flex;
    align-items: center;
    gap: 6px;
    padding: 4px 6px;
    margin: 0 -6px;
    border: 0;
    border-radius: var(--radius-sm);
    background: none;
    color: var(--text-2);
    cursor: pointer;
    text-align: left;
  }
  .disclosure:hover {
    background: var(--surface-hover);
  }
  .chev {
    display: grid;
    transition: rotate var(--dur-fast) var(--ease);
  }
  .chev.open {
    rotate: 90deg;
  }
  .tests {
    display: flex;
    flex-direction: column;
    gap: var(--space-2);
  }
  .testlist {
    display: flex;
    flex-direction: column;
    border: 1px solid var(--border);
    border-radius: var(--radius-md);
    overflow: hidden;
  }
  .testlist > li + li {
    border-top: 1px solid var(--border);
  }
  .testlist > li.muted {
    padding: var(--space-3);
  }
  .trow {
    display: flex;
    align-items: flex-start;
    gap: var(--space-3);
    padding: var(--space-2) var(--space-3);
  }
  .trow:hover {
    background: var(--surface-hover);
  }
  .tmain {
    flex: 1;
    min-width: 0;
    display: flex;
    flex-direction: column;
    gap: 3px;
  }
  .tname {
    display: flex;
    align-items: center;
    flex-wrap: wrap;
    gap: var(--space-2);
  }
  .tdesc {
    margin: 0;
    color: var(--text-2);
    font-size: var(--text-xs);
    line-height: 1.45;
    display: -webkit-box;
    -webkit-line-clamp: 2;
    line-clamp: 2;
    -webkit-box-orient: vertical;
    overflow: hidden;
  }
  .tacts {
    display: flex;
    gap: var(--space-1);
    flex: none;
  }
  .badge {
    display: inline-flex;
    align-items: center;
    gap: 3px;
    padding: 1px 7px;
    border-radius: 999px;
    background: var(--surface-2);
    border: 1px solid var(--border);
    color: var(--text-2);
    font-size: 10.5px;
    white-space: nowrap;
  }
  .badge.ok {
    color: var(--ok);
    border-color: color-mix(in srgb, var(--ok) 40%, var(--border));
  }
</style>
