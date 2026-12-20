<script lang="ts">
  import { live } from '../../stores/live.svelte';

  // the node's value: {at: when the newest image came (ms), error}; the image itself is fetched, not sent
  let { nodeId, config }: { nodeId: string; config: Record<string, unknown> } = $props();
  const fit = $derived(config.fit === 'cover' ? 'cover' : 'contain');

  const value = $derived(live.values.get(nodeId) as { at?: number | null; error?: string | null } | undefined);
  const src = $derived(value?.at ? `/api/widgets/${encodeURIComponent(nodeId)}/image?at=${value.at}` : '');
  let big = $state(false);
</script>

<figure class="image">
  {#if src}
    <button class="frame" onclick={() => (big = true)} aria-label="Show larger">
      <img {src} alt="" style:object-fit={fit} class:cover={fit === 'cover'} />
    </button>
  {:else}
    <p class="empty">{value?.error || 'No image yet'}</p>
  {/if}
  {#if src && value?.error}<figcaption class="error">{value.error}</figcaption>{/if}
</figure>

{#if big && src}
  <button class="zoom" onclick={() => (big = false)} aria-label="Close">
    <img {src} alt="" />
  </button>
{/if}

<style>
  .image {
    margin: 0;
    width: 100%;
    height: 100%;
    display: flex;
    flex-direction: column;
    gap: 4px;
    min-height: 0;
  }
  .frame {
    flex: 1;
    min-height: 0;
    padding: 0;
    border: 0;
    background: none;
    cursor: zoom-in;
    display: flex;
    align-items: center;
    justify-content: center;
  }
  .frame img.cover {
    width: 100%;
    height: 100%;
  }
  .frame img {
    max-width: 100%;
    max-height: 100%;
    object-fit: contain;
    border-radius: 8px;
  }
  figcaption {
    font-size: 12px;
    color: var(--bn-muted);
    text-align: center;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  .error {
    color: var(--bn-danger);
  }
  .empty {
    margin: auto;
    color: var(--bn-muted);
  }
  .zoom {
    position: fixed;
    inset: 0;
    z-index: 1000;
    background: rgb(0 0 0 / 0.85);
    border: 0;
    padding: 2vmin;
    display: flex;
    align-items: center;
    justify-content: center;
    cursor: zoom-out;
  }
  .zoom img {
    max-width: 100%;
    max-height: 100%;
    object-fit: contain;
  }
</style>
