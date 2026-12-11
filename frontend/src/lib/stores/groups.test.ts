// @vitest-environment jsdom
import { beforeAll, beforeEach, describe, expect, test, vi } from 'vitest';

// ui.svelte (imported by the store) reads the system theme, which jsdom does not have
window.matchMedia = ((q: string) => ({ matches: false, media: q })) as unknown as typeof window.matchMedia;

const sent: unknown[] = [];
const served = {
  rev: 1,
  tabs: [
    {
      id: 'f1',
      label: 'On',
      nodes: [
        { id: 'inj', type: 'inject', x: 0, y: 0, config: {} },
        { id: 'dbg', type: 'debug', x: 600, y: 0, config: {} },
        { id: 'taken', type: 'debug', x: 240, y: 0, config: {} },
      ],
      edges: [{ source: 'inj', output: 0, target: 'dbg' }],
      groups: [{ id: 'g0', label: 'Old', color: '#3f93cf', nodes: ['dbg', 'gone'] }],
    },
  ],
  subflows: [
    {
      id: 'sf',
      label: 'Sub',
      description: '',
      icon: 'boxes',
      params: [],
      nodes: [{ id: 'in1', type: 'subflow-in', x: 0, y: 0, config: {} }],
      edges: [],
    },
  ],
};

vi.mock('../api', () => ({
  ApiError: class extends Error {},
  api: {
    get: vi.fn(async () => structuredClone(served)),
    put: vi.fn(async (_url: string, body: unknown) => {
      sent.push(body);
      return { rev: 2, started: 0, stopped: 0, errors: {}, field_errors: {} };
    }),
    post: vi.fn(async () => ({})),
  },
}));

async function fresh() {
  vi.resetModules();
  sent.length = 0;
  const { flows } = await import('./flows.svelte');
  await flows.load();
  return flows;
}

type Group = { id: string; label: string; color: string; nodes: string[] };
const lastGroups = () => (sent.at(-1) as { tabs: { groups?: Group[] }[] }).tabs[0].groups;
const select = (flows: Awaited<ReturnType<typeof fresh>>, ids: string[]) =>
  (flows.active.nodes = flows.active.nodes.map((n) => ({ ...n, selected: ids.includes(n.id) })));

describe('groups', () => {
  beforeAll(() => import('./flows.svelte'), 30_000);
  beforeEach(() => localStorage.clear());

  test('groups come from the API and go back without the nodes that are gone', async () => {
    const flows = await fresh();
    expect(flows.active.groups.map((g) => g.id)).toEqual(['g0']);
    await flows.deploy();
    expect(lastGroups()).toEqual([{ id: 'g0', label: 'Old', color: '#3f93cf', nodes: ['dbg'] }]);
  });

  test('the selected nodes are framed, renamed, recoloured, each an undo step', async () => {
    const flows = await fresh();
    select(flows, ['inj', 'taken']);
    const id = flows.groupSelection('Mine')!;
    expect(flows.dirty).toBe(true);
    flows.editGroup(id, { label: 'Kitchen', color: '#e5604f' });
    expect(flows.active.groups.find((g) => g.id === id)).toMatchObject({ label: 'Kitchen', color: '#e5604f', nodes: ['inj', 'taken'] });
    flows.undo();
    expect(flows.active.groups.find((g) => g.id === id)?.label).toBe('Mine');
    flows.undo();
    expect(flows.active.groups.some((g) => g.id === id)).toBe(false);
  });

  test('nothing selected, no group', async () => {
    const flows = await fresh();
    select(flows, []);
    expect(flows.groupSelection()).toBeNull();
  });

  test('moving a group moves its nodes; the gesture is one undo step', async () => {
    const flows = await fresh();
    const before = flows.begin();
    flows.moveGroup('g0', 10, 5);
    flows.moveGroup('g0', 10, 5);
    expect(flows.findNode('dbg')?.position).toEqual({ x: 620, y: 10 });
    expect(flows.findNode('inj')?.position).toEqual({ x: 0, y: 0 });
    expect(flows.commit(before)).toBe(true);
    flows.undo();
    expect(flows.findNode('dbg')?.position).toEqual({ x: 600, y: 0 });
  });

  test('ungrouping and leaving a group keep the nodes', async () => {
    const flows = await fresh();
    expect(flows.removeFromGroups(['dbg'])).toBe(1);
    expect(flows.active.groups).toEqual([]); // left empty: gone
    flows.undo();
    flows.ungroup('g0');
    expect(flows.active.groups).toEqual([]);
    expect(flows.findNode('dbg')).toBeTruthy();
    await flows.deploy();
    expect(lastGroups()).toBeUndefined();
  });

  test('selecting a group selects its nodes only', async () => {
    const flows = await fresh();
    select(flows, ['inj']);
    flows.selectGroup('g0');
    expect(flows.active.nodes.filter((n) => n.selected).map((n) => n.id)).toEqual(['dbg']);
  });
});
