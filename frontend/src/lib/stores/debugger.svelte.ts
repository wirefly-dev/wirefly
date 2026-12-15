// Breakpoints and the messages they hold (the server's debugger), kept up to date by the live connection.
import { SvelteSet } from 'svelte/reactivity';
import { api } from '../api';
import type { Msg } from './live.svelte';

export interface Held {
  id: number;
  /** the node it waits to enter */
  node: string;
  /** the node it comes from ('' when not from a wire) */
  source: string;
  at: number;
  msg: Msg;
}

export interface DebuggerState {
  /** counts the server's changes: an answer older than an event already applied is ignored */
  rev: number;
  breakpoints: string[];
  stepping: string[];
  held: Held[];
}

class Debugger {
  breakpoints = new SvelteSet<string>();
  held = $state<Held[]>([]);
  /** the held message shown in the bar (an index into held) */
  current = $state(0);
  private rev = -1;

  apply(s: DebuggerState) {
    if (s.rev < this.rev) return; // an answer that left before an event already applied
    this.rev = s.rev;
    this.breakpoints.clear();
    for (const b of s.breakpoints) this.breakpoints.add(b);
    this.held = s.held;
    if (this.current >= this.held.length) this.current = Math.max(0, this.held.length - 1);
  }

  /** the server's state as it is now (at start, and after a reconnection: a restarted server counts from 0) */
  async load() {
    const s = await api.get<DebuggerState>('/api/debugger');
    this.rev = -1;
    this.apply(s);
  }

  heldAt(nodeId: string): number {
    return this.held.filter((h) => h.node === nodeId).length;
  }

  async toggle(nodeId: string) {
    this.apply(await api.put<DebuggerState>(`/api/debugger/breakpoints/${encodeURIComponent(nodeId)}`, { on: !this.breakpoints.has(nodeId) }));
  }

  async go(id: number, opts: { msg?: Msg; step?: boolean } = {}) {
    this.apply(await api.post<DebuggerState>(`/api/debugger/held/${id}/continue`, opts));
  }

  async drop(id: number) {
    this.apply(await api.post<DebuggerState>(`/api/debugger/held/${id}/drop`));
  }

  async continueAll() {
    this.apply(await api.post<DebuggerState>('/api/debugger/continue'));
  }

  async clear() {
    this.apply(await api.del<DebuggerState>('/api/debugger/breakpoints'));
  }
}

export const debug = new Debugger();
