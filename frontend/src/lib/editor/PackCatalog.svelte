<script lang="ts">
  import { Store, RefreshCw, ExternalLink, Check, TriangleAlert } from '@lucide/svelte';
  import { palette, type PackCatalog } from './paletteactions';

  let {
    busy,
    installed = [],
    oninstall,
  }: { busy: boolean; /** the packs installed now (an install in this dialog shows at once) */ installed?: string[]; oninstall: (url: string, ref: string) => void } = $props();

  let cat = $state<PackCatalog | null>(null);
  let loading = $state(false);
  let failed = $state('');
  let open = $state<string | null>(null);

  async function load(refresh = false) {
    loading = true;
    try {
      cat = await palette.catalog(refresh);
      failed = '';
    } catch (e) {
      failed = e instanceof Error ? e.message : String(e);
    } finally {
      loading = false;
    }
  }
  $effect(() => {
    load();
  });

  const nodesText = (n: number) => `${n} node${n === 1 ? '' : 's'}`;
  const meta = (p: PackCatalog['packs'][number]) =>
    [nodesText(p.nodes.length), p.license, p.authors.join(', ')].filter(Boolean).join(' · ');
  const isInstalled = (p: PackCatalog['packs'][number]) => p.installed || installed.includes(p.name);
</script>

<section class="catalog" aria-label="Pack catalogue">
  <header>
    <h3><Store size={16} /> From wirefly.dev</h3>
    <button class="icon-btn" onclick={() => load(true)} disabled={loading} aria-label="Read the catalogue again" title="Read the catalogue again">
      <RefreshCw size={14} class={loading ? 'spin' : ''} />
    </button>
  </header>
  <p class="intro">Packs that pass Wirefly's install checks. Installing one shows its checks again on this server first.</p>

  {#if failed || cat?.error}
    <p class="warn"><TriangleAlert size={14} /> {failed || cat?.error}</p>
  {/if}
  {#if cat && cat.packs.length}
    <ul>
      {#each cat.packs as p (p.name)}
        <li class:dim={!p.runs_here}>
          <div class="top">
            <button class="title" onclick={() => (open = open === p.name ? null : p.name)} aria-expanded={open === p.name}>
              <span class="name">{p.title || p.name}</span>
              {#if p.version}<span class="ver mono">{p.version}</span>{/if}
            </button>
            {#if isInstalled(p) && !p.other_source}
              <span class="tag ok"><Check size={12} /> Installed</span>
            {:else if p.other_source}
              <span class="tag" title="A pack of this name is installed from another repository">Name taken</span>
            {:else if !p.runs_here}
              <span class="tag" title="This pack needs Wirefly {p.wirefly}">Needs Wirefly {p.wirefly}</span>
            {:else}
              <button class="btn btn-primary small" disabled={busy} onclick={() => oninstall(p.url, p.ref ?? '')}>Install…</button>
            {/if}
          </div>
          <p class="desc">{p.description}</p>
          <p class="meta">
            {meta(p)}{#if p.homepage}{' · '}<a href={p.homepage} target="_blank" rel="noopener noreferrer">Repository <ExternalLink size={11} /></a>{/if}
          </p>
          {#if open === p.name && p.nodes.length}
            <ul class="nodes">
              {#each p.nodes as n (n.type)}<li><span>{n.label || n.type}</span> <span class="mono">{n.type}</span></li>{/each}
            </ul>
          {/if}
        </li>
      {/each}
    </ul>
  {:else if cat && !cat.error}
    <p class="intro">The catalogue is empty.</p>
  {:else if loading}
    <p class="intro">Reading the catalogue…</p>
  {/if}
</section>

<style>
  .catalog {
    border: 1px solid var(--border);
    border-radius: var(--radius-lg);
    padding: var(--space-3) var(--space-4);
    margin-bottom: var(--space-3);
  }
  header {
    display: flex;
    align-items: center;
    justify-content: space-between;
  }
  h3 {
    display: flex;
    align-items: center;
    gap: 6px;
    margin: 0;
    font-size: var(--text-md);
  }
  .intro {
    color: var(--text-2);
    font-size: var(--text-sm);
    margin: var(--space-1) 0 var(--space-2);
  }
  .warn {
    display: flex;
    gap: 6px;
    align-items: flex-start;
    color: var(--danger);
    font-size: var(--text-sm);
    margin: 0 0 var(--space-2);
    overflow-wrap: anywhere;
  }
  ul {
    list-style: none;
    margin: 0;
    padding: 0;
  }
  li + li {
    border-top: 1px solid var(--border);
  }
  li {
    padding: var(--space-2) 0;
  }
  li.dim .name {
    color: var(--text-2);
  }
  .top {
    display: flex;
    align-items: center;
    gap: var(--space-2);
  }
  .title {
    flex: 1;
    display: flex;
    align-items: baseline;
    gap: 8px;
    border: 0;
    background: none;
    padding: 0;
    color: var(--text);
    font: inherit;
    text-align: left;
    cursor: pointer;
  }
  .name {
    font-weight: 600;
  }
  .ver,
  .mono {
    font-family: var(--font-mono);
    font-size: var(--text-xs);
    color: var(--text-2);
  }
  .tag {
    display: inline-flex;
    align-items: center;
    gap: 4px;
    font-size: var(--text-xs);
    padding: 2px 8px;
    border-radius: 999px;
    background: var(--surface-3);
    color: var(--text-2);
    white-space: nowrap;
  }
  .tag.ok {
    color: var(--ok);
  }
  .small {
    padding: 3px 10px;
    font-size: var(--text-sm);
  }
  .desc {
    margin: 4px 0 2px;
    font-size: var(--text-sm);
  }
  .meta {
    margin: 0;
    font-size: var(--text-xs);
    color: var(--text-2);
  }
  .meta a {
    color: inherit;
  }
  .nodes {
    margin-top: var(--space-2);
    padding-left: var(--space-3);
  }
  .nodes li {
    padding: 2px 0;
    border: 0;
    font-size: var(--text-sm);
    display: flex;
    justify-content: space-between;
  }
  .icon-btn {
    border: 0;
    background: none;
    color: var(--text-2);
    cursor: pointer;
    padding: 4px;
    border-radius: 6px;
  }
  .icon-btn:hover {
    background: var(--surface-2);
  }
  :global(.spin) {
    animation: spin 1s linear infinite;
  }
  @keyframes spin {
    to {
      rotate: 360deg;
    }
  }
</style>
