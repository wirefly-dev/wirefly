// Live state of the runtime, streamed over the WebSocket (/api/ws):
// messages travelling on wires, node statuses, console entries, widget values.
import { htmlWidgets } from './htmlwidgets.svelte';
import { SvelteMap } from 'svelte/reactivity';
import { api, ApiError } from '../api';
import { flows } from './flows.svelte';
import { loadCatalog } from '../catalog.svelte';
import { aiChangeText } from './aichange';
import { packUpdates, projectSettings } from './updates.svelte';
import { updatesText, type ProjectSettings, type UpdatesSnapshot } from './packupdates';
import { ui } from './ui.svelte';
import { tests, type TestResult } from './tests.svelte';
import { profiler } from './profiler.svelte';
import { recordings, type About, type ReplayState } from './recordings.svelte';
import { debug, type DebuggerState } from './debugger.svelte';
import { auth } from './auth.svelte';
import { addPoint, type History, type PointEvent } from '../dashboard/charts/history';

export type Msg = Record<string, unknown> & { payload?: unknown; topic?: string; _msgid?: string };

export interface DebugEntry {
  id: number;
  time: Date;
  nodeId: string;
  nodeName: string;
  nodeType: string;
  tabId: string;
  tabLabel: string;
  /** 'output' = emitted by a node; 'debug' = received by a Debug node; 'error' = raised by a node */
  kind: 'output' | 'debug' | 'error';
  output: number;
  topic?: string;
  value: Msg;
  level: 'info' | 'warn' | 'error';
}

export interface Toast {
  id: number;
  text: string;
  level: 'info' | 'success' | 'warning' | 'error';
  /** a button after the text; clicking it runs the action and dismisses the toast */
  action?: { label: string; run: () => void };
}

export interface NodeStatus {
  color: 'green' | 'blue' | 'yellow' | 'red' | 'grey';
  text: string;
}

type RawEntry = Omit<DebugEntry, 'time' | 'tabLabel'> & { time: number };
type Event =
  | { t: 'snapshot'; rev: number; statuses: Record<string, NodeStatus>; values: Record<string, unknown>; series: Record<string, History>; log: RawEntry[] }
  | { t: 'batch'; events: Event[] }
  | { t: 'wire'; edge: string; msg: Msg }
  | { t: 'status'; node: string; status: NodeStatus | null }
  | { t: 'log'; entry: RawEntry }
  | { t: 'value'; node: string; value: unknown }
  | ({ t: 'point'; node: string } & PointEvent)
  | { t: 'series'; node: string; series: History }
  | { t: 'toast'; text: string; level: Toast['level']; duration?: number }
  | { t: 'notified'; id: string }
  | { t: 'deployed'; rev: number }
  | { t: 'context'; scope: 'global' | 'flow' | 'node'; id: string }
  | ({ t: 'test' } & TestResult)
  | { t: 'tests'; running: boolean }
  | ({ t: 'debugger' } & DebuggerState)
  | { t: 'recording'; recording: About | null }
  | ({ t: 'replay' } & ReplayState)
  | { t: 'profile'; running: boolean }
  | { t: 'ai-change'; id: string; tab: string; label: string; action: 'created' | 'updated' | 'deleted'; undo?: boolean }
  | { t: 'dashboard'; data: unknown }
  | { t: 'catalog' }
  | { t: 'widget-file'; name: string }
  | { t: 'pack-updates'; data: UpdatesSnapshot }
  | { t: 'settings'; data: ProjectSettings };

const MAX_ENTRIES = 500;
let toastSeq = 0;

class Live {
  connected = $state(false);
  /** edgeId -> timestamp of the last message that travelled on it */
  pulses = new SvelteMap<string, number>();
  /** edgeId -> last message (shown on hover) */
  lastMsg = new SvelteMap<string, Msg>(); // reactive: an open peek follows the new messages
  status = new SvelteMap<string, NodeStatus>();
  /** nodeId -> current widget value (shared by every dashboard client) */
  values = new SvelteMap<string, unknown>();
  /** nodeId -> chart history, series by series */
  history = new SvelteMap<string, History>();
  debug = $state<DebugEntry[]>([]);
  toasts = $state<Toast[]>([]);
  /** counts the notifications sent (or answered) since the page loaded: the bell reloads its list on it */
  notified = $state(0);
  /** scope:id → how many times that context changed (the Context tab reads it again on a change) */
  contextRev = new SvelteMap<string, number>();

  private ws: WebSocket | null = null;
  private retry = 500;

  connect() {
    const proto = location.protocol === 'https:' ? 'wss' : 'ws';
    const ws = new WebSocket(`${proto}://${location.host}/api/ws`);
    this.ws = ws;
    ws.onopen = () => {
      this.connected = true;
      this.retry = 500;
    };
    ws.onmessage = (e) => this.handle(JSON.parse(e.data) as Event);
    ws.onclose = (e) => {
      this.connected = false;
      this.ws = null;
      if (e.code === 4401 || e.code === 4403) {
        // the account was signed out, removed or changed role: start again as what it is now (the sign-in
        // page, or the dashboard). Once a minute at most, in case the server keeps refusing.
        const last = Number(sessionStorage.getItem('wirefly-live-reload') ?? 0);
        if (Date.now() - last > 60_000) {
          sessionStorage.setItem('wirefly-live-reload', String(Date.now()));
          location.reload();
          return;
        }
      }
      setTimeout(() => this.connect(), this.retry);
      this.retry = Math.min(this.retry * 2, 8000);
    };
  }

  private handle(ev: Event) {
    switch (ev.t) {
      case 'batch': {
        const entries: DebugEntry[] = [];
        for (const sub of ev.events) {
          if (sub.t === 'log') entries.push(this.entry(sub.entry));
          else this.handle(sub);
        }
        if (entries.length) this.debug = [...this.debug, ...entries].slice(-MAX_ENTRIES);
        break;
      }
      case 'snapshot':
        debug.load().catch(() => {}); // (re)connected: the breakpoints as the server has them
        recordings.load().catch(() => {});
        this.status.clear();
        for (const [k, v] of Object.entries(ev.statuses)) this.status.set(k, v);
        this.values.clear();
        for (const [k, v] of Object.entries(ev.values)) this.values.set(k, v);
        this.history.clear();
        for (const [k, v] of Object.entries(ev.series)) this.history.set(k, v);
        this.debug = ev.log.map((e) => this.entry(e));
        break;
      case 'wire':
        this.pulses.set(ev.edge, performance.now());
        this.lastMsg.set(ev.edge, ev.msg);
        break;
      case 'status':
        if (ev.status) this.status.set(ev.node, ev.status);
        else this.status.delete(ev.node);
        break;
      case 'log':
        this.debug = [...this.debug.slice(-(MAX_ENTRIES - 1)), this.entry(ev.entry)];
        break;
      case 'value':
        this.values.set(ev.node, ev.value);
        break;
      case 'series':
        this.history.set(ev.node, ev.series);
        break;
      case 'point': {
        // the window counts from the point's own time: the server's clock, not the browser's
        this.history.set(ev.node, addPoint(this.history.get(ev.node), ev, ev.point.t));
        break;
      }
      case 'deployed':
        flows.deployedElsewhere(ev.rev);
        tests.deployed();
        break;
      case 'test': {
        const { t: _event, ...result } = ev;
        tests.changed(result);
        break;
      }
      case 'tests':
        tests.running = ev.running;
        break;
      case 'debugger':
        debug.apply(ev);
        break;
      case 'profile':
        profiler.changed();
        break;
      case 'recording':
        recordings.recordingChanged(ev.recording);
        break;
      case 'replay':
        recordings.replayChanged(ev).catch(() => {});
        break;
      case 'context':
        // what a node keeps changed: the Context tab reads it again if it shows it
        this.contextRev.set(`${ev.scope}:${ev.id}`, (this.contextRev.get(`${ev.scope}:${ev.id}`) ?? 0) + 1);
        break;
      case 'catalog':
        // a node was saved/removed in the Node Studio
        loadCatalog().catch(() => {});
        break;
      case 'toast':
        this.toast(ev.text, ev.level, ev.duration);
        break;
      case 'notified':
        this.notified++;
        break;
      case 'widget-file':
        htmlWidgets.changed(ev.name);
        break;
      case 'pack-updates':
        this.announceUpdates(packUpdates.set(ev.data));
        break;
      case 'settings':
        projectSettings.values = ev.data;
        break;
      case 'ai-change': {
        if (ev.undo) break; // an undo: the window that asked says "Undone", and nothing more is undoable
        const changeId = ev.id;
        this.toast(aiChangeText(ev), 'success', undefined, {
          label: 'Undo',
          run: () => this.undoAiChange(changeId),
        });
        break;
      }
    }
  }

  private async undoAiChange(changeId: string) {
    try {
      await api.post(`/api/ai/undo/${encodeURIComponent(changeId)}`);
      this.toast('Undone', 'success');
    } catch (e) {
      if (e instanceof ApiError && e.status === 409) this.toast("Can't undo: the tab changed since", 'warning');
      else this.toast(`Undo failed: ${e instanceof Error ? e.message : e}`, 'error');
    }
  }

  private entry(e: RawEntry): DebugEntry {
    return { ...e, time: new Date(e.time), tabLabel: flows.tabs.find((t) => t.id === e.tabId)?.label ?? '' };
  }

  // ---------- actions ----------

  /** A dashboard widget was used. The new value comes back through the WebSocket. */
  widgetInput(nodeId: string, value: unknown) {
    if (!auth.canAct) return;
    // optimistic update so the widget feels instant
    if (typeof value !== 'boolean' || this.values.has(nodeId)) this.values.set(nodeId, value);
    api.post(`/api/widgets/${nodeId}`, { value }).catch((e) => this.toast(`Widget: ${e.message}`, 'error'));
  }

  /** An HTML widget sent an interaction: no optimistic update (what it sends is not its value). */
  widgetSend(nodeId: string, value: unknown) {
    if (!auth.canAct) return;
    api.post(`/api/widgets/${nodeId}`, { value }).catch((e) => this.toast(`Widget: ${e.message}`, 'error'));
  }

  /** An HTML widget changed the value it shows (wirefly.set): the node keeps it, every screen gets it back. */
  widgetSet(nodeId: string, topic: string | null, value: unknown) {
    if (!auth.canAct) return;
    api.post(`/api/widgets/${nodeId}/state`, { topic, value }).catch((e) => this.toast(`Widget: ${e.message}`, 'error'));
  }

  /** Inject button on the node itself. */
  inject(nodeId: string) {
    api.post(`/api/nodes/${nodeId}/inject`).catch(() => this.toast('Deploy the flow first to inject', 'warning'));
  }

  /** Packs with an update this browser has not heard of: one toast, which opens the Packs tab. */
  announceUpdates(packs: string[]) {
    if (!packs.length) return;
    this.toast(updatesText(packs), 'info', 12, { label: 'Show', run: () => (ui.manageTab = 'packs') });
  }

  /** A toast with an action stays 10 s (unless `seconds` says otherwise) so there is time to click it. */
  toast(text: string, level: Toast['level'] = 'info', seconds?: number, action?: Toast['action']) {
    const t: Toast = { id: toastSeq++, text, level, action };
    this.toasts = [...this.toasts, t];
    const ms = (seconds ?? (action ? 10 : 4.2)) * 1000;
    setTimeout(() => this.dismiss(t.id), ms);
  }

  dismiss(id: number) {
    this.toasts = this.toasts.filter((x) => x.id !== id);
  }

  clearDebug() {
    this.debug = [];
  }
}

export const live = new Live();
