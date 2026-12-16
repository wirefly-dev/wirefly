// The Manage palette's calls to /api/palette/ and what follows a change (the catalog reloads,
// the Studio's file list is read again, a duplicate opens in the Studio).
import { api } from '../api';
import { loadCatalog } from '../catalog.svelte';
import { live } from '../stores/live.svelte';
import { studio } from '../stores/studio.svelte';
import { ui } from '../stores/ui.svelte';

export interface PreviewNode {
  type: string;
  label: string;
  category: string;
}

export interface PreviewProblem {
  message: string;
  line: number | null;
  kind: 'error' | 'warning';
}

export interface PreviewFile {
  file: string;
  code: string;
  ok: boolean;
  nodes: PreviewNode[];
  problems: PreviewProblem[];
}

/** Something a pack needs that the user installs by hand ([[system]] in its manifest), for this computer. */
export interface SystemNeed {
  name: string;
  why: string;
  platforms: string[] | null;
  binary: string | null;
  /** a shared library looked for (portaudio for libportaudio.so, .dylib or .dll) */
  library: string | null;
  install: Record<string, string>;
  /** the binary and the library were found on the server (null: the manifest names neither) */
  found: boolean | null;
  /** the command that installs it on this computer, when the manifest names its package here */
  command: string | null;
}

/** A pack's wirefly-pack.toml, as the server validated it. */
export interface PackManifest {
  pack: {
    name: string;
    title: string;
    version: string;
    description: string;
    license: string;
    authors: string[];
    homepage: string | null;
    wirefly: string;
    platforms: string[];
  };
  python: { package: string | null; requires: string[] };
  nodes: { files: string[] };
  system: SystemNeed[];
  downloads: { what: string; size: string; when: string | null }[];
  examples: { flows: string[] } | null;
  tests: { flows: string } | null;
}

export type CheckState = 'ok' | 'warning' | 'error' | 'skipped';

/** One check of an install or update preview, passed or failed. */
export interface PreviewCheck {
  id: string;
  label: string;
  state: CheckState;
  /** what was found, or what is wrong: one line each */
  detail: string;
}

/** What an install or an update would do, shown before the user confirms it. */
export interface Preview {
  token: string;
  kind: 'file' | 'git' | 'update';
  name: string;
  url?: string;
  ref?: string | null;
  commit?: string;
  /** update only: the files added, changed or removed */
  changed?: string[];
  /** update only: node types the update removes (flows using them will show them as unknown) */
  removed_types?: string[];
  files: PreviewFile[];
  /** git and update: the Python packages of its manifest ([python].requires), installed with it */
  requirements?: string[];
  /** git and update: its dashboard widgets (widgets/<name>.html) */
  widgets?: { name: string; size: number }[];
  /** git and update: the Python package the pack ships (a folder its nodes import) */
  package?: string | null;
  /** update only: its requirements differ from the installed ones */
  requirements_changed?: boolean;
  /** update only: Wirefly must restart to use the new requirements */
  restart?: boolean;
  /** git and update: its manifest (null when it is missing or refused) */
  manifest?: PackManifest | null;
  /** git and update: every check made, in order */
  checks?: PreviewCheck[];
  /** git and update: one line about the checks, shown by the install button */
  summary?: string;
  /** update only: the installed version and licence (null: installed before manifests) */
  previous?: { version: string; license: string } | null;
  /** no check failed (for a file: every file is ok): the install may go ahead */
  ok: boolean;
  warning: string;
}

export interface Pack {
  pack: string;
  url: string;
  ref: string | null;
  commit: string;
  /** when it was installed: seconds since the epoch */
  installed: number;
  files: string[];
  types: string[];
  problems: Record<string, PreviewProblem[]>;
  /** its Python packages ([python].requires) */
  requirements: string[];
  /** its manifest (null when it has none, or a refused one) */
  manifest: PackManifest | null;
  /** why it is not loaded here (its manifest, the Wirefly or the system it needs), or null */
  blocked: string | null;
  /** the state of those packages on this machine */
  deps: 'none' | 'installed' | 'installing' | 'failed' | 'restart';
  deps_error: string | null;
}

/** One tab of a pack's test project, as the Packs tab lists it. */
export interface PackTest {
  id: string;
  label: string;
  /** its first comment, in one paragraph */
  description: string;
  nodes: number;
  /** the lights it sets (one per check) */
  checks: number;
  /** the other test tabs it needs, imported with it */
  uses: { id: string; label: string }[];
  /** new: not in the project; imported: imported from the pack; taken: the project has a tab of that id of its own */
  state: 'new' | 'imported' | 'taken';
  detail: string;
}

export interface DuplicateResult {
  name: string;
  type: string;
  label: string;
  /** a pack node's own widget: copied into widgets/, or a project widget of that name kept */
  widget?: 'copied' | 'kept' | null;
}

const seg = (pack: string) => encodeURIComponent(pack);

/** A pack listed on wirefly.dev (Manage palette › Install). */
export interface CatalogPack {
  name: string;
  title: string;
  description: string;
  version: string;
  license: string;
  authors: string[];
  homepage: string | null;
  url: string;
  ref: string | null;
  wirefly: string;
  category: string;
  nodes: { type: string; label: string }[];
  platforms: string[];
  installed: boolean;
  /** a pack of this name is installed from another repository */
  other_source: boolean;
  runs_here: boolean;
}
export interface PackCatalog {
  packs: CatalogPack[];
  url: string;
  fetched: number | null;
  error: string;
}

export const palette = {
  previewFile: (filename: string, code: string) => api.post<Preview>('/api/palette/install/file/preview', { filename, code }),
  installFile: (token: string) => api.post<{ name: string; types: string[] }>('/api/palette/install/file', { token }),
  previewGit: (url: string, ref: string) =>
    api.post<Preview>('/api/palette/install/git/preview', ref.trim() ? { url, ref: ref.trim() } : { url }),
  installGit: (token: string) => api.post<{ pack: string; types: string[] }>('/api/palette/install/git', { token }),
  packs: () => api.get<Pack[]>('/api/palette/packs'),
  catalog: (refresh = false) => api.get<PackCatalog>(`/api/palette/catalog${refresh ? '?refresh=true' : ''}`),
  previewUpdate: (pack: string) => api.post<Preview>(`/api/palette/packs/${seg(pack)}/update/preview`),
  update: (pack: string, token: string) =>
    api.post<{ pack: string; commit: string; types: string[]; restart: boolean }>(`/api/palette/packs/${seg(pack)}/update`, { token }),
  removePack: (pack: string) => api.del<{ ok: boolean; restart: boolean }>(`/api/palette/packs/${seg(pack)}`),
  retryDeps: (pack: string) => api.post<Pack>(`/api/palette/packs/${seg(pack)}/deps/retry`),
  tests: (pack: string) => api.get<{ tabs: PackTest[] }>(`/api/palette/packs/${seg(pack)}/tests`),
  importTest: (pack: string, tab: string) =>
    api.post<{ tabs: string[]; rev: number; errors: Record<string, string> }>(`/api/palette/packs/${seg(pack)}/tests/${seg(tab)}`),
  duplicate: (type: string, label: string) => api.post<DuplicateResult>('/api/palette/duplicate', { type, label }),
};

/** The catalog and the Studio's file list, after a node was installed, updated, removed or duplicated. */
export async function afterChange(): Promise<void> {
  await Promise.allSettled([loadCatalog(), studio.refresh()]);
}

/** Open a project node file in the Node Studio (selected). */
export async function openInStudio(name: string): Promise<void> {
  ui.setView('studio');
  await studio.refresh();
  await studio.open(name);
}

/** The Studio file that defines a project node type, if the file list knows it. */
export function studioFileOf(type: string): string | null {
  return studio.files.find((f) => f.types.includes(type))?.name ?? null;
}

/** Duplicate a node into a project file, refresh, and open the copy in the Studio. */
export async function duplicateToCustomise(type: string, label: string): Promise<DuplicateResult> {
  const res = await palette.duplicate(type, label);
  await afterChange();
  live.toast(`“${res.label}” is a project node now — edit it here`, 'success', 4);
  if (res.widget === 'copied') live.toast('Its dashboard widget was copied into widgets/ too', 'info', 4);
  else if (res.widget === 'kept')
    live.toast('Its dashboard widget was not copied: the project already has one of that name, which the copy uses', 'warning', 6);
  try {
    await openInStudio(res.name);
  } catch (e) {
    live.toast(`Could not open it in the Studio: ${e instanceof Error ? e.message : e}`, 'error');
  }
  return res;
}
