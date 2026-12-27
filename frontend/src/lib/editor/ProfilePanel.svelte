<script lang="ts">
  // The nodes that hold Wirefly the most, in every tab. The numbers of each node are on the canvas.
  import { Gauge, RotateCcw, Square, X } from '@lucide/svelte';
  import { flows } from '../stores/flows.svelte';
  import { live } from '../stores/live.svelte';
  import { profiler } from '../stores/profiler.svelte';
  import { canvas } from './canvas';
  import { LONG_BLOCK, ms, pct, rate, share } from './profile';

  const r = $derived(profiler.report);
  const all = $derived(Object.entries(r?.nodes ?? {}));
  const total = $derived(share(all.reduce((n, [, s]) => n + s.busy, 0), r?.seconds ?? 0));
  const top = $derived(all.filter(([, s]) => s.count).sort(([, a], [, b]) => b.busy - a.busy).slice(0, 6));
  const time = (s: number) => (s < 60 ? `${Math.round(s)} s` : s < 3600 ? `${Math.floor(s / 60)} min ${Math.round(s % 60)} s` : `${Math.floor(s / 3600)} h ${Math.floor((s % 3600) / 60)} min`);

  const act = (run: () => Promise<unknown>) => run().catch((e) => live.toast(String(e?.message ?? e), 'error'));

  /** inside a subflow: its instance, on its tab */
  function reveal(id: string) {
    const outer = id.split('~')[0];
    const tab = flows.tabs.find((t) => t.nodes.some((n) => n.id === outer));
    if (!tab) return;
    flows.activeId = tab.id;
    requestAnimationFrame(() => canvas.focusNode(outer));
  }
</script>

{#if profiler.shown && r}
  <section class="profile" aria-label="Profiling">
    <header>
      <Gauge size={15} />
      <b>{r.running ? 'Profiling' : 'Stopped'}</b>
      <span class="muted">{time(r.seconds)}</span>
      <span class="grow"></span>
      {#if r.running}<button onclick={() => act(() => profiler.stop())} title="Stop, and keep the numbers" aria-label="Stop"><Square size={13} /></button>{/if}
      <button onclick={() => act(() => profiler.restart())} title="Start again from zero" aria-label="Start again from zero"><RotateCcw size={13} /></button>
      <button onclick={() => act(() => profiler.close())} title="Stop and close" aria-label="Stop and close"><X size={14} /></button>
    </header>
    <p title="The share of the time the nodes were running code. All nodes share one thread: near 100%, everything is late">Nodes hold Wirefly <b class:warn={total >= 50}>{pct(total)}</b> of the time</p>
    {#if top.length}
      <ul>
        {#each top as [id, s] (id)}
          <li>
            <button onclick={() => reveal(id)} title={`${s.count} messages, ${rate(s.count, r.seconds)}\nLongest block: ${ms(s.block)}`}>
              <span class="name">{s.name}</span>
              {#if s.block >= LONG_BLOCK}<span class="warn">blocks {ms(s.block)}</span>{/if}
              <span class="num">{pct(share(s.busy, r.seconds))}</span>
              <span class="bar" style:width="{(s.busy / (top[0][1].busy || 1)) * 100}%"></span>
            </button>
          </li>
        {/each}
      </ul>
    {:else}
      <p class="muted">No message yet.</p>
    {/if}
  </section>
{/if}

<style>
  .profile { width: 270px; margin-top: 30px; padding: 10px 12px; border: 1px solid var(--border); border-radius: var(--radius-sm); background: var(--surface); box-shadow: var(--shadow-md); font-size: 12px; }
  header { display: flex; align-items: center; gap: 6px; }
  header button { display: grid; place-items: center; width: 24px; height: 24px; border: 0; border-radius: 6px; background: none; color: var(--text-2); cursor: pointer; }
  header button:hover { background: var(--surface-2); }
  .grow { flex: 1; }
  .muted { color: var(--text-3); }
  p { margin: 6px 0; }
  ul { margin: 0; padding: 0; list-style: none; }
  li button { position: relative; display: flex; align-items: center; gap: 8px; width: 100%; padding: 5px 2px 6px; border: 0; background: none; color: var(--text); font: inherit; text-align: left; cursor: pointer; }
  li button:hover .name { text-decoration: underline; }
  .name { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .num { font-variant-numeric: tabular-nums; }
  .warn { color: var(--danger); }
  .bar { position: absolute; bottom: 1px; left: 0; height: 2px; border-radius: 2px; background: var(--accent); }
</style>
