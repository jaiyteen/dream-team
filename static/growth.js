(() => {
  if ('serviceWorker' in navigator) navigator.serviceWorker.register('/sw.js').catch(() => {});
  const install = document.querySelector('#install');
  window.addEventListener('beforeinstallprompt', event => {
    if (!install) return;
    event.preventDefault();
    install.hidden = false;
    install.onclick = () => { event.prompt(); install.hidden = true; };
  });
  const clock = document.querySelector('#clock');
  if (!clock) return;
  const select = document.querySelector('#duration');
  const button = document.querySelector('#start');
  const message = document.querySelector('#timer-message');
  let timer = {minutes:30, remaining:1800000, end:0};
  try { Object.assign(timer, JSON.parse(localStorage.getItem('prayerTimer'))); } catch {}
  select.value = timer.minutes;
  function save() {
    try { localStorage.setItem('prayerTimer', JSON.stringify(timer)); } catch {}
    render();
  }
  const keys = document.querySelector('#word-keys');
  const editorKeys = keys && JSON.parse(keys.textContent);
  function timerText(element, name) {
    const target = element.querySelector('[data-word]') || element;
    if (document.body.classList.contains('word-editing')) return;
    if (editorKeys) target.dataset.word = editorKeys[name];
    if (target.textContent !== uiWords[name]) target.textContent = uiWords[name];
  }
  function render() {
    if (timer.end) {
      timer.remaining = Math.max(0,timer.end - Date.now());
      if (!timer.remaining) {
        timer.end = 0;
        save();
        return;
      }
    }
    const seconds = Math.ceil(timer.remaining / 1000);
    clock.textContent = [Math.floor(seconds/60), seconds%60].map(n => String(n).padStart(2,'0')).join(':');
    timerText(button, timer.end ? 'pause' : seconds && seconds < timer.minutes*60 ? 'resume' : 'start');
    select.disabled = !!timer.end;
    timerText(message, seconds ? 'timer' : 'finished');
  }
  button.onclick = () => {
    if (!timer.remaining) timer.remaining = timer.minutes * 60000;
    timer.end = timer.end ? 0 : Date.now() + timer.remaining;
    save();
  };
  select.onchange = document.querySelector('#reset').onclick = () => {
    timer = {minutes:Number(select.value), remaining:select.value*60000, end:0};
    save();
  };
  render();
  setInterval(render, 500);
})();
