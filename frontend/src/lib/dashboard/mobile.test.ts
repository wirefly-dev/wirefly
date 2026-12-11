import { describe, expect, it } from 'vitest';
import { mobileLayout, mobileRows } from './mobile';

const cell = (id: string, x: number, y: number, w: number, h: number) => ({ id, x, y, w, h });
const at = (l: ReturnType<typeof mobileLayout>) =>
  Object.fromEntries(l.map((p) => [p.id, [p.col, p.row, p.cols, p.rows]]));

describe('mobileRows', () => {
  it('gives a one-row widget the height of a desktop row', () => {
    expect(mobileRows(1, false)).toBe(2);
    expect(mobileRows(1, true)).toBe(2);
  });
  it('makes taller widgets shorter than on the desktop', () => {
    expect(mobileRows(3, false)).toBe(4);
    expect(mobileRows(3, true)).toBe(5);
    expect(mobileRows(5, true)).toBe(8);
  });
});

describe('mobileLayout', () => {
  it('pairs small widgets beside a taller one, wide ones taking both columns', () => {
    const l = mobileLayout(
      [
        cell('gauge', 0, 0, 3, 3),
        cell('chart', 3, 0, 6, 3),
        cell('switch', 9, 0, 3, 1),
        cell('button', 9, 1, 3, 1),
        cell('flow', 0, 3, 12, 4),
      ],
      12,
    );
    expect(at(l)).toEqual({
      gauge: [0, 0, 1, 4],
      chart: [0, 4, 2, 5],
      switch: [1, 0, 1, 2],
      button: [1, 2, 1, 2],
      flow: [0, 9, 2, 7],
    });
  });

  it('widens a small widget left alone', () => {
    const l = mobileLayout([cell('clock', 0, 0, 3, 3), cell('big', 3, 0, 4, 3)], 12);
    expect(at(l)).toEqual({ clock: [0, 0, 2, 5], big: [0, 5, 2, 5] });
  });

  it('keeps two small widgets side by side', () => {
    const l = mobileLayout([cell('a', 0, 0, 3, 1), cell('b', 3, 0, 3, 1)], 12);
    expect(at(l)).toEqual({ a: [0, 0, 1, 2], b: [1, 0, 1, 2] });
  });

  it('is empty for an empty page', () => {
    expect(mobileLayout([], 12)).toEqual([]);
  });
});
