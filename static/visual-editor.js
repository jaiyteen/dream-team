(() => {
  const byId = id => document.getElementById(id);
  const editor = byId('visual-editor');
  const fields = JSON.parse(byId('page-words').textContent);
  const browserKeys = JSON.parse(byId('word-keys').textContent);
  const pencil = byId('pencil');
  const bar = byId('word-bar');
  const pages = byId('word-pages');
  const save = byId('word-save');
  const tip = byId('word-tip');
  const dialog = byId('word-dialog');
  const input = byId('word-input');
  const choice = byId('word-choice');
  const changes = new Map();
  const originals = new Map();
  const isPreview = Boolean(editor.dataset.preview);
  let current, saving = false;
  const active = () => !bar.hidden;
  const currentValue = key => changes.get(key) ?? fields[key].value;

  function remember(node) {
    if (originals.has(node)) return;
    if (node.matches('input,textarea')) originals.set(node, node.placeholder);
    else originals.set(node, Array.from(node.childNodes));
  }

  function render(key, value) {
    for (const node of document.querySelectorAll('[data-word],[data-option-word]')) {
      if ((node.dataset.word || node.dataset.optionWord) !== key) continue;
      remember(node);
      const original = originals.get(node);
      if (typeof original === 'string') node.placeholder = value;
      else if (value === fields[key].value) node.replaceChildren(...original);
      else {
        const prefix = node.matches('option') ? original.map(n => n.textContent).join('').split(fields[key].value)[0] : '';
        node.textContent = prefix + value;
      }
    }
  }

  function updateBar() {
    save.disabled = saving || !changes.size;
    tip.textContent = changes.size ? changes.size + (changes.size === 1 ? ' unsaved change' : ' unsaved changes') : 'Click highlighted text to edit';
  }

  function openEditor(planner = false) {
    if (planner && byId('newplan')) byId('newplan').style.display = 'block';
    bar.hidden = false;
    pencil.hidden = true;
    pencil.setAttribute('aria-expanded','true');
    document.body.classList.add('word-editing');
    for (const node of document.querySelectorAll('span[data-word]')) node.tabIndex = 0;
    if (planner) byId('newplan')?.scrollIntoView({block:'center'});
    updateBar();
  }

  function selectPhrase(key) {
    current = key;
    input.value = currentValue(key);
    input.setCustomValidity('');
    input.maxLength = fields[key].limit || 4000;
    byId('word-reset').hidden = !!fields[key].scope;
    const tokens = fields[key].default?.match(/\{\w+\}/g);
    byId('word-help').textContent = fields[key].scope || (tokens ? 'Keep these placeholders: ' + tokens.join(', ') :
      'Updates every place this phrase is used.');
    input.focus();
    input.select();
  }

  function edit(node) {
    if (saving) return;
    const options = [...node.querySelectorAll('[data-option-word]')];
    choice.hidden = !options.length;
    choice.replaceChildren(...options.map(o => new Option(o.textContent,o.dataset.optionWord)));
    if (options.length) choice.value = node.selectedOptions[0]?.dataset.optionWord || options[0].dataset.optionWord;
    const key = node.dataset.word || choice.value;
    if (!fields[key]) return;
    node.classList.add('word-target');
    const above = node.getBoundingClientRect().top > innerHeight / 2;
    dialog.style.inset = above ? '12px 0 auto' : 'auto 0 12px';
    dialog.showModal();
    selectPhrase(key);
  }

  function cancelPhrase() {
    if (current) render(current, currentValue(current));
    dialog.close();
  }
  dialog.onclose = () => {
    document.querySelector('.word-target')?.classList.remove('word-target');
    current = null;
  };
  dialog.oncancel = e => { e.preventDefault(); cancelPhrase(); };
  byId('word-cancel').onclick = cancelPhrase;
  input.oninput = () => {
    input.setCustomValidity('');
    render(current,input.value);
  };
  byId('word-reset').onclick = () => {
    input.value = fields[current].default;
    input.oninput();
  };
  choice.onchange = () => {
    render(current,currentValue(current));
    selectPhrase(choice.value);
  };
  byId('word-form').onsubmit = event => {
    event.preventDefault();
    const value = input.value.trim();
    const tokens = fields[current].default?.match(/\{\w+\}/g) || [];
    if (!value || tokens.some(token => !value.includes(token))) {
      input.setCustomValidity('Enter wording and keep the required placeholders.');
      input.reportValidity();
      return;
    }
    if (fields[current].value === value) changes.delete(current);
    else changes.set(current,value);
    render(current,value);
    dialog.close();
    updateBar();
  };

  pencil.onclick = () => openEditor();
  function exit() {
    if (saving || (changes.size && !confirm('Discard unsaved wording changes?'))) return;
    for (const key of changes.keys()) render(key,fields[key].value);
    changes.clear();
    if (isPreview) {
      location.assign(byId('word-exit').dataset.home);
      return;
    }
    bar.hidden = true;
    pencil.hidden = false;
    pencil.setAttribute('aria-expanded','false');
    document.body.classList.remove('word-editing');
    document.querySelectorAll('span[data-word]').forEach(node => node.removeAttribute('tabindex'));
    if (location.hash.startsWith('#edit-')) history.replaceState(null,'',location.pathname+location.search);
    pencil.focus();
  }
  byId('word-exit').onclick = exit;

  function intercept(event) {
    if (editor.contains(event.target)) return;
    if (!active()) {
      if (event.type === 'click' && event.target.closest('[data-start-editor]')) {
        event.preventDefault();
        openEditor();
      }
      return;
    }
    const target = event.target.closest('[data-word],select:has([data-option-word])') ||
      event.target.closest('button,a,summary')?.querySelector('[data-word]');
    if (!target && event.target.closest('summary')) return;
    if (event.type === 'click' && !target && event.target.closest('a,button')) {
      tip.textContent = 'Select highlighted wording to edit it';
    }
    event.preventDefault();
    event.stopImmediatePropagation();
    if (event.type === 'click' && target) edit(target);
  }
  // Capture before the app's confirmation, navigation and task handlers.
  for (const type of ['click','submit','pointerdown','auxclick']) window.addEventListener(type,intercept,true);
  window.addEventListener('keydown',event => {
    if (!active() || editor.contains(event.target)) return;
    if (event.key==='Escape') exit();
    if (!['Enter',' '].includes(event.key)) return;
    const node = event.target.closest('[data-word],select:has([data-option-word])');
    if (node) { event.preventDefault(); edit(node); }
  },true);
  window.addEventListener('beforeunload',event => {
    if (changes.size) { event.preventDefault(); event.returnValue = ''; }
  });
  pages.onchange = () => {
    const url = pages.value;
    pages.value = pages.querySelector('option[selected]')?.value || '';
    if (!url || saving || (changes.size && !confirm('Discard changes and switch pages?'))) return;
    for (const key of changes.keys()) render(key,fields[key].value);
    changes.clear();
    const next = new URL(url,location.href);
    if (next.pathname === location.pathname && next.search === location.search && next.hash) {
      openEditor(next.hash === '#edit-planner');
    } else location.assign(url);
  };
  save.onclick = async () => {
    if (saving || !changes.size) return;
    saving = true;
    save.disabled = true;
    tip.textContent = 'Saving…';
    const payload = Object.fromEntries([...changes].map(([key,value]) =>
      [key,{value,before:fields[key].value}]));
    try {
      const response = await fetch(editor.dataset.save, {
        method:'POST',headers:{'Content-Type':'application/json'}, body:JSON.stringify(payload)
      });
      const data = await response.json();
      if (!response.ok || !data.saved) throw new Error(data.error || 'Could not save.');
      for (const field of document.querySelectorAll('[data-sync-word]')) {
        const key = field.dataset.syncWord;
        if (key in data.saved && field.value === fields[key].value) {
          field.value = field.defaultValue = data.saved[key];
        }
      }
      for (const [key,value] of Object.entries(data.saved)) fields[key].value = value;
      for (const [name,key] of Object.entries(browserKeys)) {
        if (key in data.saved) uiWords[name] = data.saved[key];
      }
      changes.clear();
      originals.clear();
      tip.textContent = 'Saved for everyone';
    } catch(error) {
      tip.textContent = error instanceof SyntaxError ? 'Save failed. Check your sign-in.' : error.message;
    } finally {
      saving = false;
      save.disabled = !changes.size;
    }
  };
  if (isPreview || ['#edit-wording','#edit-planner'].includes(location.hash)) openEditor(location.hash === '#edit-planner');
})();
