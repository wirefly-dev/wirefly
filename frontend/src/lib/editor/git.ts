// The Version control dialog: what GET /api/git gives, and small helpers (unit tested).

export type Change = 'added' | 'modified' | 'deleted' | 'renamed';

export interface GitStatus {
  available: boolean;
  repository: boolean;
  own?: boolean;
  toplevel?: string;
  branch?: string;
  commits?: boolean;
  remote?: string;
  upstream?: boolean;
  ahead?: number;
  behind?: number;
  changes: { path: string; change: Change }[];
  tracked_secrets: string[];
  log: { sha: string; short: string; author: string; time: number; subject: string }[];
}

export function changeMark(change: Change): string {
  return { added: '+', modified: '~', deleted: '−', renamed: '→' }[change];
}

/** "just now", "5 min ago", "3 h ago", "2 days ago", then the date. `now` in seconds (for tests). */
export function ago(time: number, now = Date.now() / 1000): string {
  const s = Math.max(0, now - time);
  if (s < 60) return 'just now';
  if (s < 3600) return `${Math.floor(s / 60)} min ago`;
  if (s < 86400) return `${Math.floor(s / 3600)} h ago`;
  if (s < 7 * 86400) {
    const d = Math.floor(s / 86400);
    return `${d} day${d > 1 ? 's' : ''} ago`;
  }
  return new Date(time * 1000).toLocaleDateString();
}
