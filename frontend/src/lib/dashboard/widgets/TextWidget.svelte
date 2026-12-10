<script lang="ts">
  import { live } from '../../stores/live.svelte';
  import type { RichMode } from './richtext';

  let { nodeId, config }: { nodeId: string; config: Record<string, unknown> } = $props();

  const value = $derived(live.values.get(nodeId));
  const text = $derived(String(value ?? '—'));
  const mode = $derived<'text' | RichMode>(config.render === 'markdown' || config.render === 'html' ? config.render : 'text');

  // marked + DOMPurify load only when a widget renders Markdown or HTML
  let renderer = $state<((source: string, mode: RichMode) => string) | null>(null);
  $effect(() => {
    if (mode !== 'text' && !renderer) import('./richtext').then((m) => (renderer = m.renderRich));
  });
  const html = $derived(mode !== 'text' && renderer && value != null ? renderer(String(value), mode) : '');
</script>

{#if mode === 'text'}
  <div class="text-wrap">
    {#key text}
      <span class="text">{text}</span>
    {/key}
  </div>
{:else}
  <div class="rich-wrap">
    {#key html}
      <div class="rich">
        {#if value == null}<p class="empty">—</p>{:else}{@html html}{/if}
      </div>
    {/key}
  </div>
{/if}

<style>
  .text-wrap {
    width: 100%;
    height: 100%;
    min-width: 0;
    display: flex;
    align-items: center;
    justify-content: center;
    padding: 0 var(--space-3);
    container-type: inline-size;
  }

  .text {
    display: block;
    min-width: 0;
    max-width: 100%;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
    text-align: center;
    font-size: clamp(18px, 11cqi, 32px);
    font-weight: 600;
    line-height: 1.25;
    color: var(--text);
    animation: flash 600ms var(--ease);
  }

  /* Markdown / HTML: reads like a note, scrolls when longer than the card. `contain: paint` keeps
     inline styles (even position: fixed) inside the card. */
  .rich-wrap {
    width: 100%;
    height: 100%;
    min-width: 0;
    overflow: auto;
    contain: paint;
    padding: var(--space-2) var(--space-3);
  }

  .rich {
    font-size: var(--text-sm);
    line-height: 1.55;
    color: var(--text);
    overflow-wrap: anywhere;
    animation: fade 600ms var(--ease);
  }
  .rich > :global(:first-child) {
    margin-top: 0;
  }
  .rich > :global(:last-child) {
    margin-bottom: 0;
  }
  .rich :global(p),
  .rich :global(ul),
  .rich :global(ol),
  .rich :global(pre),
  .rich :global(table),
  .rich :global(blockquote) {
    margin: 0 0 var(--space-2);
  }
  .rich :global(h1),
  .rich :global(h2),
  .rich :global(h3),
  .rich :global(h4) {
    margin: var(--space-3) 0 var(--space-1);
    line-height: 1.3;
    font-weight: 600;
  }
  .rich :global(h1) {
    font-size: var(--text-lg);
  }
  .rich :global(h2) {
    font-size: var(--text-md);
  }
  .rich :global(h3),
  .rich :global(h4) {
    font-size: var(--text-sm);
  }
  .rich :global(ul),
  .rich :global(ol) {
    padding-left: 1.3em;
  }
  .rich :global(li + li) {
    margin-top: 2px;
  }
  .rich :global(strong) {
    font-weight: 600;
  }
  .rich :global(a) {
    color: var(--accent);
  }
  .rich :global(code) {
    font-family: var(--font-mono);
    font-size: 0.92em;
    padding: 1px 4px;
    border-radius: 4px;
    background: var(--surface-2, rgba(127, 127, 127, 0.12));
  }
  .rich :global(pre) {
    padding: var(--space-2);
    border-radius: 6px;
    overflow-x: auto;
    background: var(--surface-2, rgba(127, 127, 127, 0.12));
  }
  .rich :global(pre code) {
    padding: 0;
    background: none;
  }
  .rich :global(blockquote) {
    padding-left: var(--space-2);
    border-left: 3px solid var(--border);
    color: var(--text-2, var(--text));
  }
  .rich :global(hr) {
    margin: var(--space-2) 0;
    border: 0;
    border-top: 1px solid var(--border);
  }
  .rich :global(table) {
    border-collapse: collapse;
  }
  .rich :global(th),
  .rich :global(td) {
    padding: 2px var(--space-2);
    border-bottom: 1px solid var(--border);
    text-align: left;
  }
  .rich :global(img) {
    max-width: 100%;
  }
  .empty {
    color: var(--text-3);
  }

  @keyframes flash {
    0% {
      color: var(--accent);
    }
    100% {
      color: var(--text);
    }
  }

  @keyframes fade {
    0% {
      opacity: 0.4;
    }
    100% {
      opacity: 1;
    }
  }

  @media (prefers-reduced-motion: reduce) {
    .text,
    .rich {
      animation: none;
    }
  }
</style>
