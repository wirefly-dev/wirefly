/** The notifications a Notify node sent, as GET /api/account/push/sent lists them (newest first). */
export interface SentAnswer {
  action: string;
  by: string | null;
  device: string;
  time: number;
}
export interface SentNote {
  id: string;
  time: number;
  title: string;
  body: string;
  url?: string;
  tag?: string;
  devices: string[];
  actions: string[];
  answers: SentAnswer[];
}

const SEEN = 'bn-notes-seen';

/** When the list was last opened (seconds, server time of the newest seen), from this browser. */
export function readSeen(): number {
  const v = Number(localStorage.getItem(SEEN));
  return Number.isFinite(v) ? v : 0;
}
export function writeSeen(t: number) {
  localStorage.setItem(SEEN, String(t));
}

/** How many came after the last look (the badge on the bell). */
export const unread = (notes: SentNote[], seen: number) => notes.filter((n) => n.time > seen).length;

/** "Open — bob on Pixel": who tapped which button. */
export function answerText(a: SentAnswer): string {
  const who = [a.by, a.device && (a.by ? `on ${a.device}` : a.device)].filter(Boolean).join(' ');
  return who ? `${a.action} — ${who}` : a.action;
}

/** "now", "5 min", "3 h", or a date: how long ago. */
export function ago(t: number, now = Date.now() / 1000): string {
  const s = Math.max(0, now - t);
  if (s < 60) return 'now';
  if (s < 3600) return `${Math.floor(s / 60)} min`;
  if (s < 86400) return `${Math.floor(s / 3600)} h`;
  return new Date(t * 1000).toLocaleDateString(undefined, { day: 'numeric', month: 'short' });
}
