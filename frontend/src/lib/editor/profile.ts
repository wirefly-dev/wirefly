// The numbers of a profiling, for the canvas: per node, a subflow instance being the sum of what runs inside it.
export interface NodeStat {
  name: string;
  count: number;
  sent: number;
  errors: number;
  /** milliseconds, over all messages: waits included, then only the time running code */
  total: number;
  busy: number;
  /** milliseconds, the worst one: a message, then a time without letting the other nodes work */
  longest: number;
  block: number;
  /** messages waiting: the most seen, then now */
  queue: number;
  waiting: number;
}
export interface Report {
  running: boolean;
  seconds: number;
  nodes: Record<string, NodeStat>;
}

/** From here, a dashboard or a button feels it: every node waited. */
export const LONG_BLOCK = 100;

/** The numbers of a node of the canvas: its own, those of its copies in each instance (the canvas of a subflow), or, for an
 * instance, of the nodes inside it. For the nodes inside, `count` is what each handled, added up. */
export function statOf(nodes: Report['nodes'], id: string, instance: boolean): NodeStat | null {
  const found = Object.entries(nodes).filter(([k]) => k === id || k.endsWith(`~${id}`) || (instance && (k.startsWith(`${id}~`) || k.includes(`~${id}~`))));
  if (!found.length) return null;
  const sum = (key: 'count' | 'sent' | 'errors' | 'total' | 'busy' | 'waiting') => found.reduce((n, [, s]) => n + s[key], 0);
  const max = (key: 'longest' | 'block' | 'queue') => Math.max(...found.map(([, s]) => s[key]));
  return {
    name: found[0][1].name,
    count: sum('count'), sent: sum('sent'), errors: sum('errors'), total: sum('total'), busy: sum('busy'), waiting: sum('waiting'),
    longest: max('longest'), block: max('block'), queue: max('queue'),
  };
}

/** Milliseconds, readable: 0.04 ms, 3.2 ms, 140 ms, 2.5 s. */
export function ms(v: number): string {
  if (v >= 999.5) return `${(v / 1000).toFixed(v < 9950 ? 1 : 0)} s`;
  return `${v >= 9.95 ? Math.round(v) : v >= 0.095 ? v.toFixed(1) : v.toFixed(2)} ms`;
}

/** Messages over a time: per second when there is at least one, else per minute or hour. */
export function rate(count: number, seconds: number): string {
  if (!count || seconds <= 0) return '0/min';
  const each = count / seconds;
  const [v, unit] = each >= 1 ? [each, 's'] : each * 60 >= 1 ? [each * 60, 'min'] : [each * 3600, 'h'];
  return `${v >= 9.95 ? Math.round(v) : Number(v.toFixed(1))}/${unit}`;
}

/** The share (%) of a time, in seconds, that `busy` milliseconds take. */
export const share = (busy: number, seconds: number) => (seconds > 0 ? Math.min(100, busy / seconds / 10) : 0);
export const pct = (v: number) => (v > 0 && v < 0.1 ? '<0.1%' : `${v.toFixed(v < 9.95 ? 1 : 0)}%`);
