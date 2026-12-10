// @vitest-environment jsdom
import { describe, expect, test } from 'vitest';
import { renderRich } from './richtext';

const dom = (html: string) => {
  const d = document.createElement('div');
  d.innerHTML = html;
  return d;
};

describe('renderRich: Markdown', () => {
  test('renders GitHub-flavored Markdown', () => {
    const d = dom(renderRich('**IP** `1.2.3.4`\n\n- a\n- b\n\n| k | v |\n|---|---|\n| port | 40684 |', 'markdown'));
    expect(d.querySelector('strong')?.textContent).toBe('IP');
    expect(d.querySelector('code')?.textContent).toBe('1.2.3.4');
    expect(d.querySelectorAll('li')).toHaveLength(2);
    expect(d.querySelector('td:last-child')?.textContent).toBe('40684');
  });

  test('keeps a single line break', () => {
    expect(dom(renderRich('one\ntwo', 'markdown')).querySelector('br')).not.toBeNull();
  });

  test('sanitizes raw HTML inside Markdown', () => {
    const d = dom(renderRich('hi <img src=x onerror="alert(1)"><script>alert(2)</script>', 'markdown'));
    expect(d.querySelector('script')).toBeNull();
    expect(d.querySelector('img')?.hasAttribute('onerror')).toBe(false);
  });

  test('accepts empty and non-Markdown text', () => {
    expect(renderRich('', 'markdown')).toBe('');
    expect(dom(renderRich('21.5', 'markdown')).textContent?.trim()).toBe('21.5');
  });
});

describe('renderRich: HTML', () => {
  test('keeps formatting and inline styles', () => {
    const d = dom(renderRich('<b style="color: red">on</b> <span class="x">ok</span>', 'html'));
    expect(d.querySelector('b')?.getAttribute('style')).toContain('red');
    expect(d.querySelector('span')?.textContent).toBe('ok');
  });

  const hostile: [string, string][] = [
    ['<script>alert(1)</script>', 'script'],
    ['<iframe src="https://x"></iframe>', 'iframe'],
    ['<form action="https://x"><input name=p></form>', 'form, input'],
    ['<button>x</button>', 'button'],
    ['<style>body{display:none}</style>', 'style'],
    ['<link rel=stylesheet href=https://x>', 'link'],
    ['<object data=x></object><embed src=x>', 'object, embed'],
    ['<base href="https://x/">', 'base'],
    ['<meta http-equiv=refresh content="0;url=https://x">', 'meta'],
  ];
  test.each(hostile)('removes %s', (html, selector) => {
    expect(dom(renderRich(html, 'html')).querySelector(selector)).toBeNull();
  });

  test('removes event handlers and javascript: links', () => {
    const d = dom(renderRich('<a href="javascript:alert(1)" onclick="alert(2)">x</a><div onmouseover="alert(3)">y</div>', 'html'));
    expect(d.querySelector('a')?.getAttribute('href') ?? '').not.toContain('javascript');
    expect(d.querySelector('a')?.hasAttribute('onclick')).toBe(false);
    expect(d.querySelector('div')?.hasAttribute('onmouseover')).toBe(false);
  });

  test('opens links in a new tab without an opener', () => {
    const a = dom(renderRich('<a href="https://example.com">x</a>', 'html')).querySelector('a');
    expect(a?.getAttribute('target')).toBe('_blank');
    expect(a?.getAttribute('rel')).toBe('noopener noreferrer');
  });

  test('leaves the help renderer alone (separate DOMPurify instance)', async () => {
    renderRich('<a href="https://example.com">x</a>', 'html');
    const { render } = await import('../../help/render');
    expect(dom(render('[x](https://example.com)')).querySelector('a')?.hasAttribute('target')).toBe(false);
  });
});
