<script lang="ts">
  // The frames of the active tab's groups, behind the wires and nodes: each one fits its nodes.
  // Its title bar moves the whole group, a double-click renames it, a right-click opens its menu.
  import { ViewportPortal, useSvelteFlow } from '@xyflow/svelte';
  import { flows, GROUP_PAD, GROUP_TITLE } from '../stores/flows.svelte';
  import { ui } from '../stores/ui.svelte';

  let {
    onmenu,
    renaming = $bindable(null),
  }: { onmenu: (id: string, x: number, y: number) => void; renaming?: string | null } = $props();

  const { getViewport } = useSvelteFlow();
  const PAD = GROUP_PAD;
  const TITLE = GROUP_TITLE;

  const frames = $derived.by(() => {
    const byId = new Map(flows.active.nodes.map((n) => [n.id, n]));
    return flows.active.groups.flatMap((g) => {
      const members = g.nodes.map((id) => byId.get(id)).filter((n) => !!n);
      if (!members.length) return [];
      const x0 = Math.min(...members.map((n) => n.position.x));
      const y0 = Math.min(...members.map((n) => n.position.y));
      const x1 = Math.max(...members.map((n) => n.position.x + (n.measured?.width ?? 180)));
      const y1 = Math.max(...members.map((n) => n.position.y + (n.measured?.height ?? 48)));
      return [{ g, x: x0 - PAD, y: y0 - PAD - TITLE, w: x1 - x0 + 2 * PAD, h: y1 - y0 + 2 * PAD + TITLE }];
    });
  });

  function rename(id: string, value: string) {
    renaming = null;
    flows.editGroup(id, { label: value.trim() });
  }

  function drag(e: PointerEvent, id: string) {
    if (ui.phone || e.button !== 0 || renaming === id) return;
    e.preventDefault();
    e.stopPropagation();
    const el = e.currentTarget as HTMLElement;
    el.setPointerCapture(e.pointerId);
    const before = flows.begin();
    const zoom = getViewport().zoom;
    let last = { x: e.clientX, y: e.clientY };
    const move = (ev: PointerEvent) => {
      flows.moveGroup(id, (ev.clientX - last.x) / zoom, (ev.clientY - last.y) / zoom);
      last = { x: ev.clientX, y: ev.clientY };
    };
    const up = () => {
      el.removeEventListener('pointermove', move);
      el.removeEventListener('pointerup', up);
      el.removeEventListener('pointercancel', up);
      if (flows.commit(before)) for (const n of flows.active.groups.find((g) => g.id === id)?.nodes ?? []) flows.changed.add(n);
    };
    el.addEventListener('pointermove', move);
    el.addEventListener('pointerup', up);
    el.addEventListener('pointercancel', up);
  }

  function focusSelect(el: HTMLInputElement) {
    el.focus();
    el.select();
  }
</script>

<ViewportPortal target="back">
  {#each frames as f (f.g.id)}
    <div
      class="frame"
      style:--c={f.g.color || 'var(--text-3)'}
      style:transform="translate({f.x}px, {f.y}px)"
      style:width="{f.w}px"
      style:height="{f.h}px"
    >
      <!-- svelte-ignore a11y_no_static_element_interactions -->
      <div
        class="title nodrag nopan"
        class:fixed={ui.phone}
        onpointerdown={(e) => drag(e, f.g.id)}
        ondblclick={() => !ui.phone && (renaming = f.g.id)}
        oncontextmenu={(e) => {
          if (ui.phone) return;
          e.preventDefault();
          onmenu(f.g.id, e.clientX, e.clientY);
        }}
      >
        {#if renaming === f.g.id}
          <input
            class="rename"
            value={f.g.label}
            use:focusSelect
            onkeydown={(e) => {
              if (e.key === 'Enter') rename(f.g.id, e.currentTarget.value);
              else if (e.key === 'Escape') renaming = null;
            }}
            onblur={(e) => rename(f.g.id, e.currentTarget.value)}
          />
        {:else}
          <span>{f.g.label || 'Group'}</span>
        {/if}
      </div>
    </div>
  {/each}
</ViewportPortal>

<style>
  .frame {
    position: absolute;
    left: 0;
    top: 0;
    border: 1.5px solid color-mix(in srgb, var(--c) 70%, transparent);
    border-radius: 12px;
    background: color-mix(in srgb, var(--c) 9%, transparent);
    pointer-events: none;
  }
  .title {
    display: flex;
    align-items: center;
    height: 26px;
    padding: 0 10px;
    border-radius: 11px 11px 0 0;
    color: color-mix(in srgb, var(--c) 80%, var(--text));
    font-size: 12px;
    font-weight: 600;
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
    pointer-events: auto;
    cursor: grab;
    user-select: none;
  }
  .title.fixed {
    cursor: default;
  }
  .title:active {
    cursor: grabbing;
  }
  .rename {
    width: 100%;
    height: 20px;
    padding: 0 4px;
    border: 1px solid var(--accent);
    border-radius: 4px;
    background: var(--surface);
    color: var(--text);
    font: inherit;
  }
</style>
