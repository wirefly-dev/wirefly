// Pack updates and the project's settings, as the server gives them (GET /api/palette/updates, /api/settings).

export type PackUpdatesEvery = 'off' | '1h' | '6h' | '1d' | '7d';

export interface ProjectSettings {
  pack_updates: PackUpdatesEvery;
  /** commit the project to its git repository after each deploy */
  git_autocommit: boolean;
  /** back the project up every night, in its backups/ folder */
  nightly_backup: boolean;
}

export const EVERY_CHOICES: { id: PackUpdatesEvery; label: string }[] = [
  { id: 'off', label: 'Never' },
  { id: '1h', label: 'Every hour' },
  { id: '6h', label: 'Every 6 hours' },
  { id: '1d', label: 'Every day' },
  { id: '7d', label: 'Every week' },
];

export interface PackUpdate {
  installed: string;
  /** the newest commit of its branch on the repository (null: not checked yet, or not found) */
  latest: string | null;
  error: string | null;
  available: boolean;
}

export interface UpdatesSnapshot {
  /** when the repositories were last asked: seconds since the epoch */
  checked: number | null;
  checking: boolean;
  /** seconds between two checks (null: never) */
  every: number | null;
  packs: Record<string, PackUpdate>;
}

/**
 * The updates not announced yet in this browser (one toast per pack and commit), and the memory of the
 * announced ones to keep: a pack whose update is gone (installed, removed) leaves it.
 */
export function freshUpdates(snap: UpdatesSnapshot, announced: Record<string, string>): { fresh: string[]; announced: Record<string, string> } {
  const keep: Record<string, string> = {};
  const fresh: string[] = [];
  for (const [pack, u] of Object.entries(snap.packs)) {
    if (!u.available || !u.latest) continue;
    keep[pack] = u.latest;
    if (announced[pack] !== u.latest) fresh.push(pack);
  }
  return { fresh, announced: keep };
}

/** The toast for updates just found. */
export function updatesText(packs: string[]): string {
  if (packs.length === 1) return `Update available for pack “${packs[0]}”`;
  return `Updates available for ${packs.length} packs: ${packs.join(', ')}`;
}

/** When the last check was, in words: "just now", "5 min ago", "3 h ago", "2 days ago", "never". */
export function checkedText(checked: number | null, now = Date.now() / 1000): string {
  if (checked === null) return 'never';
  const s = Math.max(0, now - checked);
  if (s < 60) return 'just now';
  if (s < 3600) return `${Math.floor(s / 60)} min ago`;
  if (s < 86400) return `${Math.floor(s / 3600)} h ago`;
  const d = Math.floor(s / 86400);
  return `${d} day${d === 1 ? '' : 's'} ago`;
}
