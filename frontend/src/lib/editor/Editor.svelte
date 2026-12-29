<script lang="ts">
  import { SvelteFlowProvider } from '@xyflow/svelte';
  import { SlidersVertical, Bug, PanelRightClose, PanelLeftOpen, BookOpen, Database, FlaskConical, Disc, HeartPulse } from '@lucide/svelte';
  import Palette from './Palette.svelte';
  import FlowCanvas from './FlowCanvas.svelte';
  import Inspector from './Inspector.svelte';
  import DebugPanel from './DebugPanel.svelte';
  import HelpPanel from '../help/HelpPanel.svelte';
  import ContextPanel from './ContextPanel.svelte';
  import TestsPanel from './TestsPanel.svelte';
  import HealthPanel from './HealthPanel.svelte';
  import RecordingsPanel from './RecordingsPanel.svelte';
  import { recordings } from '../stores/recordings.svelte';
  import { tests } from '../stores/tests.svelte';
  import { debug } from '../stores/debugger.svelte';
  import { onMount } from 'svelte';
  import { live } from '../stores/live.svelte';
  import { flows } from '../stores/flows.svelte';
  import { ui } from '../stores/ui.svelte';
  import { SIDE_DEFAULT, clampSideWidth } from './sidewidth';

  // ids are monotonic, so this stays correct once the console buffer is capped
  const lastId = $derived(live.debug.at(-1)?.id ?? 0);
  let seen = $state(0);
  const unread = $derived(ui.sideTab === 'debug' ? 0 : Math.max(0, lastId - seen));
  $effect(() => {
    if (ui.sideTab === 'debug') seen = lastId;
  });

  // the Tests tab's count of failures shows before the tab is opened
  onMount(() => {
    tests.load().catch(() => {});
    debug.load().catch(() => {});
  });

  // the right column is resized by dragging its left border (double-click: back to the default)
  let innerWidth = $state(window.innerWidth);
  let editorEl: HTMLDivElement | undefined = $state();
  let dragging = $state(false);
  const sideWidth = $derived(clampSideWidth(ui.sideWidth, innerWidth));

  function startResize(e: PointerEvent) {
    if (e.button !== 0 || !editorEl) return;
    e.preventDefault();
    const handle = e.currentTarget as HTMLElement;
    handle.setPointerCapture(e.pointerId);
    const right = editorEl.getBoundingClientRect().right;
    dragging = true;
    const move = (ev: PointerEvent) => ui.setSideWidth(clampSideWidth(right - ev.clientX, innerWidth));
    const stop = () => {
      dragging = false;
      handle.removeEventListener('pointermove', move);
      handle.removeEventListener('pointerup', stop);
      handle.removeEventListener('pointercancel', stop);
    };
    handle.addEventListener('pointermove', move);
    handle.addEventListener('pointerup', stop);
    handle.addEventListener('pointercancel', stop);
  }

  // a phone: the side panel is a sheet over the canvas, closed until a node is tapped
  $effect(() => {
    if (ui.phone) ui.sideOpen = false;
  });

  function openSide(tab: 'inspector' | 'debug' | 'context' | 'tests' | 'recordings' | 'help') {
    ui.sideTab = tab;
    ui.sideOpen = true;
  }

  function resizeByKey(e: KeyboardEvent) {
    const step = e.shiftKey ? 64 : 16;
    if (e.key === 'ArrowLeft') ui.setSideWidth(clampSideWidth(sideWidth + step, innerWidth));
    else if (e.key === 'ArrowRight') ui.setSideWidth(clampSideWidth(sideWidth - step, innerWidth));
    else return;
    e.preventDefault();
  }
</script>

<svelte:window bind:innerWidth />

<div
  class="editor"
  class:closed={!ui.sideOpen}
  class:no-palette={!ui.paletteShown}
  class:dragging
  class:phone={ui.phone}
  class:tall={ui.sideTab !== 'inspector'}
  style:--side-w="{sideWidth}px"
  bind:this={editorEl}
>
  <Palette />

  <!-- a hidden column leaves only a small handle on the edge of the canvas, to bring it back -->
  {#if !ui.paletteShown}
    <button class="edge left" onclick={() => (ui.paletteShown = true)} title="Show the palette" aria-label="Show the palette">
      <PanelLeftOpen size={15} />
    </button>
  {/if}
  {#if !ui.sideOpen}
    <div class="edge right" role="toolbar" aria-label="Side panel">
      <button onclick={() => openSide('inspector')} title="Inspector" aria-label="Inspector">
        <SlidersVertical size={15} />
        {#if flows.selected}<span class="dot"></span>{/if}
      </button>
      <button onclick={() => openSide('debug')} title="Console" aria-label="Console">
        <Bug size={15} />
        {#if unread}<span class="count">{unread > 99 ? '99+' : unread}</span>{/if}
      </button>
      <button onclick={() => openSide('context')} title="Context" aria-label="Context">
        <Database size={15} />
      </button>
      <button onclick={() => openSide('tests')} title="Tests" aria-label="Tests">
        <FlaskConical size={15} />
        {#if tests.summary.fail}<span class="count fail">{tests.summary.fail}</span>{/if}
      </button>
      <button onclick={() => openSide('recordings')} title="Recordings" aria-label="Recordings">
        <Disc size={15} />
        {#if recordings.current}<span class="dot rec"></span>{/if}
      </button>
      <button onclick={() => openSide('help')} title="Help" aria-label="Help">
        <BookOpen size={15} />
      </button>
    </div>
  {/if}

  <SvelteFlowProvider>
    <FlowCanvas
      onselect={() => {
        // the Help, Context and Recordings tabs follow the selection; otherwise show the Inspector
        ui.helpType = null;
        if (ui.sideTab !== 'help' && ui.sideTab !== 'context' && ui.sideTab !== 'recordings' && ui.sideTab !== 'health') ui.sideTab = 'inspector';
        ui.sideOpen = true;
      }}
      onpaneclick={() => ui.phone && (ui.sideOpen = false)}
    />
  </SvelteFlowProvider>

  <aside class="side">
    {#if ui.phone}
      <div class="grabber" aria-hidden="true"></div>
    {/if}
    {#if ui.sideOpen && !ui.phone}
      <!-- a focusable separator is a widget (ARIA), which Svelte does not know: -->
      <!-- svelte-ignore a11y_no_noninteractive_tabindex, a11y_no_noninteractive_element_interactions -->
      <div
        class="resizer"
        role="separator"
        aria-orientation="vertical"
        aria-label="Resize the side panel"
        aria-valuenow={sideWidth}
        tabindex="0"
        title="Drag to resize · double-click to reset"
        onpointerdown={startResize}
        ondblclick={() => ui.setSideWidth(SIDE_DEFAULT)}
        onkeydown={resizeByKey}
      ></div>
    {/if}
    <div class="side-tabs">
      <button class:active={ui.sideTab === 'inspector'} title="Inspector" aria-label="Inspector" onclick={() => ((ui.sideTab = 'inspector'), (ui.sideOpen = true))}>
        <SlidersVertical size={14} /> <span class="lbl">Inspector</span>
        {#if flows.selected}<span class="dot"></span>{/if}
      </button>
      <button class:active={ui.sideTab === 'debug'} title="Console" aria-label="Console" onclick={() => ((ui.sideTab = 'debug'), (ui.sideOpen = true))}>
        <Bug size={14} /> <span class="lbl">Console</span>
        {#if unread}<span class="count">{unread > 99 ? '99+' : unread}</span>{/if}
      </button>
      <button class:active={ui.sideTab === 'context'} title="Context" aria-label="Context" onclick={() => ((ui.sideTab = 'context'), (ui.sideOpen = true))}>
        <Database size={14} /> <span class="lbl">Context</span>
      </button>
      <button class:active={ui.sideTab === 'tests'} title="Tests" aria-label="Tests" onclick={() => ((ui.sideTab = 'tests'), (ui.sideOpen = true))}>
        <FlaskConical size={14} /> <span class="lbl">Tests</span>
        {#if tests.summary.fail}<span class="count fail">{tests.summary.fail}</span>{/if}
      </button>
      <button class:active={ui.sideTab === 'recordings'} title="Recordings" aria-label="Recordings" onclick={() => ((ui.sideTab = 'recordings'), (ui.sideOpen = true))}>
        <Disc size={14} /> <span class="lbl">Recordings</span>
        {#if recordings.current}<span class="dot rec"></span>{/if}
      </button>
      <button class:active={ui.sideTab === 'health'} title="Health" aria-label="Health" onclick={() => ((ui.sideTab = 'health'), (ui.sideOpen = true))}>
        <HeartPulse size={14} /> <span class="lbl">Health</span>
      </button>
      <button class:active={ui.sideTab === 'help'} title="Help" aria-label="Help" onclick={() => ((ui.sideTab = 'help'), (ui.sideOpen = true))}>
        <BookOpen size={14} /> <span class="lbl">Help</span>
      </button>
      <button class="collapse" onclick={() => (ui.sideOpen = false)} title="Hide the side panel" aria-label="Hide the side panel">
        <PanelRightClose size={15} />
      </button>
    </div>
    {#if ui.sideOpen}
      <div class="side-body" class:pad={ui.sideTab === 'inspector'}>
        {#if ui.sideTab === 'inspector'}
          <Inspector />
        {:else if ui.sideTab === 'help'}
          <HelpPanel />
        {:else if ui.sideTab === 'context'}
          <ContextPanel />
        {:else if ui.sideTab === 'tests'}
          <TestsPanel />
        {:else if ui.sideTab === 'health'}
          <HealthPanel />
        {:else if ui.sideTab === 'recordings'}
          <RecordingsPanel />
        {:else}
          <DebugPanel />
        {/if}
      </div>
    {/if}
  </aside>
</div>

<style>
  .editor {
    display: grid;
    --pal-w: 232px;
    position: relative;
    grid-template-columns: var(--pal-w) minmax(0, 1fr) var(--side-w, 380px);
    height: 100%;
    transition: grid-template-columns 260ms var(--ease);
  }
  .editor.dragging {
    transition: none;
    cursor: col-resize;
    user-select: none;
  }
  .editor.no-palette {
    --pal-w: 0px;
  }
  .editor.closed {
    grid-template-columns: var(--pal-w) minmax(0, 1fr) 0px;
  }
  /* a hidden column keeps its grid cell (0 wide), so the canvas stays in the middle one */
  .editor.no-palette :global(.palette),
  .editor.closed .side {
    visibility: hidden;
    overflow: hidden;
    border: 0;
  }
  .edge {
    position: absolute;
    top: 50%;
    translate: 0 -50%;
    z-index: 6;
    display: flex;
    flex-direction: column;
    gap: 2px;
    padding: 4px;
    border: 1px solid var(--border);
    background: var(--surface);
    box-shadow: var(--shadow-sm, 0 1px 3px rgb(0 0 0 / 0.08));
    color: var(--text-2);
  }
  .edge.left {
    left: var(--pal-w);
    border-left: 0;
    border-radius: 0 var(--radius-sm) var(--radius-sm) 0;
    padding: 10px 4px;
  }
  .edge.right {
    right: 0;
    border-right: 0;
    border-radius: var(--radius-sm) 0 0 var(--radius-sm);
  }
  .edge.left:hover,
  .edge.right button:hover {
    color: var(--text);
    background: var(--surface-hover);
  }
  .edge.right button {
    position: relative;
    display: grid;
    place-items: center;
    width: 30px;
    height: 30px;
    border: 0;
    border-radius: var(--radius-sm);
    background: none;
    color: inherit;
  }
  .edge .dot {
    position: absolute;
    top: 5px;
    right: 5px;
  }
  .edge .count {
    position: absolute;
    top: -4px;
    right: -6px;
    padding: 0 4px;
    line-height: 14px;
    font-size: 9px;
  }
  .side {
    position: relative;
    display: flex;
    flex-direction: column;
    min-height: 0;
    min-width: 0;
    background: var(--surface);
    border-left: 1px solid var(--border);
  }
  .resizer {
    position: absolute;
    top: 0;
    bottom: 0;
    left: -4px;
    width: 8px;
    cursor: col-resize;
    z-index: 5;
    touch-action: none;
  }
  .resizer::after {
    content: '';
    position: absolute;
    top: 0;
    bottom: 0;
    left: 3px;
    width: 2px;
    background: transparent;
    transition: background 150ms var(--ease);
  }
  .resizer:hover::after,
  .resizer:focus-visible::after,
  .dragging .resizer::after {
    background: var(--accent);
  }
  .resizer:focus-visible {
    outline: none;
  }
  .side-tabs {
    container-type: inline-size;
    display: flex;
    align-items: center;
    gap: 2px;
    height: 40px;
    padding: 0 var(--space-2);
    border-bottom: 1px solid var(--border);
  }
  .side-tabs button {
    display: flex;
    align-items: center;
    gap: 6px;
    height: 30px;
    padding: 0 10px;
    border: 0;
    border-radius: var(--radius-sm);
    background: none;
    color: var(--text-2);
    font-size: var(--text-sm);
    font-weight: 550;
  }
  .side-tabs button:hover {
    background: var(--surface-hover);
    color: var(--text);
  }
  .side-tabs button.active {
    background: var(--surface-3);
    color: var(--text);
  }
  /* a narrow column: the tabs not shown keep their icon only */
  @container (max-width: 420px) {
    .side-tabs button:not(.active) .lbl {
      display: none;
    }
    .side-tabs button:not(.active):not(.collapse) {
      padding: 0 8px;
    }
  }
  .collapse {
    margin-left: auto;
    width: 32px;
    justify-content: center;
    padding: 0 !important;
  }
  .dot {
    width: 6px;
    height: 6px;
    border-radius: 50%;
    background: var(--accent);
  }
  .count.fail {
    background: var(--danger);
    color: #fff;
  }
  .count {
    padding: 0 6px;
    border-radius: 999px;
    background: var(--accent);
    color: var(--accent-contrast);
    font-size: 10px;
    font-weight: 700;
    line-height: 16px;
  }
  .side-body {
    flex: 1;
    min-height: 0;
    overflow-y: auto;
  }
  .side-body.pad {
    padding: var(--space-4);
  }

  /* a phone: the canvas alone, the side panel a sheet rising from the bottom, the edge buttons in
     the bottom right corner */
  .editor.phone,
  .editor.phone.closed {
    grid-template-columns: minmax(0, 1fr);
  }
  .editor.phone .side {
    position: fixed;
    left: 0;
    right: 0;
    bottom: 0;
    z-index: 30;
    height: 62dvh;
    border: 1px solid var(--border);
    border-bottom: 0;
    border-radius: 16px 16px 0 0;
    box-shadow: 0 -10px 30px rgb(0 0 0 / 0.18);
    padding-bottom: env(safe-area-inset-bottom); /* above the home bar */
    animation: rise 220ms var(--ease);
  }
  .editor.phone.tall .side {
    height: 85dvh;
  }
  .editor.phone.closed .side {
    display: none;
  }
  @keyframes rise {
    from {
      translate: 0 40%;
      opacity: 0;
    }
  }
  .grabber {
    flex: none;
    width: 36px;
    height: 4px;
    margin: 8px auto 0;
    border-radius: 2px;
    background: var(--border-strong);
  }
  .editor.phone .edge.right {
    top: auto;
    bottom: calc(12px + env(safe-area-inset-bottom));
    right: calc(12px + env(safe-area-inset-right));
    translate: none;
    flex-direction: row;
    border: 1px solid var(--border);
    border-radius: var(--radius-md);
  }
  .editor.phone .edge.right button {
    width: 40px;
    height: 40px;
  }
  .editor.phone .side-tabs button {
    height: 36px;
  }
  .editor.phone .collapse {
    width: 40px;
  }

  /* narrow (a tiled desktop window…): no palette, so two columns — a hidden grid item takes
     no column, and the canvas would otherwise land in the palette's empty one */
  @media (max-width: 900px) {
    .editor {
      grid-template-columns: minmax(0, 1fr) var(--side-w, 320px);
    }
    .editor.closed {
      grid-template-columns: minmax(0, 1fr) 0px;
    }
    .edge.left {
      display: none; /* no palette at this width anyway */
    }
    .editor :global(.palette) {
      display: none;
    }
  }
  .dot.rec {
    background: var(--danger);
  }
</style>
