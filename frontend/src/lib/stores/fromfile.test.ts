// @vitest-environment jsdom
import { beforeAll, describe, expect, test, vi } from 'vitest';

window.matchMedia = ((q: string) => ({ matches: false, media: q })) as unknown as typeof window.matchMedia;

// the project already has a subflow "sf": an imported one with the same id must not replace it
const served = {
  rev: 1,
  tabs: [{ id: 'f1', label: 'Mine', nodes: [], edges: [] }],
  subflows: [{ id: 'sf', label: 'Mine too', description: '', icon: 'boxes', params: [], nodes: [], edges: [] }],
};

vi.mock('../api', () => ({
  ApiError: class extends Error {},
  api: { get: vi.fn(async () => structuredClone(served)), put: vi.fn(), post: vi.fn(async () => ({})) },
}));

const graph = (nodes: { id: string; type: string }[]) => ({
  wirefly: 1 as const,
  nodes: nodes.map((n, i) => ({ ...n, x: i * 200, y: 0, config: {} })),
  edges: nodes.slice(1).map((n, i) => ({ source: nodes[i].id, output: 0, target: n.id })),
});
const sub = (id: string, inner: { id: string; type: string }[]) => ({
  id,
  label: `Sub ${id}`,
  description: 'from a file',
  icon: 'boxes',
  params: [{ name: 'room', label: '', type: 'str' as const, default: 'hall' }],
  graph: graph([{ id: `${id}-in`, type: 'subflow-in' }, ...inner, { id: `${id}-out`, type: 'subflow-out' }]),
});

describe('a flow file with subflows', () => {
  beforeAll(() => import('./flows.svelte'), 30_000);

  test('its subflows come as new ones, and every instance follows them', async () => {
    const { flows } = await import('./flows.svelte');
    await flows.load();
    const tab = graph([
      { id: 'go', type: 'inject' },
      { id: 'use', type: 'subflow:sf' },
    ]);
    const id = flows.addFromFile('Imported', tab, [sub('sf', [{ id: 'deep', type: 'subflow:inner' }]), sub('inner', [])]);

    const [mine, outer, inner] = flows.subflows;
    expect(mine.label).toBe('Mine too'); // untouched
    expect(flows.subflows).toHaveLength(3);
    expect(new Set([outer.id, inner.id, mine.id]).size).toBe(3);
    expect(outer.params).toEqual([{ name: 'room', label: '', type: 'str', default: 'hall' }]);
    expect(outer.nodes.map((n) => n.data.type)).toEqual(['subflow-in', `subflow:${inner.id}`, 'subflow-out']);
    expect(outer.edges).toHaveLength(2);

    const added = flows.tabs.find((t) => t.id === id)!;
    expect(added.label).toBe('Imported');
    expect(added.nodes.map((n) => n.data.type)).toEqual(['inject', `subflow:${outer.id}`]);
    expect(flows.toApi().subflows).toHaveLength(3);

    // a file holding only a subflow: added, and opened
    const only = flows.addFromFile('Sub alone', null, [sub('alone', [])]);
    expect(flows.activeId).toBe(only);
    expect(flows.subflow(only)?.label).toBe('Sub alone');
  });

  test('one the project has: used again, or replaced where it is used', async () => {
    const { flows } = await import('./flows.svelte');
    const { nodeTypeMap } = await import('../catalog.svelte');
    const properties = { name: { default: '' }, host: { default: '' }, port: { default: 1883 }, password: { default: '', format: 'password' } };
    nodeTypeMap.broker = { type: 'broker', label: 'Broker', category: 'common', inputs: 1, outputs: 1, description: '', config: { properties } } as never;
    const lamp = (id: string, name: string, room: string) => {
      const f = sub(id, [{ id: 'b', type: 'broker' }]);
      f.label = 'Lamp';
      f.graph.nodes[1].config = { host: 'h', name } as never; // as exported: no default, no password
      f.params[0].default = room;
      const groups = [{ id: 'g', label: room, color: '', nodes: ['b'] }];
      return { ...f, graph: { ...f.graph, groups } };
    };
    const tab = graph([{ id: 'use', type: 'subflow:x' }]);
    const first = flows.addFromFile('One', tab, [lamp('x', 'B', 'hall')]);
    const sf = flows.subflows.find((s) => s.label === 'Lamp')!;
    sf.nodes[1].data.config = { host: 'h', name: 'B', password: 'pw' };
    const ids = sf.nodes.map((n) => n.id);
    const many = flows.subflows.length;

    // the same file again: nothing new but the tab
    expect(flows.matchSubflows([lamp('x', 'B', 'hall')])[0]).toMatchObject({ same: true, mine: { id: sf.id } });
    const second = flows.addFromFile('Two', tab, [lamp('x', 'B', 'hall')], { x: 'reuse' });
    expect(flows.subflows).toHaveLength(many);
    expect(flows.tabs.find((t) => t.id === second)!.nodes[0].data.type).toBe(`subflow:${sf.id}`);

    // another version, in its place
    flows.changed.clear();
    const id = flows.addFromFile('Lamp', null, [lamp('x', 'Renamed', 'attic')], { x: 'replace' });
    expect([id, flows.activeId]).toEqual([sf.id, sf.id]);
    const now = flows.subflow(sf.id)!;
    expect(flows.subflows).toHaveLength(many);
    expect(now.nodes.map((n) => n.id)).toEqual(ids);
    expect(now.edges.map((e) => [e.source, e.target])).toEqual([[ids[0], ids[1]], [ids[1], ids[2]]]);
    expect(now.nodes[1].data.config).toEqual({ host: 'h', name: 'Renamed', port: 1883, password: 'pw' });
    expect(now.params[0].default).toBe('attic');
    expect(now.groups).toMatchObject([{ label: 'attic', nodes: [ids[1]] }]);
    const user = flows.tabs.find((t) => t.id === first)!.nodes[0];
    expect(user.data.type).toBe(`subflow:${sf.id}`);
    expect(flows.changed.has(user.id)).toBe(true);
    flows.undo();
    expect(flows.subflow(sf.id)!.nodes[1].data.config.name).toBe('B');

    // a subflow that would hold itself is refused before anything changes
    const outer = sub('y', [{ id: 'l', type: 'subflow:x' }]);
    outer.label = 'Lamp';
    const inner = lamp('x', 'B', 'hall');
    inner.label = 'Uses lamp';
    flows.addFromFile('U', null, [{ ...sub('u', [{ id: 'l', type: `subflow:${sf.id}` }]), label: 'Uses lamp' }]);
    const before = JSON.stringify(flows.toApi());
    expect(() => flows.addFromFile('Z', null, [outer, inner], { y: 'replace', x: 'reuse' })).toThrow('itself');
    expect(JSON.stringify(flows.toApi())).toBe(before);
  });
});
