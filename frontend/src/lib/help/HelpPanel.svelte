<script lang="ts">
  import { BookOpen, Copy } from '@lucide/svelte';
  import { typeOf, findType, catalog } from '../catalog.svelte';
  import { flows } from '../stores/flows.svelte';
  import { ui } from '../stores/ui.svelte';
  import Markdown from './Markdown.svelte';
  import DuplicateForm from '../editor/DuplicateForm.svelte';

  // a type picked in the palette ("?"), otherwise the selected node's type
  const type = $derived(ui.helpType ?? flows.selected?.data.type ?? null);
  const t = $derived.by(() => {
    catalog.rev;
    return type && findType(type) ? typeOf(type) : null;
  });
  const sourceLabel = { builtin: 'Built-in', plugin: 'Plugin', project: 'Project node', subflow: 'Subflow' } as const;
  let dupOpen = $state(false);
</script>

{#if t}
  <div class="help">
    <header style="--cat: var(--cat-{t.category}, var(--cat-pack))">
      <span class="icon"><t.icon size={18} /></span>
      <div>
        <h2>{t.label}</h2>
        <span class="sub">
          <span class="mono">{t.type}</span> · {t.category}
          {#if t.source}· {t.source === 'pack' ? `Pack ${t.pack ?? ''}`.trim() : sourceLabel[t.source]}{/if}
        </span>
      </div>
    </header>
    {#if t.help}
      <Markdown source={t.help} />
    {:else}
      <p class="none">This node has no help yet. Its author can add one as the class docstring, in Markdown.</p>
    {/if}
    {#if t.source !== 'subflow'}
      {#key t.type}
        <div class="dupbox">
          {#if dupOpen}
            <DuplicateForm type={t.type} label={t.label} onclose={() => (dupOpen = false)} />
          {:else}
            <button class="btn btn-ghost btn-sm" onclick={() => (dupOpen = true)}>
              <Copy size={13} /> Duplicate to customise
            </button>
          {/if}
        </div>
      {/key}
    {/if}
  </div>
{:else}
  <div class="empty">
    <BookOpen size={28} strokeWidth={1.5} />
    <p class="title">Node help</p>
    <p>Select a node on the canvas, or click <b>?</b> next to a node in the palette.</p>
  </div>
{/if}

<style>
  .help {
    padding: var(--space-4);
  }
  .dupbox {
    margin-top: var(--space-4);
  }
  header {
    display: flex;
    align-items: center;
    gap: var(--space-3);
    margin-bottom: var(--space-4);
  }
  .icon {
    display: grid;
    place-items: center;
    width: 40px;
    height: 40px;
    border-radius: 11px;
    color: var(--cat);
    background: color-mix(in srgb, var(--cat) 14%, transparent);
  }
  h2 {
    margin: 0;
    font-size: var(--text-lg);
  }
  .sub {
    font-size: var(--text-xs);
    color: var(--text-3);
  }
  .none {
    color: var(--text-3);
    font-size: var(--text-sm);
  }
  .empty {
    display: flex;
    flex-direction: column;
    align-items: center;
    padding: 60px var(--space-4);
    text-align: center;
    color: var(--text-3);
    font-size: var(--text-sm);
  }
  .empty p {
    margin: 4px 0;
  }
  .empty .title {
    margin-top: var(--space-3);
    color: var(--text-2);
    font-weight: 600;
    font-size: var(--text-md);
  }
</style>
