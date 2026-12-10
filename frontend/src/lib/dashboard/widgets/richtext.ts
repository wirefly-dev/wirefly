// Text widget in Markdown or HTML mode → sanitized HTML. Lazily imported: marked + DOMPurify only load
// when a page shows such a widget.
//
// The text comes from messages, so from anything a flow receives (MQTT, an HTTP in endpoint…): it is
// always sanitized. Scripts, event handlers, forms, frames and <style> go; inline `style` stays (colors,
// sizes), and the widget's box contains it (see TextWidget: `contain: paint`, overflow clipped).
import { marked } from 'marked';
import createDOMPurify, { type DOMPurify } from 'dompurify';

export type RichMode = 'markdown' | 'html';

const FORBID_TAGS = [
  'style',
  'link',
  'meta',
  'base',
  'form',
  'input',
  'button',
  'textarea',
  'select',
  'option',
  'iframe',
  'frame',
  'object',
  'embed',
];

let purifier: DOMPurify | null = null;

// An instance of its own: the hook that opens links in a new tab must not apply to node help.
function purify(): DOMPurify {
  if (purifier) return purifier;
  purifier = createDOMPurify(window);
  purifier.addHook('afterSanitizeAttributes', (el) => {
    if (el.tagName === 'A' && el.getAttribute('href')) {
      el.setAttribute('target', '_blank');
      el.setAttribute('rel', 'noopener noreferrer');
    }
  });
  return purifier;
}

export function renderRich(source: string, mode: RichMode): string {
  const html =
    mode === 'markdown' ? (marked.parse(source ?? '', { async: false, gfm: true, breaks: true }) as string) : (source ?? '');
  return purify().sanitize(html, { FORBID_TAGS });
}
