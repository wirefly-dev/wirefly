import { describe, expect, it } from 'vitest';
import { editedMessage } from './held';

describe('editedMessage', () => {
  const shown = { payload: { $bytes: 'AA==', size: 1 }, _msgid: 'm1' };
  it('sends nothing back when untouched (the server keeps the original)', () => {
    expect(editedMessage(JSON.stringify(shown, null, 2), shown)).toEqual({ ok: true });
    expect(editedMessage(`\n${JSON.stringify(shown, null, 2)}  \n`, shown)).toEqual({ ok: true });
  });
  it('sends the changed message', () => {
    expect(editedMessage('{"payload": 3}', shown)).toEqual({ ok: true, msg: { payload: 3 } });
  });
  it('refuses what is not a message', () => {
    expect(editedMessage('{"payload": ', shown)).toMatchObject({ ok: false });
    expect(editedMessage('[1]', shown)).toMatchObject({ ok: false, error: expect.stringContaining('object') });
    expect(editedMessage('null', shown)).toMatchObject({ ok: false });
    expect(editedMessage('42', shown)).toMatchObject({ ok: false });
  });
});
