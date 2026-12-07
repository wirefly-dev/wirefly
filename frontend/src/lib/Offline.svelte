<script lang="ts">
  import { Unplug } from '@lucide/svelte';
  let { error }: { error: string } = $props();
</script>

<div class="offline">
  <div class="card">
    <Unplug size={30} strokeWidth={1.5} />
    <h1>Cannot reach the Wirefly runtime</h1>
    <p>Start it with <code>uv run wirefly run &lt;project&gt;</code> (port 1890), then reload this page.</p>
    <pre>{error}</pre>
    <button class="btn btn-primary" onclick={() => location.reload()}>Retry</button>
  </div>
</div>

<style>
  .offline {
    display: grid;
    place-items: center;
    height: 100%;
    padding: var(--space-4);
  }
  .card {
    display: flex;
    flex-direction: column;
    align-items: center;
    gap: var(--space-2);
    max-width: 460px;
    padding: var(--space-6);
    border: 1px solid var(--border);
    border-radius: var(--radius-lg);
    background: var(--surface);
    box-shadow: var(--shadow-md);
    text-align: center;
    color: var(--text-2);
  }
  h1 {
    margin: var(--space-2) 0 0;
    font-size: var(--text-lg);
    color: var(--text);
  }
  p {
    margin: 0;
  }
  code,
  pre {
    font-family: var(--font-mono);
    font-size: var(--text-sm);
  }
  pre {
    max-width: 100%;
    margin: var(--space-2) 0;
    padding: var(--space-2) var(--space-3);
    border-radius: var(--radius-sm);
    background: var(--surface-3);
    white-space: pre-wrap;
    color: var(--danger);
  }
</style>
