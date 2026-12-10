<script lang="ts">
  import { Search, ChevronDown, Package, Plus, Pencil, Link, PanelLeftClose, Copy } from '@lucide/svelte';
  import { slide } from 'svelte/transition';
  import { allCategories, allTypes, typeOf, type NodeType } from '../catalog.svelte';
  import { canvas } from './canvas';
  import { ui } from '../stores/ui.svelte';
  import { flows } from '../stores/flows.svelte';
  import { visibleTypes } from './palettefilter';
  import { packUpdates } from '../stores/updates.svelte';
  import DuplicateForm from './DuplicateForm.svelte';

  let query = $state('');
  let collapsed = $state<Record<string, boolean>>({});
  /** right-click menu on a node: its item, or the Duplicate form opened from it */
  let menu = $state<{ x: number; y: number; t: NodeType; form: boolean } | null>(null);

  // the nodes of the categories not hidden (Manage palette); a hidden category has no group at all
  const shown = $derived(visibleTypes(allTypes(), ui.hiddenCategories));

  const groups = $derived(
    allCategories()
      .map((c) => ({
        ...c,
        items: shown.filter(
          (t) =>
            t.category === c.id &&
            t.type !== 'server-ref' && // created from a server of another tab (below)
            placeable(t) &&
            (!query ||
              t.label.toLowerCase().includes(query.toLowerCase()) ||
              t.description.toLowerCase().includes(query.toLowerCase())),
        ),
      }))
      // the Subflows group always shows, for its "New subflow" button
      .filter(
        (g) =>
          !ui.hiddenCategories.includes(g.id) &&
          (g.items.length || (g.id === 'subflows' && !query) || (g.id === 'servers' && shortcuts.length)),
      ),
  );

  function openMenu(e: MouseEvent, t: NodeType) {
    if (t.source === 'subflow') return;
    e.preventDefault();
    menu = { x: Math.min(e.clientX, window.innerWidth - 270), y: Math.min(e.clientY, window.innerHeight - 160), t, form: false };
  }

  function showDuplicateForm() {
    if (menu) menu = { ...menu, form: true };
  }

  /** Servers of the other tabs: dropping one adds a shortcut to it here (service wires stay in a tab). */
  const shortcuts = $derived.by(() => {
    const here = flows.active?.id;
    const out: { id: string; name: string; tab: string; kind: NodeType }[] = [];
    for (const tab of flows.tabs) {
      if (tab.id === here) continue;
      for (const n of tab.nodes) {
        const t = typeOf(n.data.type);
        if (!t.provides || t.provides === '*') continue;
        const name = String(n.data.config.name || t.label);
        if (query && !name.toLowerCase().includes(query.toLowerCase())) continue;
        out.push({ id: n.id, name, tab: tab.label, kind: t });
      }
    }
    return out;
  });
  const refConfig = (s: { id: string; name: string }) => ({ server: s.id, name: s.name });

  function ondragshortcut(e: DragEvent, s: { id: string; name: string }) {
    e.dataTransfer?.setData('application/wirefly', 'server-ref');
    e.dataTransfer?.setData('application/wirefly-config', JSON.stringify(refConfig(s)));
    if (e.dataTransfer) e.dataTransfer.effectAllowed = 'move';
  }

  /** Ports only inside a subflow; a subflow never inside itself. */
  function placeable(t: NodeType): boolean {
    const inSubflow = flows.active?.kind === 'subflow';
    if (t.type === 'subflow-in' || t.type === 'subflow-out') return inSubflow;
    const sf = flows.subflowOfType(t.type);
    return !sf || flows.canPlace(sf.id);
  }

  function newSubflow() {
    const sf = flows.newSubflow();
    flows.openSubflow(sf.id);
    ui.sideTab = 'inspector';
    ui.sideOpen = true;
  }

  function ondragstart(e: DragEvent, t: NodeType) {
    e.dataTransfer?.setData('application/wirefly', t.type);
    if (e.dataTransfer) e.dataTransfer.effectAllowed = 'move';
  }
</script>

<aside class="palette">
  <div class="head">
    <div class="search">
      <Search size={14} />
      <input placeholder="Filter nodes" bind:value={query} />
    </div>
    <button class="hide" onclick={() => (ui.paletteShown = false)} title="Hide the palette" aria-label="Hide the palette">
      <PanelLeftClose size={15} />
    </button>
  </div>

  <div class="list">
    {#each groups as g (g.id)}
      <section>
        <button class="cat" onclick={() => (collapsed[g.id] = !collapsed[g.id])}>
          <span class="swatch" style="background: var(--cat-{g.id}, var(--cat-pack))"></span>
          <span class="label">{g.label}</span>
          <span class="count">{g.items.length}</span>
          <span class="chev" class:closed={collapsed[g.id] && !query}><ChevronDown size={14} /></span>
        </button>
        {#if !collapsed[g.id] || query}
          <div class="items" transition:slide={{ duration: 160 }}>
            {#if g.id === 'subflows'}
              <button class="new-subflow" onclick={newSubflow} title="Create an empty subflow (or select nodes and press Ctrl+Shift+G)">
                <Plus size={13} /> New subflow
              </button>
            {/if}
            {#if g.id === 'servers'}
              {#each shortcuts as s (s.id)}
                <div
                  class="item shortcut"
                  role="button"
                  tabindex="0"
                  draggable="true"
                  title="Shortcut to “{s.name}” (tab {s.tab}): wire it like the server itself"
                  style="--cat: var(--cat-servers)"
                  ondragstart={(e) => ondragshortcut(e, s)}
                  ondblclick={() => canvas.addAtCenter('server-ref', refConfig(s))}
                  onkeydown={(e) => e.key === 'Enter' && canvas.addAtCenter('server-ref', refConfig(s))}
                >
                  <span class="icon"><Link size={14} strokeWidth={2.1} /></span>
                  <span class="name">{s.name}</span>
                  <span class="tag" title="Server of the tab {s.tab}">{s.tab}</span>
                </div>
              {/each}
            {/if}
            {#each g.items as t (t.type)}
              <div
                class="item"
                role="button"
                tabindex="0"
                draggable="true"
                title={t.description}
                style="--cat: var(--cat-{t.category}, var(--cat-pack))"
                ondragstart={(e) => ondragstart(e, t)}
                oncontextmenu={(e) => openMenu(e, t)}
                ondblclick={() => canvas.addAtCenter(t.type)}
                onkeydown={(e) => e.key === 'Enter' && canvas.addAtCenter(t.type)}
              >
                <span class="icon"><t.icon size={14} strokeWidth={2.1} /></span>
                <span class="name">{t.label}</span>
                {#if t.source === 'subflow'}
                  <button
                    class="help nodrag"
                    title="Edit subflow"
                    aria-label="Edit {t.label}"
                    draggable="false"
                    onclick={(e) => {
                      e.stopPropagation();
                      flows.openSubflow(t.type.slice('subflow:'.length));
                    }}
                    ondblclick={(e) => e.stopPropagation()}
                  ><Pencil size={11} /></button>
                {/if}
                {#if t.source === 'project'}<span class="tag mine" title="Defined in this project (Node Studio)">MINE</span>
                {:else if t.widget}<span class="tag">UI</span>{/if}
                <button
                  class="help nodrag"
                  title="Help"
                  aria-label="Help for {t.label}"
                  draggable="false"
                  onclick={(e) => {
                    e.stopPropagation();
                    ui.showHelp(t.type);
                    ui.setView('editor');
                  }}
                  ondblclick={(e) => e.stopPropagation()}
                >?</button>
              </div>
            {/each}
          </div>
        {/if}
      </section>
    {/each}
  </div>

  <button class="manage" onclick={() => (ui.manageTab = packUpdates.available.length ? 'packs' : 'nodes')}>
    <Package size={14} /> Manage palette
    {#if packUpdates.available.length}
      <span class="updates" title="Pack updates available: {packUpdates.available.join(', ')}">{packUpdates.available.length}</span>
    {/if}
  </button>

  {#if menu}
    <div class="menu" role="menu" tabindex="-1" style="left: {menu.x}px; top: {menu.y}px" oncontextmenu={(e) => e.preventDefault()}>
      {#if menu.form}
        <DuplicateForm type={menu.t.type} label={menu.t.label} onclose={() => (menu = null)} />
      {:else}
        <button role="menuitem" class="menu-item" onclick={showDuplicateForm}>
          <Copy size={13} /> Duplicate to customise…
        </button>
      {/if}
    </div>
  {/if}
</aside>

<!-- a click outside the menu closes it (a click inside, the Duplicate form included, does not). The path is
     the one at the time of the click: "Duplicate to customise…" replaces itself with the form, so the clicked
     button is no longer in the page when the click reaches the window. -->
<svelte:window
  onclick={(e) => menu && !e.composedPath().some((el) => el instanceof Element && el.classList.contains('menu')) && (menu = null)}
  onkeydown={(e) => e.key === 'Escape' && (menu = null)}
/>


<style>
  .palette {
    display: flex;
    flex-direction: column;
    min-height: 0;
    background: var(--surface);
    border-right: 1px solid var(--border);
  }
  .new-subflow {
    display: flex;
    align-items: center;
    gap: 6px;
    width: 100%;
    margin: 2px 0 4px;
    padding: 6px 8px;
    border: 1px dashed color-mix(in srgb, var(--cat-subflows) 45%, var(--border));
    border-radius: var(--radius-sm);
    background: none;
    color: var(--text-2);
    font-size: var(--text-sm);
  }
  .new-subflow:hover {
    background: color-mix(in srgb, var(--cat-subflows) 8%, transparent);
    color: var(--text);
  }
  .head {
    display: flex;
    align-items: center;
    gap: 4px;
    margin: var(--space-3) var(--space-2) var(--space-3) var(--space-3);
  }
  .hide {
    display: grid;
    place-items: center;
    flex: none;
    width: 30px;
    height: 30px;
    border: 0;
    border-radius: var(--radius-sm);
    background: none;
    color: var(--text-3);
  }
  .hide:hover {
    background: var(--surface-hover);
    color: var(--text);
  }
  .search {
    display: flex;
    flex: 1;
    min-width: 0;
    align-items: center;
    gap: var(--space-2);
    padding: 0 10px;
    height: 34px;
    border: 1px solid var(--border);
    border-radius: var(--radius-sm);
    background: var(--surface-2);
    color: var(--text-3);
  }
  .search:focus-within {
    border-color: var(--accent);
    box-shadow: 0 0 0 3px var(--accent-soft);
  }
  .search input {
    flex: 1;
    min-width: 0;
    border: 0;
    outline: 0;
    background: none;
    font-size: var(--text-sm);
  }
  .list {
    flex: 1;
    overflow-y: auto;
    padding: 0 var(--space-2) var(--space-3);
  }
  section + section {
    margin-top: var(--space-1);
  }
  .cat {
    display: flex;
    align-items: center;
    gap: var(--space-2);
    width: 100%;
    padding: 8px 6px;
    border: 0;
    background: none;
    border-radius: var(--radius-sm);
  }
  .cat:hover {
    background: var(--surface-hover);
  }
  .swatch {
    width: 8px;
    height: 8px;
    border-radius: 3px;
  }
  .count {
    margin-left: auto;
    font-size: var(--text-xs);
    color: var(--text-3);
  }
  .chev {
    display: flex;
    color: var(--text-3);
    transition: rotate var(--dur) var(--ease);
  }
  .chev.closed {
    rotate: -90deg;
  }
  .items {
    display: flex;
    flex-direction: column;
    gap: 2px;
    padding: 2px 0 6px;
  }
  .item {
    display: flex;
    align-items: center;
    gap: 10px;
    padding: 5px 8px 5px 5px;
    border: 1px solid transparent;
    border-radius: var(--radius-sm);
    cursor: grab;
    font-size: var(--text-sm);
    user-select: none;
    transition:
      background var(--dur-fast) var(--ease),
      border-color var(--dur-fast) var(--ease);
  }
  .item:hover {
    background: var(--surface-2);
    border-color: var(--border);
  }
  .item:active {
    cursor: grabbing;
  }
  .icon {
    display: grid;
    place-items: center;
    width: 26px;
    height: 26px;
    border-radius: 7px;
    color: var(--cat);
    background: color-mix(in srgb, var(--cat) 14%, transparent);
  }
  .name {
    font-weight: 500;
  }
  .tag {
    margin-left: auto;
    padding: 1px 6px;
    border-radius: 999px;
    background: var(--accent-soft);
    color: var(--accent);
    font-size: 9.5px;
    font-weight: 700;
    letter-spacing: 0.04em;
  }
  .tag.mine {
    background: color-mix(in srgb, var(--ok) 15%, transparent);
    color: var(--ok);
  }
  .help {
    display: grid;
    place-items: center;
    width: 18px;
    height: 18px;
    margin-left: auto;
    padding: 0;
    border: 1px solid var(--border);
    border-radius: 50%;
    background: var(--surface);
    color: var(--text-3);
    font-size: 10.5px;
    font-weight: 700;
    opacity: 0;
    transition: opacity var(--dur-fast) var(--ease);
  }
  .help + .help {
    margin-left: 4px;
  }
  .tag + .help {
    margin-left: 4px;
  }
  .item:hover .help,
  .help:focus-visible {
    opacity: 1;
  }
  .help:hover {
    border-color: var(--accent);
    color: var(--accent);
  }
  .manage {
    display: flex;
    align-items: center;
    justify-content: center;
    gap: var(--space-2);
    margin: var(--space-3);
    height: 34px;
    border: 1px dashed var(--border-strong);
    border-radius: var(--radius-sm);
    background: none;
    color: var(--text-2);
    font-size: var(--text-sm);
  }
  .updates {
    min-width: 18px;
    height: 18px;
    padding: 0 5px;
    border-radius: 999px;
    background: var(--accent);
    color: var(--accent-contrast);
    font-size: 11px;
    font-weight: 600;
    line-height: 18px;
  }
  .manage:hover {
    color: var(--accent);
    border-color: var(--accent);
  }
  .menu {
    position: fixed;
    z-index: 60;
    width: 260px;
    padding: var(--space-1);
    border: 1px solid var(--border);
    border-radius: var(--radius-md);
    background: var(--surface);
    box-shadow: var(--shadow-lg);
  }
  .menu-item {
    display: flex;
    align-items: center;
    gap: var(--space-2);
    width: 100%;
    padding: 7px 8px;
    border: 0;
    border-radius: var(--radius-sm);
    background: none;
    color: var(--text);
    font-size: var(--text-sm);
    text-align: left;
  }
  .menu-item:hover {
    background: var(--surface-hover);
  }
</style>
