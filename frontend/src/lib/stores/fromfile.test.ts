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
});
