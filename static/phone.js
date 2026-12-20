(async () => {
  const panel = document.querySelector('#phone');
  const enable = panel.querySelector('#enable-phone');
  const stop = panel.querySelector('#phone-stop');
  const disable = stop.querySelector('button');
  const options = panel.querySelector('#phone-options');
  const status = name => panel.querySelectorAll('[data-phone]').forEach(el => {
    el.hidden = el.dataset.phone !== name;
  });
  function active(on) {
    stop.hidden = !on;
    panel.querySelector('#phone-enable').hidden = on;
    panel.querySelector('#phone-save').hidden = !on;
    status(on ? 'enabled' : 'off');
  }
  async function save(data) {
    const response = await fetch(panel.dataset.url, {
      method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(data)
    });
    if (!response.ok || response.redirected) throw new Error();
    return response.json();
  }
  const apple = /iPhone|iPad|iPod/.test(navigator.userAgent) ||
    (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1);
  if (apple && !navigator.standalone && !matchMedia('(display-mode: standalone)').matches) {
    options.hidden = true;
    options.style.display = 'none';
    return status('apple');
  }
  if (!('serviceWorker' in navigator && 'PushManager' in window && 'Notification' in window)) {
    options.style.display = 'none';
    return status('unsupported');
  }
  try {
    await navigator.serviceWorker.register('/sw.js');
    const registration = await navigator.serviceWorker.ready;
    const manager = registration.pushManager;
    let sub = await manager.getSubscription();
    active(panel.dataset.active === 'yes' && !!sub);
    if (Notification.permission === 'denied') status('denied');
    enable.disabled = false;
    enable.onclick = async () => {
      const topics = Array.from(options.querySelectorAll(':checked'), el => el.value);
      if (!topics.length) return status('choose');
      enable.disabled = disable.disabled = true;
      try {
        if (await Notification.requestPermission() !== 'granted') return status('denied');
        const key = panel.dataset.key.replace(/-/g,'+').replace(/_/g,'/');
        const applicationServerKey = Uint8Array.from(atob(key), ch => ch.charCodeAt(0));
        sub = await manager.subscribe({userVisibleOnly:true,applicationServerKey});
        const result = await save({...sub.toJSON(),topics});
        active(result.enabled);
      } catch { status('error'); }
      finally { enable.disabled = disable.disabled = false; }
    };
    disable.onclick = async () => {
      enable.disabled = disable.disabled = true;
      try {
        await save({disable:true});
        active(false);
        if (sub) await sub.unsubscribe();
        sub = null;
      } catch { status('error'); }
      finally { enable.disabled = disable.disabled = false; }
    };
  } catch { status('error'); }
})();
