/** A palette category: a built-in one, or one a pack brings (any lowercase id, e.g. `docker`). */
export type Category = BuiltinCategory | (string & {});
export type BuiltinCategory =
  | 'common'
  | 'function'
  | 'logic'
  | 'network'
  | 'home'
  | 'parser'
  | 'sequence'
  | 'dashboard'
  | 'storage'
  | 'desktop'
  | 'voice'
  | 'servers'
  | 'subflows';

export const BUILTIN: { id: BuiltinCategory; label: string }[] = [
  { id: 'common', label: 'Common' },
  { id: 'function', label: 'Function' },
  { id: 'logic', label: 'Logic' },
  { id: 'network', label: 'Network' },
  { id: 'home', label: 'Home' },
  { id: 'parser', label: 'Parser' },
  { id: 'sequence', label: 'Sequence' },
  { id: 'dashboard', label: 'Dashboard' },
  { id: 'storage', label: 'Storage' },
  { id: 'desktop', label: 'Desktop' },
  { id: 'voice', label: 'Voice' },
  { id: 'servers', label: 'Servers' },
  { id: 'subflows', label: 'Subflows' },
];

/** A category's name: `docker` → Docker, `home-lab` → Home lab. */
export const categoryLabel = (id: string) => (id.charAt(0).toUpperCase() + id.slice(1)).replaceAll('-', ' ');

/**
 * The palette's categories for these node types, in order: the built-in ones, then those the packs bring
 * (alphabetical, named after their id), with Servers and Subflows last. A built-in category without nodes
 * stays listed (Manage palette shows it); a pack's appears only while one of its nodes is installed.
 */
export function categoriesFor(types: readonly { category: string }[]): { id: Category; label: string }[] {
  const known = new Set<string>(BUILTIN.map((c) => c.id));
  const extra = [...new Set(types.map((t) => t.category))]
    .filter((id) => id && !known.has(id))
    .sort()
    .map((id) => ({ id, label: categoryLabel(id) }));
  const last = BUILTIN.findIndex((c) => c.id === 'servers');
  return [...BUILTIN.slice(0, last), ...extra, ...BUILTIN.slice(last)];
}
