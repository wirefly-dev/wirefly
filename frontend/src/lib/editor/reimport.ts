// A flow file's subflows against the project's: which ones are already there, what differs, and what becomes of
// each. Ids and places on the canvas do not count: an import gives new ones.
import type { JsonSchemaProp } from '../catalog.svelte';
import type { ApiGroup, ApiNode, ApiSubflow } from '../types';
import type { FileSubflow } from '../stores/flows.svelte';

/** use mine, put the file's in its place, or add the file's beside it */
export type Choice = 'reuse' | 'replace' | 'copy';

export interface Match {
  file: FileSubflow;
  /** the project's subflow, null when there is none */
  mine: ApiSubflow | null;
  /** what differs, in words */
  changes: string[];
  /** nothing differs, neither here nor in the subflows it uses */
  same: boolean;
  /** file node id → node id of `mine` */
  nodes: Map<string, string>;
}

export type Fields = (type: string) => Record<string, JsonSchemaProp> | null;

const PREFIX = 'subflow:';
const plain = (label: string) => label.trim().toLowerCase();

/** JSON with sorted keys: two configs are equal whatever the order of their settings */
function stable(v: unknown): string {
  if (Array.isArray(v)) return `[${v.map(stable).join()}]`;
  if (v && typeof v === 'object') {
    const o = v as Record<string, unknown>;
    return `{${Object.keys(o).filter((k) => o[k] !== undefined).sort().map((k) => `${JSON.stringify(k)}:${stable(o[k])}`).join()}}`;
  }
  return JSON.stringify(v) ?? 'null';
}

type Row = { name?: string; value?: unknown; secret?: boolean };
const isRows = (v: unknown): v is Row[] => Array.isArray(v) && v.every((r) => r && typeof r === 'object');

/**
 * The settings `theirs` gives to a node of the project: what a file never holds stays as it is in `mine` (secret
 * variables, code kept in a file of its own, passwords). A password is kept only when nothing else of the node changes:
 * with another address, it would go to another server. `kept` and `lost`: the settings concerned.
 */
export function mergeConfig(theirs: Record<string, unknown>, mine: Record<string, unknown>, fields: Record<string, JsonSchemaProp> | null) {
  const out = { ...theirs };
  const kept: string[] = [];
  const lost: string[] = [];
  const format = (k: string) => fields?.[k]?.format;
  const silent = Object.keys(mine).filter(
    (k) => (out[k] === undefined || out[k] === '') && mine[k] !== undefined && mine[k] !== '' && (!fields || format(k) === 'password' || format(k) === 'code'),
  );
  for (const [k, v] of Object.entries(mine)) {
    if (format(k) !== 'env-vars' || !isRows(out[k]) || !isRows(v)) continue;
    out[k] = (out[k] as Row[]).map((r) => {
      const own = r.secret && !r.value ? v.find((m) => m.name === r.name && m.secret && m.value) : undefined;
      return own ? { ...r, value: own.value } : r;
    });
  }
  const other = [...new Set([...Object.keys(out), ...Object.keys(mine)])].filter((k) => k !== 'name' && format(k) !== 'code' && !silent.includes(k));
  const moved = other.some((k) => stable(out[k]) !== stable(mine[k]));
  for (const k of silent) {
    if (moved && format(k) !== 'code') lost.push(k);
    else {
      out[k] = mine[k];
      kept.push(k);
    }
  }
  return { config: out, kept, lost };
}

/** Node ids in a setting (a list of nodes) follow the nodes they name. */
export const mapIds = (v: unknown, ids: Map<string, string>): unknown =>
  Array.isArray(v) && v.every((x) => typeof x === 'string') ? v.map((x) => ids.get(x) ?? x) : v;

const nameOf = (n: { type: string; config: Record<string, unknown> }) => String(n.config.name || '') || n.type.replace(PREFIX, 'subflow ');
const count = (n: number, what: string) => `${n} ${what}${n === 1 ? '' : 's'}`;

/** The project's subflow each one of the file stands for: the same id, else the same name. */
function pair(file: FileSubflow[], project: ApiSubflow[]): Map<string, ApiSubflow[]> {
  const out = new Map<string, ApiSubflow[]>();
  for (const f of file) {
    const byId = project.filter((m) => m.id === f.id);
    out.set(f.id, byId.length ? byId : project.filter((m) => plain(m.label) === plain(f.label)));
  }
  return out;
}

function compare(f: FileSubflow, mine: ApiSubflow, types: Map<string, string>, fields: Fields): { changes: string[]; nodes: Map<string, string> } {
  const typed = f.graph.nodes.map((n) => ({ ...n, type: types.get(n.type) ?? n.type }));
  const full = (n: { type: string; config: Record<string, unknown> }) => {
    const defaults = Object.entries(fields(n.type) ?? {}).map(([k, p]) => [k, p.default ?? (p.type === 'boolean' ? false : '')]);
    return { ...Object.fromEntries(defaults), ...n.config } as Record<string, unknown>;
  };
  const nodes = new Map<string, string>();
  const left = new Map(mine.nodes.map((n) => [n.id, n]));
  const pass = (fits: (a: (typeof typed)[number], b: ApiNode) => boolean) => {
    for (const a of typed) {
      if (nodes.has(a.id)) continue;
      for (const b of left.values()) {
        if (a.type !== b.type || !fits(a, b)) continue;
        nodes.set(a.id, b.id);
        left.delete(b.id);
        break;
      }
    }
  };
  pass((a, b) => a.id === b.id);
  pass((a, b) => stable(mergeConfig(full(a), full(b), fields(a.type)).config) === stable(full(b)));
  pass((a, b) => !!a.config.name && a.config.name === b.config.name);
  pass(() => true);

  const changes: string[] = [];
  if (f.label !== mine.label) changes.push(`name: “${mine.label}” → “${f.label}”`);
  if ((f.description ?? '').trim() !== (mine.description ?? '').trim()) changes.push('description');
  if ((f.icon || 'boxes') !== (mine.icon || 'boxes')) changes.push('icon');
  const param = (p: { name: string; label?: string; type?: string; default?: unknown }) => stable([p.name, p.label || '', p.type || 'str', String(p.default ?? '')]);
  for (const p of f.params) {
    const own = mine.params.find((m) => m.name === p.name);
    if (!own) changes.push(`parameter ${p.name} added`);
    else if (param(own) !== param(p)) changes.push(`parameter ${p.name} changed`);
  }
  for (const m of mine.params) if (!f.params.some((p) => p.name === m.name)) changes.push(`parameter ${m.name} removed`);

  const outs = (list: { type: string; config: Record<string, unknown> }[]) =>
    Math.max(0, ...list.filter((n) => n.type === 'subflow-out').map((n) => Number(n.config.port) || 1));
  if (outs(typed) !== outs(mine.nodes)) changes.push(`${count(outs(typed), 'output')} instead of ${outs(mine.nodes)}`);

  const byId = new Map(mine.nodes.map((n) => [n.id, n]));
  for (const a of typed) {
    const b = byId.get(nodes.get(a.id) ?? '');
    if (!b) {
      changes.push(`${nameOf(a)} added`);
      continue;
    }
    const theirs = Object.fromEntries(Object.entries(full(a)).map(([k, v]) => [k, mapIds(v, nodes)]));
    const own = full(b);
    const { config, kept, lost } = mergeConfig(theirs, own, fields(a.type));
    const what = [...new Set([...Object.keys(config), ...Object.keys(own)])].filter((k) => !lost.includes(k) && stable(config[k]) !== stable(own[k]));
    // a password is never in a file; code that is not there may be another one
    for (const k of kept) if (fields(a.type)?.[k]?.format === 'code') what.push(`${k} (not in the file: yours is kept)`);
    for (const k of lost) what.push(`${k} (to type again)`);
    if (!!a.disabled !== !!b.disabled) what.push(a.disabled ? 'disabled' : 'enabled');
    if (what.length) changes.push(`${nameOf(b)}: ${what.join(', ')}`);
  }
  for (const b of left.values()) changes.push(`${nameOf(b)} removed`);

  const wire = (e: { source: string; output: number; target: string; service?: string; disabled?: boolean }, id: (x: string) => string) =>
    stable([id(e.source), e.service ? 0 : e.output, id(e.target), e.service ?? '', !!e.disabled]);
  const theirs = new Set(f.graph.edges.map((e) => wire(e, (x) => nodes.get(x) ?? `new ${x}`)));
  const own = new Set(mine.edges.map((e) => wire(e, (x) => x)));
  const added = [...theirs].filter((w) => !own.has(w)).length;
  const removed = [...own].filter((w) => !theirs.has(w)).length;
  if (added || removed) changes.push(`wires: ${[added && `${added} added`, removed && `${removed} removed`].filter(Boolean).join(', ')}`);
  const frames = (list: ApiGroup[] | undefined, id: (x: string) => string | undefined) =>
    stable((list ?? []).map((g) => stable([g.label ?? '', g.color ?? '', g.nodes.map((n) => id(n) ?? '?').sort()])).sort());
  if (frames(f.graph.groups, (x) => nodes.get(x)) !== frames(mine.groups, (x) => x)) changes.push('groups');
  return { changes, nodes };
}

/** Each subflow of the file with the project's one it stands for, if any, and what differs. */
export function matchSubflows(file: FileSubflow[], project: ApiSubflow[], fields: Fields): Match[] {
  const candidates = pair(file, project);
  // several of the project have the name (an earlier import made doubles): the closest one, each used once
  const taken = new Set<string>();
  const chosen = new Map<string, ApiSubflow>();
  const types = () => new Map([...chosen].map(([id, m]) => [PREFIX + id, PREFIX + m.id]));
  const uses = new Map(file.map((f) => [f.id, file.filter((g) => f.graph.nodes.some((n) => n.type === PREFIX + g.id)).map((g) => g.id)]));
  // those it uses first: their types are then known
  const order: string[] = [];
  const visit = (id: string, on: Set<string>) => {
    if (order.includes(id) || on.has(id)) return;
    for (const u of uses.get(id) ?? []) visit(u, new Set([...on, id]));
    order.push(id);
  };
  for (const f of file) visit(f.id, new Set());
  for (const id of order) {
    const f = file.find((x) => x.id === id)!;
    const best = candidates
      .get(id)!
      .filter((m) => !taken.has(m.id))
      .map((m) => ({ m, n: compare(f, m, types(), fields).changes.length }))
      .sort((a, b) => a.n - b.n)[0];
    if (!best) continue;
    chosen.set(id, best.m);
    taken.add(best.m.id);
  }
  const found = new Map<string, Match>();
  for (const id of order) {
    const f = file.find((x) => x.id === id)!;
    const mine = chosen.get(id) ?? null;
    const { changes, nodes } = mine ? compare(f, mine, types(), fields) : { changes: [], nodes: new Map<string, string>() };
    const other = (uses.get(id) ?? []).filter((u) => !found.get(u)?.same);
    for (const u of other) changes.push(`it uses “${file.find((x) => x.id === u)!.label}”, which ${chosen.has(u) ? 'differs' : 'is new'}`);
    found.set(id, { file: f, mine, changes: mine ? changes : [], same: !!mine && !changes.length, nodes });
  }
  return file.map((f) => found.get(f.id)!);
}

/** Before the user chooses: what is the same is used again, what differs is added beside. Nothing of theirs changes. */
export const firstChoices = (matches: Match[]): Record<string, Choice> =>
  Object.fromEntries(matches.filter((m) => m.mine).map((m) => [m.file.id, m.same ? 'reuse' : 'copy']));

/** What comes in: from the tab (or the file's first subflow, when it has no tab) through every subflow not reused. */
export function needed(tab: { nodes: { type: string }[] } | null, matches: Match[], choices: Record<string, Choice>): Set<string> {
  const byId = new Map(matches.map((m) => [m.file.id, m]));
  const out = new Set<string>();
  const add = (id: string) => {
    const m = byId.get(id);
    if (!m || out.has(id)) return;
    out.add(id);
    if (!m.mine || choices[id] !== 'reuse') walk(m.file.graph.nodes);
  };
  const walk = (nodes: { type: string }[]) => nodes.filter((n) => n.type.startsWith(PREFIX)).forEach((n) => add(n.type.slice(PREFIX.length)));
  if (tab) walk(tab.nodes);
  else if (matches.length) add(matches[0].file.id);
  return out;
}

/** The name of a subflow that would end up inside itself with these choices, or null. */
export function loops(matches: Match[], choices: Record<string, Choice>, used: Set<string>, project: ApiSubflow[]): string | null {
  const target = (id: string) => {
    const m = matches.find((x) => x.file.id === id);
    return m?.mine && choices[id] !== 'copy' ? m.mine.id : `file ${id}`;
  };
  const graph = new Map(project.map((s) => [s.id, { label: s.label, uses: s.nodes.filter((n) => n.type.startsWith(PREFIX)).map((n) => n.type.slice(PREFIX.length)) }]));
  for (const { file, mine } of matches) {
    if (!used.has(file.id) || (mine && choices[file.id] === 'reuse')) continue;
    const inside = file.graph.nodes.filter((n) => n.type.startsWith(PREFIX)).map((n) => target(n.type.slice(PREFIX.length)));
    graph.set(target(file.id), { label: file.label, uses: inside });
  }
  const done = new Set<string>();
  const visit = (id: string, on: string[]): string | null => {
    if (on.includes(id)) return graph.get(id)!.label;
    if (done.has(id) || !graph.has(id)) return null;
    for (const u of graph.get(id)!.uses) {
      const hit = visit(u, [...on, id]);
      if (hit !== null) return hit;
    }
    done.add(id);
    return null;
  };
  for (const id of graph.keys()) {
    const hit = visit(id, []);
    if (hit !== null) return hit;
  }
  return null;
}
