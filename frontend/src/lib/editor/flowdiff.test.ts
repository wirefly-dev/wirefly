import { describe, expect, it } from 'vitest';
import { flowDiff, isEmpty } from './flowdiff';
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
