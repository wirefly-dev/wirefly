// Wirefly's service worker: it only shows push notifications (no cache, no offline copy).
self.addEventListener('install', () => self.skipWaiting());
self.addEventListener('activate', (event) => event.waitUntil(self.clients.claim()));

self.addEventListener('push', (event) => {
  let note = {};
  try {
    note = event.data ? event.data.json() : {};
  } catch {
    note = { body: event.data ? event.data.text() : '' };
  }
  const options = {
    body: note.body || '',
    icon: '/icon-192.png',
    badge: '/icon-192.png',
    data: { url: note.url || '/', id: note.id || '', token: note.token || '' },
  };
  // buttons (Android, desktop Chrome and Edge; others show the notification without them)
  if (Array.isArray(note.actions) && note.actions.length) {
    options.actions = note.actions.map((title, i) => ({ action: String(i), title: String(title) }));
  }
  if (note.tag) {
    options.tag = note.tag;
    options.renotify = true; // a replaced notification still alerts
  }
  event.waitUntil(self.registration.showNotification(note.title || 'Wirefly', options));
});

/** A tap on a button: told to Wirefly (the Notify node's Button output), without opening it. */
async function answer(data, action) {
  const sub = await self.registration.pushManager.getSubscription().catch(() => null);
  const r = await fetch('/api/account/push/answer', {
    method: 'POST',
    credentials: 'include',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ id: data.id, token: data.token, action: Number(action), endpoint: sub ? sub.endpoint : '' }),
  }).catch(() => null);
  if (!r || !r.ok) {
    // not signed in any more, or Wirefly unreachable: say so rather than lose the tap silently
    await self.registration.showNotification('Wirefly', {
      body: 'Your answer could not be sent: open Wirefly and sign in.',
      icon: '/icon-192.png',
      tag: 'wirefly-answer',
      data: { url: '/' },
    });
  }
}

self.addEventListener('notificationclick', (event) => {
  event.notification.close();
  const data = event.notification.data || {};
  if (event.action !== '' && event.action !== undefined && data.id && data.token) {
    event.waitUntil(answer(data, event.action));
    return;
  }
  const url = new URL(event.notification.data?.url || '/', self.location.origin).href;
  event.waitUntil(
    (async () => {
      const windows = await self.clients.matchAll({ type: 'window', includeUncontrolled: true });
      const same = windows.find((w) => new URL(w.url).origin === self.location.origin);
      if (same && new URL(url).origin === self.location.origin) {
        await same.focus();
        if (same.url !== url) await same.navigate(url).catch(() => undefined);
        return;
      }
      await self.clients.openWindow(url);
    })(),
  );
});
