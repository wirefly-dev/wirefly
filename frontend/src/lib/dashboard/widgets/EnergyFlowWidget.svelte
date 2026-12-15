<script lang="ts">
  import { BatteryMedium, House, Sun, UtilityPole } from '@lucide/svelte';
  import { live } from '../../stores/live.svelte';
  import { flows, period, watts, type Powers } from './energyFlow';

  // Value sent by the ui-energy-flow node: the powers in W (grid taken positive, battery giving positive)
  let { nodeId, config }: { nodeId: string; config: Record<string, unknown> } = $props();

  const p = $derived((live.values.get(nodeId) ?? {}) as Powers);
  const battery = $derived(config.battery === true);
  const f = $derived(flows(p));

  const R = 26;
  // solar on top, the grid on the left, the home on the right, the battery below
  const at = $derived(
    battery
      ? { solar: [150, 50], grid: [44, 140], home: [256, 140], battery: [150, 230] }
      : { solar: [150, 50], grid: [52, 190], home: [248, 190], battery: [150, 230] },
  ) as Record<'solar' | 'grid' | 'home' | 'battery', number[]>;

  /** A line from one circle's edge to the other's. */
  function line(a: number[], b: number[]): string {
    const dx = b[0] - a[0];
    const dy = b[1] - a[1];
    const d = Math.hypot(dx, dy) || 1;
    const k = (R + 4) / d;
    return `M ${a[0] + dx * k} ${a[1] + dy * k} L ${b[0] - dx * k} ${b[1] - dy * k}`;
  }

  type Link = { key: string; d: string; w: number; color: string };
  const links = $derived.by((): Link[] => {
    const out: Link[] = [
      { key: 'solar-home', d: line(at.solar, at.home), w: f.solarHome, color: 'var(--ef-solar)' },
      { key: 'solar-grid', d: line(at.solar, at.grid), w: f.solarGrid, color: 'var(--ef-solar)' },
      { key: 'grid-home', d: line(at.grid, at.home), w: f.gridHome, color: 'var(--ef-grid)' },
    ];
    if (battery) {
      out.push(
        { key: 'solar-battery', d: line(at.solar, at.battery), w: f.solarBattery, color: 'var(--ef-solar)' },
        { key: 'battery-home', d: line(at.battery, at.home), w: f.batteryHome, color: 'var(--ef-battery)' },
      );
    }
    return out;
  });

  const gridText = $derived.by(() => {
    const g = p.grid;
    if (typeof g !== 'number') return '—';
    if (g < 0) return `↑ ${watts(-g)}`;
    return `↓ ${watts(g)}`;
  });
  const batteryText = $derived.by(() => {
    const b = p.battery;
    if (typeof b !== 'number') return '—';
    return b < 0 ? `↓ ${watts(-b)}` : `↑ ${watts(b)}`;
  });
  const empty = $derived(!Object.keys(p).some((k) => k !== 'home_worked_out'));
</script>

<div class="ef">
  <svg viewBox={battery ? '0 0 300 274' : '0 0 300 234'} role="img" aria-label="Energy flow">
    {#each links as l (l.key)}
      <path d={l.d} class="base" />
      {#if period(l.w) !== null}
        <path
          d={l.d}
          class="run"
          style:stroke={l.color}
          style:animation-duration="{period(l.w)}s"
          style:stroke-width={l.w >= 1000 ? 3.5 : 2.5}
        />
      {/if}
    {/each}

    {#snippet node(x: number, y: number, cls: string, text: string, label: string, above = false)}
      <g class="node {cls}">
        <circle cx={x} cy={y} r={R} />
        <text x={x} y={above ? y - R - 9 : y + R + 17} class="value">{text}</text>
        <title>{label}: {text}</title>
      </g>
    {/snippet}

    {@render node(at.solar[0], at.solar[1], 'solar', watts(p.solar), 'Solar', true)}
    {@render node(at.grid[0], at.grid[1], 'grid', gridText, 'Grid')}
    {@render node(at.home[0], at.home[1], 'home', watts(p.home), 'Home')}
    {#if battery}
      {@render node(at.battery[0], at.battery[1], 'battery', batteryText, 'Battery')}
    {/if}

    <Sun x={at.solar[0] - 12} y={at.solar[1] - 12} width="24" height="24" class="icon solar" />
    <UtilityPole x={at.grid[0] - 12} y={at.grid[1] - 12} width="24" height="24" class="icon grid" />
    <House x={at.home[0] - 12} y={at.home[1] - 12} width="24" height="24" class="icon home" />
    {#if battery}
      <BatteryMedium x={at.battery[0] - 12} y={at.battery[1] - 12} width="24" height="24" class="icon battery" />
    {/if}
  </svg>
  {#if empty}
    <div class="hint">Waiting for powers…</div>
  {/if}
</div>

<style>
  .ef {
    --ef-solar: var(--warn);
    --ef-grid: var(--accent);
    --ef-battery: var(--ok);
    --ef-home: var(--text-2, var(--text));
    position: relative;
    width: 100%;
    height: 100%;
    min-height: 0;
    display: flex;
    align-items: center;
    justify-content: center;
  }
  svg {
    max-width: 100%;
    max-height: 100%;
    overflow: visible;
  }
  .base {
    fill: none;
    stroke: var(--surface-3);
    stroke-width: 2.5;
    stroke-linecap: round;
  }
  .run {
    fill: none;
    stroke-linecap: round;
    stroke-dasharray: 3 14;
    animation: run linear infinite;
  }
  @keyframes run {
    to {
      stroke-dashoffset: -17;
    }
  }
  @media (prefers-reduced-motion: reduce) {
    .run {
      animation: none;
      stroke-dasharray: none;
      opacity: 0.7;
    }
  }
  .node circle {
    fill: var(--surface);
    stroke-width: 3;
  }
  .node.solar circle {
    stroke: var(--ef-solar);
  }
  .node.grid circle {
    stroke: var(--ef-grid);
  }
  .node.home circle {
    stroke: var(--ef-home);
  }
  .node.battery circle {
    stroke: var(--ef-battery);
  }
  .value {
    fill: var(--text);
    text-anchor: middle;
    font-family: var(--font-sans);
    font-size: 14px;
    font-weight: 600;
    font-variant-numeric: tabular-nums;
  }
  :global(.ef .icon) {
    fill: none;
  }
  :global(.ef .icon.solar) {
    color: var(--ef-solar);
  }
  :global(.ef .icon.grid) {
    color: var(--ef-grid);
  }
  :global(.ef .icon.home) {
    color: var(--ef-home);
  }
  :global(.ef .icon.battery) {
    color: var(--ef-battery);
  }
  .hint {
    position: absolute;
    inset: auto 0 4px;
    text-align: center;
    font-size: 12px;
    color: var(--text-3);
  }
</style>
