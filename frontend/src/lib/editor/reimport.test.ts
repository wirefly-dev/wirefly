import { describe, expect, test } from 'vitest';
import type { JsonSchemaProp } from '../catalog.svelte';
import type { ApiSubflow } from '../types';
import type { FileSubflow } from '../stores/flows.svelte';
import { firstChoices, loops, matchSubflows, mergeConfig, needed } from './reimport';

const broker: Record<string, JsonSchemaProp> = { name: { default: '' }, host: { default: '' }, port: { default: 1883 }, password: { default: '', format: 'password' } };
const types: Record<string, Record<string, JsonSchemaProp>> = {
  broker,
  fn: { name: { default: '' }, code: { default: 'pass', format: 'code' } },
  env: { vars: { format: 'env-vars', default: [] } },
  watch: { nodes: { format: 'node-list', default: [] } },
  'subflow-in': {},
  'subflow-out': { port: { default: 1 } },
};
const fields = (t: string) => types[t] ?? (t.startsWith('subflow:') ? {} : null);

type N = [id: string, type: string, config?: Record<string, unknown>];
const nodes = (list: N[]) => list.map(([id, type, config], i) => ({ id, type, x: i * 100, y: 0, config: config ?? {} }));
const chain = (list: N[]) => list.slice(1).map((n, i) => ({ source: list[i][0], output: 0, target: n[0] }));
const file = (id: string, label: string, list: N[], more: Partial<FileSubflow> = {}): FileSubflow => ({
  id, label, description: '', icon: 'boxes', params: [], graph: { wirefly: 1, nodes: nodes(list), edges: chain(list) }, ...more,
});
const mine = (id: string, label: string, list: N[], more: Partial<ApiSubflow> = {}): ApiSubflow => ({
  id, label, description: '', icon: 'boxes', params: [], nodes: nodes(list).map((n) => ({ ...n, y: 500 })), edges: chain(list), ...more,
});
const one = (f: FileSubflow, m: ApiSubflow) => matchSubflows([f], [m], fields)[0];

describe('which subflow it is', () => {
  test('the same content under other ids and places is the same', () => {
    const m = one(file('a', 'Lamp', [['1', 'subflow-in'], ['2', 'fn', { code: 'x' }], ['3', 'subflow-out']]), mine('z', ' lamp ', [['i', 'subflow-in'], ['f', 'fn', { code: 'x', name: '' }], ['o', 'subflow-out', { port: 1 }]]));
    expect(m.mine?.id).toBe('z');
    expect(m.changes).toEqual(['name: “ lamp ” → “Lamp”']);
    expect([...m.nodes]).toEqual([['1', 'i'], ['2', 'f'], ['3', 'o']]);
  });
  test('by id before the name; another name and id is another subflow', () => {
    const f = file('a', 'Lamp', [['1', 'fn']]);
    expect(matchSubflows([f], [mine('b', 'Lamp', [['1', 'fn']]), mine('a', 'Renamed', [['1', 'fn']])], fields)[0].mine?.id).toBe('a');
    expect(one(f, mine('b', 'Other', [['1', 'fn']])).mine).toBeNull();
  });
  test('among doubles, the one that is the same', () => {
    const f = file('a', 'Lamp', [['1', 'fn', { code: 'new' }]]);
    const m = matchSubflows([f], [mine('b', 'Lamp', [['1', 'fn', { code: 'old' }]]), mine('c', 'Lamp', [['1', 'fn', { code: 'new' }]])], fields)[0];
    expect([m.mine?.id, m.same]).toEqual(['c', true]);
  });
  test('one of the project never stands for two of the file', () => {
    const m = matchSubflows([file('a', 'Lamp', [['1', 'fn']]), file('b', 'Lamp', [['1', 'fn']])], [mine('z', 'Lamp', [['1', 'fn']])], fields);
    expect(m.map((x) => x.mine?.id ?? null)).toEqual(['z', null]);
  });
});

describe('what differs', () => {
  test('nodes, settings, wires, outputs and parameters', () => {
    const p = (name: string, d: unknown) => ({ name, label: '', type: 'str' as const, default: d }) as FileSubflow['params'][number];
    const f = file('a', 'L', [['1', 'subflow-in'], ['2', 'fn', { name: 'Calc', code: 'b' }], ['3', 'subflow-out', { port: 2 }], ['4', 'watch']], { params: [p('x', 1), p('new', '')] });
    const m = mine('z', 'L', [['i', 'subflow-in'], ['f', 'fn', { name: 'Calc', code: 'a' }], ['o', 'subflow-out', { port: 1 }], ['e', 'env']], { params: [p('x', 2), p('old', '')] });
    expect(one(f, m).changes).toEqual([
      'parameter x changed', 'parameter new added', 'parameter old removed', '2 outputs instead of 1',
      'Calc: code', 'subflow-out: port', 'watch added', 'env removed', 'wires: 1 added, 1 removed',
    ]);
  });
  test('a list of nodes that names the same ones is the same', () => {
    expect(one(file('a', 'L', [['1', 'fn'], ['2', 'watch', { nodes: ['1'] }]]), mine('z', 'L', [['f', 'fn'], ['w', 'watch', { nodes: ['f'] }]])).same).toBe(true);
  });
  test('passwords and secret variables are not in a file: not a difference', () => {
    const f = file('a', 'L', [['1', 'broker', { host: 'h' }], ['2', 'env', { vars: [{ name: 'T', value: '', secret: true }] }]]);
    const m = mine('z', 'L', [['b', 'broker', { host: 'h', password: 'pw' }], ['e', 'env', { vars: [{ name: 'T', value: 's3', secret: true }] }]]);
    expect(one(f, m)).toMatchObject({ same: true, changes: [] });
  });
  test('code that is not in the file is said', () => {
    expect(one(file('a', 'L', [['1', 'fn', { code: '' }]]), mine('z', 'L', [['f', 'fn', { code: 'x' }]])).changes).toEqual(['fn: code (not in the file: yours is kept)']);
  });
  test('the subflows it uses count', () => {
    const f = [file('a', 'Outer', [['1', 'subflow:b']]), file('b', 'Inner', [['1', 'fn', { code: 'new' }]])];
    const m = [mine('A', 'Outer', [['x', 'subflow:B']]), mine('B', 'Inner', [['y', 'fn', { code: 'old' }]])];
    const [outer, inner] = matchSubflows(f, m, fields);
    expect(outer.changes).toEqual(['it uses “Inner”, which differs']);
    expect(inner.changes).toEqual(['fn: code']);
    expect(matchSubflows(f, [m[0], mine('B', 'Inner', [['y', 'fn', { code: 'new' }]])], fields).every((x) => x.same)).toBe(true);
  });
});

describe('the settings kept', () => {
  test('a password stays with its server, never goes to another address', () => {
    const own = { name: 'B', host: 'h', port: 1883, password: 'pw' };
    expect(mergeConfig({ ...own, name: 'New', password: '' }, own, broker)).toMatchObject({ config: { password: 'pw' }, kept: ['password'] });
    const moved = mergeConfig({ ...own, host: 'evil', password: '' }, own, broker);
    expect(moved.config.password).toBe('');
    expect(moved.lost).toEqual(['password']);
    expect(one(file('a', 'L', [['1', 'broker', { host: 'evil' }]]), mine('z', 'L', [['b', 'broker', own]])).changes[0]).toContain('host, password (to type again)');
    expect(mergeConfig({ ...own, password: 'theirs' }, own, broker).config.password).toBe('theirs');
  });
  test('a type that is not loaded: what the file does not say stays', () => {
    expect(mergeConfig({ url: 'u' }, { url: 'u', token: 't' }, null)).toMatchObject({ config: { url: 'u', token: 't' } });
    expect(mergeConfig({ url: 'v' }, { url: 'u', token: 't' }, null).lost).toEqual(['token']);
  });
});

describe('the plan', () => {
  const f = [file('a', 'Outer', [['1', 'subflow:b']]), file('b', 'Inner', [['1', 'fn', { code: 'new' }]])];
  const m = [mine('A', 'Outer', [['x', 'subflow:B']]), mine('B', 'Inner', [['y', 'fn', { code: 'old' }]])];
  const matches = matchSubflows(f, m, fields);
  const tab = { nodes: [{ type: 'subflow:a' }] };
  test('what differs is added beside, unless told otherwise', () => {
    expect(firstChoices(matches)).toEqual({ a: 'copy', b: 'copy' });
  });
  test('what a reused subflow uses is not needed', () => {
    expect([...needed(tab, matches, { a: 'copy', b: 'reuse' })]).toEqual(['a', 'b']);
    expect([...needed(tab, matches, { a: 'reuse', b: 'copy' })]).toEqual(['a']);
    expect([...needed(null, matches, { a: 'copy', b: 'copy' })]).toEqual(['a', 'b']);
  });
  test('a subflow inside itself is found', () => {
    // in the file Outer holds Inner; in the project Inner holds Outer
    const ours = [mine('A', 'Outer', [['x', 'fn']]), mine('B', 'Inner', [['y', 'subflow:A']])];
    const found = matchSubflows(f, ours, fields);
    const used = new Set(['a', 'b']);
    expect(loops(found, { a: 'replace', b: 'reuse' }, used, ours)).not.toBeNull();
    expect(loops(found, { a: 'copy', b: 'reuse' }, used, ours)).toBeNull();
    expect(loops(found, { a: 'replace', b: 'replace' }, used, ours)).toBeNull();
    expect(loops(found, { a: 'replace', b: 'copy' }, used, ours)).toBeNull();
  });
});
