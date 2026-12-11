<script lang="ts">
  import { fly } from 'svelte/transition';
  import { flip } from 'svelte/animate';
  import { Info, CircleCheck, TriangleAlert, CircleX } from '@lucide/svelte';
  import { live } from './stores/live.svelte';

  const icons = { info: Info, success: CircleCheck, warning: TriangleAlert, error: CircleX };
</script>

<div class="toasts" aria-live="polite">
  {#each live.toasts as t (t.id)}
    {@const Icon = icons[t.level]}
    <div class="toast {t.level}" in:fly={{ y: 16, duration: 220 }} out:fly={{ x: 40, duration: 180 }} animate:flip={{ duration: 200 }}>
      <Icon size={16} />
      <span>{t.text}</span>
      {#if t.action}
        <button class="toast-action" onclick={() => { t.action?.run(); live.dismiss(t.id); }}>{t.action.label}</button>
      {/if}
    </div>
  {/each}
</div>

<style>
  .toasts {
    position: fixed;
    right: var(--space-4);
    bottom: calc(var(--space-4) + env(safe-area-inset-bottom));
    display: flex;
    flex-direction: column;
    gap: var(--space-2);
    z-index: 100;
    pointer-events: none;
  }
  .toast {
    display: flex;
    align-items: center;
    gap: var(--space-2);
    min-width: 260px;
    max-width: 380px;
    padding: 10px 14px;
    border: 1px solid var(--border);
    border-radius: var(--radius-md);
    background: var(--surface);
    box-shadow: var(--shadow-lg);
    font-size: var(--text-sm);
    pointer-events: auto;
  }
  .toast-action {
    margin-left: auto;
    padding: 2px var(--space-2);
    border: 1px solid var(--border);
    border-radius: var(--radius-sm, var(--radius-md));
    background: transparent;
    color: var(--accent);
    font-weight: 600;
    pointer-events: auto;
  }
  .toast-action:hover {
    background: var(--accent-soft);
  }
  .toast.info :global(svg) {
    color: var(--accent);
  }
  .toast.success :global(svg) {
    color: var(--ok);
  }
  .toast.warning :global(svg) {
    color: var(--warn);
  }
  .toast.error :global(svg) {
    color: var(--danger);
  }
</style>
