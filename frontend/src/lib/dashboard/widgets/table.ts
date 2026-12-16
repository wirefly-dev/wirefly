// What the ui-table widget shows, from the rows its node sends: columns, sorting, search, cell text.

export type Row = Record<string, unknown>;
export type Column = { field: string; title: string };
export type Sort = { field: string; desc: boolean } | null;

/** `name, state:State, stats.cpu:CPU %` → columns; empty: every field of the rows, in order of appearance. */
export function columns(spec: unknown, rows: Row[]): Column[] {
  const text = typeof spec === 'string' ? spec : '';
  const given: Column[] = [];
  for (const part of text.split(',')) {
    if (!part.trim()) continue;
    const i = part.indexOf(':');
    const field = (i < 0 ? part : part.slice(0, i)).trim();
    const title = i < 0 ? '' : part.slice(i + 1).trim();
    if (field) given.push({ field, title: title || field });
  }
  if (given.length) return given;
  const seen = new Set<string>();
  for (const r of rows.slice(0, 200)) for (const k of Object.keys(r)) seen.add(k);
  return [...seen].map((k) => ({ field: k, title: k }));
}

/** The value at a dotted path of a row (`stats.cpu`); a field with a dot in its own name is found first. */
export function cell(row: Row, field: string): unknown {
  if (field in row) return row[field];
  let v: unknown = row;
  for (const k of field.split('.')) {
    if (v === null || typeof v !== 'object' || !(k in (v as object))) return undefined;
    v = (v as Record<string, unknown>)[k];
  }
  return v;
}

/** The text of a cell: ✓ / ✗ for booleans, JSON for objects, empty for nothing. */
export function text(v: unknown): string {
  if (v === undefined || v === null) return '';
  if (typeof v === 'boolean') return v ? '✓' : '✗';
  if (typeof v === 'number') return Number.isInteger(v) ? String(v) : String(Math.round(v * 1000) / 1000);
  if (typeof v === 'object') return JSON.stringify(v);
  return String(v);
}

/** `-cpu` → sort by cpu, descending; empty → none. */
export function parseSort(spec: unknown): Sort {
  const s = typeof spec === 'string' ? spec.trim() : '';
  if (!s || s === '-') return null;
  return s.startsWith('-') ? { field: s.slice(1).trim(), desc: true } : { field: s, desc: false };
}

/** A click on a header: ascending, then descending, then the rows' own order. */
export function nextSort(current: Sort, field: string): Sort {
  if (!current || current.field !== field) return { field, desc: false };
  return current.desc ? null : { field, desc: true };
}

const collator = new Intl.Collator(undefined, { numeric: true, sensitivity: 'base' });

/** Numbers before text, text in natural order (`disk2` before `disk10`), empty cells always last. */
function compare(a: unknown, b: unknown): number {
  const ea = a === undefined || a === null || a === '';
  const eb = b === undefined || b === null || b === '';
  if (ea || eb) return ea === eb ? 0 : ea ? 1 : -1;
  if (typeof a === 'number' && typeof b === 'number') return a - b;
  if (typeof a === 'number') return -1;
  if (typeof b === 'number') return 1;
  return collator.compare(text(a), text(b));
}

export type Shown = { row: Row; index: number };

/** The rows to draw, with their index in the node's list: those containing `query` (in a shown
 *  column, any case), sorted. A stable sort: equal rows keep their order. */
export function visible(rows: Row[], cols: Column[], query: string, sort: Sort): Shown[] {
  const q = query.trim().toLowerCase();
  let out = rows.map((row, index) => ({ row, index }));
  if (q) out = out.filter(({ row }) => cols.some((c) => text(cell(row, c.field)).toLowerCase().includes(q)));
  if (sort) {
    const sign = sort.desc ? -1 : 1;
    out.sort((x, y) => {
      const a = cell(x.row, sort.field);
      const b = cell(y.row, sort.field);
      const empty = (v: unknown) => v === undefined || v === null || v === '';
      if (empty(a) || empty(b)) return compare(a, b); // empty last, whichever the direction
      return sign * compare(a, b) || x.index - y.index;
    });
  }
  return out;
}

/** Whether a column holds numbers (aligned right): every value given is a number. */
export function numeric(rows: Row[], field: string): boolean {
  let any = false;
  for (const r of rows.slice(0, 200)) {
    const v = cell(r, field);
    if (v === undefined || v === null || v === '') continue;
    if (typeof v !== 'number') return false;
    any = true;
  }
  return any;
}
