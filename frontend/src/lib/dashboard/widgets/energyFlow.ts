// What the ui-energy-flow widget draws, from the powers its node sends (W; grid taken from the grid positive,
// battery giving to the home positive).

export type Powers = { solar?: number; grid?: number; home?: number; battery?: number; home_worked_out?: boolean };

export type Flows = {
  solarHome: number;
  solarGrid: number; // export
  solarBattery: number; // charging from the panels
  gridHome: number; // import
  batteryHome: number; // discharging
};

const num = (v: unknown): number => (typeof v === 'number' && Number.isFinite(v) ? v : 0);

/** How the power moves between the sources and the home: every flow is ≥ 0. */
export function flows(p: Powers | null | undefined): Flows {
  const solar = Math.max(0, num(p?.solar));
  const grid = num(p?.grid);
  const battery = num(p?.battery);
  const exported = Math.max(0, -grid);
  const charging = Math.max(0, -battery);
  const solarGrid = Math.min(solar, exported);
  const solarBattery = Math.min(solar - solarGrid, charging);
  return {
    solarHome: Math.max(0, solar - solarGrid - solarBattery),
    solarGrid,
    solarBattery,
    gridHome: Math.max(0, grid),
    batteryHome: Math.max(0, battery),
  };
}

/** 420 W, 1.2 kW, 12 kW (as the node's status writes it). */
export function watts(w: number | undefined | null): string {
  if (typeof w !== 'number' || !Number.isFinite(w)) return '—';
  const a = Math.abs(w);
  if (a >= 10_000) return `${(w / 1000).toFixed(0)} kW`;
  if (a >= 1000) return `${(w / 1000).toFixed(1)} kW`;
  return `${w.toFixed(0)} W`;
}

/** Seconds a dash takes along a line: faster with more power, still at 0 (null). */
export function period(w: number): number | null {
  if (!(w > 0.5)) return null;
  // 50 W → about 3.4 s, 1 kW → 1.3 s, 5 kW and more → 0.6 s
  return Math.max(0.6, Math.min(4, 3.6 - Math.log10(w) * 0.8));
}
