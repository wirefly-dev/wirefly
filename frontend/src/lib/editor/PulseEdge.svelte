<script lang="ts">
  import { BaseEdge, getBezierPath, type EdgeProps } from '@xyflow/svelte';
  import { peek } from './peek.svelte';
  import { selfLoopPath } from './selfloop';
  import { live } from '../stores/live.svelte';

  let { id, source, target, sourceX, sourceY, targetX, targetY, sourcePosition, targetPosition, selected, data }: EdgeProps =
    $props();
  const off = $derived(!!data?.disabled);

  // a wire from a node to itself goes around it, not behind it
  const path = $derived(
    source === target
      ? selfLoopPath(sourceX, sourceY, targetX, targetY)
      : getBezierPath({ sourceX, sourceY, targetX, targetY, sourcePosition, targetPosition })[0],
  );

  let measure: SVGPathElement | undefined = $state();
  let dot = $state<{ x: number; y: number } | null>(null);
  let active = $state(false);
  const hover = $derived(peek.edgeId === id);

  const DURATION = 420;
  let lastPulse = 0;

  $effect(() => {
    const ts = live.pulses.get(id);
    if (!ts || ts === lastPulse || !measure) return;
    lastPulse = ts;
    const el = measure;
    const len = el.getTotalLength();
    const start = performance.now();
    active = true;
    const step = (now: number) => {
      const k = Math.min(1, (now - start) / DURATION);
      const eased = k < 0.5 ? 2 * k * k : 1 - Math.pow(-2 * k + 2, 2) / 2;
      const p = el.getPointAtLength(eased * len);
      dot = { x: p.x, y: p.y };
      if (k < 1) requestAnimationFrame(step);
      else {
        dot = null;
        setTimeout(() => (active = false), 250);
      }
    };
    requestAnimationFrame(step);
  });

  function track(e: PointerEvent) {
    peek.edgeId = id;
    peek.x = e.clientX;
    peek.y = e.clientY;
  }
  function leave() {
    if (peek.edgeId === id) peek.edgeId = null;
  }
</script>

<path bind:this={measure} d={path} fill="none" stroke="none" />
<BaseEdge
  {path}
  class={['bn-edge', active && 'active', selected && 'selected', hover && 'hover', off && 'off']}
  interactionWidth={18}
  onpointerenter={track}
  onpointermove={track}
  onpointerleave={leave}
/>
{#if dot}
  <circle class="bn-pulse-halo" cx={dot.x} cy={dot.y} r="8" />
  <circle class="bn-pulse" cx={dot.x} cy={dot.y} r="4" />
{/if}

<style>
  :global(.bn-edge) {
    stroke: var(--border-strong) !important;
    stroke-width: 2 !important;
    transition: stroke 300ms var(--ease);
  }
  /* a cut wire: kept, nothing sent on it */
  :global(.bn-edge.off) {
    stroke-dasharray: 3 6;
    opacity: 0.55;
  }
  :global(.bn-edge.active) {
    stroke: color-mix(in srgb, var(--accent) 70%, var(--border-strong)) !important;
  }
  :global(.bn-edge.hover) {
    stroke: color-mix(in srgb, var(--accent) 55%, var(--border-strong)) !important;
    stroke-width: 3 !important;
  }
  :global(.bn-edge.selected) {
    stroke: var(--accent) !important;
  }
  .bn-pulse {
    fill: var(--accent);
  }
  .bn-pulse-halo {
    fill: var(--accent);
    opacity: 0.22;
  }
</style>
