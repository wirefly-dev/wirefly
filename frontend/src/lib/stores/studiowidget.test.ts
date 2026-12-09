import { afterEach, expect, test, vi } from 'vitest';
import { studio } from './studio.svelte';

// the real live store pulls in the UI store, which reads window and location
vi.mock('./live.svelte', () => ({ live: {} }));

afterEach(() => vi.unstubAllGlobals());

test('clicking the widget being edited keeps its unsaved changes', async () => {
  const fetch = vi.fn(async () => new Response(JSON.stringify({ html: '<p>saved</p>' }), { status: 200 }));
  vi.stubGlobal('fetch', fetch);
  await studio.openWidget('plan');
  studio.html = '<p>edited, not saved</p>';
  fetch.mockClear();
  await studio.openWidget('plan');
  expect(studio.html).toBe('<p>edited, not saved</p>');
  expect(fetch).not.toHaveBeenCalled();
});
