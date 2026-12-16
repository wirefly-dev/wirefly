// What the Context tab shows and how it reads what is typed into it.

export type ContextScope = 'global' | 'flow' | 'node';

export interface ContextRow {
  key: string;
  value: unknown;
  /** written to disk (JSON): survives a restart of Wirefly */
  stored: boolean;
  /** the value shown is the value itself, so saving it back loses nothing */
  editable: boolean;
}

/** The text to edit a value in: JSON, indented when it is a list or an object. */
export function formatValue(value: unknown): string {
  return typeof value === 'object' && value !== null ? JSON.stringify(value, null, 2) : JSON.stringify(value);
}

/** What typed text means: JSON when it is JSON (`42`, `true`, `"a"`, `[1]`…), the text itself otherwise.
 * Blank text is refused, as is a number JSON cannot hold (`1e999`). */
export function parseValue(text: string): { ok: true; value: unknown; asText: boolean } | { ok: false; error: string } {
  const trimmed = text.trim();
  if (!trimmed) return { ok: false, error: 'Type a value: JSON, or text' };
  try {
    const value: unknown = JSON.parse(trimmed);
    if (!finite(value)) return { ok: false, error: 'This number is too large for JSON' };
    return { ok: true, value, asText: false };
  } catch {
    return { ok: true, value: text, asText: true };
  }
}

function finite(value: unknown): boolean {
  if (typeof value === 'number') return Number.isFinite(value);
  if (Array.isArray(value)) return value.every(finite);
  if (value && typeof value === 'object') return Object.values(value).every(finite);
  return true;
}

/** The API path of a context, and a key in it. */
export function contextPath(scope: ContextScope, id: string, key?: string): string {
  const q = new URLSearchParams();
  if (scope !== 'global') q.set('id', id);
  if (key !== undefined) q.set('key', key);
  const qs = q.toString();
  return `/api/context/${scope}${qs ? `?${qs}` : ''}`;
}

/** A short one-line preview of a value, for a collapsed row. */
export function preview(value: unknown, max = 60): string {
  const text = typeof value === 'string' ? JSON.stringify(value) : JSON.stringify(value) ?? String(value);
  return text.length > max ? `${text.slice(0, max - 1)}…` : text;
}
