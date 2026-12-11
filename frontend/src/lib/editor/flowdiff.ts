import type { ApiEdge, ApiNode, ApiTab } from '../types';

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
