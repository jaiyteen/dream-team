importScripts('/static/outbox.js');
const shell = 'dream-shell-v1';
const files = ['site.css','growth.css','live.css','mark.svg','dawn.svg','growth.js',
  'live.js','outbox.js','offline.js','icon192.png','icon512.png','manifest.webmanifest',
  'visual-editor.css','visual-editor.js'].map(name=>'/static/'+name);
self.addEventListener('install',event=>event.waitUntil((async()=>{
  await (await caches.open(shell)).addAll(files);
  await self.skipWaiting();
})()));
self.addEventListener('activate',event=>event.waitUntil(self.clients.claim()));

async function navigate(request,url) {
  if (url.pathname==='/logout' || url.pathname.startsWith('/demo/')) await outbox.activate(null).catch(()=>{});
  try {
    const response = await fetch(request);
    const uid = response.headers.get('X-Offline-Owner');
    if (uid && outbox.pages.includes(url.pathname) && !url.searchParams.has('t')) {
      try {
        await outbox.activate(uid);
        await (await caches.open(outbox.cacheName(uid))).put(request,response.clone());
      } catch { /* A quota failure must not block online navigation. */ }
    } else if (new URL(response.url).pathname==='/') {
      await outbox.activate(null).catch(()=>{});
    }
    return response;
  } catch {
    const uid = await outbox.owner().catch(()=>null);
    if (uid) {
      const cache = await caches.open(outbox.cacheName(uid));
      url.searchParams.delete('t');
      const saved = await cache.match(url.pathname==='/'?'/dashboard':url.href);
      if(saved) return saved;
    }
    return new Response(`<!doctype html><meta name="viewport" content="width=device-width">
      <body style="background:#101623;color:white;font:17px system-ui;padding:10%">
      <h1>Dream Team</h1><p>This page needs a connection. Saved changes will sync when you reconnect.</p>
      <a style="color:#ffb282" href="/dashboard">Open saved Today</a></body>`,
      {headers:{'Content-Type':'text/html;charset=utf-8'}});
  }
}
self.addEventListener('fetch',event=>{
  const request=event.request,url=new URL(request.url);
  if(url.origin!==self.location.origin || request.method!=='GET') return;
  if(request.mode==='navigate') event.respondWith(navigate(request,url));
  else if(files.includes(url.pathname)) event.respondWith((async()=>{
    const cache=await caches.open(shell);
    try {
      const response=await fetch(request);
      if(response.ok) await cache.put(url.pathname,response.clone()).catch(()=>{});
      return response;
    } catch { return cache.match(url.pathname); }
  })());
});
self.addEventListener('sync',event=>{
  if(event.tag!=='dream-sync') return;
  event.waitUntil((async()=>{
    const uid=await outbox.owner();
    if(!uid) return;
    const result=await outbox.flush(uid);
    for(const client of await self.clients.matchAll()) client.postMessage({type:'synced',uid,...result});
    if(result.offline) throw new Error('Retry when connected');
  })());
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
