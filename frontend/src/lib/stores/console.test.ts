// @vitest-environment jsdom
import { beforeEach, describe, expect, test, vi } from 'vitest';

// ui.svelte (imported by the store) reads the system theme, which jsdom does not have
window.matchMedia = ((q: string) => ({ matches: false, media: q })) as unknown as typeof window.matchMedia;

async function fresh() {
  vi.resetModules();
  return (await import('./console.svelte')).consoleFilter;
}

describe('console order', () => {
  beforeEach(() => localStorage.clear());

  test('newest at the bottom by default', async () => {
    const f = await fresh();
    expect(f.newestFirst).toBe(false);
    expect(f.ordered([1, 2, 3])).toEqual([1, 2, 3]);
  });

  test('newest first reverses the display order without touching the list', async () => {
    const f = await fresh();
    f.newestFirst = true;
    const entries = [1, 2, 3];
    expect(f.ordered(entries)).toEqual([3, 2, 1]);
    expect(entries).toEqual([1, 2, 3]);
  });

  test('the choice is kept in this browser', async () => {
    (await fresh()).newestFirst = true;
    expect(localStorage.getItem('bn-console-newest-first')).toBe('1');
    expect((await fresh()).newestFirst).toBe(true);
  });

  test('it is a display preference, not a filter: Reset filters keeps it', async () => {
    const f = await fresh();
    f.newestFirst = true;
    expect(f.active).toBe(false);
    f.reset();
    expect(f.newestFirst).toBe(true);
  });
});
