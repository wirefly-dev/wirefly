<script lang="ts">
  import { onMount } from 'svelte';
  import { Play, LoaderCircle, CircleCheck, CircleX, CircleDashed, Circle } from '@lucide/svelte';
  import { tests, type TestResult } from '../stores/tests.svelte';
  import { summaryText } from '../stores/testresults';
  import { flows } from '../stores/flows.svelte';
  import { live } from '../stores/live.svelte';
  import { canvas } from './canvas';

  let error = $state('');

  onMount(() => {
    tests.load().catch((e) => (error = `Could not read the tests: ${e instanceof Error ? e.message : e}`));
  });

  const tab = $derived(flows.active?.kind === 'flow' ? flows.active : null);
  const inTab = $derived(tab ? tests.list.filter((r) => r.tab === tab.id).length : 0);
  // the editor has changes the server does not run yet: a run tests what was deployed
  const undeployed = $derived(flows.dirty);

  async function run(tabId?: string) {
    error = '';
    try {
      await tests.run(tabId);
      const s = tests.summary;
      live.toast(`Tests: ${summaryText(s)}`, s.fail || s.running ? 'error' : 'success');
    } catch (e) {
      error = `The run failed: ${e instanceof Error ? e.message : e}`;
    }
  }

  function reveal(r: TestResult) {
    if (flows.activeId !== r.tab) flows.activeId = r.tab;
    requestAnimationFrame(() => canvas.focusNode(r.node));
  }

  const labels: Record<TestResult['state'], string> = { pass: 'Passed', fail: 'Failed', running: 'Running', waiting: 'Not run yet' };
</script>

<div class="tests">
  <div class="bar">
    <button class="btn primary" onclick={() => run()} disabled={tests.running || !tests.list.length}>
      {#if tests.running}<LoaderCircle size={14} class="spin" />{:else}<Play size={14} />{/if}
      Run all
    </button>
    {#if tab && inTab}
      <button class="btn" onclick={() => run(tab.id)} disabled={tests.running} title="Run the tests of the tab {tab.label}">
        <Play size={13} /> This tab
      </button>
    {/if}
    <label class="fresh" title="Start the nodes of the tabs under test again before running, with an empty node context: counters, filters and timers as a deploy leaves them">
      <input type="checkbox" bind:checked={tests.fresh} /> Fresh start
    </label>
    <span class="summary" aria-live="polite">
      {#if tests.summary.pass}<span class="n pass">{tests.summary.pass}</span>{/if}
      {#if tests.summary.fail}<span class="n fail">{tests.summary.fail}</span>{/if}
      {#if tests.summary.running}<span class="n running">{tests.summary.running}</span>{/if}
      {#if tests.summary.waiting}<span class="n waiting">{tests.summary.waiting}</span>{/if}
    </span>
  </div>

  {#if undeployed && tests.list.length}
    <p class="note warn">Deploy first: a run tests what the server runs, not the changes in the editor.</p>
  {/if}
  {#if error}<p class="note error">{error}</p>{/if}
  {#if tests.list.length && !tests.inputs}
    <p class="note">No Inject is marked <b>Test input</b>: a run only resets the Asserts and waits for messages.</p>
  {/if}

  {#if tests.loaded && !tests.list.length}
    <div class="empty">
      <p><b>No tests yet.</b> A test is a flow:</p>
      <ol>
        <li>an <b>Inject</b> with <b>Test input</b> on sends the input,</li>
        <li>the nodes to test do their work,</li>
        <li>an <b>Assert</b> checks what comes out (equals, contains, type, …).</li>
      </ol>
      <p>Run them here, or with <code>wirefly test</code> in a terminal or a CI.</p>
    </div>
  {/if}

  <div class="list">
    {#each tests.groups as g (g.tab)}
      <div class="group">
        <div class="group-title">{g.label}</div>
        {#each g.results as r (r.node)}
          <button class="row {r.state}" onclick={() => reveal(r)} title="{labels[r.state]} · show the node">
            <span class="light">
              {#if r.state === 'pass'}<CircleCheck size={15} />
              {:else if r.state === 'fail'}<CircleX size={15} />
              {:else if r.state === 'running'}<CircleDashed size={15} class="spin" />
              {:else}<Circle size={15} />{/if}
            </span>
            <span class="text">
              <span class="name">{r.name}</span>
              {#if r.text}<span class="why">{r.text}</span>{/if}
            </span>
          </button>
        {/each}
      </div>
    {/each}
  </div>
</div>

<style>
  .tests {
    display: flex;
    flex-direction: column;
    height: 100%;
    min-height: 0;
  }
  .fresh {
    display: flex;
    align-items: center;
    gap: 4px;
    font-size: var(--text-xs);
    color: var(--text-2);
    white-space: nowrap;
    cursor: pointer;
  }
  .bar {
    display: flex;
    align-items: center;
    gap: 6px;
    padding: var(--space-2) var(--space-3);
    border-bottom: 1px solid var(--border);
  }
  .btn {
    display: flex;
    align-items: center;
    gap: 6px;
    height: 28px;
    padding: 0 10px;
    border: 1px solid var(--border);
    border-radius: var(--radius-sm);
    background: var(--surface);
    color: var(--text);
    font-size: var(--text-xs);
    font-weight: 600;
    white-space: nowrap;
  }
  .btn:hover:not(:disabled) {
    background: var(--surface-hover);
  }
  .btn.primary {
    border-color: var(--accent);
    background: var(--accent);
    color: var(--accent-contrast);
  }
  .btn.primary:hover:not(:disabled) {
    background: color-mix(in srgb, var(--accent) 88%, black);
  }
  .btn:disabled {
    opacity: 0.55;
  }
  .summary {
    display: flex;
    gap: 4px;
    margin-left: auto;
  }
  .n {
    min-width: 20px;
    padding: 1px 6px;
    border-radius: 999px;
    font-size: var(--text-xs);
    font-weight: 700;
    text-align: center;
  }
  .n.pass {
    background: color-mix(in srgb, var(--ok) 16%, transparent);
    color: var(--ok);
  }
  .n.fail {
    background: color-mix(in srgb, var(--danger) 16%, transparent);
    color: var(--danger);
  }
  .n.running {
    background: var(--accent-soft);
    color: var(--accent);
  }
  .n.waiting {
    background: var(--surface-3);
    color: var(--text-2);
  }
  .note {
    margin: 0;
    padding: var(--space-2) var(--space-3);
    border-bottom: 1px solid var(--border);
    color: var(--text-2);
    font-size: var(--text-xs);
    line-height: 1.5;
  }
  .note.warn {
    color: var(--text);
    background: color-mix(in srgb, #f5a524 12%, transparent);
  }
  .note.error {
    color: var(--danger);
  }
  .empty {
    padding: var(--space-3);
    color: var(--text-2);
    font-size: var(--text-sm);
    line-height: 1.55;
  }
  .empty p {
    margin: 0 0 6px;
  }
  .empty ol {
    margin: 0 0 8px;
    padding-left: 20px;
  }
  .empty code {
    font-family: var(--font-mono);
    font-size: 12px;
  }
  .list {
    flex: 1;
    overflow-y: auto;
    padding-bottom: var(--space-3);
  }
  .group-title {
    padding: var(--space-3) var(--space-3) 4px;
    color: var(--text-3);
    font-size: var(--text-xs);
    font-weight: 650;
    text-transform: uppercase;
    letter-spacing: 0.04em;
  }
  .row {
    display: flex;
    align-items: flex-start;
    gap: 8px;
    width: 100%;
    padding: 5px var(--space-3);
    border: 0;
    background: none;
    color: var(--text);
    text-align: left;
  }
  .row:hover {
    background: var(--surface-hover);
  }
  .light {
    display: flex;
    padding-top: 1px;
    color: var(--text-3);
  }
  .pass .light {
    color: var(--ok);
  }
  .fail .light {
    color: var(--danger);
  }
  .running .light {
    color: var(--accent);
  }
  .text {
    display: flex;
    flex-direction: column;
    min-width: 0;
  }
  .name {
    font-size: var(--text-sm);
    font-weight: 550;
  }
  .why {
    color: var(--danger);
    font-family: var(--font-mono);
    font-size: 11.5px;
    word-break: break-word;
  }
  .tests :global(.spin) {
    animation: spin 0.9s linear infinite;
  }
  @keyframes spin {
    to {
      rotate: 360deg;
    }
  }
</style>
