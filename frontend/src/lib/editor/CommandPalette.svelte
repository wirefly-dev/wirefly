<script lang="ts">
  import { onMount, type Component } from 'svelte';
  import { fade, scale } from 'svelte/transition';
  import {
    Search,
    Rocket,
    SunMoon,
    LayoutDashboard,
    Workflow,
    Database, HeartPulse,
    FlaskConical,
    FolderGit2,
    LayoutTemplate,
    CirclePause,
    Maximize,
    Wand2,
    Plus,
    CornerDownLeft,
    Code2,
    Undo2,
    Redo2,
    Boxes,
    FileUp,
    FileDown,
    Pencil,
    Trash2,
    Settings,
    Package,
    Power,
    PowerOff,
    Group,
    Ungroup,
    History,
    Link2,
  } from '@lucide/svelte';
  import { allTypes, typeOf } from '../catalog.svelte';
  import { searchConfigs } from './configsearch';
  import { flows } from '../stores/flows.svelte';
  import { exportFlow } from './exportflow';
  import { tests } from '../stores/tests.svelte';
  import { debug } from '../stores/debugger.svelte';
  import { ui } from '../stores/ui.svelte';
  import { live } from '../stores/live.svelte';
  import { canvas } from './canvas';
  import { visibleTypes } from './palettefilter';

  let { onclose, ondeploy }: { onclose: () => void; ondeploy: () => void } = $props();

  interface Cmd {
    id: string;
    group: 'Actions' | 'Add node' | 'Go to node' | 'In settings';
    label: string;
    hint?: string;
    icon: Component;
    color?: string;
    run: () => void;
  }

  const inEditor = (fn: () => void) => () => {
    if (ui.view !== 'editor') {
      ui.setView('editor');
      setTimeout(fn, 80);
    } else fn();
  };

  // the nodes selected when the palette opened (it is rebuilt at each opening)
  const selectedIds = flows.active?.nodes.filter((n) => n.selected).map((n) => n.id) ?? [];
  const selectedWires = flows.active?.edges.filter((e) => e.selected && e.type === 'pulse').map((e) => e.id) ?? [];
  const commands: Cmd[] = [
    { id: 'deploy', group: 'Actions', label: 'Deploy changes', hint: 'Ctrl D', icon: Rocket, run: () => ondeploy() },
    { id: 'theme', group: 'Actions', label: 'Toggle light / dark theme', icon: SunMoon, run: () => ui.toggleTheme() },
    { id: 'settings', group: 'Actions', label: 'Settings…', icon: Settings, run: () => (ui.settingsOpen = true) },
    { id: 'packs', group: 'Actions', label: 'Manage palette: packs and their updates', icon: Package, run: () => (ui.manageTab = 'packs') },
    { id: 'dash', group: 'Actions', label: 'Open dashboard', icon: LayoutDashboard, run: () => ui.setView('dashboard') },
    { id: 'flows', group: 'Actions', label: 'Open flow editor', icon: Workflow, run: () => ui.setView('editor') },
    { id: 'studio', group: 'Actions', label: 'Open Node Studio', icon: Code2, run: () => ui.setView('studio') },
    {
      id: 'context',
      group: 'Actions',
      label: 'Show context: what the nodes keep',
      icon: Database,
      run: inEditor(() => ((ui.sideTab = 'context'), (ui.sideOpen = true))),
    },
    ...(flows.selected && flows.active.kind === 'flow'
      ? ([
          {
            id: 'breakpoint',
            group: 'Actions',
            label: debug.breakpoints.has(flows.selected.id) ? 'Remove the breakpoint of the selected node' : 'Breakpoint on the selected node',
            hint: 'F9',
            icon: CirclePause,
            run: inEditor(() => flows.selected && debug.toggle(flows.selected.id).catch(() => {})),
          },
        ] satisfies Cmd[])
      : []),
    ...(debug.breakpoints.size || debug.held.length
      ? ([
          {
            id: 'nobreakpoints',
            group: 'Actions',
            label: 'Stop debugging: remove every breakpoint',
            icon: CirclePause,
            run: () => debug.clear().catch(() => {}),
          },
        ] satisfies Cmd[])
      : []),
    {
      id: 'health',
      group: 'Actions',
      label: 'Show health: errors and last message of each node',
      icon: HeartPulse,
      run: inEditor(() => ((ui.sideTab = 'health'), (ui.sideOpen = true))),
    },
    {
      id: 'tests',
      group: 'Actions',
      label: 'Run every test (Assert nodes)',
      icon: FlaskConical,
      run: inEditor(() => ((ui.sideTab = 'tests'), (ui.sideOpen = true), tests.run().catch(() => {}))),
    },
    { id: 'fit', group: 'Actions', label: 'Fit view', icon: Maximize, run: inEditor(() => canvas.fitView()) },
    { id: 'layout', group: 'Actions', label: 'Auto-arrange current flow', icon: Wand2, run: inEditor(() => canvas.autoLayout()) },
    { id: 'newflow', group: 'Actions', label: 'New flow tab', icon: Plus, run: inEditor(() => flows.addTab()) },
    ...(flows.selectedId
      ? ([
          {
            id: 'nodelink',
            group: 'Actions',
            label: 'Copy link to the selected node',
            hint: 'opens its tab and selects it',
            icon: Link2,
            run: () => {
              const url = ui.nodeLink(flows.selectedId!);
              navigator.clipboard?.writeText(url).then(
                () => live.toast('Link to the node copied', 'success', 2),
                () => live.toast(url, 'info', 8),
              );
            },
          },
        ] satisfies Cmd[])
      : []),
    ...(flows.active?.kind === 'flow'
      ? ([
          { id: 'renameflow', group: 'Actions', label: 'Rename current flow tab', icon: Pencil, run: inEditor(() => (flows.renamingId = flows.activeId)) },
          { id: 'deleteflow', group: 'Actions', label: 'Delete current flow tab…', icon: Trash2, run: inEditor(() => (flows.deletingId = flows.activeId)) },
          flows.active.disabled
            ? { id: 'enableflow', group: 'Actions', label: 'Enable current flow tab', icon: Power, run: inEditor(() => flows.setTabDisabled(flows.activeId, false)) }
            : { id: 'disableflow', group: 'Actions', label: 'Disable current flow tab', icon: PowerOff, run: inEditor(() => flows.setTabDisabled(flows.activeId, true)) },
        ] satisfies Cmd[])
      : []),
    ...(selectedIds.length
      ? ([
          { id: 'disablenodes', group: 'Actions', label: `Disable selected node${selectedIds.length > 1 ? 's' : ''}`, icon: PowerOff, run: inEditor(() => flows.setDisabled(selectedIds, true)) },
          { id: 'enablenodes', group: 'Actions', label: `Enable selected node${selectedIds.length > 1 ? 's' : ''}`, icon: Power, run: inEditor(() => flows.setDisabled(selectedIds, false)) },
        ] satisfies Cmd[])
      : []),
    ...(selectedIds.length
      ? ([
          { id: 'groupnodes', group: 'Actions', label: 'Group selected nodes', hint: 'Ctrl G', icon: Group, run: inEditor(() => flows.groupSelection()) },
          ...(flows.active!.groups.some((g) => g.nodes.some((n) => selectedIds.includes(n)))
            ? ([{ id: 'leavegroup', group: 'Actions', label: 'Remove selected nodes from their group', icon: Ungroup, run: inEditor(() => flows.removeFromGroups(selectedIds)) }] satisfies Cmd[])
            : []),
        ] satisfies Cmd[])
      : []),
    ...(selectedWires.length
      ? ([
          { id: 'disablewires', group: 'Actions', label: `Disable selected wire${selectedWires.length > 1 ? 's' : ''}`, icon: PowerOff, run: inEditor(() => flows.setEdgesDisabled(selectedWires, true)) },
          { id: 'enablewires', group: 'Actions', label: `Enable selected wire${selectedWires.length > 1 ? 's' : ''}`, icon: Power, run: inEditor(() => flows.setEdgesDisabled(selectedWires, false)) },
        ] satisfies Cmd[])
      : []),
    {
      id: 'import-nodered',
      group: 'Actions',
      label: 'Import flows (Wirefly or Node-RED)…',
      icon: FileUp,
      run: () => {
        ui.setView('editor');
        ui.importOpen = true;
      },
    },
    {
      id: 'export-flow',
      group: 'Actions',
      label: 'Export this flow or subflow (Wirefly file)…',
      icon: FileDown,
      run: () => exportFlow(flows.activeId),
    },
    {
      id: 'history',
      group: 'Actions',
      label: 'Deploy history…',
      icon: History,
      run: () => {
        ui.setView('editor');
        ui.historyOpen = true;
      },
    },
    {
      id: 'git',
      group: 'Actions',
      label: 'Version control: commit, push, pull…',
      icon: FolderGit2,
      run: () => (ui.gitOpen = true),
    },
    {
      id: 'templates',
      group: 'Actions',
      label: 'New flow from a template…',
      icon: LayoutTemplate,
      run: () => (ui.templatesOpen = true),
    },
    {
      id: 'newsubflow',
      group: 'Actions',
      label: 'New subflow',
      icon: Boxes,
      run: inEditor(() => flows.openSubflow(flows.newSubflow().id)),
    },
    {
      id: 'groupsubflow',
      group: 'Actions',
      label: 'Group selection into a subflow',
      hint: 'Ctrl Shift G',
      icon: Boxes,
      run: inEditor(() => canvas.groupSelection()),
    },
    ...flows.subflows.map<Cmd>((sf) => ({
      id: `edit-${sf.id}`,
      group: 'Actions',
      label: `Edit subflow “${sf.label}”`,
      icon: sf.iconComponent,
      color: 'var(--cat-subflows)',
      run: inEditor(() => flows.openSubflow(sf.id)),
    })),
    { id: 'undo', group: 'Actions', label: 'Undo', hint: 'Ctrl Z', icon: Undo2, run: inEditor(() => flows.undo()) },
    { id: 'redo', group: 'Actions', label: 'Redo', hint: 'Ctrl Shift Z', icon: Redo2, run: inEditor(() => flows.redo()) },
    ...visibleTypes(allTypes(), ui.hiddenCategories).filter((t) => !t.type.startsWith('subflow-') && !(flows.subflowOfType(t.type) && !flows.canPlace(t.type.slice(8)))).map<Cmd>((t) => ({
      id: `add-${t.type}`,
      group: 'Add node',
      label: t.label,
      hint: t.description,
      icon: t.icon,
      color: `var(--cat-${t.category}, var(--cat-pack))`,
      run: inEditor(() => canvas.addAtCenter(t.type)),
    })),
    ...flows.tabs.flatMap((tab) =>
      tab.nodes
        .filter((n) => n.data.type !== 'comment')
        .map<Cmd>((n) => {
          const t = typeOf(n.data.type);
          return {
            id: `go-${n.id}`,
            group: 'Go to node',
            label: String(n.data.config.name || t.label),
            hint: `${t.label} · ${tab.label}`,
            icon: t.icon,
            color: `var(--cat-${t.category}, var(--cat-pack))`,
            run: inEditor(() => canvas.focusNode(n.id)),
          };
        }),
    ),
  ];

  let query = $state('');
  let index = $state(0);
  let listEl: HTMLDivElement | undefined = $state();
  let inputEl: HTMLInputElement | undefined = $state();
  onMount(() => {
    // steal focus from whatever had it (e.g. the Monaco editor)
    requestAnimationFrame(() => inputEl?.focus());
  });

  function score(c: Cmd, q: string): number {
    if (!q) return c.group === 'Actions' ? 2 : c.group === 'Add node' ? 1 : 0;
    const l = c.label.toLowerCase();
    if (l.startsWith(q)) return 10;
    if (l.includes(q)) return 6;
    if ((c.hint ?? '').toLowerCase().includes(q)) return 3;
    // subsequence match
    let i = 0;
    for (const ch of l) if (ch === q[i]) i++;
    return i === q.length ? 1 : -1;
  }

  // where the text is used in the nodes' settings, every flow and subflow (after the other results)
  const settingHits = $derived.by(() =>
    searchConfigs(
      [...flows.tabs, ...flows.subflows].map((t) => ({ id: t.id, label: t.label, nodes: t.nodes.map((n) => ({ id: n.id, type: n.data.type, config: n.data.config })) })),
      query,
    ).map<Cmd>((h) => {
      const t = typeOf(h.node.type);
      const title = t.config.properties[h.field]?.title ?? h.field;
      return {
        id: `in-${h.tab.id}-${h.node.id}-${h.field}`,
        group: 'In settings',
        label: `${String(h.node.config.name || t.label)} · ${title}`,
        hint: `${h.snippet} — ${h.tab.label}`,
        icon: t.icon,
        color: `var(--cat-${t.category}, var(--cat-pack))`,
        run: inEditor(() => canvas.focusNode(h.node.id)),
      };
    }),
  );

  const results = $derived.by(() => {
    const q = query.trim().toLowerCase();
    const found = commands
      .map((c) => ({ c, s: score(c, q) }))
      .filter((r) => r.s >= 0)
      .sort((a, b) => b.s - a.s)
      .slice(0, q ? 40 : 14)
      .map((r) => r.c);
    return [...found, ...settingHits];
  });

  const grouped = $derived.by(() => {
    const out: { group: string; items: { c: Cmd; i: number }[] }[] = [];
    results.forEach((c, i) => {
      let g = out.find((x) => x.group === c.group);
      if (!g) out.push((g = { group: c.group, items: [] }));
      g.items.push({ c, i });
    });
    return out;
  });

  $effect(() => {
    query;
    index = 0;
  });

  function run(c: Cmd | undefined) {
    if (!c) return;
    onclose();
    c.run();
  }

  function onkeydown(e: KeyboardEvent) {
    if (e.key === 'Escape') onclose();
    else if (e.key === 'ArrowDown') {
      e.preventDefault();
      index = (index + 1) % results.length;
    } else if (e.key === 'ArrowUp') {
      e.preventDefault();
      index = (index - 1 + results.length) % results.length;
    } else if (e.key === 'Enter') {
      e.preventDefault();
      run(results[index]);
    } else return;
    queueMicrotask(() => listEl?.querySelector('.sel')?.scrollIntoView({ block: 'nearest' }));
  }
</script>

<svelte:window onkeydown={(e) => e.key === 'Escape' && onclose()} />

<div class="overlay" transition:fade={{ duration: 120 }} onclick={onclose} role="presentation"></div>
<div class="palette" role="dialog" aria-label="Command palette" transition:scale={{ start: 0.97, duration: 160 }}>
  <div class="search">
    <Search size={17} />
    <input
      bind:this={inputEl}
      placeholder="Type a command, a node to add, or a node to find…"
      bind:value={query}
      {onkeydown}
    />
    <span class="kbd">Esc</span>
  </div>
  <div class="list" bind:this={listEl}>
    {#each grouped as g (g.group)}
      <div class="group label">{g.group}</div>
      {#each g.items as { c, i } (c.id)}
        <button class="item" class:sel={i === index} onmouseenter={() => (index = i)} onclick={() => run(c)}>
          <span class="icon" style:--c={c.color ?? 'var(--text-2)'}><c.icon size={15} /></span>
          <span class="lbl">{c.label}</span>
          {#if c.hint}<span class="hint">{c.hint}</span>{/if}
          {#if i === index}<span class="enter"><CornerDownLeft size={13} /></span>{/if}
        </button>
      {/each}
    {:else}
      <div class="none">No results for “{query}”</div>
    {/each}
  </div>
  <footer>
    <span><span class="kbd">↑</span><span class="kbd">↓</span> navigate</span>
    <span><span class="kbd">↵</span> run</span>
  </footer>
</div>

<style>
  .overlay {
    position: fixed;
    inset: 0;
    background: var(--overlay);
    backdrop-filter: blur(2px);
    z-index: 50;
  }
  .palette {
    position: fixed;
    top: 14vh;
    left: 50%;
    translate: -50% 0;
    width: min(620px, calc(100vw - 32px));
    max-height: 64vh;
    display: flex;
    flex-direction: column;
    border: 1px solid var(--border);
    border-radius: var(--radius-lg);
    background: var(--surface);
    box-shadow: var(--shadow-lg);
    overflow: hidden;
    z-index: 51;
  }
  .search {
    display: flex;
    align-items: center;
    gap: var(--space-3);
    padding: 0 var(--space-4);
    height: 54px;
    border-bottom: 1px solid var(--border);
    color: var(--text-3);
  }
  .search input {
    flex: 1;
    border: 0;
    outline: 0;
    background: none;
    font-size: 15px;
    color: var(--text);
  }
  .list {
    flex: 1;
    overflow-y: auto;
    padding: var(--space-2);
  }
  .group {
    padding: 10px 10px 4px;
  }
  .item {
    display: flex;
    align-items: center;
    gap: var(--space-3);
    width: 100%;
    height: 40px;
    padding: 0 10px;
    border: 0;
    border-radius: var(--radius-sm);
    background: none;
    text-align: left;
    font-size: var(--text-md);
  }
  .item.sel {
    background: var(--accent-soft);
  }
  .icon {
    display: grid;
    place-items: center;
    width: 26px;
    height: 26px;
    border-radius: 7px;
    color: var(--c);
    background: color-mix(in srgb, var(--c) 13%, transparent);
  }
  .lbl {
    font-weight: 500;
    white-space: nowrap;
  }
  .hint {
    flex: 1;
    min-width: 0;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
    color: var(--text-3);
    font-size: var(--text-sm);
  }
  .enter {
    margin-left: auto;
    color: var(--accent);
    display: flex;
  }
  .none {
    padding: 32px;
    text-align: center;
    color: var(--text-3);
  }
  footer {
    display: flex;
    gap: var(--space-4);
    padding: 8px var(--space-4);
    border-top: 1px solid var(--border);
    font-size: var(--text-xs);
    color: var(--text-3);
  }
  footer span {
    display: inline-flex;
    align-items: center;
    gap: 4px;
  }
</style>
