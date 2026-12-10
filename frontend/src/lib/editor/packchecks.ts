import type { CheckState, Pack, PackManifest, Preview } from './paletteactions';

/** The words beside a check's icon, for screen readers and tooltips. */
export const CHECK_WORDS: Record<CheckState, string> = {
  ok: 'passed',
  warning: 'warning',
  error: 'failed',
  skipped: 'skipped',
};

/** A pack's heading line: its title, version and licence, or its name when it has no manifest. */
export function packHeading(name: string, manifest: PackManifest | null | undefined): { title: string; version: string | null; license: string | null } {
  if (!manifest) return { title: name, version: null, license: null };
  return { title: manifest.pack.title, version: manifest.pack.version, license: manifest.pack.license };
}

/** What an update changes in the pack's version and licence (empty when nothing, or nothing known). */
export function updateChanges(p: Pick<Preview, 'previous' | 'manifest'>): string[] {
  const now = p.manifest?.pack;
  if (!now) return [];
  if (!p.previous) return [`Version ${now.version} (installed before manifests)`];
  const out: string[] = [];
  out.push(p.previous.version === now.version ? `Version ${now.version} (unchanged)` : `Version ${p.previous.version} → ${now.version}`);
  if (p.previous.license !== now.license) out.push(`Licence changes: ${p.previous.license} → ${now.license}`);
  return out;
}

/** Where the documentation explains the rules of the pack checks. */
export const CHECKS_DOCS = 'https://wirefly.dev/nodes/pack-checks/';

/** The documentation of one check (its section is the check's id), for one that failed or warned; else null. */
export function checkHelp(c: { id: string; state: CheckState }): string | null {
  return c.state === 'error' || c.state === 'warning' ? `${CHECKS_DOCS}#${c.id}` : null;
}

/** The detail of a check, one line each (none for an empty detail). */
export function detailLines(detail: string): string[] {
  return detail ? detail.split('\n') : [];
}

/** The Packs tab's line for a pack that is not loaded here, or null. */
export function blockedLabel(p: Pick<Pack, 'blocked'>): string | null {
  return p.blocked ? `Not loaded: ${p.blocked}` : null;
}
