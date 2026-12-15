// @vitest-environment jsdom
import { describe, expect, it, vi } from 'vitest';
import { flushSync } from 'svelte';

vi.mock('./api', () => ({
  api: {
    get: async () => [
      { type: 'pack-node', label: 'Pack node', category: 'pack', icon: 'sunset', inputs: 1, outputs: 1, config: {} },
      { type: 'odd-node', label: 'Odd node', category: 'pack', icon: 'no-such-icon', inputs: 1, outputs: 1, config: {} },
    ],
  },
}));

const { loadCatalog, typeOf } = await import('./catalog.svelte');

describe('icons loaded later (any lucide icon a pack names)', () => {
  it('a reader sees a new type, with the icon, once it is loaded', async () => {
    await loadCatalog();
    const before = typeOf('pack-node');
    const seen: unknown[] = [];
    const stop = $effect.root(() => {
      const t = $derived(typeOf('pack-node'));
      $effect(() => void seen.push(t.icon));
    });
    flushSync();
    await vi.waitFor(() => expect(typeOf('pack-node')).not.toBe(before));
    flushSync();
    expect(typeOf('pack-node').icon).not.toBe(before.icon);
    expect(seen).toEqual([before.icon, typeOf('pack-node').icon]);
    stop();
  });

  it('an unknown icon name keeps the default one', async () => {
    await loadCatalog();
    const before = typeOf('odd-node');
    await vi.waitFor(() => expect(typeOf('pack-node').icon).not.toBe(before.icon));
    expect(typeOf('odd-node').icon).toBe(before.icon);
  });
});
