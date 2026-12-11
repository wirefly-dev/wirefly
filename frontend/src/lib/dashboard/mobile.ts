// The dashboard on a phone: two columns of 44 px rows, built from the desktop layout.
//
// A widget of a quarter of the page or less takes one column, a wider one both. The widgets keep the
// order of the page (top to bottom, then left to right), each in the first free place from the top,
// so small widgets pair up beside a taller one. A small widget left without a neighbour takes the
// whole width instead of leaving a hole.
//
// Heights: a one-row widget gets two rows (the height of a desktop row); a taller one less than on the
// desktop, its width having shrunk too.

export type Cell = { x: number; y: number; w: number; h: number };
export type Placed<T> = T & { col: number; row: number; cols: number; rows: number };

export function mobileRows(h: number, full: boolean): number {
  if (h <= 1) return 2;
  return full ? Math.max(2, Math.ceil(1.6 * h)) : h + 1;
}

function place<T extends Cell & { id: string }>(items: T[], full: Set<string>): Placed<T>[] {
  const taken: boolean[][] = [];
  const free = (r: number, c: number) => !taken[r]?.[c];
  const out: Placed<T>[] = [];
  for (const it of items) {
    const cols = full.has(it.id) ? 2 : 1;
    const rows = mobileRows(it.h, cols === 2);
    let at: [number, number] | null = null;
    for (let r = 0; !at; r++) {
      for (let c = 0; c + cols <= 2 && !at; c++) {
        let fits = true;
        for (let dr = 0; dr < rows && fits; dr++) for (let dc = 0; dc < cols && fits; dc++) fits = free(r + dr, c + dc);
        if (fits) at = [r, c];
      }
    }
    const [row, col] = at;
    for (let dr = 0; dr < rows; dr++) for (let dc = 0; dc < cols; dc++) (taken[row + dr] ??= [])[col + dc] = true;
    out.push({ ...it, col, row, cols, rows });
  }
  return out;
}

export function mobileLayout<T extends Cell & { id: string }>(layout: T[], pageCols: number): Placed<T>[] {
  const items = [...layout].sort((a, b) => a.y - b.y || a.x - b.x);
  const full = new Set(items.filter((p) => p.w > pageCols / 4).map((p) => p.id));
  for (;;) {
    const placed = place(items, full);
    // a one-column widget with nothing at all beside it: the whole width
    const alone = placed.find(
      (p) =>
        p.cols === 1 &&
        !placed.some((q) => q !== p && q.col !== p.col && q.row < p.row + p.rows && p.row < q.row + q.rows),
    );
    if (!alone) return placed;
    full.add(alone.id);
  }
}
