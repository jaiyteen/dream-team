(() => {
  const menu = document.querySelector('#more');
  const live = document.querySelector('#live');
  const page = document.body.dataset.page;
  let state = JSON.parse(live.textContent);
  let busy = false, dirty = false;
  document.addEventListener('click', e => {
    if (!menu.contains(e.target) && !document.body.classList.contains('word-editing')) menu.open = false;
  });
  document.addEventListener('keydown', e => { if (e.key === 'Escape') menu.open = false; });
  document.querySelector('main').addEventListener('input', () => { dirty = true; });
  function badges() {
    const count = state.messages?.[2] || 0;
    const badge = document.querySelector('#unread-count');
    badge.hidden = !count;
    badge.textContent = count || '';
    let unread = false;
    document.querySelectorAll('[data-topic]').forEach(link => {
      link.hidden = !state[link.dataset.topic]?.[1];
      unread ||= !link.hidden;
    });
    menu.querySelector('i').hidden = !unread;
  }
  function bottom() {
    const thread = document.querySelector('#thread');
    if (thread) thread.scrollTop = thread.scrollHeight;
  }
  bottom();
  badges();
  const topics = {
    messages: ['inbox'], posts: ['dashboard','hub'], feedback: ['dashboard','review'],
    progress: ['admin_home','admin_plan','admin_member','admin_insights','accountability','team'],
    plan: ['dashboard','full_plan','history','team'], board: ['team']
  };
  async function poll() {
    if (!navigator.onLine || busy || document.hidden || document.body.classList.contains('word-editing')) return;
    busy = true;
    try {
      const response = await fetch(live.dataset.url, {cache:'no-store'});
      if (!response.ok || response.redirected) return;
      const next = await response.json();
      if (document.hidden || document.body.classList.contains('word-editing')) return;
      const changed = Object.keys(next).filter(k => next[k][0] !== state[k]?.[0]);
      const relevant = changed.some(k => topics[k]?.includes(page));
      if (relevant && page === 'dashboard' && !changed.includes('plan')) {
        // Keep the review form and video player mounted during announcements.
        const result = await fetch(location.href, {cache:'no-store'});
        const doc = new DOMParser().parseFromString(await result.text(),'text/html');
        const news = doc.querySelector('#news');
        if (!news || document.body.classList.contains('word-editing')) return;
        document.querySelector('#news').replaceWith(news);
        state = next;
      } else if (relevant && page === 'inbox') {
        const thread = document.querySelector('#thread');
        const offset = thread?.scrollTop;
        const pinned = !thread || thread.scrollHeight-thread.scrollTop-thread.clientHeight < 32;
        const result = await fetch(location.href, {cache:'no-store'});
        const doc = new DOMParser().parseFromString(await result.text(),'text/html');
        const fresh = doc.querySelector('#conversations');
        if (!fresh || document.body.classList.contains('word-editing')) return;
        document.querySelector('#conversations').replaceWith(fresh);
        if (pinned) bottom();
        else document.querySelector('#thread').scrollTop = offset;
        state = JSON.parse(doc.querySelector('#live').textContent);
      } else {
        state = next;
        if (relevant) {
          const playing = [...document.querySelectorAll('video,audio')].some(el => !el.paused);
          if (dirty || playing || menu.open || document.querySelector('dialog[open], #newplan:not([style*="none"]), .tick:disabled')) {
            document.querySelector('#refresh').hidden = false;
          } else {
            location.reload();
            return;
          }
        }
      }
      badges();
      const alert = changed.map(k => document.querySelector('[data-topic="'+k+'"]')).find(el => el && !el.hidden);
      if (alert) window.toast(alert.textContent,'ok');
    } catch { /* Retry after reconnecting. */ }
    finally { busy = false; }
  }
  setInterval(poll,5000);
  document.addEventListener('visibilitychange',poll);
  window.addEventListener('focus',poll);
})();
