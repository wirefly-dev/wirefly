<script lang="ts">
  // A phone has no palette to drag from: pick a type, and the node lands after the selected
  // one, wired from its first output.
  import { Search, X } from '@lucide/svelte';
  import { allCategories, allTypes, type NodeType } from '../catalog.svelte';
  import { flows } from '../stores/flows.svelte';
  import { live } from '../stores/live.svelte';
  import { ui } from '../stores/ui.svelte';
  import { visibleTypes } from './palettefilter';

  let { from, onclose }: { from: string; onclose: () => void } = $props();
  let query = $state('');

  function fits(t: NodeType): boolean {
    if (t.inputs === 0 || t.type === 'subflow-out' || t.type === 'server-ref') return false;
    const sf = flows.subflowOfType(t.type);
    return !sf || flows.canPlace(sf.id);
  }

  const groups = $derived.by(() => {
    const q = query.trim().toLowerCase();
    const shown = visibleTypes(allTypes(), ui.hiddenCategories).filter(
      (t) => fits(t) && (!q || t.label.toLowerCase().includes(q) || t.description.toLowerCase().includes(q)),
    );
    return allCategories()
      .map((c) => ({ ...c, items: shown.filter((t) => t.category === c.id) }))
      .filter((g) => g.items.length);
  });

  function add(t: NodeType) {
    if (!flows.addAfter(from, t.type)) live.toast(`${t.label} cannot be placed here`, 'warning', 3);
    onclose();
  }
</script>

<div class="add-after">
  <div class="bar">
    <label class="search">
      <Search size={14} />
      <input class="input" type="search" placeholder="Node to add after this one" bind:value={query} />
    </label>
    <button class="btn btn-ghost btn-icon" title="Cancel" aria-label="Cancel" onclick={onclose}><X size={16} /></button>
  </div>
  {#each groups as g (g.id)}
    <div class="cat">{g.label}</div>
    {#each g.items as t (t.type)}
      <button class="type" style="--cat: var(--cat-{t.category}, var(--cat-pack))" onclick={() => add(t)}>
        <span class="ic"><t.icon size={15} /></span>
        <span class="nm">{t.label}</span>
      </button>
    {/each}
  {:else}
    <p class="none">No node matches.</p>
  {/each}
</div>

<style>
  .add-after {
    display: flex;
    flex-direction: column;
    gap: 2px;
    margin: var(--space-2) 0;
    padding: var(--space-2);
    border: 1px solid var(--border);
    border-radius: var(--radius-md);
    background: var(--surface);
  }
  .bar {
    display: flex;
    gap: var(--space-2);
    margin-bottom: var(--space-1);
  }
  .search {
    flex: 1;
    display: flex;
    align-items: center;
    gap: 6px;
    color: var(--text-3);
  }
  .search .input {
    flex: 1;
    min-width: 0;
  }
  .cat {
    margin: var(--space-2) 0 2px;
    font-size: var(--text-xs);
    font-weight: 600;
    color: var(--text-3);
    text-transform: uppercase;
    letter-spacing: 0.04em;
  }
  .type {
    display: flex;
    align-items: center;
    gap: var(--space-2);
    padding: 8px 6px;
    border: 0;
    border-radius: 6px;
    background: none;
    color: var(--text);
    font: inherit;
    text-align: left;
    cursor: pointer;
  }
  .type:hover,
  .type:active {
    background: var(--surface-hover);
  }
  .ic {
    display: grid;
    place-items: center;
    width: 26px;
    height: 26px;
    border-radius: 7px;
    color: var(--cat);
    background: color-mix(in srgb, var(--cat) 14%, transparent);
  }
  .none {
    margin: var(--space-2) 0;
    color: var(--text-3);
    font-size: var(--text-sm);
  }
</style>
