import { describe, expect, it } from 'vitest';
import { flows, period, watts } from './energyFlow';

describe('flows', () => {
  it('sends the surplus to the grid', () => {
    expect(flows({ solar: 1000, grid: -300, home: 700 })).toEqual({
      solarHome: 700,
      solarGrid: 300,
      solarBattery: 0,
      gridHome: 0,
      batteryHome: 0,
    });
  });

  it('takes what is missing from the grid', () => {
    expect(flows({ solar: 200, grid: 500, home: 700 })).toMatchObject({ solarHome: 200, gridHome: 500, solarGrid: 0 });
  });

  it('charges the battery from the panels, the battery feeds the home', () => {
    expect(flows({ solar: 1000, grid: -100, battery: -400 })).toMatchObject({
      solarGrid: 100,
      solarBattery: 400,
      solarHome: 500,
    });
    expect(flows({ solar: 0, grid: 0, battery: 600 })).toMatchObject({ batteryHome: 600, solarHome: 0 });
  });

  it('never more out of the panels than they give', () => {
    const f = flows({ solar: 100, grid: -500, battery: -500 });
    expect(f.solarGrid + f.solarBattery + f.solarHome).toBe(100);
  });

  it.each([null, undefined, {}, { solar: Number.NaN, grid: Infinity }, { solar: -50 }])(
    'is all zero without powers: %j',
    (p) => {
      expect(Object.values(flows(p as never)).every((v) => v === 0)).toBe(true);
    },
  );
});

describe('watts', () => {
  it.each([
    [0, '0 W'],
    [999.4, '999 W'],
    [1000, '1.0 kW'],
    [-1460, '-1.5 kW'],
    [12345, '12 kW'],
    [undefined, '—'],
    [Number.NaN, '—'],
  ])('%s → %s', (w, text) => {
    expect(watts(w)).toBe(text);
  });
});

describe('period', () => {
  it('is still at no power', () => {
    expect(period(0)).toBeNull();
    expect(period(-5)).toBeNull();
    expect(period(Number.NaN)).toBeNull();
  });

  it('is faster with more power, within bounds', () => {
    const p50 = period(50)!;
    const p1k = period(1000)!;
    const p10k = period(10_000)!;
    expect(p50).toBeGreaterThan(p1k);
    expect(p1k).toBeGreaterThan(p10k);
    expect(p10k).toBeGreaterThanOrEqual(0.6);
    expect(period(1)!).toBeLessThanOrEqual(4);
  });
});
