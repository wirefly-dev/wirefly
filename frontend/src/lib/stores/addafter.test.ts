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

type Edge = { source: string; output: number; target: string };
const lastTab = () => (sent.at(-1) as { tabs: { nodes: { id: string; type: string }[]; edges: Edge[] }[] }).tabs[0];

describe('add a node after another (phone)', () => {
  beforeAll(() => import('./flows.svelte'), 30_000); // the first import of the store (and its catalog) is slow
  beforeEach(() => localStorage.clear());

  test('the new node is wired from the first output, selected, and deployed', async () => {
    const flows = await fresh();
    const id = flows.addAfter('inj', 'change')!;
    expect(id).toBeTruthy();
    expect(flows.selectedId).toBe(id);
    expect(flows.dirty).toBe(true);
    await flows.deploy();
    const tab = lastTab();
    expect(tab.nodes.find((n) => n.id === id)?.type).toBe('change');
    expect(tab.edges).toContainEqual({ source: 'inj', output: 0, target: id });
  });

  test('it goes to the right, below a node already there', async () => {
    const flows = await fresh();
    const id = flows.addAfter('inj', 'change')!;
    const n = flows.findNode(id)!;
    expect(n.position.x).toBe(240);
    expect(n.position.y).toBe(60); // 'taken' is at y 0, about 48 high
  });

  test('one undo removes the node and its wire', async () => {
    const flows = await fresh();
    const before = flows.active.edges.length;
    const id = flows.addAfter('inj', 'change')!;
    expect(flows.active.edges.length).toBe(before + 1);
    flows.undo();
    expect(flows.findNode(id)).toBeUndefined();
    expect(flows.active.edges.length).toBe(before);
  });

  test('an unknown source node adds nothing', async () => {
    const flows = await fresh();
    const count = flows.active.nodes.length;
    expect(flows.addAfter('nope', 'change')).toBeNull();
    expect(flows.active.nodes.length).toBe(count);
  });
});
