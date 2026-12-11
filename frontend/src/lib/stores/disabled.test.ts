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
        { id: 'dbg', type: 'debug', x: 200, y: 0, config: {}, disabled: true },
      ],
      edges: [{ source: 'inj', output: 0, target: 'dbg' }],
    },
    { id: 'f2', label: 'Off', disabled: true, nodes: [], edges: [] },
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

type Tab = { id: string; disabled?: boolean; nodes: { id: string; disabled?: boolean }[] };
const lastTabs = () => (sent.at(-1) as { tabs: Tab[] }).tabs;
const nodeFlags = (tab: Tab) => Object.fromEntries(tab.nodes.map((n) => [n.id, n.disabled ?? false]));

describe('disabled nodes and flows', () => {
  beforeAll(() => import('./flows.svelte'), 30_000); // the first import of the store (and its catalog) is slow
  beforeEach(() => localStorage.clear());

  test('the flags come from the API and go back to it unchanged', async () => {
    const flows = await fresh();
    expect(flows.findNode('dbg')?.data.disabled).toBe(true);
    expect(flows.tabs.map((t) => t.disabled)).toEqual([false, true]);
    await flows.deploy();
    const [on, off] = lastTabs();
    expect(nodeFlags(on)).toEqual({ inj: false, dbg: true });
    expect(on.disabled).toBeUndefined(); // only said when true
    expect(off.disabled).toBe(true);
  });

  test('disabling and enabling nodes marks them changed and is one undo step', async () => {
    const flows = await fresh();
    expect(flows.setDisabled(['inj', 'dbg'], true)).toBe(1); // dbg already is
    expect(flows.changed.has('inj')).toBe(true);
    expect(flows.dirty).toBe(true);
    await flows.deploy();
    expect(nodeFlags(lastTabs()[0])).toEqual({ inj: true, dbg: true });
    flows.undo();
    expect(flows.findNode('inj')?.data.disabled).toBeUndefined();
    expect(flows.setDisabled(['dbg'], false)).toBe(1);
    expect('disabled' in (flows.findNode('dbg')?.data ?? {})).toBe(false); // no `disabled: false` left behind
  });

  test("a subflow's ports cannot be disabled", async () => {
    const flows = await fresh();
    flows.openSubflow('sf');
    flows.activeId = 'sf';
    expect(flows.setDisabled(['in1'], true)).toBe(0);
  });

  test('a flow tab is disabled and enabled at the next deploy', async () => {
    const flows = await fresh();
    expect(flows.setTabDisabled('f1', true)).toBe(true);
    expect(flows.setTabDisabled('f1', true)).toBe(false); // already
    expect(flows.dirty).toBe(true);
    await flows.deploy();
    expect(lastTabs().map((t) => t.disabled ?? false)).toEqual([true, true]);
  });

  test('a copied disabled node is pasted disabled', async () => {
    const flows = await fresh();
    flows.active.nodes = flows.active.nodes.map((n) => ({ ...n, selected: n.id === 'dbg' }));
    const data = flows.copySelection()!;
    expect(data.nodes[0].disabled).toBe(true);
    flows.paste(data);
    const pasted = flows.active.nodes.find((n) => n.selected && n.id !== 'dbg');
    expect(pasted?.data.disabled).toBe(true);
  });
});

describe('cut wires', () => {
  beforeAll(() => import('./flows.svelte'), 30_000);
  beforeEach(() => localStorage.clear());

  type Wire = { source: string; target: string; disabled?: boolean };
  const lastWires = () => (sent.at(-1) as { tabs: { edges: Wire[] }[] }).tabs[0].edges;

  test('a wire is cut and mended, each one undo step, and sent as such', async () => {
    const flows = await fresh();
    const id = flows.active.edges[0].id;
    expect(flows.setEdgesDisabled([id], true)).toBe(1);
    expect(flows.setEdgesDisabled([id], true)).toBe(0); // already
    expect(flows.dirty).toBe(true);
    await flows.deploy();
    expect(lastWires()).toEqual([{ source: 'inj', output: 0, target: 'dbg', disabled: true }]);
    flows.undo();
    expect(flows.active.edges[0].data?.disabled).toBeFalsy();
    expect(flows.setEdgesDisabled([id], true)).toBe(1);
    expect(flows.setEdgesDisabled([id], false)).toBe(1);
    expect('disabled' in (flows.active.edges[0].data ?? {})).toBe(false);
    await flows.deploy();
    expect(lastWires()[0].disabled).toBeUndefined(); // only said when true
  });

  test('a cut wire comes back cut from the API', async () => {
    const { edgeFromApi, edgeToApi } = await import('../types');
    const e = edgeFromApi({ source: 'a', output: 1, target: 'b', disabled: true });
    expect(e.data?.disabled).toBe(true);
    expect(edgeToApi(e)).toEqual({ source: 'a', output: 1, target: 'b', disabled: true });
  });
});
