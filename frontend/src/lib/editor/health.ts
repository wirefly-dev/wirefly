// The health of the flows: what GET /api/node-health gives, and the lists the Health tab shows.
export interface NodeHealth {
  name: string;
  type: string;
  running: boolean;
  /** seconds since 1970, or null: nothing since Wirefly started */
  received: number | null;
  sent: number | null;
  error: { count: number; first: number; last: number; text: string } | null;
  status: { color: string; text: string } | null;
}
export interface Health {
  now: number;
  since: number;
  nodes: Record<string, NodeHealth>;
}
export interface Row extends NodeHealth {
  id: string;
  /** its last message, in or out */
  last: number | null;
}

/** The nodes to look at, the latest error first, then those that say something is wrong; and all of those a message went
 * through, the one silent for the longest first, those that never had any at the end. `match`: part of a name or type. */
export function healthRows(h: Health, match = ''): { wrong: Row[]; all: Row[] } {
  const q = match.trim().toLowerCase();
  const rows = Object.entries(h.nodes)
    .map(([id, n]): Row => ({ ...n, id, last: n.received === null && n.sent === null ? null : Math.max(n.received ?? 0, n.sent ?? 0) }))
    .filter((r) => !q || `${r.name} ${r.type}`.toLowerCase().includes(q));
  const wrong = rows.filter((r) => r.error || r.status?.color === 'red').sort((a, b) => (b.error?.last ?? 0) - (a.error?.last ?? 0) || a.name.localeCompare(b.name));
  const all = rows.filter((r) => r.running && r.type !== 'comment').sort((a, b) => (a.last ?? Infinity) - (b.last ?? Infinity) || a.name.localeCompare(b.name));
  return { wrong, all };
}

/** How long ago, short: now, 12 s, 5 min, 3 h, 2 d. */
export function since(seconds: number): string {
  if (seconds < 1) return 'now';
  for (const [size, unit] of [[86400, 'd'], [3600, 'h'], [60, 'min']] as const) if (seconds >= size) return `${Math.floor(seconds / size)} ${unit}`;
  return `${Math.floor(seconds)} s`;
}
