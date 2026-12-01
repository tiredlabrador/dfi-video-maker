/*
 * What both pages share: messages, the connection to the app, segmented
 * controls and downloads. A plain script, so both pages can use it.
 */
'use strict';

/* ── messages ────────────────────────────────────────────────────── */

const TOAST_MS = { error: 12000, warn: 9000, ok: 6000 };

/**
 * A message in the corner. It goes by itself (not while you're pointing at
 * it), unless `sticky`. The same message twice just stays up longer.
 * `action`: {label, run} adds a button, e.g. Undo.
 */
function notify(message, kind = 'error', sticky = false, action = null) {
  if (!message) return null;
  const box = document.getElementById('toasts');
  let toast = [...box.children].find((t) => t.dataset.text === message && !t.classList.contains('is-leaving'));
  if (toast && action) { toast.remove(); toast = null; }      // a fresh one, with the new action
  if (!toast) {
    toast = document.createElement('div');
    toast.className = `toast ${kind}`;
    toast.dataset.text = message;
    toast.setAttribute('role', kind === 'error' ? 'alert' : 'status');
    const text = document.createElement('p');
    text.textContent = message;
    toast.append(text);
    if (action) {
      const button = document.createElement('button');
      button.type = 'button';
      button.className = 'toast-action';
      button.textContent = action.label;
      button.addEventListener('click', () => { closeToast(toast); action.run(); });
      toast.append(button);
    }
    const close = document.createElement('button');
    close.type = 'button';
    close.className = 'toast-close';
    close.setAttribute('aria-label', 'Close');
    close.innerHTML = '<svg aria-hidden="true"><use href="#i-close"/></svg>';
    close.addEventListener('click', () => closeToast(toast));
    toast.append(close);
    toast.addEventListener('pointerenter', () => clearTimeout(toast.timer));
    toast.addEventListener('pointerleave', () => startToast(toast));
    box.append(toast);
    while (box.children.length > 4) box.firstChild.remove();
  }
  toast.sticky = sticky;
  toast.kind = kind;
  startToast(toast);
  return toast;
}

function startToast(toast) {
  clearTimeout(toast.timer);
  if (!toast.sticky) toast.timer = setTimeout(() => closeToast(toast), TOAST_MS[toast.kind] || 6000);
}

function closeToast(toast) {
  if (!toast) return;
  clearTimeout(toast.timer);
  toast.classList.add('is-leaving');
  setTimeout(() => toast.remove(), 160);
}

/* ── the connection to the app ───────────────────────────────────── */

const connection = { up: true, run: null, toast: null, missing: [] };

/**
 * Keep an eye on the app (it stops if its Terminal window is closed) and on
 * what it's missing. The status only appears when something's wrong.
 * `onBack` is called when it answers again after going quiet; `onRestart` when
 * it's come back as a new run, so what it had made before is gone.
 */
function watchConnection({ onBack = () => {}, onRestart = () => {} } = {}) {
  const status = document.getElementById('health');
  const set = (text, title = '') => {
    status.hidden = !text;
    status.textContent = text;
    status.title = title;
  };
  const check = async () => {
    try {
      const health = await (await fetch('/api/health', { cache: 'no-store' })).json();
      const missing = [...connection.missing];          // anything else this page needs
      if (!health.ffmpeg || !health.ffprobe) missing.push('ffmpeg');
      if (!health.brand_font) missing.push('the font');
      if (!health.overlay) missing.push('the logo');
      if (!health.fallback_art) missing.push('the DFI artwork');
      set(missing.length ? `Missing ${missing.join(', ')}` : '',
          missing.length ? 'Videos won’t look right until this is installed: see INSTALL.md' : '');
      if (!connection.up) {
        closeToast(connection.toast);
        notify('Connected again.', 'ok');
        onBack();
      }
      if (connection.run && connection.run !== health.run) onRestart();
      connection.up = true;
      connection.run = health.run;
    } catch {
      set('Not connected');
      if (connection.up) {
        connection.toast = notify('The app has stopped. Double-click run again and this page will carry on.', 'error', true);
      }
      connection.up = false;
    }
  };
  check();
  setInterval(() => { if (!document.hidden || !connection.up) check(); }, 4000);
  document.addEventListener('visibilitychange', () => { if (!document.hidden) check(); });
}

/* ── segmented controls: a row of radio buttons ──────────────────── */

function setSegment(id, value) {
  const buttons = [...document.querySelectorAll(`#${id} button`)];
  for (const b of buttons) {
    const on = b.dataset.value === value;
    b.setAttribute('aria-checked', String(on));
    b.tabIndex = on ? 0 : -1;
  }
  if (buttons.length && !buttons.some((b) => b.tabIndex === 0)) buttons[0].tabIndex = 0;
}

function wireSegment(id, onChange) {
  const buttons = [...document.querySelectorAll(`#${id} button`)];
  const choose = (b) => {
    if (!b || b.disabled) return;
    setSegment(id, b.dataset.value);
    onChange(b.dataset.value);
  };
  for (const b of buttons) {
    b.tabIndex = b.getAttribute('aria-checked') === 'true' ? 0 : -1;
    b.addEventListener('click', () => choose(b));
    b.addEventListener('keydown', (e) => {            // as a radio group should
      const step = { ArrowLeft: -1, ArrowUp: -1, ArrowRight: 1, ArrowDown: 1 }[e.key];
      if (!step) return;
      e.preventDefault();
      e.stopPropagation();
      const usable = buttons.filter((o) => !o.disabled && !o.hidden);
      const next = usable[(usable.indexOf(b) + step + usable.length) % usable.length];
      next.focus();
      choose(next);
    });
  }
}

/* ── sliders that fill up to the thumb ───────────────────────────── */

function setRange(el, value) {
  const { min, max } = el;
  el.value = String(value);
  const span = Number(max) - Number(min);
  el.style.setProperty('--at', span > 0 ? `${(Number(value) - Number(min)) / span * 100}%` : '0%');
}

/* ── downloads ───────────────────────────────────────────────────── */

function downloadNow(url, name = '') {
  const link = document.createElement('a');
  link.href = url;
  link.download = name;                             // empty: the name the app gives it
  document.body.append(link);
  link.click();
  link.remove();
}
