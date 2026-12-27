<script lang="ts">
  // What becomes of the subflows of a flow file that the project already has.
  import { TriangleAlert, Boxes } from '@lucide/svelte';
  import { flows, type ClipboardData, type FileSubflow } from '../stores/flows.svelte';
  import { firstChoices, loops, needed, type Choice } from './reimport';

  let {
    tab,
    subflows,
    choices = $bindable({}),
    blocked = $bindable(false),
  }: { tab: ClipboardData | null; subflows: FileSubflow[]; choices?: Record<string, Choice>; blocked?: boolean } = $props();

  const matches = $derived(flows.matchSubflows(subflows));
  let picked = $state<Record<string, Choice>>({});
  const all = $derived({ ...firstChoices(matches), ...picked });
  const used = $derived(needed(tab, matches, all));
  const shown = $derived(matches.filter((m) => m.mine && used.has(m.file.id)));
  const looped = $derived(loops(matches, all, used, flows.toApi().subflows));

  $effect(() => {
    choices = all;
    blocked = looped !== null;
  });

  const uses = (id: string) => {
    const n = flows.instancesOf(id).length;
    return n === 0 ? 'not used yet' : `used by ${n} node${n === 1 ? '' : 's'}`;
  };
  const says: Record<Choice, string> = { reuse: 'Use mine', replace: 'Replace mine', copy: 'Add a copy' };
  const offered = (same: boolean): Choice[] => (same ? ['reuse', 'copy'] : ['reuse', 'replace', 'copy']);
</script>

{#each shown as m (m.file.id)}
  {@const mine = m.mine!}
  <fieldset>
    <legend><Boxes size={14} /> Subflow “{m.file.label}”</legend>
    <p>
      {m.same ? 'Already in this project, the same.' : 'This project has one, and it differs:'}
      <span class="muted">Yours is {uses(mine.id)}.</span>
    </p>
    {#if !m.same}
      <ul>
        {#each m.changes as c, i (i)}<li>{c}</li>{/each}
      </ul>
    {/if}
    <div class="choices">
      {#each offered(m.same) as c (c)}
        <label><input type="radio" name="subflow-{m.file.id}" checked={all[m.file.id] === c} onchange={() => (picked = { ...picked, [m.file.id]: c })} /> {says[c]}</label>
      {/each}
    </div>
    {#if all[m.file.id] === 'replace'}
      <p class="warn"><TriangleAlert size={13} /> The list above is what changes in yours, everywhere it is used. Secret variables are kept.</p>
    {/if}
  </fieldset>
{/each}
{#if looped !== null}
  <p class="warn" role="alert"><TriangleAlert size={13} /> With these choices, “{looped}” would contain itself. Add a copy instead.</p>
{/if}

<style>
  fieldset { min-width: 0; margin: 10px 0; padding: 8px 12px 10px; border: 1px solid var(--border); border-radius: var(--radius-sm); font-size: 12.5px; }
  legend { display: flex; align-items: center; gap: 6px; padding: 0 4px; font-weight: 600; }
  p { margin: 4px 0; }
  ul { max-height: 140px; margin: 6px 0; padding-left: 18px; overflow-y: auto; overflow-wrap: anywhere; }
  .muted { color: var(--text-3); }
  .choices { display: flex; flex-wrap: wrap; gap: 4px 16px; margin-top: 6px; }
  .choices label { display: flex; align-items: center; gap: 6px; }
  .warn { padding: 6px 9px; border-radius: var(--radius-sm); background: color-mix(in srgb, #f5a524 12%, transparent); }
</style>
