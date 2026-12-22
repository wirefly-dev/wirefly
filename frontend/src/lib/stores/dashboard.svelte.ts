// Dashboard layout: which widget sits where on each page.
// Each widget belongs to a ui-* node; its page comes from the node's `group`
// config, its position/size is stored in the project's dashboard.yaml.
import { api } from '../api';
import { flows } from './flows.svelte';
import { findType } from '../catalog.svelte';

export interface Placement {
  id: string; // node id
  x: number;
  y: number;
  w: number;
  h: number;
}

export const COLS = 12;

const DEFAULT_SIZE: Record<string, { w: number; h: number }> = {
  button: { w: 3, h: 1 },
  switch: { w: 3, h: 1 },
  slider: { w: 3, h: 2 },
  text: { w: 3, h: 1 },
  gauge: { w: 3, h: 3 },
  'energy-flow': { w: 4, h: 4 },
  table: { w: 6, h: 4 },
  map: { w: 6, h: 4 },
  image: { w: 4, h: 4 },
  file: { w: 4, h: 2 },
  'html:wirefly/thermostat': { w: 3, h: 5 },
  'html:wirefly/form': { w: 4, h: 5 },
  'html:wirefly/heatmap': { w: 8, h: 3 },
  'html:wirefly/status': { w: 4, h: 4 },
  chart: { w: 6, h: 3 },
  flow: { w: 6, h: 3 },
  light: { w: 3, h: 2 },
  html: { w: 4, h: 3 },
  'html:wirefly/calendar': { w: 4, h: 5 },
};

// charts that are round or wide get more room than a chart over time
const CHART_SIZE: Record<string, { w: number; h: number }> = {
  pie: { w: 4, h: 4 },
  donut: { w: 4, h: 4 },
  radar: { w: 4, h: 4 },
  funnel: { w: 4, h: 4 },
  heatmap: { w: 6, h: 4 },
  calendar: { w: 6, h: 4 },
  sankey: { w: 6, h: 4 },
  treemap: { w: 6, h: 4 },
};

let saveTimer: ReturnType<typeof setTimeout> | undefined;

class DashboardStore {
  pages = $state<string[]>(['Home']);
  page = $state('Home');
  editing = $state(false);
  layouts = $state<Record<string, Placement[]>>({});

  /** The placements of the page whose widget node still exists and still belongs to this page. */
  layout = $derived(
    (this.layouts[this.page] ?? []).filter((p) => {
      if (!flows.tabs.length) return true; // flows not loaded yet: don't hide anything
      const node = flows.findNode(p.id);
      return !!node && this.widgetOf(node.data.type) !== null && (node.data.config.group ?? 'Home') === this.page;
    }),
  );

  /** Saved pages, plus pages that widget nodes name but nobody created (e.g. imported from Node-RED). */
  knownPages = $derived.by(() => {
    const extra = new Set<string>();
    for (const n of flows.allNodes) {
      const group = n.data.config.group;
      if (this.widgetOf(n.data.type) && typeof group === 'string' && group && !this.pages.includes(group)) extra.add(group);
    }
    return [...this.pages, ...extra];
  });

  async load() {
    const data = await api.get<{ pages: string[]; layouts: Record<string, Placement[]> }>('/api/dashboard');
    this.pages = data.pages.length ? data.pages : ['Home'];
    this.layouts = data.layouts;
    if (!this.pages.includes(this.page)) this.page = this.pages[0];
  }

  /** Persist to the project (debounced). */
  private save() {
    clearTimeout(saveTimer);
    saveTimer = setTimeout(() => {
      // placements of deleted widget nodes are dropped (once the flows are known)
      const layouts: Record<string, Placement[]> = {};
      for (const [page, list] of Object.entries(this.layouts)) {
        layouts[page] = flows.tabs.length ? list.filter((p) => flows.findNode(p.id)) : list;
      }
      api.put('/api/dashboard', { pages: this.knownPages, layouts }).catch(() => {});
    }, 400);
  }

  /** Widget kind rendered for a node, if it has one that lives on a grid. */
  widgetOf(type: string): string | null {
    const w = findType(type)?.widget;
    if (w && (w === 'html' || w.startsWith('html:'))) return w;
    return w && w in DEFAULT_SIZE ? w : null;
  }

  /** ui-* nodes assigned to the current page but not placed yet. */
  get unplaced() {
    const placed = new Set(this.layout.map((p) => p.id));
    return flows.allNodes.filter(
      (n) => this.widgetOf(n.data.type) && n.data.config.group === this.page && !placed.has(n.id),
    );
  }

  collides(p: Placement, ignore: string): boolean {
    return this.layout.some(
      (o) => o.id !== ignore && p.x < o.x + o.w && p.x + p.w > o.x && p.y < o.y + o.h && p.y + p.h > o.y,
    );
  }

  move(id: string, next: Omit<Placement, 'id'>) {
    const p = { id, ...next };
    if (p.x < 0 || p.y < 0 || p.x + p.w > COLS || this.collides(p, id)) return false;
    this.layouts[this.page] = (this.layouts[this.page] ?? []).filter((o) => o.id !== id && this.layout.includes(o)).concat(p);
    this.save();
    return true;
  }

  place(id: string, type: string, config: Record<string, unknown> = {}) {
    const kind = this.widgetOf(type) ?? '';
    const size =
      (kind === 'chart' ? CHART_SIZE[String(config.kind)] : undefined) ??
      DEFAULT_SIZE[kind] ??
      DEFAULT_SIZE[kind.startsWith('html') ? 'html' : kind] ?? { w: 3, h: 2 };
    for (let y = 0; y < 100; y++) {
      for (let x = 0; x <= COLS - size.w; x++) {
        const p = { id, x, y, ...size };
        if (!this.collides(p, id)) {
          this.layouts[this.page] = [...this.layout.filter((o) => o.id !== id), p];
          this.save();
          return;
        }
      }
    }
  }

  remove(id: string) {
    this.layouts[this.page] = (this.layouts[this.page] ?? []).filter((p) => p.id !== id);
    this.save();
  }

  addPage(name: string) {
    const n = name.trim();
    if (!n || this.pages.includes(n)) return;
    this.pages = [...this.pages, n];
    this.layouts[n] = [];
    this.page = n;
    this.save();
  }

  /** Widget nodes assigned to a page: while there are some, the page comes back (knownPages). */
  widgetsOn(page: string): number {
    return flows.allNodes.filter((n) => this.widgetOf(n.data.type) && (n.data.config.group ?? 'Home') === page).length;
  }

  /** Delete an empty page (never the last one). */
  deletePage(name: string) {
    if (this.knownPages.length < 2 || this.widgetsOn(name)) return;
    this.pages = this.pages.filter((p) => p !== name);
    delete this.layouts[name];
    if (this.page === name) this.page = this.knownPages[0];
    this.save();
  }
}

export const dashboard = new DashboardStore();
