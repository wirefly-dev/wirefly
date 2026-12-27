<script lang="ts">
  import { onMount } from 'svelte';
  import { Circle, Square, Play, Trash2, FlaskConical, ChevronRight, ChevronDown, Hand, Send, CircleX, LoaderCircle, TriangleAlert } from '@lucide/svelte';
  import { recordings, type Recorded, type Recording, type Step } from '../stores/recordings.svelte';
  import { flows } from '../stores/flows.svelte';
  import { live } from '../stores/live.svelte';
  import { typeOf } from '../catalog.svelte';
  import { canvas } from './canvas';
  import JsonTree from './JsonTree.svelte';

  let error = $state('');
  let openId = $state<string | null>(null);
  let messages = $state.raw<Recorded[]>([]);
  let paced = $state(false);
  let everyStep = $state(false);

  /** an action, its failure shown in the panel */
  async function act(run: () => Promise<unknown>) {
    error = '';
    try {
      await run();
    } catch (e) {
      error = e instanceof Error ? e.message : String(e);
    }
  }

  onMount(() => void act(() => recordings.load()));

  const selected = $derived(
    flows.active?.kind === 'flow' ? flows.active.nodes.filter((n) => n.selected && !n.data.disabled && (typeOf(n.data.type)?.inputs ?? 0) > 0) : [],
  );
  const replay = $derived(recordings.replay);
  const shown = $derived((replay?.steps ?? []).filter((s) => everyStep || s.kind !== 'sent'));

  const stop = () =>
    act(async () => {
      const id = await recordings.stop();
      if (id) await open(id);
      else live.toast('No message came: nothing was kept', 'info');
    });

  async function open(id: string) {
    messages = [];
    openId = id;
    const got = await recordings.messages(id);
    if (openId === id) messages = got.messages;
  }

  function remove(r: Recording) {
    if (!confirm(`Delete this recording of ${plural(r.count, 'message')}?`)) return;
    void act(() => recordings.remove(r.id));
    if (openId === r.id) openId = null;
  }

  /** the message being made into a test: it can take a few seconds */
  let making = $state<number | null>(null);

  const makeTest = (id: string, index: number) =>
    act(async () => {
      making = index;
      try {
        const { title, tab, loose } = await recordings.makeTest(id, index);
        flows.addFromFile(title, tab);
        const types = loose.length ? ` It checks only the type of ${loose.join(', ')}: the value varies.` : '';
        live.toast(`Test ready: read it, then deploy.${types}`, 'success', 8);
      } finally {
        making = null;
      }
    });

  function reveal(nodeId: string) {
    const tab = flows.tabs.find((t) => t.nodes.some((n) => n.id === nodeId));
    if (!tab) return;
    if (flows.activeId !== tab.id) flows.activeId = tab.id;
    requestAnimationFrame(() => canvas.focusNode(nodeId));
  }

  const plural = (n: number, what: string) => `${n} ${what}${n === 1 ? '' : 's'}`;
  const names = (r: { nodes: Recording['nodes'] }) => Object.values(r.nodes).map((n) => n.name).join(', ');
  const when = (iso: string) => new Date(iso).toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'short' });
  const body = (msg: Record<string, unknown> | null) => {
    const { _msgid, ...rest } = msg ?? {};
    return rest;
  };
  const brief = (v: unknown) => {
    const text = JSON.stringify(v) ?? '(no payload)';
    return text.length > 80 ? `${text.slice(0, 80)}…` : text;
  };
  const says: Record<Step['kind'], string> = { held: 'would have received', sent: 'sent', error: 'failed', missing: 'is gone' };
</script>

<div class="panel">
  <div class="bar">
    {#if recordings.current}
      <button class="btn stop" onclick={stop}><Square size={13} /> Stop recording</button>
      <span class="live" role="status"><span class="rec"></span> {plural(recordings.current.count, 'message')} at {names(recordings.current)}</span>
    {:else}
      <button class="btn primary" disabled={!selected.length} onclick={() => act(() => recordings.start(selected.map((n) => n.id)))}>
        <Circle size={13} /> Record {selected.length ? plural(selected.length, 'node') : ''}
      </button>
      {#if !selected.length}<span class="hint">Select the nodes whose incoming messages you want to keep.</span>{/if}
    {/if}
  </div>

  {#if error}<p class="note error" role="alert">{error}</p>{/if}

  {#if replay}
    <section class="replay" aria-label="Last replay">
      <div class="title">
        {#if replay.running}<LoaderCircle size={14} class="spin" />{/if}
        <b>{replay.hold ? 'Replay, actions held' : 'Replay for real'}</b>
        <span>{replay.sent} / {plural(replay.total, 'message')}</span>
        {#if replay.running}<button class="btn small" onclick={() => act(() => recordings.stopReplay())}><Square size={11} /> Stop</button>{/if}
      </div>
      {#if replay.ending}<p class="note warn">The replay {replay.ending === 'stopped' ? 'was stopped' : `ended: ${replay.ending}`}.</p>{/if}
      {#if !replay.running}
        {#if replay.hold}
          <label class="check"><input type="checkbox" bind:checked={everyStep} /> Show every step, not only the ends</label>
          {#if !shown.length}<p class="hint">Nothing would have been shown, sent or written.</p>{/if}
        {:else if !shown.length}
          <p class="hint">Sent into the running flow: see the canvas and the Console.</p>
        {/if}
        {#each shown as s, i (i)}
          <details class="step {s.kind}">
            <summary>
              {#if s.kind === 'held'}<Hand size={13} />{:else if s.kind === 'sent'}<Send size={13} />{:else}<CircleX size={13} />{/if}
              <span class="text"><b>{s.name}</b> {says[s.kind]}{#if s.text}: {s.text}{:else if s.msg}&nbsp;<code>{brief(s.msg.payload)}</code>{/if}</span>
            </summary>
            {#if s.msg}<JsonTree value={body(s.msg)} />{/if}
            <button class="link" onclick={() => reveal(s.node)}>Show the node</button>
          </details>
        {/each}
      {/if}
    </section>
  {/if}

  {#if recordings.list.length}
    <div class="options">
      <label class="check"><input type="checkbox" bind:checked={recordings.hold} /> Hold real actions</label>
      <label class="check"><input type="checkbox" bind:checked={paced} /> At the recorded pace</label>
      {#if recordings.hold}
        <p class="hint">Runs in a copy of the deployed flow: what shows, sends or writes is only listed. A Function node still runs its code.</p>
      {:else}
        <p class="note warn"><TriangleAlert size={13} /> A replay acts for real: lights, e-mails, files…</p>
      {/if}
      {#if flows.dirty}<p class="note warn">Deploy first: a replay uses what the server runs, not the changes in the editor.</p>{/if}
    </div>
  {:else if recordings.loaded && !recordings.current}
    <div class="empty">
      <p><b>No recordings yet.</b></p>
      <ol>
        <li>Select one or more nodes and <b>Record</b> the messages that reach them.</li>
        <li>Change the flow, and deploy.</li>
        <li><b>Replay</b> the same messages, and see what comes out.</li>
      </ol>
    </div>
  {/if}

  <div class="list">
    {#each recordings.list as r (r.id)}
      <div class="recording" class:open={openId === r.id}>
        <div class="row">
          <button class="name" aria-expanded={openId === r.id} onclick={() => (openId === r.id ? (openId = null) : act(() => open(r.id)))}>
            {#if openId === r.id}<ChevronDown size={14} />{:else}<ChevronRight size={14} />{/if}
            <span class="text">
              <b>{names(r)}</b>
              <span class="hint">{when(r.created)} · {plural(r.count, 'message')}{r.full ? ' · stopped at the limit' : ''}{r.skipped ? ` · ${r.skipped} too big` : ''}</span>
            </span>
          </button>
          <button class="btn small" disabled={replay?.running} onclick={() => act(() => recordings.play(r.id, { pace: paced ? 'recorded' : 'fast' }))}>
            <Play size={12} /> Replay
          </button>
          <button class="icon" title="Delete this recording" aria-label="Delete this recording" onclick={() => remove(r)}><Trash2 size={13} /></button>
        </div>
        {#if openId === r.id}
          {#each messages as m, i (i)}
            <div class="message">
              <div class="row">
                <span class="hint">{m.at.toFixed(1)} s · {r.nodes[m.node]?.name ?? m.node}</span>
                <button class="btn small" disabled={replay?.running} onclick={() => act(() => recordings.play(r.id, { index: i }))}><Play size={12} /> Replay this one</button>
                <button class="btn small" disabled={making !== null} title="A new tab with this message, a copy of the node and an Assert" onclick={() => makeTest(r.id, i)}>
                  {#if making === i}<LoaderCircle size={12} class="spin" />{:else}<FlaskConical size={12} />{/if} Make a test
                </button>
              </div>
              {#if m.lost}<p class="note warn">Kept as text only: {m.lost.join(', ')}</p>{/if}
              <JsonTree value={body(m.msg)} />
            </div>
          {/each}
        {/if}
      </div>
    {/each}
  </div>
</div>

<style>
  .panel { height: 100%; overflow-y: auto; font-size: 12.5px; }
  .bar, .options, .replay, .empty { padding: 10px 12px; border-bottom: 1px solid var(--border); }
  .bar { display: flex; align-items: center; gap: 10px; }
  .btn { display: inline-flex; align-items: center; gap: 6px; flex: none; padding: 6px 10px; border: 1px solid var(--border); border-radius: var(--radius-sm); background: var(--surface); color: var(--text); font-weight: 500; }
  .btn:hover:not(:disabled) { background: var(--surface-2); }
  .btn:disabled { opacity: 0.5; cursor: not-allowed; }
  .btn.primary { border-color: var(--accent); background: var(--accent); color: var(--accent-contrast); }
  .btn.stop { border-color: var(--danger); color: var(--danger); }
  .btn.small { padding: 3px 8px; font-size: 11.5px; }
  .icon, .name, .link { border: 0; background: none; color: inherit; font: inherit; cursor: pointer; }
  .icon { display: flex; padding: 5px; color: var(--text-3); }
  .icon:hover { color: var(--danger); }
  .hint { margin: 0; color: var(--text-3); font-size: 11.5px; }
  .live { display: flex; align-items: center; gap: 6px; min-width: 0; }
  .rec { flex: none; width: 8px; height: 8px; border-radius: 50%; background: var(--danger); animation: blink 1.2s infinite; }
  .check { display: flex; align-items: center; gap: 6px; margin: 4px 0; }
  .note { margin: 6px 12px; padding: 6px 9px; border-radius: var(--radius-sm); }
  .options .note, .replay .note, .message .note { margin: 6px 0; }
  .note.warn { background: color-mix(in srgb, #f5a524 12%, transparent); }
  .note.error { color: var(--danger); background: color-mix(in srgb, var(--danger) 10%, transparent); }
  .title, .row { display: flex; align-items: center; gap: 8px; }
  .title span { flex: 1; color: var(--text-3); }
  .step { padding: 5px 0; border-top: 1px solid var(--border); }
  .step summary { display: flex; align-items: center; gap: 6px; cursor: pointer; }
  .step.held summary :global(svg) { color: var(--accent); }
  .step.error summary, .step.missing summary { color: var(--danger); }
  code { font-family: var(--font-mono, monospace); font-size: 11.5px; }
  .text { flex: 1; min-width: 0; overflow-wrap: anywhere; }
  .link { padding: 2px 0; color: var(--accent); font-size: 11.5px; }
  .recording { padding: 8px 12px; border-bottom: 1px solid var(--border); }
  .name { display: flex; align-items: center; gap: 6px; flex: 1; min-width: 0; text-align: left; }
  .name .hint { display: block; }
  .message { margin: 8px 0 0 20px; padding-top: 6px; border-top: 1px dashed var(--border); }
  .message .row { flex-wrap: wrap; }
  .message .row .hint { flex: 1; }
  .empty ol { margin: 6px 0 0; padding-left: 18px; line-height: 1.6; }
  .empty p { margin: 0; }
  .panel :global(.spin) { animation: spin 0.9s linear infinite; }
  @keyframes spin { to { transform: rotate(360deg); } }
  @keyframes blink { 50% { opacity: 0.25; } }
</style>
