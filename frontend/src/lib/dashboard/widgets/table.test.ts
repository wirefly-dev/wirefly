import { describe, expect, it } from 'vitest';
import { cell, columns, nextSort, numeric, parseSort, text, visible } from './table';

const rows = [
  { name: 'disk10', cpu: 3.5, up: true, stats: { mem: 200 } },
  { name: 'disk2', cpu: 12, up: false, stats: { mem: 50 } },
  { name: 'Alpha', up: true },
];

describe('columns', () => {
  it('reads field:Title, trims, skips empty parts', () => {
    expect(columns(' name , cpu:CPU % ,, stats.mem:Mem ', rows)).toEqual([
      { field: 'name', title: 'name' },
      { field: 'cpu', title: 'CPU %' },
      { field: 'stats.mem', title: 'Mem' },
    ]);
  });
  it('without a spec: every field, in order of appearance', () => {
    expect(columns('', [{ a: 1 }, { b: 2, a: 3 }]).map((c) => c.field)).toEqual(['a', 'b']);
    expect(columns(undefined, [])).toEqual([]);
  });
});

describe('cell & text', () => {
  it('reads dotted paths, a dotted own key first', () => {
    expect(cell(rows[0], 'stats.mem')).toBe(200);
    expect(cell({ 'a.b': 1, a: { b: 2 } }, 'a.b')).toBe(1);
    expect(cell(rows[2], 'stats.mem')).toBeUndefined();
  });
  it('writes booleans, objects, numbers and nothing', () => {
    expect([text(true), text(false), text(null), text(undefined)]).toEqual(['✓', '✗', '', '']);
    expect(text({ a: [1] })).toBe('{"a":[1]}');
    expect(text(1 / 3)).toBe('0.333');
    expect(text(42)).toBe('42');
  });
});

describe('sort', () => {
  it('parses Sort by', () => {
    expect(parseSort('-cpu')).toEqual({ field: 'cpu', desc: true });
    expect(parseSort(' name ')).toEqual({ field: 'name', desc: false });
    expect(parseSort('')).toBeNull();
    expect(parseSort('-')).toBeNull();
  });
  it('a header click cycles ascending, descending, none', () => {
    const a = nextSort(null, 'cpu');
    const b = nextSort(a, 'cpu');
    expect([a, b, nextSort(b, 'cpu')]).toEqual([{ field: 'cpu', desc: false }, { field: 'cpu', desc: true }, null]);
    expect(nextSort(b, 'name')).toEqual({ field: 'name', desc: false });
  });
  it('sorts text naturally, numbers as numbers, empty cells last both ways', () => {
    const cols = columns('name, cpu', rows);
    expect(visible(rows, cols, '', { field: 'name', desc: false }).map((s) => s.row.name)).toEqual(['Alpha', 'disk2', 'disk10']);
    expect(visible(rows, cols, '', { field: 'cpu', desc: false }).map((s) => s.index)).toEqual([0, 1, 2]);
    expect(visible(rows, cols, '', { field: 'cpu', desc: true }).map((s) => s.index)).toEqual([1, 0, 2]);
  });
  it('keeps the order of equal rows', () => {
    const r = [{ k: 1, i: 'a' }, { k: 1, i: 'b' }, { k: 0, i: 'c' }];
    expect(visible(r, columns('k', r), '', { field: 'k', desc: true }).map((s) => s.row.i)).toEqual(['a', 'b', 'c']);
  });
});

describe('search', () => {
  it('keeps the rows with the text in a shown column, any case, with their index', () => {
    const cols = columns('name', rows);
    expect(visible(rows, cols, ' DISK ', null).map((s) => s.index)).toEqual([0, 1]);
    expect(visible(rows, cols, '12', null)).toEqual([]); // cpu is not shown
    expect(visible(rows, columns('name, up', rows), '✗', null).map((s) => s.index)).toEqual([1]);
  });
});

it('numeric columns: every given value is a number', () => {
  expect(numeric(rows, 'cpu')).toBe(true);
  expect(numeric(rows, 'name')).toBe(false);
  expect(numeric(rows, 'missing')).toBe(false);
});
