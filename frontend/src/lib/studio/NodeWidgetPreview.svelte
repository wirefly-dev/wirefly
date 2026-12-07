<script lang="ts">
  // The HTML widget of the node being written: fed by the last test run, its clicks become test steps.
  import { studio } from '../stores/studio.svelte';
  import { htmlWidgets } from '../stores/htmlwidgets.svelte';
  import HtmlFrame from '../dashboard/widgets/HtmlFrame.svelte';
  import { publicConfig, withSet } from '../dashboard/htmlwidget';

  let { name }: { name: string } = $props();

  const html = $derived(htmlWidgets.get(name));
  const ran = $derived.by(() => {
    const events = studio.result?.events ?? [];
    for (let i = events.length - 1; i >= 0; i--) {
      const e = events[i];
      if (e.kind === 'widget') return e.value;
    }
    return undefined;
  });
  // what the widget set on itself (wirefly.set), on top of the last run's value until the next run
  let value = $state<unknown>(undefined);
  $effect(() => {
    value = ran;
  });
  let added = $state(0);
</script>

<section>
  <h3 class="label">Widget <span>{name}.html — run the test bench to feed it; a click adds a step</span></h3>
  {#if html === null}
    <p class="desc">No widget <code>{name}</code>: create it under <b>Widgets</b>.</p>
  {:else if html !== undefined}
    <div class="frame">
      <HtmlFrame
        {html}
        {value}
        config={publicConfig(studio.config, studio.node?.config)}
        onsend={(v) => {
          studio.addWidgetStep(v);
          added += 1;
        }}
        onset={(topic, v) => (value = withSet(value, topic, v))}
      />
    </div>
    {#if added}<p class="desc">{added} “Widget value” step{added > 1 ? 's' : ''} added to the test bench.</p>{/if}
  {/if}
</section>

<style>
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
  .frame {
    height: 220px;
    padding: 10px;
    border: 1px solid var(--border);
    border-radius: var(--radius-md);
    background: var(--surface);
  }
  .desc {
    margin: 6px 0 0;
    color: var(--text-3);
    font-size: var(--text-xs);
  }
  code {
    font-family: var(--font-mono);
  }
</style>
