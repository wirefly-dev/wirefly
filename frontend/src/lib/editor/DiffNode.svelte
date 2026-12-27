<script lang="ts">
  // A node of the git comparison: how it looks on the canvas, and what became of it. Read-only, away from the live flows.
  import { Handle, Position, type NodeProps, type Node } from '@xyflow/svelte';
  import { outputCount, typeOf } from '../catalog.svelte';
  import { SERVICE_OUT, serviceIn, type BNData } from '../types';
  import type { State } from './flowdiff';

  let { data, selected }: NodeProps<Node<BNData & { state: State; label: string; outs: number; slots: string[] }>> = $props();

  const t = $derived(typeOf(data.type));
  // wires of both versions: enough ports for each
  const outs = $derived(Math.max(outputCount(t, data.config), data.outs));
  const mark = { added: '+', removed: '−', changed: '~', same: '' };
</script>

<div class="node {data.state}" class:selected class:off={data.disabled} style="--cat: var(--cat-{t.category}, var(--cat-pack))">
  {#if data.state !== 'same'}<span class="mark" title={data.state} aria-label={data.state}>{mark[data.state]}</span>{/if}
  <span class="icon"><t.icon size={16} /></span>
  <span class="name">{data.label}</span>
  <Handle type="target" position={Position.Left} id="in" />
  {#each Array(outs) as _, i (i)}
    <Handle type="source" position={Position.Right} id="out-{i}" style="top: {((i + 1) / (outs + 1)) * 100}%" />
  {/each}
  {#each data.slots as s, i (s)}
    <Handle type="target" position={Position.Top} id={serviceIn(s)} style="left: {((i + 1) / (data.slots.length + 1)) * 100}%" />
  {/each}
  <Handle type="source" position={Position.Bottom} id={SERVICE_OUT} />
</div>

<style>
  .node { --c: var(--border); position: relative; display: flex; align-items: center; gap: 10px; min-width: 170px; max-width: 240px; height: 48px; padding: 0 14px 0 8px; border: 1px solid var(--border); border-radius: 12px; background: var(--surface); }
  .added { --c: var(--ok); }
  .removed { --c: var(--danger); }
  .changed { --c: #f5a524; }
  .node:not(.same) { border: 2px solid var(--c); background: color-mix(in srgb, var(--c) 10%, var(--surface)); }
  .removed { border-style: dashed !important; }
  .same { opacity: 0.55; }
  .removed .name { text-decoration: line-through; }
  .off .name { color: var(--text-3); }
  .selected { box-shadow: 0 0 0 3px color-mix(in srgb, var(--accent) 45%, transparent); }
  .icon { display: grid; place-items: center; flex: none; width: 32px; height: 32px; border-radius: 8px; color: var(--cat); background: color-mix(in srgb, var(--cat) 14%, transparent); }
  .name { overflow: hidden; font-size: 12.5px; font-weight: 600; text-overflow: ellipsis; white-space: nowrap; }
  .mark { position: absolute; top: -10px; right: -8px; display: grid; place-items: center; width: 19px; height: 19px; border-radius: 50%; background: var(--c); color: #fff; font-weight: 700; font-size: 13px; line-height: 1; }
  .node :global(.svelte-flow__handle) { opacity: 0; pointer-events: none; }
</style>
