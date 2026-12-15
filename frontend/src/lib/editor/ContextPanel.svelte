<script lang="ts">
  import { flows } from '../stores/flows.svelte';
  import ContextSection from './ContextSection.svelte';

  const tab = $derived(flows.active);
  const inSubflow = $derived(tab?.kind === 'subflow');
  const node = $derived(inSubflow ? null : flows.selected);
  const nodeName = $derived(node ? String(node.data.config.name || node.data.type) : '');
</script>

<div class="context">
  <p class="intro">What the nodes keep with <code>context</code>, <code>flow</code> and <code>global_</code>. Saved in the project: it survives a restart.</p>
  {#if node}
    <ContextSection scope="node" id={node.id} title="Node" subtitle={nodeName} />
  {/if}
  {#if tab && !inSubflow}
    <ContextSection scope="flow" id={tab.id} title="Flow" subtitle={tab.label} />
  {:else if inSubflow}
    <p class="note">Each instance of a subflow keeps its own flow and node context: select the instance in its flow tab.</p>
  {/if}
  <ContextSection scope="global" title="Global" />
  {#if !node && !inSubflow}
    <p class="note">Select a node to see what it keeps.</p>
  {/if}
</div>

<style>
  .context {
    height: 100%;
    overflow-y: auto;
  }
  .intro,
  .note {
    margin: 0;
    padding: var(--space-2) var(--space-3);
    color: var(--text-3);
    font-size: var(--text-xs);
    line-height: 1.5;
  }
  .intro {
    border-bottom: 1px solid var(--border);
  }
  code {
    font-family: var(--font-mono);
    color: var(--text-2);
  }
</style>
