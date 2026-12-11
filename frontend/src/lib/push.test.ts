// @vitest-environment jsdom
import { describe, expect, test } from 'vitest';
import { deviceName, keyBytes, unsupported } from './push';

const nav = (ua: string, extra: Record<string, unknown> = {}) =>
  ({ userAgent: ua, platform: '', maxTouchPoints: 0, serviceWorker: {}, ...extra }) as unknown as Navigator;
const win = (extra: Record<string, unknown> = {}) => ({ PushManager: {}, Notification: {}, isSecureContext: true, ...extra }) as unknown as typeof globalThis;
const IPHONE = 'Mozilla/5.0 (iPhone; CPU iPhone OS 26_1 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/26.1 Mobile/15E148 Safari/604.1';
const CHROME_ANDROID = 'Mozilla/5.0 (Linux; Android 15; Pixel 9) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/140.0 Mobile Safari/537.36';
const FIREFOX_MAC = 'Mozilla/5.0 (Macintosh; Intel Mac OS X 15.1; rv:140.0) Gecko/20100101 Firefox/140.0';

describe('push on this device', () => {
  test('an iPhone must open Wirefly from the Home Screen', () => {
    expect(unsupported(nav(IPHONE), win())).toMatch(/Home Screen/);
    expect(unsupported(nav(IPHONE, { standalone: true }), win())).toBe('');
  });

  test('an iPad passing as a Mac is still told about the Home Screen', () => {
    expect(unsupported(nav(FIREFOX_MAC, { platform: 'MacIntel', maxTouchPoints: 5 }), win())).toMatch(/Home Screen/);
  });

  test('a browser without push, or over plain HTTP, says why', () => {
    expect(unsupported(nav(CHROME_ANDROID), win({ PushManager: undefined }))).toBe('');
    const noPush = win();
    delete (noPush as Record<string, unknown>).PushManager;
    expect(unsupported(nav(CHROME_ANDROID), noPush)).toMatch(/cannot receive/);
    expect(unsupported(nav(CHROME_ANDROID), win({ isSecureContext: false }))).toMatch(/HTTPS/);
    expect(unsupported(nav(CHROME_ANDROID), win())).toBe('');
  });

  test('a device is named after its system and browser', () => {
    expect(deviceName(IPHONE)).toBe('iPhone');
    expect(deviceName(CHROME_ANDROID)).toBe('Android · Chrome');
    expect(deviceName(FIREFOX_MAC)).toBe('Mac · Firefox');
    expect(deviceName('curl/8')).toBe('Device');
  });

  test('the VAPID key becomes its 65 bytes', () => {
    const raw = new Uint8Array(65).map((_, i) => (i * 37) % 256);
    const b64u = btoa(String.fromCharCode(...raw)).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
    expect([...keyBytes(b64u)]).toEqual([...raw]);
  });
});
