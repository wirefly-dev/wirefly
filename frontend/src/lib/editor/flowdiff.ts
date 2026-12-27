import type { ApiEdge, ApiGroup, ApiNode, ApiSubflow, ApiTab } from '../types';

/** Flows as the API carries them: what the editor has, or a kept deploy. */
export interface Flows {
  tabs: ApiTab[];
  subflows?: ApiTab[];
}

export interface NodeChange {
  kind: 'added' | 'removed' | 'changed';
  id: string;
  type: string;
  /** the node's name, or its type */
  name: string;
  /** the tab (or subflow) it is in: in `to` when it is there, else in `from` */
  tab: string;
  /** for a change: what differs (setting names, "on/off", "wires") */
  what: string[];
}

export interface FlowDiff {
  tabsAdded: string[];
  tabsRemoved: string[];
  tabsRenamed: { from: string; to: string }[];
  nodes: NodeChange[];
}

interface Where {
  node: ApiNode;
  tab: string;
  tabId: string;
  wires: string[];
}

function index(f: Flows): Map<string, Where> {
  const out = new Map<string, Where>();
  for (const tab of [...f.tabs, ...(f.subflows ?? [])]) {
    const wires = new Map<string, string[]>();
    for (const e of tab.edges as ApiEdge[]) {
      const key = `${e.output}>${e.target}${e.service ? `@${e.service}` : ''}${e.disabled ? ' off' : ''}`;
      wires.set(e.source, [...(wires.get(e.source) ?? []), key]);
    }
    for (const node of tab.nodes) out.set(node.id, { node, tab: tab.label, tabId: tab.id, wires: (wires.get(node.id) ?? []).sort() });
  }
  return out;
}

const nameOf = (n: ApiNode) => (typeof n.config.name === 'string' && n.config.name.trim()) || n.type;
const same = (a: unknown, b: unknown) => JSON.stringify(a ?? null) === JSON.stringify(b ?? null);

/**
 * What going from `from` to `to` changes: tabs, then nodes added, removed and changed. A node only moved
 * on the canvas is not a change; a change names what differs.
 */
export function flowDiff(from: Flows, to: Flows): FlowDiff {
  const before = index(from);
  const after = index(to);
  const nodes: NodeChange[] = [];
  for (const [id, b] of after) {
    const a = before.get(id);
    if (!a) {
      nodes.push({ kind: 'added', id, type: b.node.type, name: nameOf(b.node), tab: b.tab, what: [] });
      continue;
    }
    const what: string[] = [];
    if (a.node.type !== b.node.type) what.push('type');
    const keys = new Set([...Object.keys(a.node.config), ...Object.keys(b.node.config)]);
    for (const k of [...keys].sort()) if (!same(a.node.config[k], b.node.config[k])) what.push(k);
    if (!!a.node.disabled !== !!b.node.disabled) what.push(b.node.disabled ? 'disabled' : 'enabled');
    if (!same(a.wires, b.wires)) what.push('wires');
    if (a.tabId !== b.tabId) what.push('tab'); // a renamed tab is not a move
    if (what.length) nodes.push({ kind: 'changed', id, type: b.node.type, name: nameOf(b.node), tab: b.tab, what });
  }
  for (const [id, a] of before) {
    if (!after.has(id)) nodes.push({ kind: 'removed', id, type: a.node.type, name: nameOf(a.node), tab: a.tab, what: [] });
  }
  const order = { removed: 0, changed: 1, added: 2 };
  nodes.sort((x, y) => order[x.kind] - order[y.kind] || x.tab.localeCompare(y.tab) || x.name.localeCompare(y.name));

  const tabsOf = (f: Flows) => new Map([...f.tabs, ...(f.subflows ?? [])].map((t) => [t.id, t.label]));
  const ta = tabsOf(from);
  const tb = tabsOf(to);
  return {
    tabsAdded: [...tb].filter(([id]) => !ta.has(id)).map(([, l]) => l),
    tabsRemoved: [...ta].filter(([id]) => !tb.has(id)).map(([, l]) => l),
    tabsRenamed: [...tb].filter(([id, l]) => ta.has(id) && ta.get(id) !== l).map(([id, l]) => ({ from: ta.get(id)!, to: l })),
    nodes,
  };
}

/** True when nothing differs. */
export const isEmpty = (d: FlowDiff) => !d.tabsAdded.length && !d.tabsRemoved.length && !d.tabsRenamed.length && !d.nodes.length;

export type State = 'added' | 'removed' | 'changed' | 'same';

/** A tab or subflow with both versions in one: what was removed is still in it, marked. */
export interface GraphDiff {
  id: string;
  label: string;
  subflow: boolean;
  state: State;
  /** `node`: the new version, or the old one when removed. `before`: the old one, when it changed. */
  nodes: { node: ApiNode; state: State; what: string[]; before?: ApiNode }[];
  edges: { edge: ApiEdge; state: State }[];
  groups: ApiGroup[];
  /** what changed besides nodes and wires */
  notes: string[];
  /** nodes and wires added, removed or changed */
  count: number;
}

const wireKey = (e: ApiEdge) => JSON.stringify([e.source, e.output, e.target, e.service ?? '']);
const groupsKey = (t?: ApiTab) => JSON.stringify((t?.groups ?? []).map((g) => [g.label, g.color, [...g.nodes].sort()]));

/** The tabs, then the subflows, that differ, to draw them. */
export function graphDiffs(from: Flows, to: Flows): GraphDiff[] {
  const changes = new Map(flowDiff(from, to).nodes.map((c) => [c.id, c]));
  const all = (f: Flows) => new Map([...f.tabs.map((t) => [t, false] as const), ...(f.subflows ?? []).map((t) => [t, true] as const)].map(([t, sub]) => [t.id, { t, sub }]));
  const [a, b] = [all(from), all(to)];
  const out: GraphDiff[] = [];
  for (const id of new Set([...b.keys(), ...a.keys()])) {
    const old = a.get(id)?.t;
    const now = b.get(id)?.t;
    const { t, sub } = (b.get(id) ?? a.get(id))!;
    const was = new Map(old?.nodes.map((n) => [n.id, n]));
    const kept = new Set(now?.nodes.map((n) => n.id));
    const nodes: GraphDiff['nodes'] = (now?.nodes ?? []).map((node) => {
      const before = was.get(node.id);
      if (!before) return { node, state: 'added', what: [] };
      const c = changes.get(node.id);
      const what = (c?.what ?? []).filter((w) => w !== 'wires'); // the wires show it themselves
      return what.length ? { node, state: 'changed', what, before } : { node, state: 'same', what };
    });
    for (const node of old?.nodes ?? []) if (!kept.has(node.id)) nodes.push({ node, state: 'removed', what: [] });

    const wires = new Map(old?.edges.map((e) => [wireKey(e), e]));
    const edges: GraphDiff['edges'] = (now?.edges ?? []).map((edge) => {
      const before = wires.get(wireKey(edge));
      wires.delete(wireKey(edge));
      return { edge, state: !before ? 'added' : !!before.disabled !== !!edge.disabled ? 'changed' : 'same' };
    });
    for (const edge of wires.values()) edges.push({ edge, state: 'removed' });

    const notes: string[] = [];
    if (old && now) {
      if (old.label !== now.label) notes.push(`renamed from “${old.label}”`);
      if (!!old.disabled !== !!now.disabled) notes.push(now.disabled ? 'disabled' : 'enabled');
      const [x, y] = [old, now] as Partial<ApiSubflow>[];
      if (!same(x.params, y.params)) notes.push('parameters changed');
      if ((x.description ?? '') !== (y.description ?? '')) notes.push('description changed');
      if ((x.icon ?? '') !== (y.icon ?? '')) notes.push('icon changed');
      if (groupsKey(old) !== groupsKey(now)) notes.push('groups changed');
      const moved = now.nodes.filter((n) => was.has(n.id) && (was.get(n.id)!.x !== n.x || was.get(n.id)!.y !== n.y)).length;
      if (moved) notes.push(`${moved} node${moved > 1 ? 's' : ''} moved`);
    }
    const state: State = !old ? 'added' : !now ? 'removed' : 'changed';
    const count = nodes.filter((n) => n.state !== 'same').length + edges.filter((e) => e.state !== 'same').length;
    if (count || notes.length || state !== 'changed') out.push({ id, label: t.label, subflow: sub, state, nodes, edges, groups: t.groups ?? [], notes, count });
  }
  return out;
}
