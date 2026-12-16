<script lang="ts">
  import { ArrowDown, ArrowUp, Search } from '@lucide/svelte';
  import { live } from '../../stores/live.svelte';
  import { auth } from '../../stores/auth.svelte';
  import { cell, columns, nextSort, numeric, parseSort, text, visible, type Row, type Sort } from './table';

  // Value sent by the ui-table node: { rows: [...] }
  let { nodeId, config }: { nodeId: string; config: Record<string, unknown> } = $props();

  const rows = $derived.by((): Row[] => {
    const v = live.values.get(nodeId) as { rows?: unknown } | undefined;
    return Array.isArray(v?.rows) ? (v.rows.filter((r) => r && typeof r === 'object' && !Array.isArray(r)) as Row[]) : [];
  });
  const cols = $derived(columns(config.columns, rows));
  const right = $derived(new Set(cols.filter((c) => numeric(rows, c.field)).map((c) => c.field)));

  let query = $state('');
  // the user's sort once they click a header; until then the node's Sort by
  let picked = $state<{ sort: Sort } | null>(null);
  const sort = $derived(picked ? picked.sort : parseSort(config.sort));
  const shown = $derived(visible(rows, cols, config.search === false ? '' : query, sort));
  const key = $derived(typeof config.key === 'string' ? config.key.trim() : '');

  function click(index: number, row: Row) {
    live.widgetSend(nodeId, key ? { index, key: cell(row, key) ?? null } : { index });
  }
</script>

<div class="tbl">
  {#if config.search !== false}
    <label class="search">
      <Search size={13} />
      <input type="search" placeholder="Search" bind:value={query} aria-label="Search the table" />
      {#if query.trim()}<span class="count">{shown.length} / {rows.length}</span>{/if}
    </label>
  {/if}
  <div class="scroll">
    {#if rows.length === 0}
      <div class="hint">No rows yet</div>
    {:else}
      <table>
        <thead>
          <tr>
            {#each cols as c (c.field)}
              <th class:num={right.has(c.field)} aria-sort={sort?.field === c.field ? (sort.desc ? 'descending' : 'ascending') : 'none'}>
                <button type="button" onclick={() => (picked = { sort: nextSort(sort, c.field) })} title="Sort by {c.title}">
                  <span>{c.title}</span>
                  {#if sort?.field === c.field}
                    {#if sort.desc}<ArrowDown size={12} />{:else}<ArrowUp size={12} />{/if}
                  {/if}
                </button>
              </th>
            {/each}
          </tr>
        </thead>
        <tbody>
          {#each shown as s (s.index)}
            <tr class:clickable={auth.canAct} onclick={() => click(s.index, s.row)}>
              {#each cols as c (c.field)}
                {@const v = cell(s.row, c.field)}
                <td class:num={right.has(c.field)} class:yes={v === true} class:no={v === false} title={text(v)}>{text(v)}</td>
              {/each}
            </tr>
          {/each}
        </tbody>
      </table>
      {#if shown.length === 0}
        <div class="hint">No row contains “{query.trim()}”</div>
      {/if}
    {/if}
  </div>
</div>

<style>
  .tbl {
    display: flex;
    flex-direction: column;
    gap: 6px;
    width: 100%;
    min-height: 0;
    min-width: 0;
  }
  .search {
    flex: none;
    display: flex;
    align-items: center;
    gap: 6px;
    height: 28px;
    padding: 0 8px;
    border: 1px solid var(--border);
    border-radius: var(--radius-sm);
    background: var(--surface-2);
    color: var(--text-3);
  }
  .search:focus-within {
    border-color: var(--accent);
  }
  .search input {
    flex: 1;
    min-width: 0;
    height: 100%;
    padding: 0;
    border: 0;
    outline: 0;
    background: transparent;
    color: var(--text);
    font-size: var(--text-sm);
  }
  .count {
    font-size: var(--text-xs);
    font-variant-numeric: tabular-nums;
  }
  .scroll {
    flex: 1;
    min-height: 0;
    overflow: auto;
  }
  table {
    width: 100%;
    border-collapse: collapse;
    font-size: var(--text-sm);
    font-variant-numeric: tabular-nums;
  }
  th {
    position: sticky;
    top: 0;
    z-index: 1;
    padding: 0;
    background: var(--surface);
    border-bottom: 1px solid var(--border-strong);
    text-align: left;
    white-space: nowrap;
  }
  th button {
    display: inline-flex;
    align-items: center;
    gap: 3px;
    width: 100%;
    padding: 5px 8px;
    border: 0;
    background: none;
    color: var(--text-2);
    font: inherit;
    font-weight: 600;
    cursor: pointer;
  }
  th.num button {
    justify-content: flex-end;
  }
  th button:hover {
    color: var(--text);
  }
  td {
    max-width: 280px;
    padding: 5px 8px;
    border-bottom: 1px solid var(--border);
    color: var(--text);
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }
  .num {
    text-align: right;
  }
  td.yes {
    color: var(--ok);
  }
  td.no {
    color: var(--danger);
  }
  tr.clickable {
    cursor: pointer;
  }
  tbody tr:hover td {
    background: var(--surface-hover);
  }
  .hint {
    padding: var(--space-3);
    text-align: center;
    font-size: var(--text-sm);
    color: var(--text-3);
  }
</style>
