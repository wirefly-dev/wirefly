<script lang="ts">
  import { tick } from 'svelte';
  import { fade, fly } from 'svelte/transition';
  import { Pencil, Check, Plus, Smartphone, Monitor, LayoutGrid, Maximize, Trash2 } from '@lucide/svelte';
  import { ui } from '../stores/ui.svelte';
  import { auth } from '../stores/auth.svelte';
  import { dashboard, COLS, type Placement } from '../stores/dashboard.svelte';
  import { typeOf } from '../catalog.svelte';
  import WidgetCard from './WidgetCard.svelte';
  import NotesBell from './NotesBell.svelte';
  import { mobileLayout } from './mobile';

  const KIOSK_PAD = 8;

  let width = $state(0);
  let viewHeight = $state(0);
  const GAP = $derived(ui.kiosk ? 8 : 14);
  // kiosk: the rows of the page fill the screen height exactly (a 1280×400 rack screen…)
  const usedRows = $derived(Math.max(1, ...dashboard.layout.map((p) => p.y + p.h)));
  const ROW = $derived(
    ui.kiosk && viewHeight
      ? Math.max(36, (viewHeight - 2 * KIOSK_PAD - GAP * (usedRows - 1)) / usedRows)
      : 88,
  );

  // the page named in the URL (#/dashboard?page=…)
  $effect(() => {
    const wanted = ui.routePage;
    if (wanted && dashboard.knownPages.includes(wanted)) dashboard.page = wanted;
  });
  $effect(() => {
    if (ui.kiosk) dashboard.editing = false;
  });
  // the tabs of the pages scroll on a phone: keep the open one in sight (a rotated phone too)
  let tabs = $state<HTMLElement>();
  function showOpenTab() {
    const el = tabs?.querySelector<HTMLElement>('.active');
    if (!tabs || !el) return;
    if (el.offsetLeft < tabs.scrollLeft) tabs.scrollLeft = el.offsetLeft;
    else if (el.offsetLeft + el.offsetWidth > tabs.scrollLeft + tabs.clientWidth)
      tabs.scrollLeft = el.offsetLeft + el.offsetWidth - tabs.clientWidth;
  }
  $effect(() => {
    void dashboard.page;
    void dashboard.knownPages.length; // the tabs come with the project, maybe after the page
    tick().then(showOpenTab);
  });
  $effect(() => {
    if (!tabs) return;
    const watch = new ResizeObserver(showOpenTab);
    watch.observe(tabs);
    return () => watch.disconnect();
  });
  let newPage = $state<string | null>(null);
  let preview = $state<'auto' | 'mobile'>('auto');
  // a phone (or a narrow window): two columns, nothing to arrange. The window's width, not the frame's:
  // the phone preview narrows the frame, and must keep its way back
  const narrow = $derived(ui.phone);
  const compact = $derived(!ui.kiosk && (preview === 'mobile' || narrow));
  const colW = $derived((width - GAP * (COLS - 1)) / COLS);

  // live drag/resize state
  let active = $state<{
    id: string;
    mode: 'move' | 'resize';
    start: { x: number; y: number };
    orig: Placement;
    dx: number;
    dy: number;
    target: Placement;
    valid: boolean;
  } | null>(null);

  const rect = (p: Pick<Placement, 'x' | 'y' | 'w' | 'h'>) => ({
    left: p.x * (colW + GAP),
    top: p.y * (ROW + GAP),
    width: p.w * colW + (p.w - 1) * GAP,
    height: p.h * ROW + (p.h - 1) * GAP,
  });

  // mobile: two columns (see mobile.ts)
  const MOBILE_ROW = 44;
  const stacked = $derived(mobileLayout(dashboard.layout, COLS));

  const rows = $derived(
    ui.kiosk
      ? usedRows
      : Math.max(4, ...dashboard.layout.map((p) => p.y + p.h), active ? active.target.y + active.target.h + 1 : 0),
  );

  function begin(e: PointerEvent, p: Placement, mode: 'move' | 'resize') {
    e.preventDefault();
    (e.currentTarget as Element).setPointerCapture(e.pointerId);
    active = { id: p.id, mode, start: { x: e.clientX, y: e.clientY }, orig: p, dx: 0, dy: 0, target: p, valid: true };
  }

  function onpointermove(e: PointerEvent) {
    if (!active) return;
    const dx = e.clientX - active.start.x;
    const dy = e.clientY - active.start.y;
    const cx = Math.round(dx / (colW + GAP));
    const cy = Math.round(dy / (ROW + GAP));
    const o = active.orig;
    let target: Placement;
    if (active.mode === 'move') {
      target = { ...o, x: Math.max(0, Math.min(COLS - o.w, o.x + cx)), y: Math.max(0, o.y + cy) };
    } else {
      target = { ...o, w: Math.max(2, Math.min(COLS - o.x, o.w + cx)), h: Math.max(1, o.h + cy) };
    }
    active.dx = dx;
    active.dy = dy;
    active.target = target;
    active.valid = !dashboard.collides(target, o.id);
  }

  function onpointerup() {
    if (!active) return;
    if (active.valid) dashboard.move(active.id, active.target);
    active = null;
  }

  function style(p: Placement) {
    let r = rect(p);
    if (active?.id === p.id) {
      if (active.mode === 'move') r = { ...r, left: r.left + active.dx, top: r.top + active.dy };
      else r = { ...r, width: Math.max(colW * 2, r.width + active.dx), height: Math.max(ROW, r.height + active.dy) };
    }
    return `left:${r.left}px;top:${r.top}px;width:${r.width}px;height:${r.height}px`;
  }
</script>

<svelte:window {onpointermove} {onpointerup} />

<div class="dash" class:kiosk={ui.kiosk}>
  {#if !ui.kiosk}
  <div class="head">
    <nav class="pages" bind:this={tabs}>
      {#each dashboard.knownPages as p}
        <button class:active={dashboard.page === p} onclick={() => (dashboard.page = p)}>{p}</button>
      {/each}
      {#if dashboard.editing}
        {#if newPage !== null}
          <!-- svelte-ignore a11y_autofocus -->
          <input
            class="input page-input"
            placeholder="Page name"
            autofocus
            bind:value={newPage}
            onkeydown={(e) => {
              if (e.key === 'Enter') {
                dashboard.addPage(newPage ?? '');
                newPage = null;
              } else if (e.key === 'Escape') newPage = null;
            }}
            onblur={() => (newPage = null)}
          />
        {:else}
          <button class="add-page" title="Add page" onclick={() => (newPage = '')}><Plus size={14} /></button>
        {/if}
        {@const used = dashboard.widgetsOn(dashboard.page)}
        <button
          class="add-page"
          aria-label="Delete page {dashboard.page}"
          title={dashboard.knownPages.length < 2
            ? 'The last page cannot be deleted'
            : used
              ? `${used} widget${used > 1 ? 's are' : ' is'} assigned to "${dashboard.page}": move or delete ${used > 1 ? 'them' : 'it'} in the flows first`
              : `Delete page "${dashboard.page}"`}
          disabled={dashboard.knownPages.length < 2 || used > 0}
          onclick={() => dashboard.deletePage(dashboard.page)}><Trash2 size={14} /></button>
      {/if}
    </nav>
    <div class="tools">
      {#if auth.admin && !narrow}
      <div class="preview">
        <button class:on={preview === 'auto'} onclick={() => (preview = 'auto')} title="Desktop"><Monitor size={15} /></button>
        <button class:on={preview === 'mobile'} onclick={() => (preview = 'mobile')} title="Mobile preview"><Smartphone size={15} /></button>
      </div>
      {/if}
      {#if !auth.admin || (narrow && !dashboard.editing)}
        <!-- the layout is the admins', arranged on a wider screen -->
      {:else if dashboard.editing}
        <button class="btn btn-primary" onclick={() => (dashboard.editing = false)}><Check size={15} /> Done</button>
      {:else}
        <button class="btn" onclick={() => ((dashboard.editing = true), (preview = 'auto'))} disabled={compact}>
          <Pencil size={14} /> Edit layout
        </button>
      {/if}
      <NotesBell />
      <button
        class="btn btn-ghost btn-icon"
        title="Full screen for a wall or rack screen (Escape to leave)"
        aria-label="Kiosk mode"
        onclick={() => ui.enterKiosk(dashboard.page)}
      >
        <Maximize size={15} />
      </button>
    </div>
  </div>
  {/if}

  <div class="scroll" bind:clientHeight={viewHeight}>
    <div class="frame" class:mobile={preview === 'mobile'} bind:clientWidth={width}>
      {#if dashboard.editing && dashboard.unplaced.length}
        <div class="tray" transition:fly={{ y: -8, duration: 180 }}>
          <span class="label">Available widgets</span>
          {#each dashboard.unplaced as n (n.id)}
            {@const t = typeOf(n.data.type)}
            <button class="chip" onclick={() => dashboard.place(n.id, n.data.type, n.data.config)}>
              <t.icon size={13} />
              {n.data.config.label || n.data.config.name || t.label}
              <Plus size={13} />
            </button>
          {/each}
        </div>
      {/if}

      {#key dashboard.page}
        <div in:fade={{ duration: 180 }}>
          {#if dashboard.layout.length === 0}
            <div class="empty">
              <LayoutGrid size={30} strokeWidth={1.4} />
              <p class="t">This page is empty</p>
              {#if auth.admin}
                <p>
                  Add a dashboard node (Button, Gauge, Chart…) in the flow editor and set its page to
                  <b>{dashboard.page}</b>, then place it here in edit mode.
                </p>
              {:else}
                <p>Nothing has been placed on it yet.</p>
              {/if}
            </div>
          {:else if compact}
            <div class="stack" style="--row: {MOBILE_ROW}px">
              {#each stacked as p (p.id)}
                <div class="cell" style="grid-column: {p.col + 1} / span {p.cols}; grid-row: {p.row + 1} / span {p.rows}">
                  <WidgetCard
                    nodeId={p.id}
                    editing={false}
                    compact
                    ondragstart={() => {}}
                    onresizestart={() => {}}
                    onremove={() => {}}
                  />
                </div>
              {/each}
            </div>
          {:else}
            <div
              class="grid"
              class:editing={dashboard.editing}
              style="height: {rows * (ROW + GAP) - GAP}px; --col: {colW + GAP}px; --row: {ROW + GAP}px"
            >
              {#if active}
                {@const r = rect(active.target)}
                <div
                  class="ghost"
                  class:invalid={!active.valid}
                  style="left:{r.left}px;top:{r.top}px;width:{r.width}px;height:{r.height}px"
                ></div>
              {/if}
              {#each dashboard.layout as p (p.id)}
                <div class="item" class:dragging={active?.id === p.id} style={style(p)}>
                  <WidgetCard
                    nodeId={p.id}
                    editing={dashboard.editing}
                    compact={false}
                    ondragstart={(e) => begin(e, p, 'move')}
                    onresizestart={(e) => begin(e, p, 'resize')}
                    onremove={() => dashboard.remove(p.id)}
                  />
                </div>
              {/each}
            </div>
          {/if}
        </div>
      {/key}
    </div>
  </div>
</div>

<style>
  .dash {
    display: flex;
    flex-direction: column;
    height: 100%;
    background: var(--bg);
  }
  .head {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: var(--space-3);
    padding: var(--space-4) var(--space-5) 0;
    position: relative;
    z-index: 5; /* the bell's list opens over the widgets */
  }
  .pages {
    position: relative; /* the offsets of the tabs, to scroll the open one in sight */
    flex: 1;
    min-width: 0;
    display: flex;
    gap: var(--space-1);
    overflow-x: auto;
  }
  .pages button {
    height: 34px;
    padding: 0 var(--space-4);
    border: 0;
    border-radius: 999px;
    background: none;
    color: var(--text-2);
    font-size: var(--text-md);
    font-weight: 550;
    white-space: nowrap;
    transition: all var(--dur-fast) var(--ease);
  }
  .pages button:hover {
    color: var(--text);
    background: var(--surface-hover);
  }
  .pages button.active {
    background: var(--text);
    color: var(--bg);
  }
  .page-input {
    width: 150px;
    height: 34px;
    border-radius: 999px;
  }
  .pages .add-page {
    width: 34px;
    padding: 0;
    display: grid;
    place-items: center;
    border: 1px dashed var(--border-strong);
  }
  .pages .add-page:disabled {
    opacity: 0.4;
    cursor: not-allowed;
  }
  .tools {
    display: flex;
    gap: var(--space-2);
  }
  .preview {
    display: flex;
    padding: 2px;
    border-radius: var(--radius-sm);
    background: var(--surface-3);
  }
  .preview button {
    display: grid;
    place-items: center;
    width: 30px;
    height: 28px;
    border: 0;
    border-radius: 5px;
    background: none;
    color: var(--text-3);
  }
  .preview button.on {
    background: var(--surface);
    color: var(--text);
    box-shadow: var(--shadow-sm);
  }
  .btn:disabled {
    opacity: 0.5;
    cursor: default;
  }

  .scroll {
    flex: 1;
    min-height: 0;
    overflow-y: auto;
    padding: var(--space-5);
  }
  .kiosk .scroll {
    padding: max(8px, env(safe-area-inset-top)) max(8px, env(safe-area-inset-right)) max(8px, env(safe-area-inset-bottom))
      max(8px, env(safe-area-inset-left));
    overflow-x: hidden; /* rows fit the height; a page with too many rows still scrolls */
  }
  .kiosk .frame {
    max-width: none;
  }
  .frame {
    max-width: 1400px;
    margin: 0 auto;
    transition: max-width 300ms var(--ease);
  }
  .frame.mobile {
    max-width: 390px;
    padding: var(--space-4);
    border: 1px solid var(--border);
    border-radius: 28px;
    background: var(--bg);
    box-shadow: var(--shadow-lg);
  }

  .tray {
    display: flex;
    align-items: center;
    flex-wrap: wrap;
    gap: var(--space-2);
    margin-bottom: var(--space-4);
    padding: var(--space-3);
    border: 1px dashed var(--accent);
    border-radius: var(--radius-md);
    background: var(--accent-soft);
  }
  .tray .label {
    margin-right: var(--space-2);
  }
  .chip {
    display: inline-flex;
    align-items: center;
    gap: 6px;
    height: 28px;
    padding: 0 10px;
    border: 1px solid var(--border);
    border-radius: 999px;
    background: var(--surface);
    font-size: var(--text-sm);
    font-weight: 500;
  }
  .chip:hover {
    border-color: var(--accent);
    color: var(--accent);
  }

  .grid {
    position: relative;
    transition: height var(--dur) var(--ease);
  }
  .grid.editing {
    background-image:
      linear-gradient(to right, color-mix(in srgb, var(--accent) 4%, transparent) calc(100% - 14px), transparent 0),
      linear-gradient(to bottom, color-mix(in srgb, var(--accent) 4%, transparent) calc(100% - 14px), transparent 0);
    background-size:
      var(--col) var(--row),
      var(--col) var(--row);
    background-blend-mode: multiply;
    border-radius: var(--radius-md);
  }
  .item {
    position: absolute;
    transition:
      left 220ms var(--ease),
      top 220ms var(--ease),
      width 220ms var(--ease),
      height 220ms var(--ease);
  }
  .item.dragging {
    transition: none;
    z-index: 5;
    filter: drop-shadow(0 18px 30px rgba(0, 0, 0, 0.2));
  }
  .ghost {
    position: absolute;
    border: 2px dashed var(--accent);
    border-radius: var(--radius-lg);
    background: var(--accent-soft);
    transition: all 120ms var(--ease);
  }
  .ghost.invalid {
    border-color: var(--danger);
    background: color-mix(in srgb, var(--danger) 10%, transparent);
  }

  .stack {
    display: grid;
    grid-template-columns: repeat(2, minmax(0, 1fr));
    grid-auto-rows: var(--row);
    gap: 10px;
  }

  .empty {
    display: flex;
    flex-direction: column;
    align-items: center;
    max-width: 420px;
    margin: 80px auto;
    text-align: center;
    color: var(--text-3);
    font-size: var(--text-sm);
  }
  .empty p {
    margin: 4px 0;
  }
  .empty .t {
    margin-top: var(--space-3);
    color: var(--text-2);
    font-size: var(--text-lg);
    font-weight: 600;
  }
  @media (max-width: 560px) {
    .head {
      padding: var(--space-3) var(--space-3) 0;
    }
    .scroll {
      padding: var(--space-3) calc(var(--space-3) + env(safe-area-inset-right))
        calc(var(--space-3) + env(safe-area-inset-bottom)) calc(var(--space-3) + env(safe-area-inset-left));
    }
    .pages {
      scrollbar-width: none;
    }
  }
</style>
