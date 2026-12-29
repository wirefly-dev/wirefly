import { SIDE_DEFAULT } from '../editor/sidewidth';

export type View = 'editor' | 'dashboard' | 'studio';
export type Theme = 'light' | 'dark';

function readTheme(): Theme {
  try {
    const t = localStorage.getItem('bn-theme');
    if (t === 'light' || t === 'dark') return t;
  } catch {}
  return window.matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light';
}

/** `#/dashboard?page=Rack&kiosk`: query part of the hash route */
function readQuery(): URLSearchParams {
  const q = location.hash.indexOf('?');
  return new URLSearchParams(q >= 0 ? location.hash.slice(q + 1) : '');
}

function readSideWidth(): number {
  try {
    const w = Number(localStorage.getItem('bn-side-width'));
    if (w > 0) return w;
  } catch {}
  return SIDE_DEFAULT;
}

function readFlag(key: string, fallback: boolean): boolean {
  try {
    const v = localStorage.getItem(key);
    if (v === '1' || v === '0') return v === '1';
  } catch {}
  return fallback;
}

function writeFlag(key: string, value: boolean) {
  try {
    localStorage.setItem(key, value ? '1' : '0');
  } catch {}
}

/** a JSON list of strings stored under `key`; [] when missing or not a list */
function readList(key: string): string[] {
  try {
    const v: unknown = JSON.parse(localStorage.getItem(key) ?? 'null');
    if (Array.isArray(v)) return v.filter((x): x is string => typeof x === 'string');
  } catch {}
  return [];
}

function writeList(key: string, value: string[]) {
  try {
    localStorage.setItem(key, JSON.stringify(value));
  } catch {}
}

function readView(): View {
  if (location.hash.startsWith('#/dashboard')) return 'dashboard';
  if (location.hash.startsWith('#/studio')) return 'studio';
  return 'editor';
}

/** a phone, or a window as narrow: the editor becomes a viewer with light adjustments */
const PHONE = '(max-width: 720px)';

class UI {
  theme = $state<Theme>(readTheme());
  phone = $state(window.matchMedia(PHONE).matches);
  view = $state<View>(readView());
  /** a dashboard account: the dashboard is the only view */
  dashboardOnly = $state(false);
  /** full-screen dashboard (a wall or rack screen): no app bar, no toolbar, rows fit the height */
  kiosk = $state(readQuery().has('kiosk'));
  /** dashboard page asked for in the URL */
  routePage = $state(readQuery().get('page'));
  /** `#/editor?node=<id>`: a link to a node, opened (then cleared) by the canvas */
  routeNode = $state(readView() === 'editor' ? readQuery().get('node') : null);
  paletteOpen = $state(false);
  importOpen = $state(false);
  /** the deploy history dialog */
  historyOpen = $state(false);
  /** the Version control dialog */
  gitOpen = $state(false);
  /** the New flow from a template dialog */
  templatesOpen = $state(false);
  /** the Manage palette dialog, open on this tab (null: closed) */
  manageTab = $state<'nodes' | 'install' | 'packs' | 'categories' | null>(null);
  settingsOpen = $state(false);
  /** the section the Settings dialog opens on */
  settingsSection = $state<'general' | 'account' | 'notifications' | 'users' | 'backup'>('general');
  sideTab = $state<'inspector' | 'debug' | 'context' | 'tests' | 'recordings' | 'health' | 'help'>('debug');
  /** node type shown in the Help tab when picked from the palette (null = follow the selection) */
  helpType = $state<string | null>(null);

  showHelp(type: string) {
    this.helpType = type;
    this.sideTab = 'help';
    this.sideOpen = true;
  }
  /** the editor's right column (Inspector, Console, Help): hidden entirely when closed; remembered */
  #sideOpen = $state(readFlag('bn-side-open', true));
  get sideOpen(): boolean {
    return this.#sideOpen;
  }
  set sideOpen(open: boolean) {
    this.#sideOpen = open;
    writeFlag('bn-side-open', open);
  }
  /** the editor's left column (the palette of nodes); remembered */
  #paletteShown = $state(readFlag('bn-palette-shown', true));
  get paletteShown(): boolean {
    return this.#paletteShown;
  }
  set paletteShown(shown: boolean) {
    this.#paletteShown = shown;
    writeFlag('bn-palette-shown', shown);
  }
  /** ids of the palette categories the user hid (left out of the palette and Ctrl+K); remembered */
  #hiddenCategories = $state(readList('bn-hidden-categories'));
  get hiddenCategories(): string[] {
    return this.#hiddenCategories;
  }
  set hiddenCategories(ids: string[]) {
    this.#hiddenCategories = ids;
    writeList('bn-hidden-categories', ids);
  }
  /** width of the editor's right column as the user dragged it (clamped to the window when shown) */
  sideWidth = $state(readSideWidth());

  setSideWidth(width: number) {
    this.sideWidth = width;
    try {
      localStorage.setItem('bn-side-width', String(width));
    } catch {}
  }

  constructor() {
    window.addEventListener('hashchange', () => {
      this.view = this.dashboardOnly ? 'dashboard' : readView();
      const q = readQuery();
      this.kiosk = q.has('kiosk');
      this.routePage = q.get('page');
      if (this.view === 'editor' && q.get('node')) this.routeNode = q.get('node');
    });
  }

  /** the address of a node: `#/editor?node=<id>` (opens its tab, selects it, centres it) */
  nodeLink(id: string): string {
    return `${location.origin}${location.pathname}#/editor?node=${encodeURIComponent(id)}`;
  }

  setView(v: View) {
    if (this.dashboardOnly && v !== 'dashboard') return;
    location.hash = `#/${v}`;
  }

  /** for a dashboard account: the dashboard, whatever the address says */
  keepToDashboard() {
    this.dashboardOnly = true;
    this.view = 'dashboard';
    if (!location.hash.startsWith('#/dashboard')) history.replaceState(null, '', '#/dashboard');
  }

  /** the dashboard full screen on one page (Escape leaves it) */
  enterKiosk(page: string) {
    location.hash = `#/dashboard?page=${encodeURIComponent(page)}&kiosk`;
  }

  toggleTheme() {
    this.theme = this.theme === 'dark' ? 'light' : 'dark';
    try {
      localStorage.setItem('bn-theme', this.theme);
    } catch {}
  }
}

export const ui = new UI();
window.matchMedia(PHONE).addEventListener?.('change', (e) => (ui.phone = e.matches));
