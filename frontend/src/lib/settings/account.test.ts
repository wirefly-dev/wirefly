import { describe, expect, it } from 'vitest';
import { firstPassword, groupSecret, protection } from './account';

describe('groupSecret', () => {
  it('groups by four', () => {
    expect(groupSecret('ABCDEFGHIJ')).toBe('ABCD EFGH IJ');
    expect(groupSecret('ABCD')).toBe('ABCD');
  });
});

describe('firstPassword', () => {
  it('is 16 readable characters in groups, long enough for the server', () => {
    const p = firstPassword();
    expect(p).toMatch(/^[a-zA-Z2-9]{4}(-[a-zA-Z2-9]{4}){3}$/);
    expect(p).not.toMatch(/[01lIoO]/);
    expect(p.length).toBeGreaterThanOrEqual(10);
  });
  it('uses the random numbers given', () => {
    expect(firstPassword((n) => new Uint32Array(n))).toBe('aaaa-aaaa-aaaa-aaaa');
  });
});

describe('protection', () => {
  it('names the second steps', () => {
    expect(protection([])).toBe('Password only');
    expect(protection(['totp', 'recovery'])).toBe('Password + authenticator app');
    expect(protection(['totp', 'recovery', 'passkey'])).toBe('Password + authenticator app or passkey');
  });
});
