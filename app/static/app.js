/*
 * The Dig: the page. One list of tracks: a single track is just a list of one.
 *
 * Each track shows its artwork (as the record it'll be), its title and artist,
 * and its waveform with the 25-second clip on it. On the right is the video
 * itself, live: the record, logo and caption are drawn by the engine that
 * renders, and the sound is cut the way the render cuts it.
 *
 * Talks to the small Python server on this machine: the "upload" is a copy
 * between two folders on your own disk. The list is remembered between visits.
 */
import Sortable from '/static/vendor/sortablejs-1.15.7/sortable.esm.js';

const CLIP = 25;                          // seconds in every video
const SESSION = 'dig-session-v1';
const $ = (id) => document.getElementById(id);
const show = (el, on) => { el.hidden = !on; };
const icon = (name) => `<svg aria-hidden="true"><use href="#i-${name}"/></svg>`;

const state = {
  tracks: [],              // in posting order
  selected: null,
  playing: null,           // the track whose clip is playing
  watching: false,         // a rendered video has the stage
  busy: false,
  job: null,               // {id, ids, whole}: the render under way
  level: true,             // every clip as loud as the rest
  polling: null,
  artFor: null,            // the track whose artwork is being chosen
};
let nextId = 1;
const known = new Map();                  // every track this visit, by id: removed ones can come back

/* ── small helpers ───────────────────────────────────────────────── */

/** Seconds as m:ss, with a tenth if there is one. */
function timecode(seconds) {
  const t = Math.round(Math.max(0, seconds) * 10) / 10;
  const whole = Math.floor(t);
  const tenth = Math.round((t - whole) * 10);
  return `${Math.floor(whole / 60)}:${String(whole % 60).padStart(2, '0')}${tenth ? `.${tenth}` : ''}`;
}

function parseTime(text) {
  const parts = String(text || '').trim().split(':').map(Number);
  if (!String(text).trim() || parts.some((n) => !Number.isFinite(n) || n < 0)) return null;
  return parts.reduce((total, n) => total * 60 + n, 0);
}

const plural = (n, word) => `${n} ${word}${n === 1 ? '' : 's'}`;
const query = (params) => new URLSearchParams(params).toString();
const typing = (el) => el && el.matches && el.matches('input:not([type=range]), textarea');

async function request(path, options) {
  let response;
  try {
    response = await fetch(path, options);
  } catch {
    throw new Error('The app isn’t answering. Is its Terminal window still open?');
  }
  const payload = await response.json().catch(() => ({}));
  if (!response.ok) throw Object.assign(new Error(payload.error || `That didn’t work (${response.status}).`), { status: response.status });
  return payload;
}

function announce(text) { $('announce').textContent = text; }

/* ── adding tracks ───────────────────────────────────────────────── */

const isAudio = (f) => (f.type || '').startsWith('audio/') || /\.(mp3|wav|flac|m4a|aiff?|aac|ogg)$/i.test(f.name);

function newTrack(details) {
  const track = {
    id: nextId++, name: '', title: '', artist: '', start: 0, duration: 0,
    token: null, reading: true, problem: '',
    cover: false, blank: false,           // a cover in the file; and whether it's just the shop's placeholder
    art: 'dfi', own: null,                // 'cover', 'dfi', or the token of your own image
    peaks: null, hover: null, result: null, made: '',
    yours: new Set(),                     // what you've changed: its tags don't overwrite that
    ...details,
  };
  known.set(track.id, track);
  track.el = buildRow(track);
  return track;
}

function addFiles(files) {
  const audio = [...files].filter(isAudio);
  const others = files.length - audio.length;
  if (!audio.length) { notify('Those aren’t audio files. MP3, FLAC, WAV, AIFF and M4A all work.'); return; }
  if (others) notify(`Left out ${plural(others, 'file')} that ${others === 1 ? 'isn’t' : 'aren’t'} audio.`, 'warn');
  for (const file of audio) {
    const track = newTrack({ name: file.name, title: file.name.replace(/\.[^.]+$/, '') });
    state.tracks.push(track);
    $('track-list').append(track.el);
    fillRow(track);
    inspect(track, file);
  }
  if (!state.selected) select(state.tracks[0]);
  refresh();
}

/** Give the app a copy of the track, and read its tags, artwork and waveform. */
async function inspect(track, file) {
  try {
    // Sent as the whole body, straight to disk: a long 24-bit WAV is fine.
    const info = await request('/api/inspect-file', {
      method: 'POST', body: file,
      headers: { 'Content-Type': 'application/octet-stream', 'X-Filename': encodeURIComponent(track.name) },
    });
    track.token = info.upload_token;
    // No tags, but named "Artist - Title": use the name.
    const named = track.name.replace(/\.[^.]+$/, '').match(/^(.+?)\s+[-–]\s+(.+)$/);
    const title = info.track || (named && !info.artist ? named[2].trim() : '');
    const artist = info.artist || (named ? named[1].trim() : '');
    if (title && !track.yours.has('title')) track.title = title;
    if (artist && !track.yours.has('artist')) track.artist = artist;
    track.duration = info.duration || 0;
    track.cover = info.artwork_source === 'embedded';
    track.blank = Boolean(info.blank_cover);
    if (!track.yours.has('art')) track.art = track.cover && !track.blank ? 'cover' : 'dfi';
    if (!info.readable) track.problem = info.error || 'This file couldn’t be read as audio.';
  } catch (error) {
    track.problem = error.message;
  }
  track.reading = false;
  fillRow(track);                                     // even if removed meanwhile: there's Undo
  if (state.selected === track) showTrack();
  refresh();
  saveSession();
  if (!track.problem) loadWave(track).catch(() => {});
}

async function loadWave(track) {
  try {
    const wave = await request(`/api/dig/peaks?${query({ audio: track.token })}`);
    track.peaks = wave.peaks;
    track.duration = wave.duration;
    setStart(track, track.start, true);               // kept inside the track
  } catch (error) {
    if (error.status) {                               // the app answered: it's the track, not the app
      track.problem = error.message;
      fillRow(track);
      refresh();
    }
    throw error;
  }
}

/** Waveforms that couldn't be fetched while the app was away. */
function loadMissingWaves() {
  for (const t of state.tracks) if (t.token && !t.peaks && !t.problem && !t.reading) loadWave(t).catch(() => {});
}

/* ── a row ───────────────────────────────────────────────────────── */

function buildRow(track) {
  const li = document.createElement('li');
  li.className = 'track';
  li.dataset.id = String(track.id);
  li.innerHTML = `
    <button type="button" class="handle" title="Drag to reorder"><span class="num"></span>${icon('grip')}</button>
    <button type="button" class="art" title="Change the artwork" aria-haspopup="menu"><span class="record-thumb"><img alt=""></span>${icon('image')}</button>
    <div class="fields">
      <input class="title" type="text" placeholder="Add a title" aria-label="Title" spellcheck="false" autocomplete="off">
      <input class="artist" type="text" placeholder="Add the artist" aria-label="Artist" spellcheck="false" autocomplete="off">
    </div>
    <button type="button" class="icon-btn listen" title="Play the clip (Space)" aria-label="Play the clip">${icon('play')}</button>
    <div class="wave is-loading" role="slider" tabindex="0" aria-label="Where the clip starts" aria-valuemin="0"><canvas></canvas></div>
    <input class="input clip-time" type="text" value="0:00" aria-label="Clip start" title="Clip start (m:ss)" autocomplete="off">
    <div class="side"></div>
    <button type="button" class="icon-btn remove" title="Remove (Delete)" aria-label="Remove">${icon('close')}</button>
    <p class="clip-note"></p>`;
  const q = (s) => li.querySelector(s);
  for (const field of ['title', 'artist']) {
    q(`.${field}`).addEventListener('input', (e) => { track[field] = e.target.value; track.yours.add(field); changed(track); });
    q(`.${field}`).addEventListener('keydown', (e) => { if (e.key === 'Enter' || e.key === 'Escape') e.target.blur(); });
  }
  q('.clip-time').addEventListener('change', (e) => {
    const t = parseTime(e.target.value);
    if (t === null) { notify('Type the clip start like 1:05.', 'warn'); e.target.value = timecode(track.start); return; }
    setStart(track, t);
  });
  q('.clip-time').addEventListener('keydown', (e) => { if (e.key === 'Enter') e.target.blur(); });
  opensArtMenu(q('.art'), () => track);
  q('.remove').addEventListener('click', () => removeTracks([track]));
  q('.listen').addEventListener('click', () => { select(track); togglePlay(track); });
  q('.handle').addEventListener('keydown', (e) => moveByKey(track, e));
  li.addEventListener('pointerdown', (e) => { if (!e.target.closest('.remove')) select(track); });
  li.addEventListener('focusin', (e) => { if (!e.target.closest('.remove')) select(track); });
  wireWave(track, q('.wave'));
  return li;
}

const artURL = (track, choice = track.art) => `/api/dig/art?${query({ audio: track.token || '', art: choice })}`;
const ART_NAMES = { cover: 'Track’s cover', dfi: 'DFI artwork' };
const artName = (choice) => ART_NAMES[choice] || 'Your image';

/** Set an <img>'s picture, only if it changed. */
function setImage(img, src) {
  if (img.getAttribute('src') !== src) img.src = src;
}

function fillRow(track) {
  const q = (s) => track.el.querySelector(s);
  for (const field of ['title', 'artist']) {
    if (document.activeElement !== q(`.${field}`)) q(`.${field}`).value = track[field];
  }
  if (track.token && !track.problem) setImage(q('.art img'), artURL(track));
  q('.art').setAttribute('aria-label', `Artwork: ${artName(track.art)}`);
  if (document.activeElement !== q('.clip-time')) q('.clip-time').value = timecode(track.start);
  const wave = q('.wave');
  wave.setAttribute('aria-valuemax', String(Math.max(0, Math.floor(track.duration - CLIP))));
  wave.setAttribute('aria-valuenow', String(Math.round(track.start)));
  wave.setAttribute('aria-valuetext', timecode(track.start));
  for (const el of [q('.listen'), wave, q('.clip-time'), q('.art')]) {
    el.toggleAttribute(el === wave ? 'aria-disabled' : 'disabled', Boolean(track.problem) || track.reading);
  }
  wave.classList.toggle('is-loading', !track.peaks && !track.problem);
  track.el.classList.toggle('has-problem', Boolean(track.problem));
  const note = q('.clip-note');
  const short = track.duration && track.duration < CLIP - 0.05;
  const failed = track.result && track.result.status === 'error' ? track.result.error : '';
  note.className = `clip-note${track.problem || failed ? ' error' : short ? ' warn' : ''}`;
  note.textContent = track.problem || failed
    || (short ? `The track is only ${timecode(track.duration)} long, so the sound will stop before the video does.` : '')
    || (track.blank && track.art === 'dfi' ? 'Its cover is Beatport’s blank one, so it has the DFI artwork.' : '');
  renderSide(track);
}

/** The right-hand end of a row: how its video is getting on, and what you can do. */
function renderSide(track) {
  const side = track.el.querySelector('.side');
  const r = track.result;
  const stale = isStale(track);
  let label = '';
  if (track.reading) label = '<span class="state">Reading…</span>';
  else if (track.problem) label = '<span class="state error">Can’t be used</span>';
  else if (r && r.status === 'pending') label = `<span class="state${r.running ? ' running' : ''}">${r.running ? 'Rendering' : 'Waiting'}</span>`;
  else if (r && r.status === 'error') label = '<span class="state error">Failed</span>';
  else if (stale) label = '<span class="state changed">Changed</span>';
  else if (r && r.status === 'done') label = `<span class="state done">${icon('check')}<span class="sr-only">Rendered</span></span>`;
  const idle = !track.reading && !track.problem && !(r && r.status === 'pending');
  const ready = r && r.status === 'done' && !stale;
  const key = `${label}|${idle}|${ready}|${state.busy}|${ready && r.download_url}|${indexOf(track)}|${saver.folder}`;
  if (side.dataset.key === key) return;               // rebuilding it would lose the keyboard's place
  side.dataset.key = key;
  side.innerHTML = label;
  if (ready) {
    const watch = button('Watch the video', 'film', () => { select(track); watchResult(track); });
    const download = document.createElement('a');
    download.className = 'icon-btn';
    download.title = saver.folder ? `Save to ${saver.name()}` : 'Download';
    download.setAttribute('aria-label', `${download.title}: ${track.title || 'the video'}`);
    download.innerHTML = icon('download');
    guard(download, () => [track]);
    side.append(watch, download);
  }
  if (idle && !ready) {
    const one = document.createElement('button');
    one.type = 'button';
    one.className = `btn btn--small btn--ghost render-one${r ? ' is-needed' : ''}`;
    one.textContent = 'Render';
    one.title = 'Render just this track';
    one.disabled = state.busy;
    one.addEventListener('click', () => render([track]));
    side.append(one);
  }
}

function button(title, name, onClick) {
  const b = document.createElement('button');
  b.type = 'button';
  b.className = 'icon-btn';
  b.title = title;
  b.setAttribute('aria-label', title);
  b.innerHTML = icon(name);
  b.addEventListener('click', onClick);
  return b;
}

/** What a video is made from. If that's changed since, it's out of date. */
function madeFrom(track) {
  return JSON.stringify([track.title.trim(), track.artist.trim(), track.start, track.art, state.level]);
}

function isStale(track) {
  const r = track.result;
  return Boolean(r && r.status === 'done' && track.made && madeFrom(track) !== track.made);
}

const isFinished = (t) => Boolean(t.result && t.result.status === 'done' && !isStale(t));
const indexOf = (track) => state.tracks.indexOf(track);
const usable = () => state.tracks.filter((t) => !t.problem);

/** Something about a track changed: show it, and that its video may be out of date. */
function changed(track) {
  if (state.selected === track) {
    stopWatching();
    scheduleLayer();
  }
  fillRow(track);
  refreshHead();
  if (state.selected === track) showAbout();
  saveSession();
}

function removeTracks(tracks) {
  const before = [...state.tracks];
  const at = Math.min(...tracks.map(indexOf));
  if (tracks.includes(state.playing)) pause();
  for (const t of tracks) t.el.remove();
  state.tracks = state.tracks.filter((t) => !tracks.includes(t));
  if (tracks.includes(state.selected)) select(state.tracks[Math.min(at, state.tracks.length - 1)] || null);
  refresh();
  saveSession();
  const what = tracks.length === 1 ? `“${tracks[0].title || tracks[0].name}” removed.` : `${plural(tracks.length, 'track')} removed.`;
  notify(what, 'ok', false, { label: 'Undo', run: () => {
    // Each back beside its old neighbours, wherever they are now.
    for (const t of [...before].reverse().filter((each) => tracks.includes(each))) {
      const was = before.indexOf(t);
      const next = before.slice(was + 1).find((n) => state.tracks.includes(n));
      const previous = before.slice(0, was).reverse().find((n) => state.tracks.includes(n));
      const to = next ? indexOf(next) : previous ? indexOf(previous) + 1 : state.tracks.length;
      state.tracks.splice(to, 0, t);
      if (t.result && t.result.status === 'pending' && !(state.job && state.job.ids.includes(t.id))) t.result = null;
    }
    $('track-list').append(...state.tracks.map((t) => t.el));
    for (const t of tracks) { fillRow(t); drawWave(t); }
    select(tracks[0]);
    refresh();
    loadMissingWaves();
    saveSession();
  } });
}

/** Every clip as loud as the rest, or each as it came. */
function setLevel(on) {
  state.level = on;
  for (const t of state.tracks) fillRow(t);
  refreshHead();
  if (state.selected) showAbout();
  if (state.playing) replaySoon(); else cueSoon();
  saveSession();
}

/* ── the waveform and the clip on it ─────────────────────────────── */

const WAVE = { rest: '#4b4b53', clip: '#ffe14d', played: '#fff8d6' };

function drawWave(track) {
  const canvas = track.el.querySelector('canvas');
  const w = canvas.clientWidth, h = canvas.clientHeight;
  if (!track.peaks || !w) return;
  const ratio = window.devicePixelRatio || 1;
  const pw = Math.round(w * ratio), ph = Math.round(h * ratio);
  if (canvas.width !== pw || canvas.height !== ph) { canvas.width = pw; canvas.height = ph; }
  const ctx = canvas.getContext('2d');
  ctx.setTransform(ratio, 0, 0, ratio, 0, 0);
  ctx.clearRect(0, 0, w, h);
  const xOf = (t) => t / track.duration * w;
  const a = xOf(track.start), b = xOf(Math.min(track.duration, track.start + CLIP));
  const head = state.playing === track ? xOf(track.start + player().currentTime) : a;
  ctx.fillStyle = 'rgba(255, 225, 77, .14)';
  ctx.fillRect(a, 0, Math.max(2, b - a), h);
  const n = track.peaks.length, mid = h / 2;
  for (let x = 0; x < w; x += 1) {
    const i0 = Math.floor(x / w * n), i1 = Math.max(i0 + 1, Math.floor((x + 1) / w * n));
    let v = 0;
    for (let i = i0; i < i1 && i < n; i++) v = Math.max(v, track.peaks[i]);
    const bar = Math.max(1, v ** 1.4 * (h - 8));      // a little steeper: breaks and drops stand out
    const within = x + 0.5 >= a && x < b;
    ctx.fillStyle = within ? (x < head ? WAVE.played : WAVE.clip) : WAVE.rest;
    ctx.fillRect(x, mid - bar / 2, 1, bar);
  }
  ctx.fillStyle = WAVE.clip;
  ctx.fillRect(a, 0, 2, h);
  if (state.playing === track) {
    ctx.fillStyle = '#fff';
    ctx.fillRect(Math.round(head), 0, 1.5, h);
  }
  if (track.hover !== null) {                         // where you're pointing
    const x = xOf(track.hover), text = timecode(track.hover);
    ctx.fillStyle = 'rgba(255,255,255,.6)';
    ctx.fillRect(Math.round(x), 0, 1, h);
    ctx.font = '600 11px -apple-system, sans-serif';
    const tw = ctx.measureText(text).width + 8;
    const tx = x + tw + 4 > w ? x - tw - 3 : x + 4;
    ctx.fillStyle = 'rgba(11,11,12,.85)';
    ctx.beginPath(); ctx.roundRect(tx, 2, tw, 16, 4); ctx.fill();
    ctx.fillStyle = '#fff';
    ctx.fillText(text, tx + 4, 14);
  }
}

function wireWave(track, el) {
  const timeAt = (e) => {
    const box = el.getBoundingClientRect();
    return Math.max(0, Math.min(1, (e.clientX - box.left) / box.width)) * track.duration;
  };
  const inClip = (t) => t >= track.start && t <= track.start + CLIP;
  let grab = null;
  el.addEventListener('pointerdown', (e) => {
    if (!track.peaks || e.button) return;
    const t = timeAt(e);
    // On the clip: drag it from where you hold it. Off it: it starts where you click.
    grab = inClip(t) ? t - track.start : 0;
    if (!inClip(t)) setStart(track, Math.round(t));
    el.setPointerCapture(e.pointerId);
    el.classList.add('is-dragging');
    track.hover = null;
  });
  el.addEventListener('pointermove', (e) => {
    if (!track.peaks) return;
    const t = timeAt(e);
    if (grab !== null) { setStart(track, Math.round(t - grab)); return; }
    el.classList.toggle('is-over-clip', inClip(t));
    track.hover = inClip(t) ? null : Math.round(t);
    drawWave(track);
  });
  const end = () => { grab = null; el.classList.remove('is-dragging'); };
  el.addEventListener('pointerup', end);
  el.addEventListener('pointercancel', end);
  el.addEventListener('pointerleave', () => { track.hover = null; drawWave(track); });
  el.addEventListener('keydown', (e) => {
    if (e.key === 'Home' || e.key === 'End') {
      e.preventDefault();
      setStart(track, e.key === 'Home' ? 0 : track.duration);
    }
  });
}

/** Move the clip. `quiet`: not a change of yours, just keeping it in range. */
function setStart(track, t, quiet = false) {
  const latest = track.duration ? Math.max(0, track.duration - CLIP) : t;
  const start = Math.round(Math.max(0, Math.min(t, latest)) * 10) / 10;
  const moved = start !== track.start;
  track.start = start;
  if (quiet) fillRow(track); else if (moved) changed(track);
  drawWave(track);
  if (moved || quiet) {
    if (state.playing === track) replaySoon();
    else if (state.selected === track) cueSoon();
  }
}

/* ── hearing the clip ────────────────────────────────────────────── */

const listen = new Audio();
listen.preload = 'auto';
const player = () => listen;
let cueTimer = null;
let frame = 0;

const clipURL = (track) => `/api/dig/clip?${query({ audio: track.token, start: track.start, ...(state.level ? { level: 1 } : {}) })}`;

/** Have the selected track's clip ready, so it plays the moment you ask. */
function cue(track) {
  if (!track || !track.token || track.problem || track.reading) return;
  const url = clipURL(track);
  if (listen.getAttribute('src') !== url) listen.src = url;
}

function cueSoon() {
  clearTimeout(cueTimer);
  cueTimer = setTimeout(() => { if (!state.playing) { cue(state.selected); showDeck(); } }, 250);
}

function replaySoon() {
  clearTimeout(cueTimer);
  cueTimer = setTimeout(() => {
    if (!state.playing) return;
    cue(state.playing);
    listen.play().catch((error) => { if (error.name !== 'AbortError') pause(); });
  }, 160);
}

function play(track) {
  if (!track || !track.token || track.problem || track.reading) return;
  stopWatching();
  const was = state.playing;
  state.playing = track;
  cue(track);
  if (was && was !== track) paintPlaying(was);
  paintPlaying(track);
  listen.play().catch((error) => {
    if (error.name === 'AbortError') return;          // moved on to another
    pause();
    notify('That clip couldn’t be played. Is the app still running?');
  });
  cancelAnimationFrame(frame);
  frame = requestAnimationFrame(tick);
}

function pause() {
  listen.pause();
  const track = state.playing;
  state.playing = null;
  cancelAnimationFrame(frame);
  if (track) paintPlaying(track);
}

function togglePlay(track = state.selected) {
  if (state.watching) {                               // a rendered video: play or pause that
    const video = $('player');
    if (video.paused) video.play().catch(() => {}); else video.pause();
    return;
  }
  if (state.playing && state.playing === track) pause(); else play(track);
}

function tick() {
  if (!state.playing) return;
  drawWave(state.playing);
  showDeck();
  frame = requestAnimationFrame(tick);
}

function paintPlaying(track) {
  const on = state.playing === track;
  track.el.classList.toggle('is-playing', on);
  const b = track.el.querySelector('.listen');
  b.querySelector('use').setAttribute('href', on ? '#i-pause' : '#i-play');
  b.setAttribute('aria-label', on ? 'Pause' : 'Play the clip');
  drawWave(track);
  showDeck();
}

function showDeck() {
  const track = state.selected;
  const on = Boolean(track) && state.playing === track;
  $('stage').classList.toggle('is-turning', on && !listen.paused);
  const b = $('play-btn');
  b.querySelector('use').setAttribute('href', on ? '#i-pause' : '#i-play');
  b.setAttribute('aria-label', on ? 'Pause' : 'Play');
  if (!track) return;
  b.disabled = Boolean(track.problem) || track.reading;
  const length = Math.min(CLIP, track.duration ? track.duration - track.start : CLIP);
  const mine = !state.playing || on;                  // the sound loaded is this track's
  const at = mine ? Math.min(length, listen.currentTime || 0) : 0;
  const scrub = $('deck-scrub');
  scrub.max = String(length);
  setRange(scrub, at);
  $('deck-now').textContent = timecode(Math.floor(at));
  $('deck-total').textContent = timecode(Math.round(length));
  $('prev-track').disabled = indexOf(track) === 0;
  $('next-track').disabled = indexOf(track) === state.tracks.length - 1;
}

function wireListening() {
  listen.addEventListener('ended', () => { pause(); listen.currentTime = 0; showDeck(); });
  listen.addEventListener('playing', showDeck);
  listen.addEventListener('loadedmetadata', showDeck);
  $('play-btn').addEventListener('click', () => { stopWatching(); togglePlay(); });
  $('prev-track').addEventListener('click', () => step(-1));
  $('next-track').addEventListener('click', () => step(1));
  $('deck-scrub').addEventListener('input', (e) => {
    const to = Number(e.target.value);                // before pausing redraws the slider
    stopWatching();
    if (state.playing && state.playing !== state.selected) pause();
    cue(state.selected);
    listen.currentTime = to;
    showDeck();
    if (state.selected) drawWave(state.selected);
  });
}

/* ── the list ────────────────────────────────────────────────────── */

function refresh() {
  state.tracks.forEach((t, i) => {
    const n = String(i + 1).padStart(2, '0');
    t.el.querySelector('.num').textContent = n;
    t.el.querySelector('.handle').setAttribute('aria-label', `${n}, track ${i + 1} of ${state.tracks.length}. Up and down arrows move it.`);
    renderSide(t);
  });
  const n = state.tracks.length;
  show($('tracks-head'), n > 0);
  show($('tracks-empty'), n === 0);
  $('tracks-count').textContent = plural(n, 'track');
  refreshHead();
  showDeck();
}

/** The buttons that act on the whole list. */
function refreshHead() {
  const able = usable().length;
  const ready = able > 0 && state.tracks.every((t) => !t.reading) && !state.busy;
  const go = $('render-all');
  if (!state.busy) go.textContent = able > 1 ? `Render ${able}` : 'Render';
  go.disabled = !ready;
  const left = state.tracks.length - able;
  go.title = left ? `${plural(left, 'track')} can’t be used and will be left out` : '';
  $('clear-tracks').disabled = state.busy;
  const made = finished().length;
  const all = able > 0 && made === able;
  go.classList.toggle('btn--ghost', all);             // nothing left to render: downloading comes first
  const zip = $('zip-download');
  show(zip, made > 1 && !state.busy);
  zip.classList.toggle('btn--ghost', !all);
  const verb = saver.folder ? 'Save' : 'Download';
  zip.querySelector('span').textContent = all ? `${verb} all` : `${verb} ${made}`;
  if (made > 1) zip.href = zipURL();
  $('even-volume').disabled = state.busy;
}

const finished = () => state.tracks.filter(isFinished);

const fileURL = (track) => `${track.result.download_url}?n=${indexOf(track) + 1}`;
const zipURL = (tracks = finished()) => `/api/dig/zip?files=${tracks.map((t) => `${t.result.job}:${t.result.index}:${indexOf(t) + 1}`).join(',')}`;

/**
 * Follow a download link only once the file is known to be there: the app
 * forgets its renders when it's restarted, and the browser would save the
 * app's "gone" message as the video.
 */
function guard(link, tracks) {
  if (tracks().length) link.href = urlFor(tracks());
  link.setAttribute('download', '');
  link.addEventListener('click', async (e) => {
    e.preventDefault();
    try {
      await Promise.all([...new Set(tracks().map((t) => t.result.job))].map((id) => request(`/api/jobs/${id}`)));
      deliver(tracks());
    } catch (error) {
      if (error.status === 404) forgetRenders();
      if (error.status === 404) notify('Those videos are gone: the app was restarted since they were made. Render again.', 'warn');
      else if (connection.up) notify(error.message);
    }
  });
}

const urlFor = (tracks) => (tracks.length === 1 ? fileURL(tracks[0]) : zipURL(tracks));

/** Finished videos, to where they go: the chosen folder, or Downloads (as one zip, if several). */
function deliver(tracks) {
  const url = urlFor(tracks);
  if (!saver.folder) { downloadNow(url); return; }
  saver.save(tracks.map((t) => ({ job: t.result.job, index: t.result.index, n: indexOf(t) + 1 })), () => downloadNow(url));
}

/** Everything that says where videos go. */
function saverChanged() {
  for (const t of state.tracks) renderSide(t);
  refreshHead();
  if (state.selected) showAbout();
}

function reorderFromList() {
  const order = [...$('track-list').children].map((li) => Number(li.dataset.id));
  state.tracks.sort((a, b) => order.indexOf(a.id) - order.indexOf(b.id));
  refresh();
  saveSession();
}

/** The number, focused: arrows move the track up and down the list. */
function moveByKey(track, e) {
  const by = { ArrowUp: -1, ArrowDown: 1 }[e.key];
  if (!by) return;
  e.preventDefault();
  e.stopPropagation();
  const from = indexOf(track), to = from + by;
  if (to < 0 || to >= state.tracks.length) return;
  state.tracks.splice(to, 0, ...state.tracks.splice(from, 1));
  const list = $('track-list');
  list.insertBefore(track.el, list.children[by > 0 ? to + 1 : to] || null);
  track.el.querySelector('.handle').focus();
  refresh();
  saveSession();
  announce(`Moved to ${to + 1} of ${state.tracks.length}`);
}

function step(by) {
  const next = state.tracks[indexOf(state.selected) + by];
  if (!next) return;
  const on = Boolean(state.playing);
  select(next);
  next.el.scrollIntoView({ block: 'nearest' });
  if (on) play(next);
}

/* ── the viewer ──────────────────────────────────────────────────── */

function select(track) {
  if (state.selected === track) return;
  state.selected = track;
  for (const t of state.tracks) t.el.classList.toggle('is-selected', t === track);
  stopWatching();
  showTrack();
  saveSession();
}

/** Show the selected track as its video will be (or, with none, what one looks like). */
function showTrack() {
  const track = state.selected;
  show($('deck'), Boolean(track));
  show($('about'), Boolean(track));
  scheduleLayer(0);
  if (!track || (track.token && !track.problem)) {
    setImage($('disc'), `/api/dig/disc?${query(track ? { audio: track.token, art: track.art } : { art: 'dfi' })}`);
    show($('disc'), true);
  }
  if (!track) return;
  if (!state.playing) cueSoon();
  showDeck();
  showAbout();
}

let layerTimer = null;
let layerSeq = 0;

/** Redraw the logo and caption, a moment after you stop typing. */
function scheduleLayer(delay = 120) {
  clearTimeout(layerTimer);
  layerTimer = setTimeout(refreshLayer, delay);
}

async function refreshLayer() {
  const track = state.selected;
  const seq = ++layerSeq;
  const words = track ? { track: track.title.trim() || 'Untitled', artist: track.artist.trim() }
    : { track: 'Track title', artist: 'Artist' };
  const response = await fetch(`/api/dig/layer?${query(words)}`).catch(() => null);
  if (!response || !response.ok || seq !== layerSeq) return;
  const missing = decodeURIComponent(response.headers.get('X-Dig-Missing') || '');
  const url = URL.createObjectURL(await response.blob());
  const img = $('layer');
  const old = img.src;
  img.src = url;
  show(img, true);
  if (old.startsWith('blob:')) URL.revokeObjectURL(old);
  const note = $('viewer-note');
  note.textContent = missing && track
    ? `The DFI font has no ${[...missing].join(' ')}, so ${missing.length === 1 ? 'it' : 'they'} won’t appear in the video.` : '';
  show(note, Boolean(note.textContent));
}

/** Below the stage: the artwork, and the finished video if there is one. */
function showAbout() {
  const track = state.selected;
  if (!track) return;
  $('art-choice').disabled = Boolean(track.problem) || track.reading;
  if (track.token && !track.problem) setImage($('art-choice-img'), artURL(track));
  $('art-choice-name').textContent = track.reading ? 'Reading…' : artName(track.art);
  const made = $('made');
  const r = track.result;
  const on = Boolean(r && r.status === 'done' && !isStale(track));
  show(made, on);
  made.innerHTML = '';
  if (!on) return;
  const wrong = problemsWith(r.probe || {});
  made.classList.toggle('is-wrong', wrong.length > 0);
  const facts = document.createElement('span');
  facts.className = 'grow';
  const p = r.probe || {};
  facts.innerHTML = wrong.length ? '' : icon('check');
  facts.append(wrong.length ? `Check this one: ${wrong.join(', ')}`
    : `${p.width}×${p.height}, ${Math.round((p.duration || 0) * 10) / 10}s, ${((p.size_bytes || 0) / 1048576).toFixed(1)} MB`);
  const watch = document.createElement('button');
  watch.type = 'button';
  watch.className = 'btn btn--small btn--ghost';
  watch.textContent = 'Watch';
  watch.addEventListener('click', () => watchResult(track));
  const download = document.createElement('a');
  download.className = 'btn btn--small btn--ghost';
  download.textContent = saver.folder ? 'Save' : 'Download';
  guard(download, () => [track]);
  made.append(facts, watch, download);
}

/** What was made, checked against what it should be ("it rendered" isn't "it's right"). */
function problemsWith(p) {
  return [
    [p.width === 1080 && p.height === 1350, `it’s ${p.width}×${p.height}`],
    [Math.abs((p.duration || 0) - CLIP) <= 0.05, `it’s ${(p.duration || 0).toFixed(2)}s long`],
    [p.video_codec === 'h264' && p.pix_fmt === 'yuv420p', `the video is ${p.video_codec}`],
    [p.audio_codec === 'aac' && p.channels === 2, `the sound is ${p.audio_codec || 'missing'}`],
  ].filter(([right]) => !right).map(([, what]) => what);
}

function watchResult(track) {
  const r = track.result;
  if (!r || r.status !== 'done') return;
  pause();
  state.watching = true;
  const video = $('player');
  const url = r.download_url;
  if (!(video.getAttribute('src') || '').endsWith(url)) video.src = url;
  show(video, true);
  show($('exact-bar'), true);
  video.play().catch(() => {});
}

function stopWatching() {
  if (!state.watching) return;
  state.watching = false;
  $('player').pause();
  show($('player'), false);
  show($('exact-bar'), false);
}

/* ── the artwork ─────────────────────────────────────────────────── */

const menu = $('art-menu');
let menuAnchor = null;
let menuReturns = false;                  // closed by the keyboard or a choice: give the focus back

/** Make a button open the menu, or close it if it's the one that opened it. */
function opensArtMenu(anchor, track) {
  // Pressing it closes the menu (as pressing anywhere does), so remember it was open.
  let wasOpen = false;
  anchor.addEventListener('pointerdown', () => { wasOpen = menu.matches(':popover-open') && menuAnchor === anchor; });
  anchor.addEventListener('click', () => {
    if (wasOpen) { wasOpen = false; if (menu.matches(':popover-open')) menu.hidePopover(); return; }
    openArtMenu(track(), anchor);
  });
}

function chosen() {
  menuReturns = true;
  menu.hidePopover();
}

/** The choices for a track's artwork, beside whatever was clicked. */
function openArtMenu(track, anchor) {
  if (!track || track.problem || track.reading) return;
  select(track);
  menuReturns = false;
  menu.innerHTML = '';
  const choice = (value, name, enabled = true) => {
    const b = document.createElement('button');
    b.type = 'button';
    b.setAttribute('role', 'menuitemradio');
    b.setAttribute('aria-checked', String(track.art === value));
    b.disabled = !enabled;
    b.innerHTML = `<span class="record-thumb">${enabled ? `<img alt="" src="${artURL(track, value)}">` : ''}</span>`
      + `<span class="name">${name}</span><svg class="check" aria-hidden="true"><use href="#i-check"/></svg>`;
    b.addEventListener('click', () => { chosen(); setArt([track], value); });
    menu.append(b);
  };
  const plain = (name, onClick) => {
    const b = document.createElement('button');
    b.type = 'button';
    b.className = 'plain';
    b.setAttribute('role', 'menuitem');
    b.textContent = name;
    b.addEventListener('click', () => { chosen(); onClick(); });
    menu.append(b);
  };
  choice('cover', track.cover ? (track.blank ? 'Beatport’s blank cover' : ART_NAMES.cover) : 'No cover in the file', track.cover);
  choice('dfi', ART_NAMES.dfi);
  if (track.own) choice(track.own, 'Your image');
  menu.append(document.createElement('hr'));
  plain(track.own ? 'Choose another image…' : 'Choose an image…', () => { state.artFor = track; $('art-input').click(); });
  if (usable().length > 1) plain('Use the DFI artwork on every track', () => setArt(usable(), 'dfi'));

  menuAnchor = anchor;
  anchor.setAttribute('aria-expanded', 'true');
  menu.showPopover();
  const at = anchor.getBoundingClientRect(), w = menu.offsetWidth, h = menu.offsetHeight;
  const below = at.bottom + 6 + h < innerHeight;
  const left = Math.max(8, Math.min(at.left, innerWidth - w - 8));
  menu.style.left = `${left}px`;
  menu.style.top = `${below ? at.bottom + 6 : Math.max(8, at.top - h - 6)}px`;
  menu.style.setProperty('--origin', `${Math.min(w, at.left - left + 24)}px ${below ? 'top' : 'bottom'}`);
  (menu.querySelector('[aria-checked=true]') || menu.querySelector('button')).focus({ focusVisible: false });
}

function wireMenu() {
  menu.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') menuReturns = true;
    const items = [...menu.querySelectorAll('button:not(:disabled)')];
    const at = items.indexOf(document.activeElement);
    const to = { ArrowDown: at + 1, ArrowUp: at - 1, Home: 0, End: items.length - 1 }[e.key];
    if (to === undefined) { if (e.key === 'Tab') menu.hidePopover(); return; }
    e.preventDefault();
    e.stopPropagation();
    items[(to + items.length) % items.length].focus();
  });
  menu.addEventListener('toggle', (e) => {
    if (e.newState === 'open') return;
    menuAnchor?.setAttribute('aria-expanded', 'false');
    if (menuReturns) menuAnchor?.focus({ focusVisible: false });
    menuReturns = false;
  });
}

/** Give tracks an artwork, with a way back if it was more than one. */
function setArt(tracks, value) {
  const before = new Map(tracks.map((t) => [t, t.art]));
  const moved = tracks.filter((t) => t.art !== value);
  for (const t of tracks) t.yours.add('art');
  for (const t of moved) { t.art = value; changed(t); }
  if (moved.includes(state.selected)) showTrack();
  if (moved.length > 1) {
    notify(`${plural(moved.length, 'track')} changed to the DFI artwork.`, 'ok', false, { label: 'Undo', run: () => {
      for (const [t, art] of before) { t.art = art; changed(t); }
      showTrack();
    } });
  }
}

async function useOwnArtwork(track, file) {
  if (!track || !file) return;
  const form = new FormData();
  form.append('artwork', file);
  try {
    const { upload_token: token } = await request('/api/upload', { method: 'POST', body: form });
    track.own = token;
    select(track);
    setArt([track], token);
  } catch (error) {
    notify(error.message);
  }
}

/* ── rendering ───────────────────────────────────────────────────── */

async function render(tracks) {
  if (state.busy || !tracks.length) return;
  const chosen = tracks.filter((t) => !t.problem);
  if (!chosen.length) return;
  pause();
  stopWatching();
  const whole = chosen.length === usable().length;
  for (const t of chosen) { t.result = { status: 'pending' }; t.made = madeFrom(t); }
  setBusy(true);
  let job;
  try {
    job = await request('/api/batch', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        level: state.level,
        items: chosen.map((t) => ({
          upload_token: t.token, track: t.title.trim(), artist: t.artist.trim(),
          clip_start: String(t.start), position: indexOf(t) + 1,
          artwork: t.art === 'dfi' ? 'dfi' : undefined,
          artwork_token: t.art === t.own && t.own ? t.own : undefined,
        })),
      }),
    });
  } catch (error) {
    notify(error.message);
    for (const t of chosen) t.result = null;
    setBusy(false);
    return;
  }
  follow({ id: job.id, ids: chosen.map((t) => t.id), whole });
}

function setBusy(busy) {
  state.busy = busy;
  show($('batch-progress'), busy);
  if (busy) progress(0); else document.title = 'The Dig · DFI Video Maker';
  for (const t of state.tracks) fillRow(t);
  refresh();
  if (state.selected) showAbout();
}

function progress(fraction) {
  const percent = Math.round(fraction * 100);
  $('progress-fill').style.transform = `scaleX(${fraction})`;
  $('batch-progress').setAttribute('aria-valuenow', String(percent));
  $('render-all').textContent = `Rendering ${percent}%`;
  document.title = `${percent}% · The Dig`;
}

/** Keep up with a render until it's done (also after a reload part-way through). */
function follow(job) {
  state.job = job;
  saveSession();
  clearInterval(state.polling);
  const poll = async () => {
    let now;
    try {
      now = await request(`/api/jobs/${job.id}`);
    } catch (error) {
      if (error.status === 404) finish(job, null);    // the app was restarted: it's gone
      return;                                         // otherwise it may come back
    }
    if (state.job !== job) return;
    progress(now.progress || 0);
    take(job, now);
    if (now.status === 'done' || now.status === 'error') finish(job, now);
  };
  state.polling = setInterval(poll, 400);
  poll();
}

/** Put a job's results on its tracks. */
function take(job, now) {
  (now.items || []).forEach((item, i) => {
    const t = known.get(job.ids[i]);                  // removed or not: there's Undo
    if (!t) return;
    const was = t.result && t.result.status;
    t.result = { ...item, job: job.id, index: i };
    if (item.status !== was) fillRow(t); else renderSide(t);
  });
}

function finish(job, now) {
  clearInterval(state.polling);
  state.job = null;
  const all = job.ids.map((id) => known.get(id)).filter(Boolean);
  const mine = all.filter((t) => state.tracks.includes(t));
  if (!now) {
    for (const t of all) t.result = null;
    notify('The app was restarted part-way through. Render again.', 'warn');
  } else if (now.status === 'error') {
    for (const t of all) if (t.result && t.result.status === 'pending') t.result = null;
    notify(now.error || 'That failed.');
  }
  setBusy(false);
  saveSession();
  if (!now || now.status === 'error') return;
  const failed = mine.filter((t) => t.result && t.result.status === 'error').length;
  if (failed) notify(`${plural(failed, 'track')} couldn’t be made: the reason is under ${failed === 1 ? 'it' : 'each'}.`, 'warn', true);
  announce(`${plural(mine.length - failed, 'video')} made`);
  const made = mine.filter(isFinished);
  if (made.length) deliver(job.whole && made.length > 1 ? finished() : made);
}

const isDone = (t) => Boolean(t.result && t.result.status === 'done');

/** The app came back as a new run: what it had made is gone, the tracks aren't. */
function forgetRenders() {
  stopWatching();
  for (const t of state.tracks) if (isDone(t)) t.result = null;
  for (const t of state.tracks) fillRow(t);
  refresh();
  if (state.selected) showAbout();
  saveSession();
}

/* ── remembering the list ────────────────────────────────────────── */

const KEPT = ['name', 'title', 'artist', 'start', 'duration', 'token', 'cover', 'blank', 'art', 'own', 'made'];
let saveTimer = null;
let restoring = false;
let outdated = false;                     // the app is open in another tab, which has saved since

function saveSession() {
  if (restoring || outdated) return;
  clearTimeout(saveTimer);
  saveTimer = setTimeout(saveNow, 250);
}

/** Save what's waiting to be saved (nothing, if nothing's changed). */
function saveNow() {
  if (!saveTimer || restoring || outdated) return;
  clearTimeout(saveTimer);
  saveTimer = null;
  const kept = state.tracks.filter((t) => t.token);
  try {
    localStorage.setItem(SESSION, JSON.stringify({
      tracks: kept.map((t) => ({
        ...Object.fromEntries(KEPT.map((k) => [k, t[k]])),
        result: t.result && t.result.status !== 'pending' && t.result.job
          ? { job: t.result.job, index: t.result.index } : null,
      })),
      level: state.level,
      selected: kept.indexOf(state.selected),
      job: state.job && { ...state.job, ids: state.job.ids.map((id) => kept.findIndex((t) => t.id === id)) },
    }));
  } catch { /* private window: fine */ }
}

/** Another tab changed the list: pick its version up on coming back to this one. */
function wireOtherTabs() {
  window.addEventListener('storage', (e) => { if (e.key === SESSION) outdated = true; });
  const catchUp = () => { if (outdated && !document.hidden && document.hasFocus()) location.reload(); };
  window.addEventListener('focus', catchUp);
  document.addEventListener('visibilitychange', catchUp);
}

/** Pick up the last list, minus anything the app no longer has. */
async function restoreSession() {
  let saved;
  try { saved = JSON.parse(localStorage.getItem(SESSION) || 'null'); } catch { saved = null; }
  if (saved && saved.level === false) { state.level = false; $('even-volume').checked = false; }
  if (!saved || !saved.tracks || !saved.tracks.length) return;
  restoring = true;
  const tracks = saved.tracks.map(({ result, ...details }) => {
    const track = newTrack({ ...details, reading: false });
    track.saved = result;
    return track;
  });
  state.tracks.push(...tracks);
  $('track-list').append(...tracks.map((t) => t.el));
  for (const t of tracks) fillRow(t);
  select(tracks[Math.max(0, saved.selected)] || tracks[0]);
  refresh();
  const jobs = new Map();
  const jobNow = (id) => {
    if (!jobs.has(id)) jobs.set(id, request(`/api/jobs/${id}`).catch(() => null));
    return jobs.get(id);
  };
  const gone = [];
  await Promise.all(tracks.map(async (t) => {
    // Only forget a track the app says it doesn't have: not answering isn't that.
    try { await loadWave(t); } catch (error) { if (error.status === 404) { gone.push(t); return; } }
    const job = t.saved && await jobNow(t.saved.job);
    const item = job && (job.items || [])[t.saved.index];
    if (item && item.status === 'done') t.result = { ...item, ...t.saved };
    delete t.saved;
    fillRow(t);
  }));
  restoring = false;
  if (gone.length) {
    for (const t of gone) t.el.remove();
    state.tracks = state.tracks.filter((t) => !gone.includes(t));
    if (gone.includes(state.selected)) select(state.tracks[0] || null);
    notify(`${plural(gone.length, 'track')} from last time ${gone.length === 1 ? 'is' : 'are'} gone. Add ${gone.length === 1 ? 'it' : 'them'} again.`, 'warn');
  }
  refresh();
  if (state.selected) showAbout();
  if (saved.job && await jobNow(saved.job.id)) {      // a render was under way
    const ids = saved.job.ids.map((i) => (tracks[i] ? tracks[i].id : -1));
    for (const t of tracks) if (ids.includes(t.id)) t.result = { status: 'pending' };
    setBusy(true);
    follow({ ...saved.job, ids });
  }
  saveSession();
}

/* ── wiring ──────────────────────────────────────────────────────── */

function wireDrop() {
  let depth = 0;
  const over = (on) => document.body.classList.toggle('is-over', on);
  const carriesFiles = (e) => [...(e.dataTransfer?.types || [])].includes('Files');
  document.addEventListener('dragenter', (e) => { if (!carriesFiles(e)) return; e.preventDefault(); depth += 1; over(true); });
  document.addEventListener('dragover', (e) => { if (carriesFiles(e)) e.preventDefault(); });
  document.addEventListener('dragleave', (e) => { if (!carriesFiles(e)) return; depth -= 1; if (depth <= 0) { depth = 0; over(false); } });
  document.addEventListener('drop', (e) => {
    if (!e.dataTransfer?.files?.length) return;
    e.preventDefault();
    depth = 0;
    over(false);
    const files = [...e.dataTransfer.files];
    // An image dropped on a track, or on the record, becomes its artwork.
    const image = files.length === 1 && (files[0].type || '').startsWith('image/') ? files[0] : null;
    if (image) {
      const row = e.target.closest && e.target.closest('.track');
      const track = row ? state.tracks.find((t) => t.el === row) : e.target.closest('.viewer-pane') && state.selected;
      if (track) useOwnArtwork(track, image);
      else notify('Drop an image on a track to use it as that track’s artwork.', 'warn');
      return;
    }
    addFiles(files);
  });
}

function wireKeys() {
  document.addEventListener('keydown', (e) => {
    if (e.metaKey || e.ctrlKey || menu.matches(':popover-open')) return;
    const target = e.target, track = state.selected;
    if (typing(target)) return;
    if (e.key === 'Escape') { stopWatching(); return; }
    if (!track) return;
    const own = target.matches && target.matches('button, a, input[type=range], video');
    if (e.key === ' ') {
      if (own) return;
      e.preventDefault();
      togglePlay();
    } else if (e.key === 'ArrowLeft' || e.key === 'ArrowRight') {
      if (target.matches && target.matches('input[type=range], video')) return;
      if (!track.peaks) return;
      e.preventDefault();
      const size = e.altKey ? 0.1 : e.shiftKey ? 5 : 1;
      setStart(track, track.start + (e.key === 'ArrowLeft' ? -size : size));
    } else if (e.key === 'ArrowUp' || e.key === 'ArrowDown') {
      if (target.matches && target.matches('input[type=range], video')) return;
      e.preventDefault();
      step(e.key === 'ArrowUp' ? -1 : 1);
    } else if ((e.key === 'Delete' || e.key === 'Backspace') && !state.busy) {
      e.preventDefault();
      removeTracks([track]);
    }
  });
}

const saver = makeSaver('dig-save-folder', $('save-to'), () => saverChanged());

function wire() {
  watchConnection({ onBack: loadMissingWaves, onRestart: () => { if (!state.job) forgetRenders(); } });
  wireListening();
  wireMenu();
  wireDrop();
  wireKeys();
  for (const id of ['add-tracks', 'tracks-empty']) $(id).addEventListener('click', () => $('tracks-input').click());
  $('tracks-input').addEventListener('change', (e) => { addFiles([...e.target.files]); e.target.value = ''; });
  $('art-input').addEventListener('change', (e) => { useOwnArtwork(state.artFor, e.target.files[0]); state.artFor = null; e.target.value = ''; });
  opensArtMenu($('art-choice'), () => state.selected);
  $('clear-tracks').addEventListener('click', () => { if (state.tracks.length) removeTracks([...state.tracks]); });
  $('render-all').addEventListener('click', () => render(usable()));
  $('even-volume').addEventListener('change', (e) => setLevel(e.target.checked));
  $('exact-close').addEventListener('click', stopWatching);
  $('player').addEventListener('play', pause);        // one sound at a time
  guard($('zip-download'), finished);

  Sortable.create($('track-list'), {
    handle: '.handle', animation: 150, easing: 'cubic-bezier(.23, 1, .32, 1)', onEnd: reorderFromList,
  });
  new ResizeObserver(() => state.tracks.forEach(drawWave)).observe($('track-list'));
  window.addEventListener('pagehide', saveNow);
  wireOtherTabs();
  refresh();
  showTrack();
  restoreSession();
}

wire();
