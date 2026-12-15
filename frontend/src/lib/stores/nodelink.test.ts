// @vitest-environment jsdom
import { beforeAll, describe, expect, test } from 'vitest';

// ui.svelte reads the system theme, which jsdom does not have
window.matchMedia = ((q: string) => ({ matches: false, media: q })) as unknown as typeof window.matchMedia;

let ui: typeof import('./ui.svelte').ui;

beforeAll(async () => {
  history.replaceState(null, '', '/#/editor?node=first');
  ({ ui } = await import('./ui.svelte'));
});

function go(hash: string) {
  location.hash = hash;
  window.dispatchEvent(new HashChangeEvent('hashchange'));
}

describe('a link to a node', () => {
  test('the address at start names the node', () => {
    expect(ui.view).toBe('editor');
    expect(ui.routeNode).toBe('first');
  });

  test('a later address too, in the editor only', () => {
    ui.routeNode = null;
    go('#/editor?node=n%201');
    expect(ui.routeNode).toBe('n 1');
    ui.routeNode = null;
    go('#/dashboard?node=x');
    expect(ui.routeNode).toBeNull();
    go('#/editor');
    expect(ui.routeNode).toBeNull();
  });

  test('the link of a node', () => {
    expect(ui.nodeLink('a b/c')).toBe(`${location.origin}${location.pathname}#/editor?node=a%20b%2Fc`);
  });
});
