import { describe, expect, it } from 'vitest';
import { creationOptions, credentialJSON, passkeyError, requestOptions, toB64u, toBuffer } from './webauthn';

const bytes = (b: ArrayBuffer) => Array.from(new Uint8Array(b));

describe('base64url', () => {
  it('goes both ways without padding', () => {
    for (const data of [[], [0], [255, 254], [1, 2, 3, 4, 5], Array.from({ length: 64 }, (_, i) => (i * 37) % 256)]) {
      const text = toB64u(new Uint8Array(data))!;
      expect(text).not.toMatch(/[+/=]/);
      expect(bytes(toBuffer(text))).toEqual(data);
    }
  });
  it('reads a view of part of a buffer', () => {
    const big = new Uint8Array([9, 1, 2, 9]);
    expect(toB64u(big.subarray(1, 3))).toBe(toB64u(new Uint8Array([1, 2])));
    expect(toB64u(null)).toBeNull();
  });
});

describe('options', () => {
  it('turns ids and the challenge into buffers', () => {
    const o = creationOptions({ challenge: 'AQID', rp: { id: 'h' }, user: { id: 'BAU', name: 'x' }, excludeCredentials: [{ id: 'Bg', type: 'public-key' }] });
    expect(bytes(o.challenge)).toEqual([1, 2, 3]);
    expect(bytes(o.user.id)).toEqual([4, 5]);
    expect(o.user.name).toBe('x');
    expect(bytes(o.excludeCredentials[0].id)).toEqual([6]);
    const r = requestOptions({ challenge: 'AQID', rpId: 'h' });
    expect(r.allowCredentials).toEqual([]);
  });
});

describe('credentialJSON', () => {
  const buf = (...b: number[]) => new Uint8Array(b).buffer;
  it('writes a registration', () => {
    const c = { id: 'AQ', rawId: buf(1), type: 'public-key', response: { clientDataJSON: buf(2), attestationObject: buf(3), getTransports: () => ['usb'] }, getClientExtensionResults: () => ({}) };
    expect(credentialJSON(c)).toMatchObject({ id: 'AQ', rawId: 'AQ', response: { clientDataJSON: 'Ag', attestationObject: 'Aw', transports: ['usb'] } });
  });
  it('writes an assertion', () => {
    const c = { id: 'AQ', rawId: buf(1), type: 'public-key', response: { clientDataJSON: buf(2), authenticatorData: buf(3), signature: buf(4), userHandle: null } };
    expect(credentialJSON(c).response).toEqual({ clientDataJSON: 'Ag', authenticatorData: 'Aw', signature: 'BA', userHandle: null });
  });
});

describe('passkeyError', () => {
  const err = (name: string) => Object.assign(new Error('x'), { name });
  it('is silent when the user cancels', () => {
    expect(passkeyError(err('NotAllowedError'))).toBe('');
  });
  it('explains the rest', () => {
    expect(passkeyError(err('InvalidStateError'))).toMatch(/already/);
    expect(passkeyError(err('SecurityError'))).toMatch(/HTTPS/);
  });
});
