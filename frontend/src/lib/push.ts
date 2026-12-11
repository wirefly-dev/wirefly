// Push notifications on this device: the browser's subscription, and Wirefly's list of devices.
import { api } from './api';

export interface PushDevice {
  id: string;
  name: string;
  user: string | null;
  created: number;
  /** the push service's host (web.push.apple.com, fcm.googleapis.com…) */
  service: string;
}

const THIS_DEVICE = 'wirefly.pushDevice';

/** Why this browser cannot get notifications, or '' when it can. */
export function unsupported(nav: Navigator = navigator, win: typeof globalThis = globalThis): string {
  const ios = /iPhone|iPad|iPod/.test(nav.userAgent) || (nav.platform === 'MacIntel' && nav.maxTouchPoints > 1);
  const standalone = (nav as Navigator & { standalone?: boolean }).standalone === true;
  if (ios && !standalone) return 'On an iPhone or iPad, add Wirefly to the Home Screen first (Share › Add to Home Screen), then open it from there.';
  if (!('serviceWorker' in nav) || !('PushManager' in win) || !('Notification' in win)) return 'This browser cannot receive notifications.';
  if (!win.isSecureContext) return 'Notifications need Wirefly reached over HTTPS (or localhost).';
  return '';
}

/** A name for this device, from its browser: "iPhone", "Android · Chrome", "Mac · Firefox"… */
export function deviceName(ua: string = navigator.userAgent): string {
  const os = /iPhone/.test(ua)
    ? 'iPhone'
    : /iPad/.test(ua)
      ? 'iPad'
      : /Android/.test(ua)
        ? 'Android'
        : /Mac OS X|Macintosh/.test(ua)
          ? 'Mac'
          : /Windows/.test(ua)
            ? 'Windows'
            : /Linux/.test(ua)
              ? 'Linux'
              : 'Device';
  if (os === 'iPhone' || os === 'iPad') return os;
  const browser = /Edg\//.test(ua) ? 'Edge' : /Firefox\//.test(ua) ? 'Firefox' : /Chrome\//.test(ua) ? 'Chrome' : /Safari\//.test(ua) ? 'Safari' : '';
  return browser ? `${os} · ${browser}` : os;
}

/** The base64url VAPID key as the bytes PushManager.subscribe() wants. */
export function keyBytes(key: string): Uint8Array<ArrayBuffer> {
  const b64 = (key + '='.repeat((4 - (key.length % 4)) % 4)).replace(/-/g, '+').replace(/_/g, '/');
  const raw = atob(b64);
  const out = new Uint8Array(new ArrayBuffer(raw.length));
  for (let i = 0; i < raw.length; i++) out[i] = raw.charCodeAt(i);
  return out;
}

export const pushApi = {
  list: () => api.get<{ devices: PushDevice[] }>('/api/account/push'),
  key: () => api.post<{ key: string }>('/api/account/push/key'),
  remove: (id: string) => api.del(`/api/account/push/${id}`),
  test: (id: string) => api.post(`/api/account/push/${id}/test`),
};

/** The id Wirefly gave this browser's subscription, if it has one. */
export const thisDevice = (): string | null => localStorage.getItem(THIS_DEVICE);

async function registration(): Promise<ServiceWorkerRegistration> {
  await navigator.serviceWorker.register('/sw.js', { scope: '/' });
  return navigator.serviceWorker.ready;
}

/** Ask for the permission, subscribe this browser with the project's key, and tell Wirefly. */
export async function subscribe(name: string): Promise<PushDevice> {
  const permission = await Notification.requestPermission();
  if (permission !== 'granted') throw new Error('Notifications are blocked for this site: allow them in the browser’s settings.');
  const reg = await registration();
  const want = keyBytes((await pushApi.key()).key);
  let sub = await reg.pushManager.getSubscription();
  const sameKey = (s: PushSubscription) => {
    const k = s.options.applicationServerKey;
    return !!k && new Uint8Array(k).every((b, i) => b === want[i]);
  };
  if (sub && !sameKey(sub)) {
    await sub.unsubscribe(); // made with another project's key
    sub = null;
  }
  sub ??= await reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: want });
  const json = sub.toJSON();
  const device = await api.post<PushDevice>('/api/account/push', { endpoint: json.endpoint, keys: json.keys, name });
  localStorage.setItem(THIS_DEVICE, device.id);
  return device;
}

/** Stop notifications on this browser, here and in Wirefly. */
export async function unsubscribe(): Promise<void> {
  const id = thisDevice();
  const reg = await navigator.serviceWorker.getRegistration('/');
  await (await reg?.pushManager.getSubscription())?.unsubscribe();
  localStorage.removeItem(THIS_DEVICE);
  if (id) await pushApi.remove(id).catch(() => undefined); // already gone: nothing to do
}
