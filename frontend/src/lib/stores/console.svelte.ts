// Filters of the debug console, shared so other parts of the UI
// (e.g. the Inspector's "Show messages") can drive it.
import { SvelteSet } from 'svelte/reactivity';
import { ui } from './ui.svelte';
import type { DebugEntry } from './live.svelte';

const NEWEST_FIRST = 'bn-console-newest-first';

function readNewestFirst(): boolean {
  try {
    return localStorage.getItem(NEWEST_FIRST) === '1';
  } catch {
    return false;
  }
}

class ConsoleFilter {
  /** 'all' = every node output; 'debug' = only what Debug nodes receive */
  source = $state<'all' | 'debug'>('all');
  /** selected node ids — empty means "all nodes" */
  nodes = new SvelteSet<string>();
  text = $state('');
  currentFlowOnly = $state(false);
  /** display order, not a filter: newest message on top instead of at the bottom (kept in this browser) */
  #newestFirst = $state(readNewestFirst());

  get newestFirst(): boolean {
    return this.#newestFirst;
  }

  set newestFirst(v: boolean) {
    this.#newestFirst = v;
    try {
      localStorage.setItem(NEWEST_FIRST, v ? '1' : '0');
    } catch {}
  }

  /** the entries in display order */
  ordered<T>(entries: T[]): T[] {
    return this.newestFirst ? [...entries].reverse() : entries;
  }

  get active(): boolean {
    return this.nodes.size > 0 || this.text !== '' || this.currentFlowOnly || this.source !== 'all';
  }

  matches(d: DebugEntry, activeTabId: string): boolean {
    if (this.source === 'debug' && d.kind !== 'debug') return false;
    if (this.currentFlowOnly && d.tabId !== activeTabId) return false;
    if (this.nodes.size && !this.nodes.has(d.nodeId)) return false;
    if (this.text) {
      const q = this.text.toLowerCase();
      const hay = `${d.nodeName} ${d.topic ?? ''} ${JSON.stringify(d.value.payload ?? '')}`.toLowerCase();
      if (!hay.includes(q)) return false;
    }
    return true;
  }

  /** Show only this node's messages in the console. */
  only(nodeId: string) {
    this.nodes.clear();
    this.nodes.add(nodeId);
    this.source = 'all';
    ui.sideTab = 'debug';
    ui.sideOpen = true;
  }

  reset() {
    this.nodes.clear();
    this.text = '';
    this.currentFlowOnly = false;
    this.source = 'all';
  }
}

export const consoleFilter = new ConsoleFilter();
