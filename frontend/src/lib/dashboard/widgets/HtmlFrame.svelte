<script lang="ts">
  // One HTML widget in its sandboxed frame. Used by the dashboard (HtmlWidget) and the Studio preview.
  import { tick } from 'svelte';
  import { ui } from '../../stores/ui.svelte';
  import { Bridge, buildSrcdoc, themeVars } from '../htmlwidget';

  let {
    html,
    value,
    config,
    onsend,
    onset,
  }: {
    html: string;
    value: unknown;
    config: Record<string, unknown>;
    onsend: (value: unknown) => void;
    /** wirefly.set(topic, value): the widget changes the value it shows */
    onset: (topic: string | null, value: unknown) => void;
  } = $props();

  const MAX_LEAVES = 3;
  let frame = $state<HTMLIFrameElement | null>(null);
  let generation = $state(0);
  let leaves = $state(0);
  let ready = false;
  const loaded = new WeakSet<HTMLIFrameElement>();

  // one nonce per frame document: what does not carry it is not this widget's
  const nonce = $derived((void generation, crypto.randomUUID()));
  // the frame's document is built once per file content and theme; values travel by message
  const srcdoc = $derived(buildSrcdoc(html, themeVars(), ui.theme, nonce));

  const bridge = $derived(
    new Bridge(
      nonce,
      () => frame?.contentWindow ?? null,
      (v) => onsend(v),
      Date.now,
      () => {
        ready = true;
        bridge.init($state.snapshot(value), $state.snapshot(config), themeVars(), ui.theme);
      },
      () => left(),
      (topic, v) => onset(topic, v),
    ),
  );

  $effect(() => {
    const b = bridge;
    const listen = (e: MessageEvent) => b.handle(e);
    window.addEventListener('message', listen);
    return () => window.removeEventListener('message', listen);
  });

  $effect(() => {
    const v = $state.snapshot(value);
    if (ready) bridge.value(v);
  });
  $effect(() => {
    const c = $state.snapshot(config);
    if (ready) bridge.config(c);
  });
  $effect(() => {
    const mode = ui.theme;
    tick().then(() => ready && bridge.theme(themeVars(), mode)); // after the page's own theme switched
  });
  $effect(() => {
    void srcdoc;
    ready = false;
  });

  /** The widget left its document (location = …): nothing more is sent to the frame; put it back, then stop it. */
  let handled = -1; // the generation whose leaving was counted (gone and load both come for one navigation)
  function left() {
    if (handled === generation) return;
    handled = generation;
    ready = false;
    leaves += 1;
    if (leaves < MAX_LEAVES) generation += 1;
  }

  /** A load after the first one: the frame holds another document (the bootstrap's `gone` may not have come). */
  function onload(el: HTMLIFrameElement) {
    if (!loaded.has(el)) {
      loaded.add(el);
      return;
    }
    left();
  }
</script>

{#if leaves >= MAX_LEAVES}
  <div class="stopped">This widget tried to leave its frame: it was stopped.</div>
{:else}
  {#key `${generation}:${srcdoc}`}
    <iframe
      bind:this={frame}
      title="widget"
      sandbox="allow-scripts"
      referrerpolicy="no-referrer"
      {srcdoc}
      onload={(e) => onload(e.currentTarget as HTMLIFrameElement)}
    ></iframe>
  {/key}
{/if}

<style>
  iframe {
    display: block;
    width: 100%;
    height: 100%;
    border: 0;
    background: transparent;
    color-scheme: normal;
  }
  .stopped {
    display: grid;
    place-items: center;
    height: 100%;
    color: var(--danger);
    font-size: var(--text-sm);
    text-align: center;
  }
</style>
