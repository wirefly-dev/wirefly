// The held-message bar: what the typed text means (unit tested).
import type { Msg } from '../stores/live.svelte';

/** The message to send on: `msg` undefined when the text is as shown (the server keeps the original, which the
 * text only shows cut down: bytes, long texts, big numbers…); an object when it was changed. */
export function editedMessage(draft: string, shown: Msg): { ok: true; msg?: Msg } | { ok: false; error: string } {
  if (draft.trim() === JSON.stringify(shown, null, 2).trim()) return { ok: true };
  let value: unknown;
  try {
    value = JSON.parse(draft);
  } catch (e) {
    return { ok: false, error: `Not JSON: ${e instanceof Error ? e.message : e}` };
  }
  if (!value || typeof value !== 'object' || Array.isArray(value)) return { ok: false, error: 'A message is an object: { "payload": … }' };
  return { ok: true, msg: value as Msg };
}
