(() => {
  const root = document.querySelector('#planner');
  const form = root.closest('form');
  const {start_date: start, end_date: end, schedule} = form.elements;
  const days = root.querySelector('#days');
  const ms = 86400000;
  const today = new Date();
  const clone = id => root.querySelector(id).content.firstElementChild.cloneNode(true);
  const fields = ['kind', 'title', 'note', 'url', 'source'];
  const read = day => ({
    question: day.querySelector('.question').value,
    tasks: Array.from(day.querySelectorAll('.assignment'), row =>
      Object.fromEntries(fields.map(key => [key, row.querySelector('.' + key).value])))
  });
  const filled = day => day.question || day.tasks.length;
  const count = () => (end.valueAsNumber - start.valueAsNumber) / ms + 1;

  function addTask(day, task = {}) {
    const list = day.querySelector('.activities');
    if (list.children.length >= 20) return;
    const row = clone('#task-template');
    for (const key of fields) {
      if (task[key] !== undefined) row.querySelector('.' + key).value = task[key];
    }
    const kind = row.querySelector('.kind');
    kind.onchange = () => {
      row.querySelector('.title').placeholder = ({
        prayer: uiWords.prayerHint, meditation: uiWords.meditationHint,
        bible: uiWords.bibleHint, audio: uiWords.audioHint, video: uiWords.videoHint,
        book: uiWords.bookHint, activity: uiWords.activityHint
      })[kind.value];
    };
    kind.onchange();
    const name = row.querySelector('.title');
    name.oninput = () => name.setCustomValidity(name.value.trim() ? '' : uiWords.titleNeeded);
    row.querySelector('.remove').onclick = () => { row.remove(); refresh(); };
    list.append(row);
    refresh();
  }

  function populate(day, data) {
    day.querySelector('.activities').replaceChildren();
    day.querySelector('.question').value = data.question;
    data.tasks.forEach(task => addTask(day, task));
    refresh();
  }

  function refresh() {
    Array.from(days.children).forEach((day, i) => {
      const date = new Date(start.valueAsNumber + i * ms);
      const label = date.toLocaleDateString(undefined, {weekday:'short', month:'short', day:'numeric', timeZone:'UTC'});
      const n = day.querySelector('.activities').children.length;
      day.querySelector('summary').textContent = uiWords.day + ' ' + (i + 1) + ' · ' + label + ' · ' + n + (n === 1 ? ' ' + uiWords.single : ' ' + uiWords.plural);
      day.querySelector('.add').disabled = n >= 20;
    });
  }

  function resize() {
    const n = count();
    end.setCustomValidity(n >= 1 && n <= 366 ? '' : uiWords.dateRange);
    if (!end.validity.valid) return;
    const removed = Array.from(days.children).slice(n);
    if (removed.some(day => filled(read(day))) && !confirm(uiWords.shortenPlan)) {
      end.valueAsNumber = start.valueAsNumber + (days.children.length - 1) * ms;
      refresh();
      return;
    }
    removed.forEach(day => day.remove());
    while (days.children.length < n) {
      const day = clone('#day-template');
      day.open = !days.children.length;
      day.querySelector('.add').onclick = () => addTask(day);
      const copy = day.querySelector('.copy');
      if (day.open) copy.remove();
      copy.onclick = () => {
        if (!filled(read(day)) || confirm(uiWords.replaceDay)) {
          populate(day, read(day.previousElementSibling));
        }
      };
      days.append(day);
    }
    refresh();
  }
  start.required = end.required = true;
  if (!start.value) start.valueAsNumber = Date.UTC(today.getFullYear(), today.getMonth(), today.getDate());
  start.onchange = () => {
    if (!start.value) return;
    end.valueAsNumber = start.valueAsNumber + ((days.children.length || 7) - 1) * ms;
    resize();
  };
  end.onchange = resize;
  if (end.value) resize();
  else start.onchange();

  const copyData = document.querySelector('#duplicate-data');
  if (copyData) {
    const draft = JSON.parse(copyData.textContent);
    for (const key of ['title','subtitle','description','season_label']) {
      form.elements[key].value = draft.plan[key] || '';
    }
    form.elements.title.value += ' ' + uiWords.copy;
    end.valueAsNumber = start.valueAsNumber + (draft.days.length - 1) * ms;
    resize();
    draft.days.forEach((data, i) => populate(days.children[i], data));
  }

  form.addEventListener('invalid', e => {
    const day = e.target.closest('details');
    if (day) day.open = true;
  }, true);
  form.onsubmit = event => {
    const data = Array.from(days.children, read);
    if (data.length !== count()) {
      event.preventDefault();
      return;
    }
    schedule.value = JSON.stringify(data);
  };
})();
