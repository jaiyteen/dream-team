(async () => {
  const panel = document.querySelector('#sync-panel');
  const uid = panel.dataset.owner;
  const status = document.querySelector('#sync-status');
  const items = document.querySelector('#sync-items');
  const path = location.pathname;
  const params = new URLSearchParams(location.search);
  params.delete('t');
  const page = path + (params.size ? '?' + params : '');
  const review = document.querySelector('.review-card form');
  let dirty = false, pending = [], disconnected = !navigator.onLine;
  let registration, running = false, repeat = false;
  const canReload=()=>!dirty && !document.body.classList.contains('word-editing') &&
    !document.querySelector('dialog[open]') && ![...document.querySelectorAll('video,audio')].some(el=>!el.paused);
  function notice(text) {
    status.textContent = text;
    panel.hidden = !text;
  }
  function button(parent,label,action) {
    const el = document.createElement('button');
    el.type='button'; el.className='btn sm ghost'; el.textContent=label;
    el.onclick=action; parent.append(el);
  }
  function paintTick(data) {
    const btn = document.querySelector('.tick[data-id="'+data.item_id+'"]');
    if (!btn) return;
    btn.classList.toggle('on',!!data.done);
    btn.closest('.item,.task')?.classList.toggle('done',!!data.done);
    const tag = btn.closest('.task')?.querySelector('.done-tag');
    if(tag) tag.hidden=!data.done;
    const week=btn.closest('.week');
    if(week) {
      week.querySelector('.week-h .n:last-child').textContent =
        week.querySelectorAll('.tick.on').length+' / '+week.querySelectorAll('.tick').length;
      const buttons=[...document.querySelectorAll('.week .tick')];
      const done=buttons.filter(b=>b.classList.contains('on')).length;
      const pct=Math.round(100*done/buttons.length);
      document.querySelector('#done-count').textContent=done;
      document.querySelector('#ring-pct').firstChild.textContent=pct;
      document.querySelector('#ring').style.strokeDashoffset=402.1*(1-pct/100);
      for(const count of document.querySelectorAll('.kdone')) {
        const group=buttons.filter(b=>b.dataset.kind===count.dataset.kind);
        const checked=group.filter(b=>b.classList.contains('on')).length;
        count.textContent=checked;
        const bar=document.querySelector('.kbar[data-kind="'+count.dataset.kind+'"]');
        if(bar) bar.style.width=(group.length?100*checked/group.length:0)+'%';
      }
    }
  }
  function restore(row) {
    if(row.error) return;
    const data=row.data;
    if(row.path==='/toggle') paintTick(data);
    if(review && new URL(review.action,location.href).pathname===row.path &&
       review.elements.plan_id.value===data.plan_id) {
      for(const key of ['wins','challenges','application','rating']) review.elements[key].value=data[key];
      review.elements.revision.value=Number(data.revision)+1;
      review.closest('.review-card').classList.add('has');
      document.querySelector('#review-state').textContent='Saved on device';
    }
    if(row.path==='/growth' && path==='/growth' && data.id) {
      const form=document.querySelector('.line input[value="'+data.id+'"]')?.form;
      if(form && data.action==='remove') form.remove();
      if(form && data.action==='toggle') {
        form.dataset.done=data.done;
        form.querySelector('span').style.textDecoration=data.done==='1'?'line-through':'none';
        form.querySelector('button').textContent=data.done==='1'?'Done':'Mark done';
      }
    }
    if(document.querySelector('#daily-count')) window.updateDaily?.();
  }
  async function display(result={}) {
    pending=await outbox.list(uid);
    items.replaceChildren();
    const errors=pending.some(row=>row.error);
    const savedDay=document.querySelector('#daily-summary')?.dataset.date;
    const dateLabel=savedDay?' · '+savedDay:'';
    notice(result.auth?'Sign in again with the same account to sync.':
      errors?'Some changes need your attention.':
      pending.length?(disconnected?'Offline · ':'')+pending.length+' saved on device · Waiting to sync':
      disconnected?'Offline'+dateLabel+' · Showing saved pages. Changes sync when you reconnect.':'');
    for(const row of pending) {
      const detail=document.createElement('details');
      const summary=document.createElement('summary');
      summary.textContent=row.label+(row.error==='conflict'?' · Another device changed this review':
        row.error?' · Could not save':'');
      detail.append(summary);
      const text=document.createElement('p');
      text.textContent=Object.entries(row.data).filter(([key])=>!['revision','plan_id'].includes(key))
        .map(([k,v])=>k+' · '+v).join('\n');
      detail.append(text);
      if(row.error==='conflict') {
        const server=document.createElement('p');
        server.textContent='On the server\n'+['wins','application','challenges','rating']
          .map(k=>k+' · '+(row.server?.[k]??'')).join('\n');
        detail.append(server);
        button(detail,'Use my version',async()=>{
          row.data.revision=String(row.revision);
          delete row.error;
          await outbox.update(row);
          await sync();
        });
      }
      if(row.error) button(detail,'Discard local change',async()=>{
        if(!confirm('Discard this saved change on this device?')) return;
        await outbox.remove(row.seq);
        location.reload();
      });
      items.append(detail);
    }
  }
  async function finish(result) {
    disconnected=!!result.offline || !navigator.onLine;
    await display(result);
    if(result.sent && !result.onlyTicks) {
      if(!pending.length && canReload() && outbox.pages.includes(path)) location.reload();
      else window.toast('Changes synced','ok');
    }
  }
  async function sync() {
    if(!navigator.onLine || await outbox.owner()!==uid) return;
    if(running) { repeat=true; return; }
    running=true;
    try {
      const result=await outbox.flush(uid);
      await finish(result);
      if(result.offline) registration?.sync?.register('dream-sync').catch(()=>{});
    } finally {
      running=false;
      if(repeat) { repeat=false; sync(); }
    }
  }
  async function save(row,form) {
    if(await outbox.owner()!==uid) throw new Error('Account changed');
    await outbox.add({...row,owner:uid,page});
    if(form && form!==review) form.reset();
    if(!navigator.onLine) window.toast('Saved on this device · Sync pending','ok');
    if(form) dirty=false;
    restore(row);
    await display();
    if(navigator.onLine) sync();
    else registration?.sync?.register('dream-sync').catch(()=>{});
  }
  try {
    if(!('serviceWorker' in navigator) || !crypto.randomUUID) return;
    await outbox.activate(uid);
    await display();
    pending.forEach(restore);
    document.querySelector('main').addEventListener('input',()=>{dirty=true;});
    document.addEventListener('click',e=>{
      const link=e.target.closest('a');
      if(link && new URL(link.href).pathname==='/logout') {
        if(!navigator.onLine) {
          e.preventDefault();
          window.toast('Reconnect to sign out.');
        } else if(pending.length && !confirm('Unsynced changes will stay on this device until you sign back in. Sign out?')) {
          e.preventDefault();
        }
        return;
      }
      const tick=e.target.closest('.tick');
      if(!tick || tick.disabled || document.body.classList.contains('word-editing')) return;
      e.preventDefault(); e.stopImmediatePropagation();
      tick.disabled=true;
      const data={item_id:tick.dataset.id,done:tick.classList.contains('on')?0:1};
      save({path:'/toggle',label:tick.closest('.item,.task').querySelector('.t,.task-t').textContent,data})
        .catch(()=>window.toast('Could not save. Check device storage.'))
        .finally(()=>{tick.disabled=false;});
    },true);
    document.addEventListener('submit',async e=>{
      const form=e.target;
      if(form.method!=='post' || !form.closest('main')) return;
      const target=new URL(form.action);
      const data=Object.fromEntries(new FormData(form));
      const action=e.submitter?.value;
      let label;
      if(form===review) label='Daily review';
      else if(target.pathname==='/review') label='Journal entry';
      else if(target.pathname==='/messages') label='Private message';
      else if(target.pathname==='/growth' && ['goal','toggle','remove'].includes(action)) {
        data.action=action;
        if(action==='toggle') data.done=form.dataset.done==='1'?'0':'1';
        label='Personal goal';
      } else {
        if(!navigator.onLine) {e.preventDefault();window.toast('This action requires a connection.');}
        return;
      }
      e.preventDefault();
      if(form.dataset.saving) return;
      if([...form.querySelectorAll('[required]')].some(el=>!el.value.trim())) {
        window.toast('Complete the required fields first.');return;
      }
      form.dataset.saving='true';
      target.searchParams.delete('t');
      try { await save({path:target.pathname+target.search,label,data},form); }
      catch {window.toast('Could not save. Check device storage.');}
      finally {delete form.dataset.saving;}
    },true);
    registration=await navigator.serviceWorker.ready;
    const reconnect=async()=>{
      disconnected=false;
      if((await outbox.list(uid)).length) return sync();
      await display();
      if(canReload() && outbox.pages.includes(path)) location.reload();
    };
    window.addEventListener('online',reconnect);
    window.addEventListener('offline',()=>{disconnected=true;display();});
    navigator.serviceWorker.addEventListener('message',e=>{
      if(e.data?.type==='synced' && e.data.uid===uid) finish(e.data);
    });
    const retry=()=>{if(pending.length && !document.hidden && pending.some(r=>!r.error)) sync();};
    document.addEventListener('visibilitychange',retry);
    setInterval(retry,12000);
    if(pending.length) await sync();
    const cache=await caches.open(outbox.cacheName(uid));
    const saved=(await cache.keys()).map(req=>new URL(req.url).pathname);
    const missing=outbox.pages.filter(key=>!saved.includes(key));
    if(navigator.onLine) {
      const last=Number(sessionStorage.getItem('saved-'+uid));
      const paths=Date.now()-last>300000 ? [...outbox.pages] : missing;
      if(paths.length)sessionStorage.setItem('saved-'+uid,Date.now());
      if(outbox.pages.includes(path) && (!navigator.serviceWorker.controller || location.search.includes('t='))) paths.push(page);
      await outbox.refresh(uid,[...new Set(paths)]);
    }
    const ready=await Promise.all(outbox.pages.map(key=>cache.match(key)));
    const badge=document.querySelector('#offline-ready');
    if(badge && ready.every(Boolean)) badge.hidden=false;
  } catch { notice('Offline storage is unavailable on this device.'); }
})();
