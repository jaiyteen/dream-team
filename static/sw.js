// Never cache authenticated pages, links containing session tokens, or reflections.
self.addEventListener('fetch', event => {
  if (event.request.mode === 'navigate') {
    event.respondWith(fetch(event.request).catch(() =>
      new Response('Dream Team needs a connection. Reconnect and reload.', {
        headers: {'Content-Type':'text/plain'}, status:503
      })));
  }
});
