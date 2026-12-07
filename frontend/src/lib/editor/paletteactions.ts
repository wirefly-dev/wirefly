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
  /** git and update: the Python packages of its requirements.txt, installed with it */
  requirements?: string[];
  /** git and update: its dashboard widgets (widgets/<name>.html) */
  widgets?: { name: string; size: number }[];
  /** git and update: the Python package the pack ships (a folder its nodes import) */
  package?: string | null;
  /** update only: its requirements differ from the installed ones */
  requirements_changed?: boolean;
  /** update only: Wirefly must restart to use the new requirements */
  restart?: boolean;
  /** every file is ok and nothing clashes: the install may go ahead */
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
  /** its requirements.txt (Python packages) */
  requirements: string[];
  /** the state of those packages on this machine */
  deps: 'none' | 'installed' | 'installing' | 'failed' | 'restart';
  deps_error: string | null;
}

export interface DuplicateResult {
  name: string;
  type: string;
  label: string;
  /** a pack node's own widget: copied into widgets/, or a project widget of that name kept */
  widget?: 'copied' | 'kept' | null;
}

const seg = (pack: string) => encodeURIComponent(pack);

export const palette = {
  previewFile: (filename: string, code: string) => api.post<Preview>('/api/palette/install/file/preview', { filename, code }),
  installFile: (token: string) => api.post<{ name: string; types: string[] }>('/api/palette/install/file', { token }),
  previewGit: (url: string, ref: string) =>
    api.post<Preview>('/api/palette/install/git/preview', ref.trim() ? { url, ref: ref.trim() } : { url }),
  installGit: (token: string) => api.post<{ pack: string; types: string[] }>('/api/palette/install/git', { token }),
  packs: () => api.get<Pack[]>('/api/palette/packs'),
  previewUpdate: (pack: string) => api.post<Preview>(`/api/palette/packs/${seg(pack)}/update/preview`),
  update: (pack: string, token: string) =>
    api.post<{ pack: string; commit: string; types: string[]; restart: boolean }>(`/api/palette/packs/${seg(pack)}/update`, { token }),
  removePack: (pack: string) => api.del<{ ok: boolean; restart: boolean }>(`/api/palette/packs/${seg(pack)}`),
  retryDeps: (pack: string) => api.post<Pack>(`/api/palette/packs/${seg(pack)}/deps/retry`),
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
