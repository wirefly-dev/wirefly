<script lang="ts">
  import { CirclePause, StepForward, Play, FastForward, Trash2, ChevronLeft, ChevronRight, Crosshair, OctagonX } from '@lucide/svelte';
  import { debug } from '../stores/debugger.svelte';
  import { flows } from '../stores/flows.svelte';
  import { live } from '../stores/live.svelte';
  import { typeOf } from '../catalog.svelte';
  import { canvas } from './canvas';
  import { editedMessage } from './held';

  const h = $derived(debug.held[debug.current] ?? null);
  let draft = $state('');
  let shownId = $state(-1);
  let error = $state('');
  let busy = $state(false);

  // a new held message in the bar: its text, fresh
  $effect(() => {
    if (h && h.id !== shownId) {
      shownId = h.id;
      draft = JSON.stringify(h.msg, null, 2);
      error = '';
    }
  });

  function label(id: string): string {
    if (!id) return 'outside the flow';
    const n = flows.findNode(id);
    return n ? String(n.data.config.name || typeOf(n.data.type).label) : id;
  }

  async function act(run: () => Promise<void>) {
    busy = true;
    error = '';
    try {
      await run();
    } catch (e) {
      error = e instanceof Error ? e.message : String(e);
    } finally {
      busy = false;
    }
  }

  function go(step: boolean) {
    if (!h) return;
    const edited = editedMessage(draft, h.msg);
    if (!edited.ok) {
      error = edited.error;
      return;
    }
    const id = h.id;
    act(() => debug.go(id, { msg: edited.msg, step }));
  }

  function keydown(e: KeyboardEvent) {
    if (!h || (e.target as HTMLElement)?.closest?.('textarea, input, .monaco-editor')) return;
    if (e.key === 'F10') {
      e.preventDefault();
      go(true);
    } else if (e.key === 'F8') {
      e.preventDefault();
      go(false);
    }
  }
</script>

<svelte:window onkeydown={keydown} />

{#if h}
  <div class="held" role="region" aria-label="Message held at a breakpoint">
    <header>
      <CirclePause size={16} />
      <span class="where">
        Held before <button class="link" onclick={() => canvas.focusNode(h.node)} title="Show the node"><b>{label(h.node)}</b> <Crosshair size={11} /></button>
        {#if h.source}<span class="from">from {label(h.source)}</span>{/if}
      </span>
      {#if debug.held.length > 1}
        <span class="nav">
          <button class="icon" aria-label="Previous held message" disabled={debug.current === 0} onclick={() => debug.current--}><ChevronLeft size={14} /></button>
          {debug.current + 1}/{debug.held.length}
          <button class="icon" aria-label="Next held message" disabled={debug.current >= debug.held.length - 1} onclick={() => debug.current++}><ChevronRight size={14} /></button>
        </span>
      {/if}
    </header>
    <textarea bind:value={draft} spellcheck="false" aria-label="The held message (JSON): change it before it goes on" rows={Math.min(10, Math.max(3, draft.split('\n').length))}></textarea>
    {#if error}<p class="error">{error}</p>{/if}
    <footer>
      <button class="btn primary" disabled={busy} onclick={() => go(true)} title="Let it in, and hold what this node sends next (F10)">
        <StepForward size={14} /> Step
      </button>
      <button class="btn" disabled={busy} onclick={() => go(false)} title="Let it in (F8)"><Play size={14} /> Continue</button>
      <button class="btn" disabled={busy} onclick={() => act(() => debug.drop(h.id))} title="Drop this message"><Trash2 size={14} /> Drop</button>
      <span class="spacer"></span>
      {#if debug.held.length > 1}
        <button class="btn ghost" disabled={busy} onclick={() => act(() => debug.continueAll())} title="Let every held message in; the breakpoints stay">
          <FastForward size={14} /> All
        </button>
      {/if}
      <button
        class="btn ghost"
        disabled={busy}
        onclick={() => act(async () => (await debug.clear(), live.toast('Breakpoints removed', 'info', 2)))}
        title="Remove every breakpoint and let everything go on"
      >
        <OctagonX size={14} /> Stop debugging
      </button>
    </footer>
  </div>
{/if}

<style>
  .held {
    position: absolute;
    left: 50%;
    bottom: 76px;
    translate: -50% 0;
    width: min(560px, calc(100% - 24px));
    display: flex;
    flex-direction: column;
    gap: 8px;
    padding: 10px 12px;
    border: 1px solid color-mix(in srgb, #f5a524 60%, var(--border));
    border-radius: var(--radius-lg);
    background: var(--surface);
    box-shadow: var(--shadow-lg);
    z-index: 20;
  }
  header {
    display: flex;
    align-items: center;
    gap: 8px;
    color: #d18b00;
    font-size: var(--text-sm);
  }
  .where {
    flex: 1;
    min-width: 0;
    color: var(--text);
  }
  .link {
    display: inline-flex;
    align-items: center;
    gap: 3px;
    padding: 0;
    border: 0;
    background: none;
    color: inherit;
    font: inherit;
    cursor: pointer;
  }
  .link:hover b {
    text-decoration: underline;
  }
  .from {
    margin-left: 4px;
    color: var(--text-3);
  }
  .nav {
    display: flex;
    align-items: center;
    gap: 2px;
    color: var(--text-2);
    font-size: var(--text-xs);
  }
  .icon {
    display: grid;
    place-items: center;
    width: 22px;
    height: 22px;
    padding: 0;
    border: 0;
    border-radius: 4px;
    background: none;
    color: var(--text-2);
  }
  .icon:disabled {
    opacity: 0.4;
  }
  textarea {
    width: 100%;
    box-sizing: border-box;
    padding: 6px 8px;
    border: 1px solid var(--border);
    border-radius: var(--radius-sm);
    background: var(--surface-2);
    color: var(--text);
    font-family: var(--font-mono);
    font-size: 12px;
    resize: vertical;
  }
  textarea:focus {
    outline: 0;
    border-color: var(--accent);
  }
  .error {
    margin: 0;
    color: var(--danger);
    font-size: var(--text-xs);
  }
  footer {
    display: flex;
    align-items: center;
    gap: 6px;
    flex-wrap: wrap;
  }
  .spacer {
    flex: 1;
  }
  .btn {
    display: flex;
    align-items: center;
    gap: 5px;
    height: 28px;
    padding: 0 10px;
    border: 1px solid var(--border);
    border-radius: var(--radius-sm);
    background: var(--surface);
    color: var(--text);
    font-size: var(--text-xs);
    font-weight: 600;
  }
  .btn:hover:not(:disabled) {
    background: var(--surface-hover);
  }
  .btn.primary {
    border-color: var(--accent);
    background: var(--accent);
    color: var(--accent-contrast);
  }
  .btn.ghost {
    border-color: transparent;
    color: var(--text-2);
  }
  .btn:disabled {
    opacity: 0.55;
  }
</style>
