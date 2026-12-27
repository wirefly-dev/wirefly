import { SvelteSet } from 'svelte/reactivity';
import { api } from '../api';
import {
  defaultConfig,
  findType,
  outputCount,
  typeOf,
  setLocalTypes,
  resolveIcon,
  type FieldError,
  type NodeType,
  type JsonSchemaProp,
} from '../catalog.svelte';
import { Boxes } from '@lucide/svelte';
import type { Component } from 'svelte';
import { dashboard } from './dashboard.svelte';
import { changedConfigIds, editorConfigErrors, mergeConfigErrors, withoutEntries } from './configerrors';
import { fieldtexts, fill } from '../editor/fieldtexts';
import { cleanTabLabel } from '../editor/tablabel';
import { loops, mapIds, matchSubflows, mergeConfig, needed, type Choice, type Match } from '../editor/reimport';
import { tabDeletion } from '../editor/tabdeletion';
import {
  edgeId,
  edgeFromApi,
  edgeToApi,
  isServiceEdge,
  type ApiEdge,
  type ApiGroup,
  type ApiParam,
  type ApiSubflow,
  type ApiTab,
  type BNEdge,
  type BNNode,
} from '../types';

export const SUBFLOW_IN = 'subflow-in';
export const SUBFLOW_OUT = 'subflow-out';
export const SUBFLOW_PREFIX = 'subflow:';
/** a config check starts once the typing has paused this long */
const CHECK_DELAY_MS = 400;

/** What a deploy reports (PUT /api/flows). */
export interface DeployReport {
  rev: number;
  started: number;
  stopped: number;
  errors: Record<string, string>;
  /** every config error, per deployed node id (see editorConfigErrors) */
  field_errors: Record<string, FieldError[]>;
}

export class FlowTab {
  id: string;
  kind: 'flow' | 'subflow' = 'flow';
  label = $state('');
  /** 'ai': made by an AI client through /mcp; '' the user's (Keep as my flow) */
  owner = $state<'' | 'ai'>('');
  /** a flow tab none of whose nodes start (not for subflows) */
  disabled = $state(false);
  nodes = $state.raw<BNNode[]>([]);
  edges = $state.raw<BNEdge[]>([]);
  /** frames around some nodes (flow tabs only) */
  groups = $state.raw<ApiGroup[]>([]);
  // subflows only
  description = $state('');
  icon = $state('boxes');
  params = $state<ApiParam[]>([]);
  /** the resolved lucide component of `icon` */
  iconComponent = $state.raw<Component>(Boxes);

  constructor(id: string, label: string, nodes: BNNode[], edges: BNEdge[], kind: 'flow' | 'subflow' = 'flow') {
    this.id = id;
    this.label = label;
    this.nodes = nodes;
    this.edges = edges;
    this.kind = kind;
  }

  get type(): string {
    return SUBFLOW_PREFIX + this.id;
  }

  setIcon(name: string) {
    this.icon = name;
    resolveIcon(name).then((c) => {
      if (this.icon === name) this.iconComponent = c;
    });
  }
}

/** The palette node type of a subflow, computed live from its definition. */
function subflowType(sf: FlowTab): NodeType {
  const outs = sf.nodes.filter((n) => n.data.type === SUBFLOW_OUT);
  const outputs = Math.max(0, ...outs.map((n) => Number(n.data.config.port) || 1));
  const labels = Array.from({ length: outputs }, (_, i) => {
    const port = outs.find((n) => (Number(n.data.config.port) || 1) === i + 1 && n.data.config.name);
    return port ? String(port.data.config.name) : '';
  });
  const properties: Record<string, JsonSchemaProp> = { name: { type: 'string', title: 'Name', default: '' } };
  for (const p of sf.params) {
    if (!p.name) continue;
    properties[p.name] = {
      type: p.type === 'num' ? 'number' : p.type === 'bool' ? 'boolean' : 'string',
      title: p.label || p.name,
      default: p.type === 'num' ? Number(p.default) || 0 : p.type === 'bool' ? p.default === true || p.default === 'true' : String(p.default ?? ''),
    };
  }
  const help = sf.description.trim() || `Subflow “${sf.label || sf.id}”.`;
  return {
    type: sf.type,
    label: sf.label || sf.id,
    category: 'subflows',
    icon: sf.iconComponent,
    inputs: sf.nodes.some((n) => n.data.type === SUBFLOW_IN) ? 1 : 0,
    outputs,
    outputLabels: labels.some(Boolean) ? labels : null,
    description: help.split('\n')[0].replace(/^#+\s*/, ''),
    help,
    config: { properties },
    source: 'subflow',
  };
}

/** Dashboard-page fields default to the page currently shown in the dashboard. */
function pageDefaults(t: NodeType): Record<string, unknown> {
  return Object.fromEntries(
    Object.entries(t.config.properties)
      .filter(([, p]) => p.format === 'dashboard-page')
      .map(([k]) => [k, dashboard.page]),
  );
}

interface Snapshot {
  nodes: BNNode[];
  edges: BNEdge[];
  groups: ApiGroup[];
}
interface History {
  past: Snapshot[];
  future: Snapshot[];
}
const HISTORY_LIMIT = 100;

/** What Ctrl+C puts in the clipboard (also as JSON text, so it can go to another tab or window). */
export interface ClipboardData {
  wirefly: 1;
  nodes: { id: string; type: string; x: number; y: number; config: Record<string, unknown>; disabled?: boolean }[];
  edges: ApiEdge[];
  /** the groups of the copied nodes, cut down to them */
  groups?: ApiGroup[];
}

const clean = (nodes: BNNode[]): BNNode[] =>
  nodes.map(({ id, type, position, data, selected }) => ({
    id,
    type,
    position: { ...position },
    data: structuredClone($state.snapshot(data)) as BNNode['data'],
    selected,
  }));

let counter = 0;
// ids become file names on the server: letters, digits, '-' and '_' only
const uid = (prefix: string) =>
  `${prefix.replace(/[^A-Za-z0-9_-]/g, '-').replace(/^[^A-Za-z0-9]+/, '') || 'node'}-${Date.now().toString(36)}${(counter++).toString(36)}`;

/** A subflow's ports carry messages in and out of every instance: they cannot be disabled. */
export const canDisable = (type: string) => type !== SUBFLOW_IN && type !== SUBFLOW_OUT && type !== 'comment';

function fromApi(t: ApiTab, kind: 'flow' | 'subflow' = 'flow'): FlowTab {
  const nodes: BNNode[] = t.nodes.map((n) => ({
    id: n.id,
    type: 'bn',
    position: { x: n.x, y: n.y },
    // fill in fields added to the node type since the flow was saved
    data: {
      type: n.type,
      config: { ...defaultConfig(typeOf(n.type)), ...n.config },
      ...(n.disabled ? { disabled: true } : {}),
    },
  }));
  const edges: BNEdge[] = t.edges.map(edgeFromApi);
  const tab = new FlowTab(t.id, t.label, nodes, edges, kind);
  if (kind === 'flow') {
    tab.owner = t.owner === 'ai' ? 'ai' : '';
    tab.disabled = t.disabled === true;
  }
  tab.groups = (t.groups ?? []).map((g) => ({ ...g, nodes: [...g.nodes] }));
  if (kind === 'subflow') {
    const sf = t as ApiSubflow;
    tab.description = sf.description ?? '';
    tab.params = (sf.params ?? []).map((p) => ({ ...p }));
    tab.setIcon(sf.icon || 'boxes');
  }
  return tab;
}

function subflowToApi(tab: FlowTab): ApiSubflow {
  return {
    ...toApi(tab),
    description: tab.description,
    icon: tab.icon,
    params: tab.params.filter((p) => p.name).map((p) => ({ ...p })),
  };
}

function toApi(tab: FlowTab): ApiTab {
  return {
    id: tab.id,
    label: tab.label,
    ...(tab.kind === 'flow' ? { owner: tab.owner } : {}),
    ...(tab.kind === 'flow' && tab.disabled ? { disabled: true } : {}),
    nodes: tab.nodes.map((n) => ({
      id: n.id,
      type: n.data.type,
      x: Math.round(n.position.x),
      y: Math.round(n.position.y),
      config: n.data.config,
      ...(n.data.disabled ? { disabled: true } : {}),
    })),
    edges: tab.edges.map(edgeToApi),
    ...(liveGroups(tab).length ? { groups: liveGroups(tab) } : {}),
  };
}

/** The groups of a tab with only the nodes still in it; a group left empty is gone. */
export function liveGroups(tab: FlowTab): ApiGroup[] {
  const ids = new Set(tab.nodes.map((n) => n.id));
  return tab.groups
    .map((g) => ({ ...g, nodes: g.nodes.filter((id) => ids.has(id)) }))
    .filter((g) => g.nodes.length);
}

/** A subflow of a flow file (template, pack example, import): its properties and its graph to paste. */
export interface FileSubflow {
  id: string;
  label: string;
  description: string;
  icon: string;
  params: ApiParam[];
  graph: ClipboardData;
}

/** What POST /api/import/node-red returns. */
export interface ImportResult {
  tabs: ApiTab[];
  subflows: ApiSubflow[];
  report: { level: 'info' | 'warning'; node: string; type: string; message: string }[];
  stats: { tabs: number; subflows: number; nodes: number; warnings: number };
}

/** A group's frame around its nodes, in flow units (GroupFrames draws it the same). */
export const GROUP_PAD = 18;
export const GROUP_TITLE = 26;

const outputOf = (e: BNEdge) => Number(String(e.sourceHandle ?? 'out-0').replace('out-', '')) || 0;

const edge = (source: string, output: number, target: string): BNEdge => ({
  id: edgeId(source, output, target),
  source,
  target,
  sourceHandle: `out-${output}`,
  targetHandle: 'in',
  type: 'pulse',
});

class FlowStore {
  tabs = $state<FlowTab[]>([]);
  subflows = $state<FlowTab[]>([]);
  /** subflows open as tabs in the editor */
  openSubflows = $state<string[]>([]);
  activeId = $state('');
  private selection = $state<string | null>(null);
  get selectedId(): string | null {
    return this.selection;
  }
  /** Selecting a node checks its config, as an edit does (after the typing pauses). */
  set selectedId(id: string | null) {
    if (id === this.selection) return;
    this.selection = id;
    this.validateSelected();
  }
  /** Node ids modified since the last deploy (shown with a dot, like Node-RED). */
  changed = new SvelteSet<string>();
  /** structural edits (wires, nodes added/removed, tabs, subflows) count up; a deploy records the one it sent */
  private structureRev = $state(0);
  private deployedStructureRev = $state(0);
  get structureDirty(): boolean {
    return this.structureRev !== this.deployedStructureRev;
  }
  set structureDirty(dirty: boolean) {
    if (dirty) this.structureRev++;
    else this.deployedStructureRev = this.structureRev;
  }
  deploying = $state(false);
  /** the runtime's deploy these flows come from: a deploy from another editor since then is a conflict */
  baseRev = $state<number | null>(null);
  /** per tab undo/redo stacks; bumped to make canUndo/canRedo reactive */
  private history = new Map<string, History>();
  private historyRev = $state(0);
  private lastEdit = { key: '', at: 0 };

  active = $derived(
    this.tabs.find((t) => t.id === this.activeId) ?? this.subflows.find((t) => t.id === this.activeId) ?? this.tabs[0],
  );
  selected = $derived(this.active?.nodes.find((n) => n.id === this.selectedId) ?? null);
  dirty = $derived(this.changed.size > 0 || this.structureRev !== this.deployedStructureRev);

  async load() {
    const data = await api.get<{ tabs: ApiTab[]; subflows?: ApiSubflow[]; rev?: number | null }>('/api/flows');
    this.baseRev = data.rev ?? null;
    this.outOfDate = false;
    this.tabs = data.tabs.map((t) => fromApi(t));
    this.subflows = (data.subflows ?? []).map((t) => fromApi(t, 'subflow'));
    this.openSubflows = [];
    if (!this.tabs.length) this.tabs = [new FlowTab('flow-1', 'Flow 1', [], [])];
    this.activeId = this.tabs[0].id;
    this.changed.clear();
    this.structureDirty = false;
  }

  /** Config errors per editor node id: the last deploy's, merged with the live check of each node (mergeConfigErrors). */
  private deployErrors = $state<Record<string, FieldError[]>>({});
  private liveErrors = $state<Record<string, FieldError[]>>({});
  configErrors = $derived.by(() => {
    const out: Record<string, FieldError[]> = {};
    for (const id of new Set([...Object.keys(this.deployErrors), ...Object.keys(this.liveErrors)])) {
      out[id] = mergeConfigErrors(this.deployErrors[id], this.liveErrors[id], this.findNode(id)?.data.config ?? {});
    }
    return out;
  });
  private checkTimer: ReturnType<typeof setTimeout> | undefined;
  private checkAbort: AbortController | undefined;

  /** Every tab and subflow as the runtime API takes them (what a deploy sends). */
  toApi(): { tabs: ApiTab[]; subflows: ApiSubflow[] } {
    return { tabs: this.tabs.map(toApi), subflows: this.subflows.map(subflowToApi) };
  }

  /** Send every tab to the runtime. Returns the runtime's report. */
  async deploy(): Promise<DeployReport> {
    this.deploying = true;
    // a live check on its way answers for a config this deploy supersedes: it must not hide the deploy's errors
    clearTimeout(this.checkTimer);
    this.checkAbort?.abort();
    try {
      const payload = this.toApi();
      const sentStructure = this.structureRev;
      const sent = new Map(
        [...payload.tabs, ...payload.subflows].flatMap((g) => g.nodes.map((n) => [n.id, JSON.stringify(n)] as const)),
      );
      const base = this.baseRev === null ? '' : `?base=${this.baseRev}`;
      const res = await api.put<DeployReport>(`/api/flows${base}`, payload);
      this.baseRev = res.rev;
      // what the runtime found is for the config it was sent: it replaces every earlier check
      this.deployErrors = editorConfigErrors(res.field_errors);
      this.liveErrors = {};
      // edits made while the request was on its way were not deployed: they stay marked
      const now = new Map(
        [...this.tabs, ...this.subflows].flatMap((g) => toApi(g).nodes.map((n) => [n.id, JSON.stringify(n)] as const)),
      );
      for (const id of [...this.changed]) {
        if (!now.has(id) || now.get(id) === sent.get(id)) this.changed.delete(id);
      }
      this.deployedStructureRev = sentStructure;
      return res;
    } finally {
      this.deploying = false;
    }
  }

  /**
   * Another editor (or an AI client) deployed, seen on the live connection. With nothing edited here, the
   * flows are reloaded at once, staying on the same tab; otherwise this editor is out of date, and says so
   * instead of throwing the edits away.
   */
  deployedElsewhere(rev: number) {
    if (this.deploying || this.baseRev === null || rev <= this.baseRev) return;
    if (this.dirty) this.outOfDate = true;
    else void this.reload();
  }

  /** Load the deployed flows again, keeping the tab shown when it still exists. */
  async reload() {
    const active = this.activeId;
    await this.load();
    if ([...this.tabs, ...this.subflows].some((t) => t.id === active)) this.activeId = active;
    this.history.clear();
    this.historyRev++;
  }
  outOfDate = $state(false);

  /** All nodes across tabs (the runtime sees every tab). */
  get allNodes(): BNNode[] {
    return this.tabs.flatMap((t) => t.nodes);
  }
  get allEdges(): BNEdge[] {
    return this.tabs.flatMap((t) => t.edges);
  }

  findNode(id: string): BNNode | undefined {
    for (const t of [...this.tabs, ...this.subflows]) {
      const n = t.nodes.find((x) => x.id === id);
      if (n) return n;
    }
  }

  /** The flow tab or subflow holding a node. */
  tabOf(nodeId: string): FlowTab | undefined {
    return [...this.tabs, ...this.subflows].find((t) => t.nodes.some((n) => n.id === nodeId));
  }

  /** Every tab, subflow and node id in the editor (an import must not reuse them). */
  allIds(): string[] {
    const graphs = [...this.tabs, ...this.subflows];
    return [...graphs.map((t) => t.id), ...graphs.flatMap((t) => t.nodes.map((n) => n.id))];
  }

  /** Add converted flows (Node-RED import) as new tabs and subflows — not deployed yet. */
  importConverted(r: ImportResult) {
    // subflows first: their node types must exist when the tabs' instances are created
    const subs = r.subflows.map((s) => fromApi(s, 'subflow'));
    this.subflows = [...this.subflows, ...subs];
    const tabs = r.tabs.map((t) => fromApi(t));
    this.tabs = [...this.tabs, ...tabs];
    for (const g of [...subs, ...tabs]) for (const n of g.nodes) this.changed.add(n.id);
    if (tabs.length) this.activeId = tabs[0].id;
    else if (subs.length) this.openSubflow(subs[0].id);
    this.selectedId = null;
    this.structureDirty = true;
  }

  // ------------------------------------------------------------ subflows

  subflow(id: string): FlowTab | undefined {
    return this.subflows.find((s) => s.id === id);
  }

  /** The subflow of an instance node type (`subflow:<id>`). */
  subflowOfType(type: string): FlowTab | undefined {
    return type.startsWith(SUBFLOW_PREFIX) ? this.subflow(type.slice(SUBFLOW_PREFIX.length)) : undefined;
  }

  /** Nodes (in flows and other subflows) that are instances of a subflow. */
  instancesOf(id: string): { tab: FlowTab; node: BNNode }[] {
    const type = SUBFLOW_PREFIX + id;
    return [...this.tabs, ...this.subflows].flatMap((tab) =>
      tab.nodes.filter((n) => n.data.type === type).map((node) => ({ tab, node })),
    );
  }

  /** Subflows that `id` uses, directly or not (an instance of these inside `id` would loop). */
  private uses(id: string, seen = new Set<string>()): Set<string> {
    for (const n of this.subflow(id)?.nodes ?? []) {
      const child = this.subflowOfType(n.data.type);
      if (child && !seen.has(child.id)) {
        seen.add(child.id);
        this.uses(child.id, seen);
      }
    }
    return seen;
  }

  /** Can an instance of subflow `id` be placed in the active tab? */
  canPlace(id: string): boolean {
    if (this.active?.kind !== 'subflow') return true;
    return id !== this.active.id && !this.uses(id).has(this.active.id);
  }

  openSubflow(id: string) {
    if (!this.subflow(id)) return;
    if (!this.openSubflows.includes(id)) this.openSubflows = [...this.openSubflows, id];
    this.activeId = id;
    this.selectedId = null;
  }

  closeSubflow(id: string) {
    this.openSubflows = this.openSubflows.filter((x) => x !== id);
    if (this.activeId === id) this.activeId = this.tabs[0]?.id ?? '';
  }

  newSubflow(nodes: BNNode[] = [], edges: BNEdge[] = [], label?: string): FlowTab {
    const id = uid('subflow');
    const n = this.subflows.length + 1;
    const sf = new FlowTab(id, label ?? `Subflow ${n}`, nodes, edges, 'subflow');
    if (!nodes.length) {
      const inId = uid(SUBFLOW_IN);
      const outId = uid(SUBFLOW_OUT);
      sf.nodes = [
        { id: inId, type: 'bn', position: { x: 80, y: 120 }, data: { type: SUBFLOW_IN, config: { name: '' } } },
        { id: outId, type: 'bn', position: { x: 520, y: 120 }, data: { type: SUBFLOW_OUT, config: { name: '', port: 1 } } },
      ];
      sf.edges = [edge(inId, 0, outId)];
    }
    this.subflows = [...this.subflows, sf];
    this.structureDirty = true;
    return sf;
  }

  /** Delete a subflow. Refused (returns false) while instances of it exist. */
  deleteSubflow(id: string): boolean {
    if (this.instancesOf(id).length) return false;
    this.closeSubflow(id);
    this.subflows = this.subflows.filter((s) => s.id !== id);
    this.history.delete(id);
    this.structureDirty = true;
    return true;
  }

  /** Change a subflow's properties (label, icon, description, parameters). */
  updateSubflow(id: string, patch: Partial<Pick<FlowTab, 'label' | 'description' | 'params'>> & { icon?: string }) {
    const sf = this.subflow(id);
    if (!sf) return;
    if (patch.label !== undefined) sf.label = patch.label;
    if (patch.description !== undefined) sf.description = patch.description;
    if (patch.params !== undefined) {
      // a renamed parameter keeps the values the instances gave it (same position, new name)
      const before = sf.params;
      if (before.length === patch.params.length) {
        for (let i = 0; i < before.length; i++) {
          const from = before[i].name;
          const to = patch.params[i].name;
          if (from === to || !from || !to) continue;
          for (const { node } of this.instancesOf(id)) {
            const config = node.data.config;
            if (from in config && !(to in config)) {
              config[to] = config[from];
              delete config[from];
            }
          }
        }
      }
      sf.params = patch.params;
    }
    if (patch.icon !== undefined) sf.setIcon(patch.icon);
    this.structureDirty = true;
    // instances changed type (ports, parameters): they need redeploying
    for (const { node } of this.instancesOf(id)) this.changed.add(node.id);
  }

  /**
   * Move the selected nodes of the active tab into a new subflow and put an instance in their place.
   * Wires entering the selection go to one input port; each distinct (node, output) leaving it gets an output.
   */
  selectionToSubflow(): FlowTab | null {
    const tab = this.active;
    const picked = tab.nodes.filter((n) => n.selected && n.data.type !== SUBFLOW_IN && n.data.type !== SUBFLOW_OUT);
    if (!picked.length) return null;
    this.checkpoint();
    const ids = new Set(picked.map((n) => n.id));
    const inner = tab.edges.filter((e) => ids.has(e.source) && ids.has(e.target));
    // service wires don't become subflow ports: one crossing the selection is dropped
    const incoming = tab.edges.filter((e) => !isServiceEdge(e) && !ids.has(e.source) && ids.has(e.target));
    const outgoing = tab.edges.filter((e) => !isServiceEdge(e) && ids.has(e.source) && !ids.has(e.target));

    const minX = Math.min(...picked.map((n) => n.position.x));
    const maxX = Math.max(...picked.map((n) => n.position.x));
    const minY = Math.min(...picked.map((n) => n.position.y));
    const maxY = Math.max(...picked.map((n) => n.position.y));
    const midY = (minY + maxY) / 2;
    const dx = 320 - minX;
    const dy = 160 - minY;
    const nodes: BNNode[] = picked.map((n) => ({ ...n, selected: false, position: { x: n.position.x + dx, y: n.position.y + dy } }));
    const edges: BNEdge[] = inner.map((e) => ({ ...e }));

    if (incoming.length) {
      const inId = uid(SUBFLOW_IN);
      nodes.push({ id: inId, type: 'bn', position: { x: 80, y: midY + dy }, data: { type: SUBFLOW_IN, config: { name: '' } } });
      for (const target of new Set(incoming.map((e) => e.target))) edges.push(edge(inId, 0, target));
    }
    // one output per distinct (source node, source output), top to bottom
    const yOf = (id: string) => picked.find((n) => n.id === id)!.position.y;
    const exits = [...new Map(outgoing.map((e) => [`${e.source}:${outputOf(e)}`, e])).values()].sort(
      (a, b) => yOf(a.source) - yOf(b.source) || outputOf(a) - outputOf(b),
    );
    const exitPort = new Map<string, number>();
    exits.forEach((e, i) => {
      const key = `${e.source}:${outputOf(e)}`;
      exitPort.set(key, i);
      const outId = uid(SUBFLOW_OUT);
      // stacked in output order, never on top of each other
      nodes.push({
        id: outId,
        type: 'bn',
        position: { x: maxX + dx + 260, y: minY + dy + i * 80 },
        data: { type: SUBFLOW_OUT, config: { name: '', port: i + 1 } },
      });
      edges.push(edge(e.source, outputOf(e), outId));
    });

    const sf = this.newSubflow(nodes, edges);
    const instId = uid('subflow');
    const instance: BNNode = {
      id: instId,
      type: 'bn',
      position: { x: (minX + maxX) / 2, y: midY },
      data: { type: sf.type, config: { name: '' } },
      selected: true,
    };
    const keep = tab.edges.filter((e) => !ids.has(e.source) && !ids.has(e.target));
    const into = [...new Map(incoming.map((e) => [`${e.source}:${outputOf(e)}`, e])).values()].map((e) =>
      edge(e.source, outputOf(e), instId),
    );
    const out = [...new Map(outgoing.map((e) => [`${exitPort.get(`${e.source}:${outputOf(e)}`)}->${e.target}`, e])).values()].map((e) =>
      edge(instId, exitPort.get(`${e.source}:${outputOf(e)}`)!, e.target),
    );
    tab.nodes = [...tab.nodes.filter((n) => !ids.has(n.id)).map((n) => ({ ...n, selected: false })), instance];
    tab.edges = [...keep, ...into, ...out];
    this.selectedId = instId;
    this.changed.add(instId);
    this.structureDirty = true;
    return sf;
  }

  // ------------------------------------------------------------ history

  private stack(): History {
    let h = this.history.get(this.activeId);
    if (!h) this.history.set(this.activeId, (h = { past: [], future: [] }));
    return h;
  }

  private snapshot(): Snapshot {
    return {
      nodes: clean(this.active.nodes),
      edges: this.active.edges.map((e) => ({ ...e })),
      groups: this.active.groups.map((g) => ({ ...g, nodes: [...g.nodes] })),
    };
  }

  /** A snapshot to commit later with `commit()` (gestures that may turn out to change nothing). */
  begin(): Snapshot {
    return this.snapshot();
  }

  /** Commit a snapshot taken with `begin()` if the tab changed since. */
  commit(before: Snapshot): boolean {
    const moved = this.active.nodes.some((n) => {
      const b = before.nodes.find((x) => x.id === n.id);
      return !b || b.position.x !== n.position.x || b.position.y !== n.position.y;
    });
    const changed = moved || before.nodes.length !== this.active.nodes.length;
    if (changed) this.checkpoint(before);
    return changed;
  }

  /** Record the current state of the active tab (or `state`) before changing it. */
  checkpoint(state?: Snapshot) {
    const h = this.stack();
    h.past.push(state ?? this.snapshot());
    if (h.past.length > HISTORY_LIMIT) h.past.shift();
    h.future = [];
    this.lastEdit = { key: '', at: 0 };
    this.historyRev++;
  }

  get canUndo() {
    this.historyRev;
    return (this.history.get(this.activeId)?.past.length ?? 0) > 0;
  }
  get canRedo() {
    this.historyRev;
    return (this.history.get(this.activeId)?.future.length ?? 0) > 0;
  }

  private restore(s: Snapshot) {
    this.lastEdit = { key: '', at: 0 }; // the next keystroke starts a new undo step
    const changed = changedConfigIds(this.active.nodes, s.nodes);
    this.active.nodes = s.nodes;
    this.active.edges = s.edges;
    this.active.groups = s.groups;
    if (this.selectedId && !s.nodes.some((n) => n.id === this.selectedId)) this.selectedId = null;
    // a live error is for the config it was checked with: a node whose config the history changed loses it
    // (the selected one is checked again, below); deploy-sourced errors stay until the next deploy
    if (changed.length) this.liveErrors = withoutEntries(this.liveErrors, changed);
    if (this.selectedId && changed.includes(this.selectedId)) this.validateSelected();
    this.structureDirty = true;
    this.historyRev++;
  }

  undo() {
    const h = this.stack();
    const prev = h.past.pop();
    if (!prev) return;
    h.future.push(this.snapshot());
    this.restore(prev);
  }

  redo() {
    const h = this.stack();
    const next = h.future.pop();
    if (!next) return;
    h.past.push(this.snapshot());
    this.restore(next);
  }

  // ------------------------------------------------------- copy / paste

  copySelection(): ClipboardData | null {
    const nodes = this.active.nodes.filter((n) => n.selected);
    if (!nodes.length) return null;
    const ids = new Set(nodes.map((n) => n.id));
    return {
      wirefly: 1,
      nodes: nodes.map((n) => ({
        id: n.id,
        type: n.data.type,
        x: n.position.x,
        y: n.position.y,
        config: structuredClone($state.snapshot(n.data.config)) as Record<string, unknown>,
        ...(n.data.disabled ? { disabled: true } : {}),
      })),
      edges: this.active.edges.filter((e) => ids.has(e.source) && ids.has(e.target)).map(edgeToApi),
      groups: this.active.groups
        .map((g) => ({ ...g, nodes: g.nodes.filter((n) => ids.has(n)) }))
        .filter((g) => g.nodes.length),
    };
  }

  deleteSelection() {
    const ids = new Set(this.active.nodes.filter((n) => n.selected).map((n) => n.id));
    if (!ids.size) return;
    this.checkpoint();
    this.active.nodes = this.active.nodes.filter((n) => !ids.has(n.id));
    this.active.edges = this.active.edges.filter((e) => !ids.has(e.source) && !ids.has(e.target));
    if (this.selectedId && ids.has(this.selectedId)) this.selectedId = null;
    this.structureDirty = true;
  }

  /** Paste nodes with fresh ids. `at` = flow position of the top-left node (default: offset copy). */
  paste(data: ClipboardData, at?: { x: number; y: number }): number {
    if (!data?.nodes?.length) return 0;
    this.checkpoint();
    return this.insert(data, new Map(data.nodes.map((n) => [n.id, uid(n.type)])), at);
  }

  /** The nodes, wires and groups of `data` in the active tab, under the ids of `ids`, selected. */
  private insert(data: ClipboardData, ids: Map<string, string>, at?: { x: number; y: number }): number {
    const minX = Math.min(...data.nodes.map((n) => n.x));
    const minY = Math.min(...data.nodes.map((n) => n.y));
    const dx = at ? at.x - minX : 40;
    const dy = at ? at.y - minY : 40;
    const pasted: BNNode[] = data.nodes.map((n) => ({
      id: ids.get(n.id)!,
      type: 'bn',
      position: { x: n.x + dx, y: n.y + dy },
      data: {
        type: n.type,
        config: { ...defaultConfig(typeOf(n.type)), ...n.config },
        ...(n.disabled ? { disabled: true } : {}),
      },
      selected: true,
    }));
    // node-list fields pointing at copied nodes follow the copies
    for (const n of pasted) {
      for (const [k, v] of Object.entries(n.data.config)) n.data.config[k] = mapIds(v, ids);
    }
    const edges: BNEdge[] = data.edges
      .filter((e) => ids.has(e.source) && ids.has(e.target))
      .map((e) => edgeFromApi({ ...e, source: ids.get(e.source)!, target: ids.get(e.target)! }));
    this.active.nodes = [...this.active.nodes.map((n) => ({ ...n, selected: false })), ...pasted];
    this.active.edges = [...this.active.edges, ...edges];
    const groups = (data.groups ?? [])
      .map((g) => ({ id: uid('group'), label: String(g.label ?? ''), color: /^#[0-9a-f]{6}$/i.test(g.color ?? '') ? g.color : '', nodes: (g.nodes ?? []).map((n) => ids.get(n)).filter((n) => !!n) as string[] }))
      .filter((g) => g.nodes.length);
    if (groups.length) this.active.groups = [...this.active.groups, ...groups];
    for (const n of pasted) this.changed.add(n.id);
    this.selectedId = pasted.length === 1 ? pasted[0].id : null;
    return pasted.length;
  }

  // ---------------------------------------------------------- editing

  addNode(type: string, position: { x: number; y: number }, overrides: Record<string, unknown> = {}): string {
    const t = typeOf(type);
    const id = uid(type);
    this.checkpoint();
    const node: BNNode = {
      id,
      type: 'bn',
      position,
      data: { type, config: { ...defaultConfig(t), ...pageDefaults(t), ...overrides } },
    };
    this.active.nodes = [...this.active.nodes.map((n) => ({ ...n, selected: false })), { ...node, selected: true }];
    this.selectedId = id;
    this.changed.add(id);
    return id;
  }

  /**
   * A new node to the right of `fromId`, wired from its first output: on a phone there is
   * no drag to place or wire one. Below any node already there. Null when it cannot be placed.
   */
  addAfter(fromId: string, type: string): string | null {
    const from = this.active.nodes.find((n) => n.id === fromId);
    if (!from) return null;
    const sf = this.subflowOfType(type);
    if (sf && !this.canPlace(sf.id)) return null;
    const x = Math.round((from.position.x + (from.measured?.width ?? 180) + 60) / 10) * 10;
    // a free spot: no node box (with a margin) over the new one's (about 200 × 60)
    const clash = (y: number) =>
      this.active.nodes.some(
        (n) =>
          n.position.x < x + 220 &&
          n.position.x + (n.measured?.width ?? 180) + 20 > x &&
          n.position.y < y + 70 &&
          n.position.y + (n.measured?.height ?? 48) + 10 > y,
      );
    let y = from.position.y;
    for (let i = 0; i < 50 && clash(y); i++) y += 20;
    const id = this.addNode(type, { x, y });
    const fromType = typeOf(from.data.type);
    if (outputCount(fromType, from.data.config) > 0 && typeOf(type).inputs > 0)
      this.active.edges = [...this.active.edges, edge(fromId, 0, id)];
    this.structureDirty = true;
    return id;
  }

  updateConfig(id: string, key: string, value: unknown) {
    // typing in a field = one undo step, not one per keystroke
    const editKey = `${id}/${key}`;
    const now = Date.now();
    if (this.lastEdit.key !== editKey || now - this.lastEdit.at > 1500) this.checkpoint();
    this.lastEdit = { key: editKey, at: now };
    this.active.nodes = this.active.nodes.map((n) =>
      n.id === id ? { ...n, data: { ...n.data, config: { ...n.data.config, [key]: value } } } : n,
    );
    this.changed.add(id);
  }

  addTab() {
    const id = uid('flow');
    this.tabs.push(new FlowTab(id, `Flow ${this.tabs.length + 1}`, [], []));
    this.activeId = id;
    this.structureDirty = true;
  }

  /** The subflows of a flow file against the project's own. */
  matchSubflows(subflows: FileSubflow[]): Match[] {
    return matchSubflows(subflows, this.toApi().subflows, (type) => findType(type)?.config.properties ?? null);
  }

  /**
   * A flow file's content: its subflows, then its tab, if it has one. `choices` says what becomes of a subflow the
   * project already has; by default it is added as a new one, with fresh ids, and the project's own is left alone.
   * Returns the new tab's id, or the first subflow's (then opened).
   */
  addFromFile(title: string, tab: ClipboardData | null, subflows: FileSubflow[] = [], choices: Record<string, Choice> = {}): string {
    const matches = this.matchSubflows(subflows);
    const plan: Record<string, Choice> = Object.fromEntries(matches.map((m) => [m.file.id, (m.mine && choices[m.file.id]) || 'copy']));
    const used = Object.keys(choices).length ? needed(tab, matches, plan) : new Set(subflows.map((s) => s.id));
    const looped = loops(matches, plan, used, this.toApi().subflows);
    if (looped) throw new Error(`“${looped}” would contain itself`);
    const types = new Map(matches.map((m) => [SUBFLOW_PREFIX + m.file.id, SUBFLOW_PREFIX + (plan[m.file.id] === 'copy' ? uid('subflow') : m.mine!.id)]));
    const target = (id: string) => types.get(SUBFLOW_PREFIX + id)!.slice(SUBFLOW_PREFIX.length);
    const retype = (d: ClipboardData): ClipboardData => ({
      ...d,
      nodes: d.nodes.map((n) => ({ ...n, type: types.get(n.type) ?? n.type })),
    });
    const copies = subflows.filter((s) => used.has(s.id) && plan[s.id] === 'copy');
    const made = copies.map((s) => {
      const sf = new FlowTab(target(s.id), s.label, [], [], 'subflow');
      this.describe(sf, s);
      return sf;
    });
    // every subflow exists before any graph is pasted: their instances refer to each other
    this.subflows = [...this.subflows, ...made];
    const replaced = matches.filter((m) => used.has(m.file.id) && plan[m.file.id] === 'replace');
    for (const m of replaced) this.describe(this.subflow(m.mine!.id)!, m.file);
    copies.forEach((s, i) => {
      this.activeId = made[i].id;
      this.paste(retype(s.graph), { x: 80, y: 80 });
      made[i].nodes = made[i].nodes.map((n) => ({ ...n, selected: false }));
      this.history.delete(made[i].id);
    });
    for (const m of replaced) this.replaceGraph(this.subflow(m.mine!.id)!, retype(m.file.graph), m.nodes);
    this.structureDirty = true;
    if (tab) return this.addTabFrom(title, retype(tab));
    this.openSubflow(target(subflows[0].id));
    return target(subflows[0].id);
  }

  private describe(sf: FlowTab, s: FileSubflow) {
    sf.label = s.label;
    sf.description = s.description;
    sf.params = s.params.map((p) => ({ ...p }));
    sf.setIcon(s.icon || 'boxes');
  }

  /** The nodes and wires of a flow file in place of a subflow's. A node that stays (`kept`: file id → its id) keeps its
   * id, so its values, its place on the dashboard, and what the file cannot hold (see mergeConfig). */
  private replaceGraph(sf: FlowTab, data: ClipboardData, kept: Map<string, string>) {
    this.activeId = sf.id;
    this.checkpoint();
    const before = new Map(sf.nodes.map((n) => [n.id, $state.snapshot(n.data.config)]));
    [sf.nodes, sf.edges, sf.groups] = [[], [], []];
    if (data.nodes.length) this.insert(data, new Map(data.nodes.map((n) => [n.id, kept.get(n.id) ?? uid(n.type)])), { x: 80, y: 80 });
    sf.nodes = sf.nodes.map((n) => {
      const own = before.get(n.id);
      const t = findType(n.data.type);
      const config = own ? mergeConfig(n.data.config, { ...defaultConfig(typeOf(n.data.type)), ...own }, t?.config.properties ?? null).config : n.data.config;
      return { ...n, selected: false, data: { ...n.data, config } };
    });
    this.selectedId = null;
    for (const { node } of this.instancesOf(sf.id)) this.changed.add(node.id); // ports, parameters
  }

  addTabFrom(label: string, data: ClipboardData): string {
    this.addTab();
    const tab = this.active;
    tab.label = label;
    this.paste(data, { x: 80, y: 80 });
    tab.nodes = tab.nodes.map((n) => ({ ...n, selected: false }));
    this.history.delete(tab.id); // the copy is the tab's first state: nothing to undo
    return tab.id;
  }

  /** The flow tab whose name is being edited in the tab bar (double-click, or Ctrl+K → Rename). */
  renamingId = $state<string | null>(null);

  /** The flow tab whose deletion waits for confirmation (tab menu, or Ctrl+K → Delete). */
  deletingId = $state<string | null>(null);

  /** Delete a flow tab and its nodes; the last tab is kept. Saved at the next deploy. */
  deleteTab(id: string): boolean {
    const i = this.tabs.findIndex((t) => t.id === id);
    if (i < 0 || !tabDeletion(this.tabs[i], this.tabs).allowed) return false;
    const gone = new Set(this.tabs[i].nodes.map((n) => n.id));
    this.tabs = this.tabs.filter((t) => t.id !== id);
    if (this.activeId === id) this.activeId = this.tabs[Math.min(i, this.tabs.length - 1)].id;
    if (this.selectedId && gone.has(this.selectedId)) this.selectedId = null;
    this.history.delete(id);
    for (const n of gone) this.changed.delete(n);
    this.liveErrors = withoutEntries(this.liveErrors, [...gone]);
    this.deployErrors = withoutEntries(this.deployErrors, [...gone]);
    this.structureDirty = true;
    this.historyRev++;
    return true;
  }

  /** Rename a flow tab; a blank or unchanged name changes nothing. Saved at the next deploy. */
  renameTab(id: string, raw: string): boolean {
    const tab = this.tabs.find((t) => t.id === id);
    const label = tab ? cleanTabLabel(raw, tab.label) : null;
    if (!tab || label === null) return false;
    tab.label = label;
    this.structureDirty = true;
    return true;
  }

  /** Disable or enable nodes of the open tab (a subflow's ports stay enabled). Saved at the next deploy. */
  setDisabled(ids: string[], disabled: boolean): number {
    const wanted = new Set(
      this.active.nodes
        .filter((n) => ids.includes(n.id) && canDisable(n.data.type) && !!n.data.disabled !== disabled)
        .map((n) => n.id),
    );
    if (!wanted.size) return 0;
    this.checkpoint();
    this.active.nodes = this.active.nodes.map((n) => {
      if (!wanted.has(n.id)) return n;
      const { disabled: _, ...data } = n.data;
      return { ...n, data: disabled ? { ...data, disabled: true } : data };
    });
    for (const id of wanted) this.changed.add(id);
    return wanted.size;
  }

  /** Disable or enable a whole flow tab: none of its nodes start. Saved at the next deploy. */
  // ------------------------------------------------------------ groups

  /** A frame around the selected nodes. Its id, or null with nothing selected. */
  groupSelection(label = 'Group'): string | null {
    const nodes = this.active.nodes.filter((n) => n.selected).map((n) => n.id);
    if (!nodes.length) return null;
    this.checkpoint();
    const id = uid('group');
    this.active.groups = [...this.active.groups, { id, label, color: '', nodes }];
    this.structureDirty = true;
    return id;
  }

  /** Rename or recolour a group: one undo step. */
  editGroup(id: string, patch: Partial<Pick<ApiGroup, 'label' | 'color'>>): void {
    const g = this.active.groups.find((x) => x.id === id);
    if (!g || Object.entries(patch).every(([k, v]) => g[k as 'label' | 'color'] === v)) return;
    this.checkpoint();
    this.active.groups = this.active.groups.map((x) => (x.id === id ? { ...x, ...patch } : x));
    this.structureDirty = true;
  }

  /** Remove a group's frame; its nodes stay. */
  ungroup(id: string): void {
    if (!this.active.groups.some((g) => g.id === id)) return;
    this.checkpoint();
    this.active.groups = this.active.groups.filter((g) => g.id !== id);
    this.structureDirty = true;
  }

  /** Take nodes out of every group they are in. How many groups changed. */
  removeFromGroups(ids: string[]): number {
    const out = new Set(ids);
    const hit = this.active.groups.filter((g) => g.nodes.some((n) => out.has(n)));
    if (!hit.length) return 0;
    this.checkpoint();
    const here = new Set(this.active.nodes.map((n) => n.id));
    this.active.groups = this.active.groups
      .map((g) => ({ ...g, nodes: g.nodes.filter((n) => !out.has(n) && here.has(n)) }))
      .filter((g) => g.nodes.length);
    this.structureDirty = true;
    return hit.length;
  }

  /** Select the nodes of a group, and only them. */
  selectGroup(id: string): void {
    const g = this.active.groups.find((x) => x.id === id);
    if (!g) return;
    const ids = new Set(g.nodes);
    this.active.nodes = this.active.nodes.map((n) => ({ ...n, selected: ids.has(n.id) }));
  }

  /**
   * After a drag: a moved node dropped inside another group's frame joins it; one dragged out of its
   * group's frame (measured without the moved nodes) leaves it. A whole group moved together stays.
   */
  regroup(moved: string[]): boolean {
    const M = new Set(moved);
    const byId = new Map(this.active.nodes.map((n) => [n.id, n]));
    const box = (ids: string[]) => {
      const ns = ids.map((id) => byId.get(id)).filter((n) => !!n);
      if (!ns.length) return null;
      return {
        x0: Math.min(...ns.map((n) => n.position.x)) - GROUP_PAD,
        y0: Math.min(...ns.map((n) => n.position.y)) - GROUP_PAD - GROUP_TITLE,
        x1: Math.max(...ns.map((n) => n.position.x + (n.measured?.width ?? 180))) + GROUP_PAD,
        y1: Math.max(...ns.map((n) => n.position.y + (n.measured?.height ?? 48))) + GROUP_PAD,
      };
    };
    const frames = new Map(this.active.groups.map((g) => [g.id, box(g.nodes.filter((n) => !M.has(n)))]));
    let groups = this.active.groups.map((g) => ({ ...g, nodes: [...g.nodes] }));
    let changed = false;
    for (const id of M) {
      const n = byId.get(id);
      if (!n) continue;
      const cx = n.position.x + (n.measured?.width ?? 180) / 2;
      const cy = n.position.y + (n.measured?.height ?? 48) / 2;
      const inside = (f: ReturnType<typeof box>) => !!f && cx >= f.x0 && cx <= f.x1 && cy >= f.y0 && cy <= f.y1;
      for (const g of groups) {
        const f = frames.get(g.id);
        if (g.nodes.includes(id) && f && !inside(f)) {
          g.nodes = g.nodes.filter((x) => x !== id);
          changed = true;
        }
      }
      if (groups.some((g) => g.nodes.includes(id))) continue;
      const area = (f: NonNullable<ReturnType<typeof box>>) => (f.x1 - f.x0) * (f.y1 - f.y0);
      const target = groups
        .filter((g) => inside(frames.get(g.id) ?? null))
        .sort((a, b) => area(frames.get(a.id)!) - area(frames.get(b.id)!))[0];
      if (target) {
        target.nodes.push(id);
        changed = true;
      }
    }
    if (!changed) return false;
    groups = groups.filter((g) => g.nodes.length);
    this.active.groups = groups;
    this.structureDirty = true;
    return true;
  }

  /** Move a group's nodes by (dx, dy), the whole gesture one undo step (see begin / commit). */
  moveGroup(id: string, dx: number, dy: number): void {
    const g = this.active.groups.find((x) => x.id === id);
    if (!g || (!dx && !dy)) return;
    const ids = new Set(g.nodes);
    this.active.nodes = this.active.nodes.map((n) =>
      ids.has(n.id) ? { ...n, position: { x: n.position.x + dx, y: n.position.y + dy } } : n,
    );
  }

  /** Cut message wires (kept, nothing sent on them) or mend them: one undo step. How many changed. */
  setEdgesDisabled(ids: string[], disabled: boolean): number {
    const want = new Set(ids);
    const hit = this.active.edges.filter((e) => want.has(e.id) && e.type === 'pulse' && !!e.data?.disabled !== disabled);
    if (!hit.length) return 0;
    this.checkpoint();
    const changed = new Set(hit.map((e) => e.id));
    this.active.edges = this.active.edges.map((e) => {
      if (!changed.has(e.id)) return e;
      const { disabled: _, ...rest } = e.data ?? {};
      return { ...e, data: disabled ? { ...rest, disabled: true } : rest };
    });
    this.structureDirty = true;
    return hit.length;
  }

  setTabDisabled(id: string, disabled: boolean): boolean {
    const tab = this.tabs.find((t) => t.id === id);
    if (!tab || tab.disabled === disabled) return false;
    tab.disabled = disabled;
    this.structureDirty = true;
    return true;
  }

  /** Take an AI tab back: it becomes the user's, and the AI can no longer change it (at the next Deploy). */
  keepTab(id: string): void {
    const tab = this.tabs.find((t) => t.id === id);
    if (!tab || tab.owner !== 'ai') return;
    tab.owner = '';
    this.structureDirty = true;
  }

  markStructureChanged() {
    this.structureDirty = true;
  }

  /** Check the selected node's config after the typing pauses. A newer edit cancels the check before it. */
  validateSelected(): void {
    const id = this.selectedId;
    clearTimeout(this.checkTimer);
    this.checkAbort?.abort();
    if (id === null) return;
    this.checkTimer = setTimeout(() => void this.checkNode(id), CHECK_DELAY_MS);
  }

  private async checkNode(id: string): Promise<void> {
    const node = this.findNode(id);
    if (!node) return;
    const sent = JSON.stringify(node.data.config);
    const ctl = new AbortController();
    this.checkAbort = ctl;
    try {
      const res = await api.post<{ errors: FieldError[] }>(
        `/api/node-types/${encodeURIComponent(node.data.type)}/validate`,
        { config: node.data.config },
        ctl.signal,
      );
      // the config changed while the check was on its way: that answer is for something the node no longer has
      const now = this.findNode(id);
      if (!now || JSON.stringify(now.data.config) !== sent) return;
      this.liveErrors = { ...this.liveErrors, [id]: res.errors };
    } catch {
      // cancelled by a newer edit, or the check failed: nothing to show for this config
    } finally {
      if (this.checkAbort === ctl) this.checkAbort = undefined;
    }
  }

  /** How an error names a subflow instance: its flow and name when it has one, else its id. */
  instanceLabel(id: string): string {
    const name = this.findNode(id)?.data.config.name;
    if (!name) return id;
    const tab = this.tabOf(id);
    return tab ? fill(fieldtexts['instance.path'], { tab: tab.label, name: String(name) }) : String(name);
  }
}

export const flows = new FlowStore();

// the palette, the Inspector and every node read subflow types from here
setLocalTypes(() => flows.subflows.map(subflowType));
