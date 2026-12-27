import { describe, expect, it } from 'vitest';
import { flowDiff, graphDiffs, isEmpty } from './flowdiff';
import type { ApiNode, ApiTab } from '../types';

const node = (id: string, config: Record<string, unknown> = {}, extra: Partial<ApiNode> = {}): ApiNode => ({
  id,
  type: 'debug',
  x: 0,
  y: 0,
  config,
  ...extra,
});
const tab = (id: string, label: string, nodes: ApiNode[], edges: ApiTab['edges'] = []): ApiTab => ({ id, label, nodes, edges });

describe('flowDiff', () => {
  it('sees nothing when only positions differ', () => {
    const a = { tabs: [tab('t', 'T', [node('a', { name: 'A' })])] };
    const b = { tabs: [tab('t', 'T', [node('a', { name: 'A' }, { x: 300, y: 40 })])] };
    expect(isEmpty(flowDiff(a, b))).toBe(true);
  });

  it('lists removed, changed then added nodes, naming what changed', () => {
    const a = {
      tabs: [tab('t', 'Home', [node('a', { name: 'Lamp', topic: 'x' }), node('b'), node('c', {}, { type: 'inject' })])],
    };
    const b = {
      tabs: [
        tab('t', 'Home', [node('a', { name: 'Lamp', topic: 'y' }, { disabled: true }), node('c', {}, { type: 'inject' }), node('d', { name: 'New' })], [
          { source: 'c', output: 0, target: 'a' },
        ]),
      ],
    };
    const d = flowDiff(a, b);
    expect(d.nodes.map((n) => [n.kind, n.name, n.what])).toEqual([
      ['removed', 'debug', []],
      ['changed', 'inject', ['wires']],
      ['changed', 'Lamp', ['topic', 'disabled']],
      ['added', 'New', []],
    ]);
  });

  it('sees a cut wire, a node moved to another tab, and tabs added, removed, renamed', () => {
    const wire = { source: 'a', output: 0, target: 'b' };
    const a = { tabs: [tab('t1', 'One', [node('a'), node('b')], [wire]), tab('t2', 'Two', [])], subflows: [tab('s', 'Sub', [node('c')])] };
    const b = {
      tabs: [tab('t1', 'Uno', [node('a')], [{ ...wire, disabled: true }]), tab('t3', 'Three', [node('b')])],
      subflows: [tab('s', 'Sub', [node('c')])],
    };
    const d = flowDiff(a, b);
    expect(d.tabsAdded).toEqual(['Three']);
    expect(d.tabsRemoved).toEqual(['Two']);
    expect(d.tabsRenamed).toEqual([{ from: 'One', to: 'Uno' }]);
    expect(d.nodes.map((n) => [n.id, n.what])).toEqual([
      ['b', ['tab']],
      ['a', ['wires']],
    ]);
  });
});

describe('graphDiffs', () => {
  const wire = (source: string, target: string, more = {}) => ({ source, output: 0, target, ...more });
  const states = (list: { state: string }[], id: (x: never) => string) => Object.fromEntries(list.map((x) => [id(x as never), x.state]));
  const nodeStates = (g: ReturnType<typeof graphDiffs>[number]) => states(g.nodes, (n: { node: ApiNode }) => n.node.id);
  const wireStates = (g: ReturnType<typeof graphDiffs>[number]) => states(g.edges, (e: { edge: { source: string; target: string } }) => `${e.edge.source}>${e.edge.target}`);

  it('puts both versions of a tab in one picture', () => {
    const a = { tabs: [tab('t', 'Home', [node('a', { x: 1 }), node('b'), node('c')], [wire('a', 'b'), wire('b', 'c'), wire('a', 'c')])] };
    const b = { tabs: [tab('t', 'Home', [node('a', { x: 2 }), node('c'), node('d')], [wire('a', 'c', { disabled: true }), wire('a', 'd')])] };
    const [g] = graphDiffs(a, b);
    expect(nodeStates(g)).toEqual({ a: 'changed', b: 'removed', c: 'same', d: 'added' });
    expect(wireStates(g)).toEqual({ 'a>b': 'removed', 'b>c': 'removed', 'a>c': 'changed', 'a>d': 'added' });
    expect(g.nodes[0]).toMatchObject({ what: ['x'], before: { config: { x: 1 } } });
    expect(g).toMatchObject({ state: 'changed', count: 7, notes: [] });
  });

  it('leaves out what is the same, and says what is neither a node nor a wire', () => {
    const one = tab('t', 'Home', [node('a')]);
    expect(graphDiffs({ tabs: [one] }, { tabs: [one] })).toEqual([]);
    const sub = { ...tab('s', 'Lamp', [node('b')]), description: '', icon: 'boxes', params: [] };
    const now = { ...sub, label: 'Light', description: 'x', nodes: [node('b', {}, { x: 999 })], groups: [{ id: 'g', label: 'G', color: '', nodes: ['b'] }] };
    const [g] = graphDiffs({ tabs: [one], subflows: [sub] }, { tabs: [one], subflows: [now] });
    expect(g).toMatchObject({ subflow: true, count: 0, notes: ['renamed from “Lamp”', 'description changed', 'groups changed', '1 node moved'] });
  });

  it('shows added and removed tabs, and a node moved between two', () => {
    const got = graphDiffs({ tabs: [tab('x', 'X', [node('a')]), tab('old', 'Old', [])] }, { tabs: [tab('x', 'X', []), tab('y', 'Y', [node('a')])] });
    expect(got.map((g) => [g.id, g.state, nodeStates(g)])).toEqual([
      ['x', 'changed', { a: 'removed' }],
      ['y', 'added', { a: 'added' }],
      ['old', 'removed', {}],
    ]);
  });
});
