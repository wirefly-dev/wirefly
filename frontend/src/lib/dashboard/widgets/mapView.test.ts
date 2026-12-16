import { describe, expect, it } from 'vitest';
import { ago, bounds, isOsm, markers } from './mapView';

describe('markers', () => {
  it('reads the node value, sorted by name, broken ones out', () => {
    const ms = markers({
      markers: {
        zoe: { pos: [48.8, 2.3], trace: [[48.7, 2.2], 'x', [91, 0], [48.8, 2.3]], label: 'Zoé', t: 5 },
        bike: { pos: [45, 5] },
        bad: { pos: [100, 0] },
        worse: 3,
      },
    });
    expect(ms).toEqual([
      { name: 'bike', pos: [45, 5], trace: [] },
      { name: 'zoe', pos: [48.8, 2.3], trace: [[48.7, 2.2], [48.8, 2.3]], label: 'Zoé', t: 5 },
    ]);
  });
  it('anything else: no marker', () => {
    for (const v of [undefined, null, 3, {}, { markers: [] }, { markers: 'x' }]) expect(markers(v)).toEqual([]);
  });
});

describe('bounds', () => {
  const ms = markers({ markers: { a: { pos: [1, 2], trace: [[-5, 10]] }, b: { pos: [3, -4] } } });
  it('around the positions, the traces with traces', () => {
    expect(bounds(ms)).toEqual([[1, -4], [3, 2]]);
    expect(bounds(ms, true)).toEqual([[-5, -4], [3, 10]]);
    expect(bounds([])).toBeNull();
  });
});

it('ago', () => {
  const now = 1_000_000_000;
  expect(ago(undefined, now)).toBe('');
  expect(ago(now - 30_000, now)).toBe('just now');
  expect(ago(now + 5000, now)).toBe('just now');
  expect(ago(now - 5 * 60_000, now)).toBe('5 min ago');
  expect(ago(now - 3 * 3600_000, now)).toBe('3 h ago');
  expect(ago(now - 86400_000, now)).toBe('1 day ago');
  expect(ago(now - 3 * 86400_000, now)).toBe('3 days ago');
});

it('isOsm', () => {
  expect(isOsm(undefined)).toBe(true);
  expect(isOsm(' https://tile.openstreetmap.org/{z}/{x}/{y}.png ')).toBe(true);
  expect(isOsm('https://tiles.example/{z}/{x}/{y}.png')).toBe(false);
});
