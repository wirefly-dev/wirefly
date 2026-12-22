<script lang="ts">
  import { onDestroy } from 'svelte';
  import { Check, CircleAlert, FileUp } from '@lucide/svelte';
  import { ApiError, upload } from '../../api';

  let { nodeId, config }: { nodeId: string; config: Record<string, unknown> } = $props();

  const maxMb = $derived(Number(config.max_mb) || 10);
  const maxFiles = $derived(Number(config.max_files) || 1);
  const hint = $derived(
    [String(config.accept || '').trim(), maxFiles > 1 && `${maxFiles} files at once`, `up to ${maxMb} MB${maxFiles > 1 ? ' each' : ''}`]
      .filter(Boolean)
      .join(' · '),
  );

  let input: HTMLInputElement;
  let over = $state(false);
  let sending = $state<{ name: string; sent: number } | null>(null);
  let done = $state('');
  let errors = $state<string[]>([]);
  const gone = new AbortController();
  onDestroy(() => gone.abort());

  async function send(list: FileList | null | undefined) {
    const files = [...(list ?? [])];
    if (!files.length || sending) return;
    done = '';
    errors = [];
    if (files.length > maxFiles) {
      errors = [`${files.length} files: ${maxFiles} at once at most, nothing sent`];
      return;
    }
    let ok = 0;
    for (const file of files) {
      sending = { name: file.name, sent: 0 };
      try {
        // the server checks too: this spares sending a big file for nothing
        if (file.size > maxMb * 1e6) throw new ApiError(413, `larger than ${maxMb} MB`);
        await upload(`/api/widgets/${encodeURIComponent(nodeId)}/file`, file, (sent) => (sending = { name: file.name, sent }), gone.signal);
        ok++;
      } catch (e) {
        if (gone.signal.aborted) return;
        errors.push(`${file.name}: ${e instanceof Error ? e.message : e}`);
      }
    }
    sending = null;
    if (ok) done = ok === 1 && files.length === 1 ? `${files[0].name} sent` : `${ok} of ${files.length} files sent`;
  }

  function drop(e: DragEvent) {
    e.preventDefault();
    over = false;
    void send(e.dataTransfer?.files);
  }

  function pick() {
    void send(input.files);
    input.value = ''; // the same file can be picked again
  }
</script>

<!-- no `accept` on the input: phones grey out the files whose extension they do not know, such as .torrent -->
<input type="file" multiple={maxFiles > 1} hidden bind:this={input} onchange={pick} />
<button
  type="button"
  class="drop"
  class:over
  disabled={!!sending}
  onclick={() => input.click()}
  ondragover={(e) => {
    e.preventDefault();
    over = true;
  }}
  ondragleave={() => (over = false)}
  ondrop={drop}
>
  {#if sending}
    <span class="line">{sending.name}</span>
    <progress max="1" value={sending.sent} aria-label="Sending {sending.name}"></progress>
  {:else}
    <span class="line main"><FileUp size={16} /> {maxFiles > 1 ? 'Drop files, or choose them' : 'Drop a file, or choose one'}</span>
    <span class="line hint">{hint}</span>
  {/if}
  <span class="result" role="status">
    {#if done}<span class="line ok"><Check size={13} /> {done}</span>{/if}
    {#each errors as error}<span class="line error"><CircleAlert size={13} /> {error}</span>{/each}
  </span>
</button>

<style>
  .drop {
    width: 100%;
    height: 100%;
    display: flex;
    flex-direction: column;
    align-items: center;
    justify-content: safe center;
    gap: var(--space-1);
    padding: var(--space-2);
    overflow: auto;
    border: 1.5px dashed var(--border-strong);
    border-radius: var(--radius-md);
    background: transparent;
    color: var(--text);
    font: inherit;
    font-size: var(--text-sm);
    cursor: pointer;
  }
  .drop:hover:enabled,
  .drop.over {
    border-color: var(--accent);
    background: color-mix(in srgb, var(--accent) 8%, transparent);
  }
  .drop:disabled {
    cursor: progress;
  }
  .drop > :global(*) {
    max-width: 100%;
  }
  /* else dragleave fires on each child crossed */
  .drop.over > :global(*) {
    pointer-events: none;
  }
  .line {
    display: block;
    max-width: 100%;
    overflow-wrap: anywhere;
  }
  .line :global(svg) {
    vertical-align: -3px;
  }
  .main {
    font-weight: 600;
  }
  .hint {
    color: var(--text-2);
    font-size: var(--text-xs);
  }
  .result {
    font-size: var(--text-xs);
  }
  .ok {
    color: var(--ok);
  }
  .error {
    color: var(--danger);
  }
  progress {
    width: 80%;
    accent-color: var(--accent);
  }
</style>
