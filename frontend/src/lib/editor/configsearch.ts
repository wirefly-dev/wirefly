// Ctrl+K › "In settings": where a text is used in the nodes' settings (a topic, a variable, a piece of code…),
// in every flow and subflow.

export interface SearchNode {
  id: string;
  type: string;
  config: Record<string, unknown>;
}
export interface SearchTab {
  id: string;
  label: string;
  nodes: SearchNode[];
}
export interface ConfigHit {
  tab: SearchTab;
  node: SearchNode;
  /** the setting's key (its title is the caller's to find) */
  field: string;
  /** the matched text with some context, on one line */
  snippet: string;
}

const CONTEXT = 24;

/** The text of a setting's value: strings as they are, anything else as JSON. */
function textOf(value: unknown): string {
  if (typeof value === 'string') return value;
  if (value === null || value === undefined || typeof value === 'boolean') return '';
  try {
    return JSON.stringify(value);
  } catch {
    return '';
  }
}

/** `text` around its first match of `q` (lowercase), on one line, "…" where cut. */
export function snippetOf(text: string, at: number, length: number): string {
  const start = Math.max(0, at - CONTEXT);
  const end = Math.min(text.length, at + length + CONTEXT);
  const middle = text.slice(start, end).replace(/\s+/g, ' ').trim();
  return `${start > 0 ? '…' : ''}${middle}${end < text.length ? '…' : ''}`;
}

/** Every node setting containing `query` (case ignored, 2 characters at least), the name field aside. */
export function searchConfigs(tabs: SearchTab[], query: string, limit = 30): ConfigHit[] {
  const q = query.trim().toLowerCase();
  if (q.length < 2) return [];
  const hits: ConfigHit[] = [];
  for (const tab of tabs) {
    for (const node of tab.nodes) {
      for (const [field, value] of Object.entries(node.config)) {
        if (field === 'name') continue; // "Go to node" finds names
        const text = textOf(value);
        const at = text.toLowerCase().indexOf(q);
        if (at < 0) continue;
        hits.push({ tab, node, field, snippet: snippetOf(text, at, q.length) });
        if (hits.length >= limit) return hits;
      }
    }
  }
  return hits;
}
