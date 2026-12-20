// Never cache authenticated pages, links containing session tokens, or reflections.
self.addEventListener('fetch', event => {
  if (event.request.mode === 'navigate') {
    event.respondWith(fetch(event.request).catch(() =>
      new Response('Dream Team needs a connection. Reconnect and reload.', {
        headers: {'Content-Type':'text/plain'}, status:503
      })));
  }
});

self.addEventListener('push', event => {
  const notice = event.data.json();
  event.waitUntil(self.registration.showNotification(notice.title, {
    body: notice.body, tag: notice.tag, icon: '/static/icon192.png',
    data: {path: notice.path}
  }));
});

self.addEventListener('notificationclick', event => {
  event.notification.close();
  const path = event.notification.data?.path;
  const target = ['/messages','/growth','/dashboard'].includes(path) ? path : '/dashboard';
  event.waitUntil((async () => {
    const open = await self.clients.matchAll({type:'window'});
    const existing = open.find(client => new URL(client.url).pathname === target);
    if (existing) return existing.focus();
    return self.clients.openWindow(target);
  })());
});
