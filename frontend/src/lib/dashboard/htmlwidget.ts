// HTML widgets: a widget file shown in a sandboxed iframe, talking to Wirefly by postMessage.
//
// The frame is `sandbox="allow-scripts"` without `allow-same-origin`: an opaque origin, no cookies, no
// storage, no access to this page. Its document (srcdoc) starts with a CSP that allows no network, then
// the theme variables, then the bootstrap defining `window.wirefly`, then the widget's own HTML, appended
// as written: nothing of the widget is searched or parsed here, so no comment or string can move our part.
//
// Each frame has a nonce the bootstrap keeps to itself (its script element is removed): a message without it
// is not the widget's, e.g. a page the frame was sent to. The bootstrap says `gone` when its page goes away.

export const CSP =
  "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data: blob:; font-src data:; media-src data: blob:";

export const SEND_PER_SECOND = 20;

export type Mode = 'light' | 'dark';
export type ThemeVars = Record<string, string>;

/** app CSS variable -> the name a widget sees */
const VARS: [string, string][] = [
  ['--bn-bg', '--surface'],
  ['--bn-surface', '--surface-2'],
  ['--bn-text', '--text'],
  ['--bn-muted', '--text-3'],
  ['--bn-border', '--border'],
  ['--bn-accent', '--accent'],
  ['--bn-ok', '--ok'],
  ['--bn-warn', '--warn'],
  ['--bn-danger', '--danger'],
  ['--bn-font', '--font-sans'],
];

/** The app's current colours and font, under the names widgets use. */
export function themeVars(el: Element = document.documentElement): ThemeVars {
  const css = getComputedStyle(el);
  return Object.fromEntries(VARS.map(([ours, app]) => [ours, css.getPropertyValue(app).trim()]));
}

const BOOTSTRAP = `(function () {
  var P = window.parent, N = __NONCE__, value, has = false, cfg = {}, theme = 'light', onV = [], onT = [];
  if (document.currentScript) document.currentScript.remove();
  function post(m) { m.wirefly = 1; m.nonce = N; P.postMessage(m, '*'); }
  function call(fns, arg) { fns.forEach(function (f) { try { f(arg); } catch (e) { console.error(e); } }); }
  function vars(v) { var s = document.documentElement.style; for (var k in v) s.setProperty(k, v[k]); }
  window.wirefly = {
    get value() { return value; },
    get config() { return cfg; },
    get theme() { return theme; },
    onValue: function (f) { onV.push(f); if (has) call([f], value); },
    onTheme: function (f) { onT.push(f); },
    send: function (v) { post({ kind: 'send', value: v }); },
    set: function (topic, value) {
      if (arguments.length < 2) { value = topic; topic = null; }
      value = value === undefined ? null : value;
      post({ kind: 'set', topic: topic, value: value });
    }
  };
  addEventListener('pagehide', function () { post({ kind: 'gone' }); });
  addEventListener('message', function (e) {
    var d = e.data;
    if (e.source !== P || !d || d.wirefly !== 1) return;
    if (d.kind === 'init' || d.kind === 'config') cfg = d.config || {};
    if (d.kind === 'init' || d.kind === 'theme') {
      theme = d.theme.mode; vars(d.theme.vars);
      document.documentElement.setAttribute('data-theme', theme);
      if (d.kind === 'theme') call(onT, theme);
    }
    if ((d.kind === 'init' && d.value !== undefined) || d.kind === 'value') { value = d.value; has = true; call(onV, value); }
  });
  post({ kind: 'ready' });
})();`;

function styleOf(vars: ThemeVars): string {
  const decl = Object.entries(vars)
    .map(([k, v]) => `${k}:${String(v).replace(/[<>{};]/g, '')}`)
    .join(';');
  return `:root{${decl}}html,body{margin:0;height:100%;background:transparent;color:var(--bn-text);font-family:var(--bn-font)}`;
}

/** The iframe's document: our CSP, the theme, the bootstrap, then the widget's text untouched. The HTML parser
 * merges a later `<html>`/`<head>` of a full-document widget into ours; ours always comes first. */
export function buildSrcdoc(html: string, vars: ThemeVars, _mode: Mode, nonce: string): string {
  const boot = BOOTSTRAP.replace('__NONCE__', JSON.stringify(nonce));
  return (
    `<!doctype html><meta http-equiv="Content-Security-Policy" content="${CSP}">` +
    `<meta charset="utf-8"><style>${styleOf(vars)}</style><script>${boot}</script>` +
    html
  );
}

type Incoming = { wirefly?: unknown; nonce?: unknown; kind?: unknown; value?: unknown; topic?: unknown };

/** The parent's side of one widget frame. */
export class Bridge {
  private sends: number[] = [];

  constructor(
    private nonce: string,
    private frame: () => Window | null,
    private post: (value: unknown) => void,
    private now: () => number = Date.now,
    private onReady: () => void = () => {},
    private onGone: () => void = () => {},
    private onSet: (topic: string | null, value: unknown) => void = () => {},
  ) {}

  /** At most SEND_PER_SECOND interactions (send and set together) per rolling second. */
  private allowed(): boolean {
    const t = this.now();
    this.sends = this.sends.filter((s) => t - s < 1000);
    if (this.sends.length >= SEND_PER_SECOND) return false;
    this.sends.push(t);
    return true;
  }

  /** A message event of this page: only that frame's, only ours. */
  handle(e: MessageEvent): void {
    const frame = this.frame();
    const d = e.data as Incoming;
    if (!d || d.wirefly !== 1 || d.nonce !== this.nonce) return;
    // `gone` is sent while the frame's document goes away: once delivered, its source is no longer the
    // frame's window. The nonce, which only our bootstrap holds, is enough for it.
    if (d.kind === 'gone') return this.onGone();
    if (!frame || e.source !== frame) return;
    if (d.kind === 'ready') this.onReady();
    else if (d.kind === 'send') {
      if (this.allowed()) this.post(d.value);
    } else if (d.kind === 'set') {
      const topic = d.topic === null || d.topic === undefined ? null : d.topic;
      if ((topic === null || typeof topic === 'string') && this.allowed()) this.onSet(topic, d.value);
    }
  }

  private send(m: Record<string, unknown>) {
    this.frame()?.postMessage({ wirefly: 1, ...m }, '*');
  }

  init(value: unknown, config: Record<string, unknown>, vars: ThemeVars, mode: Mode) {
    this.send({ kind: 'init', value, config, theme: { vars, mode } });
  }
  value(value: unknown) {
    this.send({ kind: 'value', value });
  }
  theme(vars: ThemeVars, mode: Mode) {
    this.send({ kind: 'theme', theme: { vars, mode } });
  }
  config(config: Record<string, unknown>) {
    this.send({ kind: 'config', config });
  }
}

/** The widget file a node shows: `ui-html` names it in its config, a Studio node in its kind. */
export function htmlWidgetName(kind: string | null | undefined, config: Record<string, unknown>): string | null {
  if (kind === 'html') return typeof config.widget === 'string' && config.widget ? config.widget : null;
  if (kind?.startsWith('html:')) return kind.slice(5) || null;
  return null;
}

/** The node's settings a widget may see: never a password field. */
export function publicConfig(
  config: Record<string, unknown>,
  schema: { properties?: object } | undefined,
): Record<string, unknown> {
  const props = (schema?.properties ?? {}) as Record<string, { format?: unknown } | undefined>;
  return Object.fromEntries(Object.entries(config).filter(([k]) => props[k]?.format !== 'password'));
}

/** The value after `wirefly.set(topic, value)`, as a node applies it: one key of an object, or all of it. */
export function withSet(current: unknown, topic: string | null, value: unknown): unknown {
  if (topic === null) return value;
  const base = current && typeof current === 'object' && !Array.isArray(current) ? (current as Record<string, unknown>) : {};
  return { ...base, [topic]: value };
}
