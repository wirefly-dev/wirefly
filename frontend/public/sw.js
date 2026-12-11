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
    data: { url: note.url || '/' },
  };
  if (note.tag) {
    options.tag = note.tag;
    options.renotify = true; // a replaced notification still alerts
  }
  event.waitUntil(self.registration.showNotification(note.title || 'Wirefly', options));
});

self.addEventListener('notificationclick', (event) => {
  event.notification.close();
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
