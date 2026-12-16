// What the ui-map widget draws, from the markers its node sends: { markers: { name: { pos, trace, label?, t? } } }.

export type LatLon = [number, number];
export type Marker = { name: string; pos: LatLon; trace: LatLon[]; label?: string; t?: number };

const OSM = 'https://tile.openstreetmap.org/{z}/{x}/{y}.png';

function latLon(v: unknown): LatLon | null {
  if (!Array.isArray(v) || v.length !== 2) return null;
  const [a, b] = v;
  if (typeof a !== 'number' || typeof b !== 'number' || !Number.isFinite(a) || !Number.isFinite(b)) return null;
  if (a < -90 || a > 90 || b < -180 || b > 180) return null;
  return [a, b];
}

/** The markers of the node's value, sorted by name (so each keeps its colour); broken ones left out. */
export function markers(value: unknown): Marker[] {
  const raw = (value as { markers?: unknown } | null | undefined)?.markers;
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return [];
  const out: Marker[] = [];
  for (const [name, m] of Object.entries(raw as Record<string, unknown>)) {
    if (!m || typeof m !== 'object') continue;
    const r = m as Record<string, unknown>;
    const pos = latLon(r.pos);
    if (!pos) continue;
    const trace = Array.isArray(r.trace) ? r.trace.map(latLon).filter((p): p is LatLon => p !== null) : [];
    const marker: Marker = { name, pos, trace };
    if (typeof r.label === 'string' && r.label) marker.label = r.label;
    if (typeof r.t === 'number') marker.t = r.t;
    out.push(marker);
  }
  return out.sort((a, b) => a.name.localeCompare(b.name));
}

/** The box around the markers ([[south, west], [north, east]]), their traces too with `traces`; null when none. */
export function bounds(ms: Marker[], traces = false): [LatLon, LatLon] | null {
  const pts = ms.flatMap((m) => (traces ? [...m.trace, m.pos] : [m.pos]));
  if (!pts.length) return null;
  const lats = pts.map((p) => p[0]);
  const lons = pts.map((p) => p[1]);
  return [
    [Math.min(...lats), Math.min(...lons)],
    [Math.max(...lats), Math.max(...lons)],
  ];
}

/** "just now", "5 min ago", "3 h ago", "2 days ago": how old a position is. */
export function ago(t: number | undefined, now = Date.now()): string {
  if (typeof t !== 'number') return '';
  const s = Math.max(0, (now - t) / 1000);
  if (s < 60) return 'just now';
  if (s < 3600) return `${Math.floor(s / 60)} min ago`;
  if (s < 86400) return `${Math.floor(s / 3600)} h ago`;
  const d = Math.floor(s / 86400);
  return `${d} day${d === 1 ? '' : 's'} ago`;
}

/** OpenStreetMap's tiles (the default) are drawn darker in the dark theme; other tiles as they come. */
export function isOsm(tiles: unknown): boolean {
  return typeof tiles !== 'string' || !tiles.trim() || tiles.trim() === OSM;
}
