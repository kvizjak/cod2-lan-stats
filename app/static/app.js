// Copy buttons, confirmations and the automatic page refresh.
function copyText(text) {
  // navigator.clipboard is blocked on plain http:// LAN addresses, so use the older method.
  const area = document.createElement('textarea');
  area.value = text;
  area.style.cssText = 'position:fixed;top:0;opacity:0';
  document.body.append(area);
  area.select();
  let ok = false;
  try { ok = document.execCommand('copy'); } catch { /* reported by the button */ }
  area.remove();
  return ok;
}

document.addEventListener('click', (event) => {
  const button = event.target.closest('[data-copy]');
  if (!button) return;
  const label = button.dataset.label ??= button.textContent;
  if (copyText(button.dataset.copy)) {
    button.textContent = 'Copied';
  } else {
    getSelection().selectAllChildren(button.previousElementSibling);
    button.textContent = 'Press Ctrl+C';
  }
  setTimeout(() => { button.textContent = label; }, 2000);
});

document.addEventListener('submit', (event) => {
  const question = event.target.dataset.confirm;
  if (question && !confirm(question)) event.preventDefault();
});

// Save one table row without reloading, so edits in other rows are not lost.
async function autosave(field) {
  if (!field.form.reportValidity()) return;
  const flash = document.getElementById('flash');
  let message = 'Not saved: no connection to the app.';
  let bad = true;
  try {
    const response = await fetch(field.form.action, {
      method: 'POST', body: new URLSearchParams(new FormData(field.form)) });
    if (response.url.endsWith('/admin/login')) { location.reload(); return; }
    const shown = new DOMParser().parseFromString(await response.text(), 'text/html').getElementById('flash');
    message = shown.textContent;
    bad = !response.ok || shown.classList.contains('bad');
  } catch { /* the message above is shown */ }
  flash.textContent = message;
  flash.classList.toggle('bad', bad);
  flash.hidden = !bad;
  field.classList.toggle('saved', !bad);
  setTimeout(() => field.classList.remove('saved'), 1500);
}

let edited = false;
document.addEventListener('input', () => { edited = true; });
document.addEventListener('change', (event) => {
  if (event.target.matches('[data-submit]')) event.target.form.requestSubmit();
  if (event.target.form?.matches('[data-autosave]')) autosave(event.target);
});

// Schedule page: show how long the chosen round robins take.
const plan = document.querySelector('[data-estimate]');
if (plan) {
  const show = () => {
    let stages = 0;
    let minutes = 0;
    for (const select of plan.querySelectorAll('select')) {
      const count = plan.dataset.estimate * select.value;
      stages += count;
      minutes += count * select.dataset.minutes;
    }
    plan.querySelector('output').textContent = `${stages} stages, about ${(minutes / 60).toFixed(1)} hours.`;
  };
  plan.addEventListener('change', show);
  show();
}

const main = document.querySelector('main[data-refresh]');
if (main) {
  const offline = document.getElementById('offline');
  let last = null;
  const busy = () => edited || main.querySelector('details[open]') || !getSelection().isCollapsed
    || document.activeElement?.matches('input, select');
  setInterval(async () => {
    try {
      const response = await fetch(location.pathname, {
        headers: { 'X-Refresh': '1' }, signal: AbortSignal.timeout(4000) });
      if (!response.ok) throw new Error(response.status);
      offline.hidden = true;
      const next = new DOMParser().parseFromString(await response.text(), 'text/html');
      document.title = next.title;
      const html = next.querySelector('main').innerHTML;
      last ??= main.innerHTML;
      // Never replace the page while someone is typing, selecting or using an open menu.
      if (html !== last && !busy()) { main.innerHTML = html; last = html; }
    } catch { offline.hidden = false; }
  }, 5000);
}
