<script lang="ts">
  // The preview of a widget file opened alone: a sample value drives it, what it sends is listed.
  import { untrack } from 'svelte';
  import { studio } from '../stores/studio.svelte';
  import HtmlFrame from '../dashboard/widgets/HtmlFrame.svelte';
  import CodeEditor from '../editor/CodeEditor.svelte';
  import { withSet } from '../dashboard/htmlwidget';

  // the frame is rebuilt from the text a moment after typing stops, not at every key
  let shown = $state(untrack(() => studio.html));
  $effect(() => {
    const html = studio.html;
    const t = setTimeout(() => (shown = html), 700);
    return () => clearTimeout(t);
  });

  const parsed = $derived.by(() => {
    try {
      return { ok: true as const, value: JSON.parse(studio.sample) as unknown };
    } catch (e) {
      return { ok: false as const, error: e instanceof Error ? e.message : String(e) };
    }
  });
  let value = $state<unknown>(undefined);
  $effect(() => {
    if (parsed.ok) value = parsed.value;
  });
</script>

<div class="frame">
  <HtmlFrame
    html={shown}
    {value}
    config={{}}
    onsend={(v) => (studio.sends = [...studio.sends, v].slice(-20))}
    onset={(topic, v) => (value = withSet(value, topic, v))}
  />
</div>

<section>
  <h3 class="label">Sample value <span>what the node would send, as JSON</span></h3>
  <CodeEditor value={studio.sample} format="value" compact onchange={(v) => (studio.sample = v)} />
  {#if !parsed.ok}<p class="err">{parsed.error}</p>{/if}
</section>

<section>
  <h3 class="label">Sent by the widget <span>wirefly.send(…)</span></h3>
  {#if studio.sends.length}
    <ul class="sends">
      {#each [...studio.sends].reverse() as s, i (studio.sends.length - i)}
        <li class="mono">{JSON.stringify(s)}</li>
      {/each}
    </ul>
  {:else}
    <p class="desc">Nothing yet: click the widget.</p>
  {/if}
</section>

<style>
  .frame {
    height: 260px;
    padding: 12px;
    border: 1px solid var(--border);
    border-radius: var(--radius-md);
    background: var(--surface);
  }
  section {
    margin-top: var(--space-4);
  }
  .label span {
    margin-left: 6px;
    color: var(--text-3);
    font-weight: 400;
    text-transform: none;
    letter-spacing: 0;
  }
  .err {
    margin: 6px 0 0;
    color: var(--danger);
    font-size: var(--text-xs);
  }
  .desc {
    margin: 0;
    color: var(--text-3);
    font-size: var(--text-sm);
  }
  .sends {
    margin: 0;
    padding: 0;
    list-style: none;
    font-size: 12px;
  }
  .sends li {
    padding: 4px 8px;
    border-bottom: 1px solid var(--border);
    color: var(--text-2);
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
</style>
