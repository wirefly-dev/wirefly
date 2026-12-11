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

  const moveTo = (flows: Awaited<ReturnType<typeof fresh>>, id: string, x: number, y: number) =>
    (flows.active.nodes = flows.active.nodes.map((n) => (n.id === id ? { ...n, position: { x, y } } : n)));

  test('a node dropped inside a frame joins it, dragged out it leaves, one undo step with the move', async () => {
    const flows = await fresh();
    let before = flows.begin();
    moveTo(flows, 'inj', 610, 10);
    expect(flows.regroup(['inj'])).toBe(true);
    expect(flows.commit(before)).toBe(true);
    expect(flows.active.groups[0].nodes).toEqual(['dbg', 'gone', 'inj']);
    before = flows.begin();
    moveTo(flows, 'inj', 0, 400);
    expect(flows.regroup(['inj'])).toBe(true);
    flows.commit(before);
    expect(flows.active.groups[0].nodes).not.toContain('inj');
    flows.undo();
    expect(flows.active.groups[0].nodes).toContain('inj');
    expect(flows.findNode('inj')?.position).toEqual({ x: 610, y: 10 });
  });

  test('a whole group moved together stays a group; a move elsewhere changes nothing', async () => {
    const flows = await fresh();
    moveTo(flows, 'dbg', 900, 900);
    expect(flows.regroup(['dbg'])).toBe(false);
    moveTo(flows, 'inj', -500, -500);
    expect(flows.regroup(['inj'])).toBe(false);
    expect(flows.active.groups.map((g) => g.nodes)).toEqual([['dbg', 'gone']]);
  });

  test('copied nodes are pasted with their group, cut down to them, under new ids', async () => {
    const flows = await fresh();
    select(flows, ['dbg', 'inj']);
    const data = flows.copySelection()!;
    expect(data.groups).toEqual([{ id: 'g0', label: 'Old', color: '#3f93cf', nodes: ['dbg'] }]);
    flows.paste(data);
    const pastedDbg = flows.active.nodes.find((n) => n.selected && n.data.type === 'debug')!;
    const copy = flows.active.groups.find((g) => g.id !== 'g0')!;
    expect(copy).toMatchObject({ label: 'Old', color: '#3f93cf', nodes: [pastedDbg.id] });
  });

  test('a pasted group with a bad colour gets the default', async () => {
    const flows = await fresh();
    flows.paste({ wirefly: 1, nodes: [{ id: 'x', type: 'debug', x: 0, y: 0, config: {} }], edges: [], groups: [{ id: 'g', label: 'L', color: 'red;', nodes: ['x', 'nope'] }] });
    expect(flows.active.groups.at(-1)).toMatchObject({ label: 'L', color: '' });
    expect(flows.active.groups.at(-1)!.nodes).toHaveLength(1);
  });
});
