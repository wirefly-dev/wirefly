import { describe, expect, test } from 'vitest';
import { Bridge, buildSrcdoc, htmlWidgetName, publicConfig } from './htmlwidget';

const msg = (source: unknown, data: unknown) => ({ source, data }) as MessageEvent;

const OURS = '<!doctype html><meta http-equiv="Content-Security-Policy"';

describe('buildSrcdoc against hostile widgets', () => {
  const hostile = [
    '<!-- <html> --><html><body><script>fetch("http://x")</script>',
    '<html><!-- <head> --><head></head><body><script>fetch("http://x")</script>',
    '<script>//<html>\n</script><script>fetch("http://x")</script>',
    '<html><script>fetch("http://x")</script><head>',
    '<img src="http://x/a.png"><html><head></head></html>',
    '<meta http-equiv="Content-Security-Policy" content="default-src *"><html>',
  ];
  test.each(hostile)('our policy and bootstrap come before anything of the widget: %s', (html) => {
    const doc = buildSrcdoc(html, {}, 'light', 'n0nce');
    expect(doc.startsWith(OURS)).toBe(true);
    expect(doc.endsWith(html)).toBe(true); // the widget's text, untouched, after ours
    expect(doc.indexOf('window.wirefly')).toBeLessThan(doc.length - html.length);
  });
  test('a fragment mentioning <html> in a string is left as written', () => {
    const html = '<script>const s = "<html>";</script>';
    expect(buildSrcdoc(html, {}, 'light', 'n').endsWith(html)).toBe(true);
  });
});

describe('buildSrcdoc', () => {
  test('csp comes first in a fragment, the bootstrap before the widget', () => {
    const doc = buildSrcdoc('<p>hi</p>', { '--bn-bg': '#fff' }, 'light', 'n0nce');
    expect(doc).toContain("default-src 'none'");
    expect(doc.indexOf('Content-Security-Policy')).toBeLessThan(doc.indexOf('<script'));
    expect(doc.indexOf('window.wirefly')).toBeLessThan(doc.indexOf('<p>hi</p>'));
    expect(doc).toContain('--bn-bg:#fff');
    expect(doc).toContain('"n0nce"');
  });

  test('csp comes first in a full document with its own csp', () => {
    const doc = buildSrcdoc(
      '<!doctype html><html><head><meta http-equiv="Content-Security-Policy" content="default-src *"><title>t</title></head><body>x</body></html>',
      {},
      'dark',
      'n',
    );
    expect(doc.indexOf("default-src 'none'")).toBeLessThan(doc.indexOf('default-src *'));
    expect(doc.indexOf('window.wirefly')).toBeLessThan(doc.indexOf('default-src *'));
  });

  test('a full document without head gets one', () => {
    const doc = buildSrcdoc('<html><body>x</body></html>', {}, 'light', 'n');
    expect(doc.indexOf("default-src 'none'")).toBeLessThan(doc.indexOf('x</body>'));
  });

  test('no network in the policy', () => {
    const doc = buildSrcdoc('', {}, 'light', 'n');
    expect(doc).not.toContain('connect-src');
    expect(doc).toContain("img-src data: blob:");
  });
});

const N = 'n0nce';
const m = (data: Record<string, unknown>) => ({ wirefly: 1, nonce: N, ...data });

describe('Bridge', () => {
  test('only messages carrying the frame nonce count (a page the frame navigated to has none)', () => {
    const frame = {} as Window;
    const sent: unknown[] = [];
    const b = new Bridge(N, () => frame, (v) => sent.push(v));
    b.handle(msg(frame, { wirefly: 1, kind: 'send', value: 'no nonce' }));
    b.handle(msg(frame, { wirefly: 1, nonce: 'guess', kind: 'send', value: 'wrong nonce' }));
    b.handle(msg(frame, m({ kind: 'send', value: 'ok' })));
    expect(sent).toEqual(['ok']);
  });

  test('gone counts with the nonce even from a window that is no longer the frame (it has navigated)', () => {
    const frame = {} as Window;
    let gone = 0;
    const b = new Bridge(N, () => frame, () => {}, Date.now, () => {}, () => gone++);
    b.handle(msg(null, m({ kind: 'gone' })));
    b.handle(msg({}, { wirefly: 1, nonce: 'guess', kind: 'gone' }));
    b.handle(msg({}, m({ kind: 'send', value: 'x' }))); // anything else still needs the frame itself
    expect(gone).toBe(1);
  });

  test('set goes to its own callback, shares the 20 per second cap with send', () => {
    const frame = {} as Window;
    const sets: unknown[] = [];
    const sends: unknown[] = [];
    const b = new Bridge(N, () => frame, (v) => sends.push(v), () => 0, () => {}, () => {}, (topic, v) => sets.push([topic, v]));
    b.handle(msg(frame, m({ kind: 'set', topic: 'mode', value: 'digital' })));
    b.handle(msg(frame, m({ kind: 'set', value: 42 })));
    b.handle(msg(frame, m({ kind: 'set', topic: 3, value: 1 }))); // a topic is text or nothing
    expect(sets).toEqual([['mode', 'digital'], [null, 42]]);
    for (let i = 0; i < 30; i++) b.handle(msg(frame, m({ kind: 'send', value: i })));
    expect(sends.length).toBe(18);
  });

  test('the bootstrap offers wirefly.set', () => {
    expect(buildSrcdoc('', {}, 'light', 'n')).toContain("set: function (topic, value)");
  });

  test('gone: the widget left its document', () => {
    const frame = {} as Window;
    let gone = 0;
    const b = new Bridge(N, () => frame, () => {}, Date.now, () => {}, () => gone++);
    b.handle(msg(frame, m({ kind: 'gone' })));
    expect(gone).toBe(1);
  });

  test('ignores other sources and caps send at 20 per second', () => {
    const frame = {} as Window;
    const sent: unknown[] = [];
    let t = 0;
    const b = new Bridge(N, () => frame, (v) => sent.push(v), () => t);
    b.handle(msg({}, m({ kind: 'send', value: 'other' })));
    b.handle(msg(frame, { kind: 'send', value: 'no-tag' }));
    for (let i = 0; i < 25; i++) b.handle(msg(frame, m({ kind: 'send', value: i })));
    expect(sent.length).toBe(20);
    expect(sent[0]).toBe(0);
    t = 1001;
    b.handle(msg(frame, m({ kind: 'send', value: 'x' })));
    expect(sent.at(-1)).toBe('x');
  });

  test('two bridges keep their own frames', () => {
    const f1 = {} as Window;
    const f2 = {} as Window;
    const a: unknown[] = [];
    const b: unknown[] = [];
    const b1 = new Bridge(N, () => f1, (v) => a.push(v));
    const b2 = new Bridge(N, () => f2, (v) => b.push(v));
    for (const br of [b1, b2]) {
      br.handle(msg(f1, m({ kind: 'send', value: 1 })));
      br.handle(msg(f2, m({ kind: 'send', value: 2 })));
    }
    expect([a, b]).toEqual([[1], [2]]);
  });

  test('posts to the frame', () => {
    const posted: unknown[] = [];
    const frame = { postMessage: (m: unknown) => posted.push(m) } as unknown as Window;
    const b = new Bridge(N, () => frame, () => {});
    b.init(5, { a: 1 }, { '--bn-bg': '#000' }, 'dark');
    b.value(6);
    expect(posted).toEqual([
      { wirefly: 1, kind: 'init', value: 5, config: { a: 1 }, theme: { vars: { '--bn-bg': '#000' }, mode: 'dark' } },
      { wirefly: 1, kind: 'value', value: 6 },
    ]);
  });

  test('ready asks for init', () => {
    const frame = {} as Window;
    let ready = 0;
    const b = new Bridge(N, () => frame, () => {}, Date.now, () => ready++);
    b.handle(msg(frame, m({ kind: 'ready' })));
    expect(ready).toBe(1);
  });
});

describe('names and config', () => {
  test('which widget file a node shows', () => {
    expect(htmlWidgetName('html', { widget: 'house-plan' })).toBe('house-plan');
    expect(htmlWidgetName('html', { widget: '' })).toBe(null);
    expect(htmlWidgetName('html:meters/meter', {})).toBe('meters/meter');
    expect(htmlWidgetName('gauge', {})).toBe(null);
    expect(htmlWidgetName(null, {})).toBe(null);
  });

  test('password fields never reach the widget', () => {
    const schema = { properties: { label: { type: 'string' }, key: { type: 'string', format: 'password' } } };
    expect(publicConfig({ label: 'x', key: 'secret' }, schema)).toEqual({ label: 'x' });
  });
});

test('withSet: one key of an object, or the whole value', async () => {
  const { withSet } = await import('./htmlwidget');
  expect(withSet({ a: 1 }, 'b', 2)).toEqual({ a: 1, b: 2 });
  expect(withSet(5, 'b', 2)).toEqual({ b: 2 });
  expect(withSet([1], 'b', 2)).toEqual({ b: 2 });
  expect(withSet({ a: 1 }, null, 7)).toBe(7);
});
