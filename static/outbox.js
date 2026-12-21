// Shared by the page and service worker. Never persist session tokens.
self.outbox = (() => {
  const ready = new Promise((resolve,reject) => {
    const req = indexedDB.open('dream-team-offline',1);
    req.onupgradeneeded = () => {
      req.result.createObjectStore('changes',{keyPath:'seq',autoIncrement:true});
      req.result.createObjectStore('meta');
    };
    req.onsuccess = () => resolve(req.result);
    req.onerror = () => reject(req.error);
  });
  async function run(store,method,...args) {
    const db = await ready;
    return new Promise((resolve,reject) => {
      const tx = db.transaction(store,'readwrite');
      const req = tx.objectStore(store)[method](...args);
      tx.oncomplete = () => resolve(req.result);
      tx.onabort = () => reject(tx.error);
    });
  }
  const owner = () => run('meta','get','owner');
  const list = async uid => (await run('changes','getAll')).filter(row => row.owner === uid);
  const add = row => run('changes','add',{...row,key:crypto.randomUUID().replaceAll('-','')});
  const update = row => run('changes','put',row);
  const remove = seq => run('changes','delete',seq);
  const exclusive = fn => navigator.locks ? navigator.locks.request('dream-team-sync',fn) : fn();
  const cacheName = uid => 'dream-private-'+uid;
  async function activate(uid) {
    const old = await owner();
    if (old !== uid) {
      await run('meta','put',uid,'owner');
      if (old) await caches.delete(cacheName(old));
    }
  }
  async function snapshot(uid,path) {
    const response = await fetch(path,{cache:'no-store',headers:{'X-Snapshot':'1'},redirect:'error'});
    if (!response.ok || response.headers.get('X-Offline-Owner') !== uid) return;
    if (await owner() === uid) await (await caches.open(cacheName(uid))).put(path,response);
  }
  const pages = ['/dashboard','/plan','/growth','/review','/history','/messages','/team'];
  async function refresh(uid,paths=pages) {
    await Promise.allSettled(paths.map(path=>snapshot(uid,path)));
  }
  async function drain(uid) {
    let sent = 0, offline = false, auth = false;
    const changed = new Set();
    const conflicts = new Set();
    let onlyTicks = true;
    for (const row of await list(uid)) {
      const reviewKey = row.path.startsWith('/day/') ? row.path+':'+row.data.plan_id : null;
      if (reviewKey && row.error) conflicts.add(reviewKey);
      if (row.error || conflicts.has(reviewKey) || await owner() !== uid) continue;
      const json = row.path === '/toggle';
      try {
        const response = await fetch(row.path,{
          method:'POST',redirect:'manual',cache:'no-store',
          headers:{'X-Owner':uid,'X-Operation':row.key,
            'Content-Type':json?'application/json':'application/x-www-form-urlencoded'},
          body:json?JSON.stringify(row.data):new URLSearchParams(row.data),
          signal:AbortSignal.timeout(20000)
        });
        if(response.status===401) { auth=true; break; }
        if(response.status>=500 || response.status===429) { offline=true; break; }
        const result = await response.json().catch(()=>({}));
        if(response.ok && result.saved) {
          await remove(row.seq);
          sent++;
          onlyTicks &&= json;
          if(row.page) changed.add(row.page);
          if (json || reviewKey) {
            changed.add('/dashboard');
            changed.add('/plan');
            changed.add('/history');
            changed.add('/team');
            if(reviewKey) changed.add('/review');
          }
        } else {
          if(reviewKey) conflicts.add(reviewKey);
          row.error = response.status===409 ? 'conflict' : 'rejected';
          row.server = result.current;
          row.revision = result.revision;
          await update(row);
        }
      } catch { offline=true; break; }
    }
    if(sent) await refresh(uid,[...changed]);
    return {sent,offline,auth,onlyTicks};
  }
  return {owner,activate,add,list,update,remove,refresh,pages,cacheName,
    flush:uid=>exclusive(()=>drain(uid))};
})();
