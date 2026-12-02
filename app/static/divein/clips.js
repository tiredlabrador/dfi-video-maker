/*
 * Clips on their own: camera footage with no mix. Each clip is made whole,
 * with its own sound, the look and the graphics.
 *
 * What the page shows follows what's loaded (`mode()`):
 *   'none'   nothing yet: start with the footage
 *   'cover'  just a photo: the 1:1 cover, to frame and export
 *   'clips'  footage, no mix: a strip of clips along the bottom, no timeline,
 *            no photo, and Details only if the tape or name is on
 *   'mix'    a mix: the full editor, clips cut from the mix's timeline
 */
'use strict';

function mode() {
  if (state.task === 'divein') return state.audio ? 'mix' : 'none';
  if (state.task === 'effects') return state.clips ? 'clips' : 'none';
  if (state.task === 'cover') return state.photo ? 'cover' : 'none';
  return 'none';
}

/** The clip being worked on in clips mode, or null. */
function currentClip() {
  return (state.clips && state.clips.list[state.selected]) || null;
}

/** Show the parts of the page this mode uses, and hide the rest. */
function updateMode() {
  const m = mode();
  if (m !== state.modeShown) {
    show($('files'), false);                        // what was made before isn't of this
    if (m === 'cover') state.format = 'square';     // all there is to see
    else if (state.modeShown === 'cover') state.format = 'portrait';
  }
  state.modeShown = m;
  document.body.classList.toggle('mode-clips', m === 'clips');
  document.body.classList.toggle('mode-mix', m === 'mix');
  document.body.classList.toggle('mode-none', m === 'none');
  document.body.classList.toggle('mode-cover', m === 'cover');
  for (const t of ['effects', 'divein', 'cover']) document.body.classList.toggle(`task-${t}`, state.task === t);
  document.body.classList.toggle('no-task', !state.task);
  setSegment('task-choice', state.task || '');
  $('footage-heading').textContent = state.task === 'effects' ? 'Videos' : 'Footage';
  showFolder(state.task === 'effects' ? state.clipsFolder : $('footage-folder').value);
  show($('footage-tag'), state.task === 'divein');
  show($('mix-tag'), false);
  show($('audio-actions'), m === 'mix');
  show($('soundcloud-link'), m !== 'mix');
  show($('photo-actions'), Boolean(state.photo) && state.task === 'divein');
  show($('details-section'), m === 'mix' || Boolean(state.photo) || $('tape-on').checked || $('name-on').checked);
  show($('clip-strip'), m === 'clips');
  show($('mix-dock'), m !== 'clips');
  show($('square-choice'), m === 'mix' && Boolean(state.photo));
  show($('prev-clip'), m === 'clips' || m === 'mix');
  show($('next-clip'), m === 'clips' || m === 'mix');
  $('prev-clip').title = m === 'clips' ? 'Previous clip ([)' : 'Previous clip';
  $('next-clip').title = m === 'clips' ? 'Next clip (])' : 'Next clip';
  if (m !== 'cover' && !(m === 'mix' && state.photo)) state.format = 'portrait';
  setSegment('format-choice', state.format === 'square' ? 'square' : state.aspect);
  // In clips mode the footage plays its own sound; with a mix, the mix's.
  $('footage').muted = m !== 'clips';
  show($('timeline'), m === 'clips' || m === 'mix');
  updateActions();
  showLog();
}

/** The D-Log switch: only when some of the footage on hand was filmed flat. */
function showLog() {
  const m = mode();
  const flat = m === 'clips' ? state.clips.list.some((c) => c.log)
    : Boolean(state.footage && state.footage.matches.some((f) => f.log));
  show($('lut-row'), flat);
}

/* ── reading the clips ───────────────────────────────────────────── */

let clipsRequest = 0;

/** Follow a job until it's done; resolves with its final state. */
function followJob(id, onProgress) {
  return new Promise((resolve) => {
    const timer = setInterval(async () => {
      let s;
      try { s = await (await fetch(`/api/divein/jobs/${id}`)).json(); } catch { return; }
      if (s.status !== 'done' && s.status !== 'error') { onProgress(s); return; }
      clearInterval(timer);
      resolve(s);
    }, 300);
  });
}

/**
 * Read the clips in `folder` (just `names`, if some files were dropped rather
 * than a folder). `restored`: the last session, to pick its framing back up.
 */
async function readClips(folder, names = null, restored = null) {
  const request = ++clipsRequest;
  const status = $('footage-status');
  status.textContent = 'Reading the clips…';
  let job;
  try {
    job = await (await postJSON('/api/divein/clips', { folder, names })).json();
  } catch (error) {
    if (request !== clipsRequest) return;
    status.textContent = error.message;
    if (!restored) setError(error.message);
    return;
  }
  const s = await followJob(job.id, (p) => {
    if (request === clipsRequest) status.textContent = `${p.message || 'Reading the clips'}…`;
  });
  if (request !== clipsRequest || state.audio) return;      // replaced, or a mix took over
  if (s.status === 'error') {
    status.textContent = s.error || 'The clips couldn’t be read.';
    if (!restored) setError(status.textContent);
    return;
  }
  pause();
  closeExact();
  const keep = restored && restored.clips && restored.clips.folder === folder;
  state.clips = { token: s.clips.token, folder, names, list: s.clips.list };
  state.clipFraming = keep ? (restored.clip_framing || {}) : {};
  state.clipSkip = new Set(keep ? (restored.clip_skip || []) : []);
  const again = keep ? state.clips.list.findIndex((c) => c.name === restored.clip_name) : -1;
  state.selected = Math.max(0, again);
  state.clipTime = keep && again >= 0 ? Number(restored.clip_time) || 0 : 0;
  status.textContent = clipsSummary(s.clips);
  updateMode();
  renderClipStrip();
  updateViewer();
  refreshExport();
  saveSession();
}

function clipsSummary(found) {
  const n = found.list.length;
  const total = found.list.reduce((sum, c) => sum + c.duration, 0);
  const skipped = (found.skipped || []).length;
  return `${n} clip${n === 1 ? '' : 's'} · ${timecode(total)} in all`
    + (skipped ? ` · ${skipped} couldn’t be read` : '');
}

function forgetClips() {
  clipsRequest += 1;
  state.clips = null;
  state.clipTime = 0;
  updateMode();
  updateViewer();
  refreshExport();
}

/* ── the strip of clips along the bottom ─────────────────────────── */

/** A long name cut in the middle: camera files differ at the end. */
function middle(name, most) {
  if (name.length <= most) return name;
  const end = Math.floor((most - 1) * 0.6);
  return `${name.slice(0, most - 1 - end)}…${name.slice(-end)}`;
}

function thumbURL(i) {
  return `/api/divein/clips/thumb?clips=${encodeURIComponent(state.clips.token)}&video=${i}`;
}

function renderClipStrip() {
  const box = $('clip-cards');
  box.innerHTML = '';
  if (!state.clips) return;
  state.clips.list.forEach((clip, i) => {
    const b = document.createElement('button');
    b.type = 'button';
    b.className = `clip-card${i === state.selected ? ' is-selected' : ''}`;
    b.setAttribute('aria-pressed', String(i === state.selected));
    b.title = clip.name;
    const img = document.createElement('img');
    img.alt = '';
    img.loading = 'lazy';
    img.src = thumbURL(i);
    const name = document.createElement('span');
    name.className = 'clip-name';
    name.textContent = middle(clip.name.replace(/\.(mp4|mov|m4v)$/i, ''), 16);
    const len = document.createElement('span');
    len.className = 'clip-len';
    len.textContent = timecode(clip.duration);
    b.append(img, name, len);
    b.addEventListener('click', () => selectOwnClip(i));
    box.append(b);
  });
  updateScrub();
}

/** From looking at the cover, back to the clips. */
function leaveCover() {
  if (state.format !== 'square') return;
  state.format = 'portrait';
  setSegment('format-choice', state.aspect);
  prepareDraftSources();
}

function selectOwnClip(i) {
  if (!state.clips || i < 0 || i >= state.clips.list.length) return;
  leaveCover();
  const wasPlaying = state.playing;
  if (i !== state.selected) {
    pause();
    state.selected = i;
    state.clipTime = 0;
  }
  closeExact();
  [...$('clip-cards').children].forEach((c, k) => {
    c.classList.toggle('is-selected', k === i);
    c.setAttribute('aria-pressed', String(k === i));
  });
  $('clip-cards').children[i]?.scrollIntoView({ block: 'nearest', inline: 'nearest' });
  updateViewer();
  updateScrub();
  saveSession();
  if (wasPlaying && !state.playing) playOwnClip();
}

function stepClip(direction) {
  if (state.clips) selectOwnClip(Math.max(0, Math.min(state.clips.list.length - 1, state.selected + direction)));
}

function updateScrub() {
  const clip = currentClip();
  const scrub = $('clip-scrub');
  if (!clip) return;
  scrub.max = String(clip.duration);
  if (document.activeElement !== scrub || state.playing || Number(scrub.value) === state.clipTime) setRange(scrub, state.clipTime);
}

/** Go to `t` seconds into the clip on show. */
function seekOwnClip(t, rough = false) {
  const clip = currentClip();
  if (!clip) return;
  state.clipTime = Math.max(0, Math.min(clip.duration, t));
  if (state.playing) $('footage').currentTime = state.clipTime;
  else updateViewer(rough);
  updateScrub();
}

/* ── what the viewer shows ───────────────────────────────────────── */

function footageSrc(at) {
  if (mode() === 'clips') {
    return `/api/divein/footage/video?clips=${encodeURIComponent(state.clips.token)}&video=${at.video}`;
  }
  return `/api/divein/footage/video?audio=${encodeURIComponent(state.audio.token)}&video=${at.video}`;
}

/** The viewer's target in clips mode: the selected clip, at the playhead. */
function clipsTarget() {
  const clip = currentClip();
  if (state.format === 'square') return { t: 0, clip: -1, source: 'photo', at: null };   // the cover
  if (!clip) return { t: 0, clip: -1, source: 'video', at: null };
  return { t: state.clipTime, clip: state.selected, source: 'video',
           at: { video: state.selected, time: state.clipTime, log: Boolean(clip.log) } };
}

/** The black bars to leave out of clip `i`, as [x, y, w, h] in the video's pixels, or null. */
function boxOf(i) {
  if (mode() !== 'clips' || !state.clips) return null;
  const clip = state.clips.list[i];
  return clip && clip.box ? clip.box : null;
}

/** Clip i's framing in clips mode: each clip its own, zoom included. Clips with bars start whole. */
function ownFraming(i) {
  const clip = state.clips && state.clips.list[i];
  const f = clip && state.clipFraming[clip.name];
  if (f) return { cx: f.cx, cy: f.cy, zoom: f.zoom };
  return { cx: 0.5, cy: 0.5, zoom: clip && clip.box ? 0.1 : 1 };   // 0.1: as far out as it goes
}

function setOwnFraming(i, f) {
  const clip = state.clips && state.clips.list[i];
  if (clip) state.clipFraming[clip.name] = { cx: f.cx, cy: f.cy, zoom: f.zoom };
}

/* ── playing a clip, with its own sound ──────────────────────────── */

function playOwnClip() {
  const clip = currentClip();
  if (!clip || state.playing) return;
  leaveCover();
  closeExact();
  if (state.clipTime >= clip.duration - 0.1) state.clipTime = 0;
  state.playing = true;
  setPlayIcon();
  updateViewer();                                    // the frame tools hide while playing
  const el = $('footage');
  el.muted = false;
  el.playbackRate = 1;
  if (Math.abs(el.currentTime - state.clipTime) > 0.05) el.currentTime = state.clipTime;
  const token = ++playToken;
  el.play().catch(() => { if (token === playToken) pause(); });
  stopTicking();
  ticker = setInterval(() => {
    if (token !== playToken) return;
    state.clipTime = el.currentTime;
    updateTime();
    updateScrub();
    if (el.ended) pause();
  }, 40);
}

/* ── making the files ────────────────────────────────────────────── */

/** Everything the server needs to preview or export clips. */
function clipsDesign(extra = {}) {
  return design({
    audio: null, photo: null, starts: [], sources: [],
    clips: state.clips.token,
    footage_crops: state.clips.list.map((_, i) => ownFraming(i)),
    ...extra,
  });
}

/** The clips ticked for export, as numbers. */
function chosenClips() {
  return state.clips.list.map((c, i) => (state.clipSkip.has(c.name) ? -1 : i)).filter((i) => i >= 0);
}

/** The export panel's list in clips mode: one tick box per clip. */
function renderClipsExportList() {
  const list = $('export-list');
  list.innerHTML = '';
  state.clips.list.forEach((clip, i) => {
    const li = document.createElement('li');
    li.className = 'clip-row';
    const label = document.createElement('label');
    const tick = document.createElement('input');
    tick.type = 'checkbox';
    tick.checked = !state.clipSkip.has(clip.name);
    tick.addEventListener('change', () => {
      if (tick.checked) state.clipSkip.delete(clip.name); else state.clipSkip.add(clip.name);
      saveSession();
      renderExportList();
    });
    const img = document.createElement('img');
    img.alt = '';
    img.src = thumbURL(i);
    const name = document.createElement('span');
    name.className = 'when';
    name.textContent = middle(clip.name.replace(/\.(mp4|mov|m4v)$/i, ''), 16);
    name.title = clip.name;
    const len = document.createElement('span');
    len.className = 'src';
    len.textContent = timecode(clip.duration);
    label.append(tick, img, name, len);
    li.append(label);
    list.append(li);
  });
  const n = chosenClips().length;
  const go = $('export-go');
  go.disabled = !n || state.busy;
  go.textContent = `Export ${n} clip${n === 1 ? '' : 's'}`;
  go.title = n ? '' : 'Tick at least one clip';
  explainExport('');
}

function wireClips() {
  $('clip-scrub').addEventListener('input', () => seekOwnClip(Number($('clip-scrub').value), true));
  $('clip-scrub').addEventListener('change', () => seekOwnClip(Number($('clip-scrub').value)));
  $('audio-clear').addEventListener('click', removeMix);
  for (const piece of ['tape', 'name']) $(`${piece}-on`).addEventListener('change', updateMode);
}
