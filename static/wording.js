(() => {
  const form = document.querySelector('#wording');
  const search = document.querySelector('#find-copy');
  const edited = document.querySelector('#edited');
  const sections = [...form.querySelectorAll('details')];
  const dirty = new Set();
  const words = id => document.querySelector('#'+id);
  function update(row) {
    const field = row.querySelector('textarea');
    const changed = field.value !== field.defaultValue;
    if (changed) dirty.add(field);
    else dirty.delete(field);
    const custom = field.value !== field.dataset.original;
    row.classList.toggle('custom',custom);
    row.querySelector('.restore').disabled = !custom;
    row.querySelector('.original').hidden = !custom;
    words('changes').textContent = dirty.size ? dirty.size + ' ' + uiWords.unsaved : '';
  }
  function filter() {
    let total = 0;
    const term = search.value.toLowerCase().trim();
    for (const section of sections) {
      let count = 0;
      const heading = section.querySelector('summary span').textContent.toLowerCase();
      for (const row of section.querySelectorAll('.copy-row')) {
        const field = row.querySelector('textarea');
        const match = [heading, field.dataset.original, field.value, row.querySelector('label').textContent]
          .some(value => value.toLowerCase().includes(term));
        row.hidden = !match || (edited.checked && !row.classList.contains('custom'));
        if (!row.hidden) count++;
      }
      section.hidden = !count;
      section.open = count && (term || edited.checked || !total);
      section.querySelector('small').textContent = count;
      total += count;
    }
    words('results').textContent = total + ' ' + uiWords.phrases;
    words('empty-search').hidden = !!total;
  }
  form.querySelectorAll('.copy-row').forEach(row => {
    const field = row.querySelector('textarea');
    row.querySelector('.original').textContent = uiWords.original + ' · ' + field.dataset.original;
    row.querySelector('.restore').onclick = () => {
      field.value = field.dataset.original;
      update(row);
      field.focus();
    };
    field.oninput = () => update(row);
    update(row);
  });
  search.oninput = edited.onchange = filter;
  filter();
  form.addEventListener('formdata', e => {
    for (const field of form.querySelectorAll('textarea')) {
      if (!dirty.has(field)) e.formData.delete(field.name);
    }
  });
  form.onsubmit = () => { window.onbeforeunload = null; };
  window.onbeforeunload = event => {
    if (dirty.size) { event.preventDefault(); event.returnValue = ''; }
  };
  search.onkeydown = e => { if (e.key==='Enter') e.preventDefault(); };
})();
