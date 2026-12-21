import { expect, test, vi } from 'vitest';

const put = vi.fn(async () => ({}));
const nodes = [{ id: 'g1', data: { type: 'ui-gauge', config: { group: 'Solar' } } }];
vi.mock('../api', () => ({ api: { get: async () => ({ pages: ['Home', 'Solar', 'Spare'], layouts: {} }), put } }));
vi.mock('./flows.svelte', () => ({ flows: { tabs: [{}], allNodes: nodes, findNode: () => undefined } }));
vi.mock('../catalog.svelte', () => ({ findType: () => ({ widget: 'gauge' }) }));

const { dashboard } = await import('./dashboard.svelte');

test('an empty page is deleted and saved; a page with widgets or the last page stays', async () => {
  vi.useFakeTimers();
  await dashboard.load();
  dashboard.page = 'Spare';

  dashboard.deletePage('Solar'); // a gauge is assigned to it
  expect(dashboard.knownPages).toEqual(['Home', 'Solar', 'Spare']);

  dashboard.deletePage('Spare');
  expect(dashboard.knownPages).toEqual(['Home', 'Solar']);
  expect(dashboard.page).toBe('Home');
  await vi.runAllTimersAsync();
  expect(put).toHaveBeenLastCalledWith('/api/dashboard', { pages: ['Home', 'Solar'], layouts: {} });

  nodes.length = 0;
  dashboard.deletePage('Solar');
  dashboard.deletePage('Home'); // the last one
  expect(dashboard.knownPages).toEqual(['Home']);
  vi.useRealTimers();
});
