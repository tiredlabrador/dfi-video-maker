/*
 * What goes in: the mix, the camera footage, the photo. Plus remembering the
 * session, so a reload (or a restart of the app) doesn't lose your work.
 */
'use strict';

const SESSION = 'divein-session-v1';
let chosenThisVisit = false;              // a choice you've made beats the last session
let audioSeq = 0;                         // the latest mix chosen wins, however slow the others

/* ── the mix ─────────────────────────────────────────────────────── */

async function useAudio(file) {
  if (!file) return;
  chosenThisVisit = true;
  const seq = ++audioSeq;
  $('soundcloud-link').disabled = false;
  $('audio-label').textContent = file.name;
  $('audio-hint').textContent = 'Copying…';
  let info;
  try {
    info = await upload('audio', file);
    if (seq !== audioSeq) return;                   // another mix was chosen meanwhile
  } catch (error) {
    if (seq !== audioSeq) return;
    $('audio-label').textContent = state.audio ? state.audio.name : 'Choose the mix';
    $('audio-hint').textContent = state.audio ? timecode(state.audio.duration) : 'to cut clips from a DJ set';
    setError(error.message);
    return;
  }
  await mixChosen({ ...info, name: file.name }, true);
}

const SOUNDCLOUD = /^(https?:\/\/)?(on\.|www\.|m\.)?soundcloud\.com\/\S+$/i;

/** The mix from a SoundCloud link (unlisted ones too): the app fetches it. */
async function useSoundCloud(link) {
  chosenThisVisit = true;
  const seq = ++audioSeq;
  const field = $('soundcloud-link');
  const fail = (message) => {
    if (seq !== audioSeq) return;                   // another mix was chosen meanwhile
    $('audio-label').textContent = state.audio ? state.audio.name : 'Choose the mix';
    $('audio-hint').textContent = state.audio ? timecode(state.audio.duration) : 'to cut clips from a DJ set';
    field.disabled = false;
    field.value = link;                             // to correct, or try again
    setError(message);
  };
  $('audio-label').textContent = 'SoundCloud mix';
  $('audio-hint').textContent = 'Finding it…';
  field.value = '';
  field.disabled = true;
  let job;
  try {
    job = await (await postJSON('/api/divein/soundcloud', { link })).json();
  } catch (error) { fail(error.message); return; }
  const done = await followJob(job.id, (p) => {
    if (seq === audioSeq) $('audio-hint').textContent = p.message || 'Getting it from SoundCloud';
  });
  if (seq !== audioSeq) return;
  field.disabled = false;
  if (done.status === 'error' || !done.audio) { fail(done.error || 'That couldn’t be fetched.'); return; }
  await mixChosen(done.audio, true);
}

/** A mix is ready on the server: set everything up for it. `fresh`: a new choice, not a restore. */
async function mixChosen(info, fresh) {
  pause();
  closeExact();
  state.audio = { token: info.token, duration: info.duration, name: info.name || 'Mix' };
  $('audio-label').textContent = state.audio.name;
  $('audio-hint').textContent = timecode(state.audio.duration);
  $('audio-drop').classList.add('is-set');
  state.overview = null;
  state.detail = null;
  state.transitions = [];
  state.footage = null;
  clipsRequest += 1;                      // a mix takes over from clips being read
  updateMode();
  $('footage-status').textContent = '';
  if (fresh) {
    state.starts = [];
    state.sources = [];
    state.framing = [];
    state.selected = 0;
    state.playhead = 0;
    state.view.start = 0;
  }
  startsChanged();
  const token = state.audio.token;
  try {
    const response = await fetch(`/api/divein/overview?audio=${encodeURIComponent(token)}`);
    const overview = response.ok ? await response.json() : null;
    // Only if it's still the mix on screen, and only if it's a real answer.
    if (state.audio && state.audio.token === token && overview && Array.isArray(overview.peaks)) {
      state.overview = overview;
    }
  } catch { /* the timeline still works without the shape */ }
  drawTimeline();
  updateViewer();
  findTransitions(token);                 // a few seconds more; drawn when ready
  findDetail(token);
  if ($('footage-folder').value.trim()) findFootage(true);   // the last folder, ready to go
  saveSession();
}

/* ── the camera footage ──────────────────────────────────────────── */

let footagePolling = null;

/** Look for the mix in the footage folder. `quiet`: done for you, so only report success. */
async function findFootage(quiet = false) {
  if (!state.audio) { if (!quiet) setError('Choose the mix first.'); return; }
  const folder = $('footage-folder').value.trim();
  if (!folder) { if (!quiet) setError('Choose the footage folder first.'); return; }
  save();
  const token = state.audio.token;
  state.footage = null;                   // the old strip belongs to the old folder
  if (!grade.ready) grade.problem = '';    // the colour file may have been added since
  show($('lut-row'), false);
  drawTimeline();
  updateViewer();
  const status = $('footage-status');
  const button = $('footage-btn');
  button.disabled = true;
  status.textContent = 'Looking…';
  let job;
  try {
    job = await (await postJSON('/api/divein/footage', { audio: token, folder })).json();
  } catch (error) {
    if (!quiet) setError(error.message);
    status.textContent = error.message;             // shown even when looked for quietly
    button.disabled = false;
    refreshExport();
    return;
  }
  clearInterval(footagePolling);
  footagePolling = setInterval(async () => {
    let s;
    try { s = await (await fetch(`/api/divein/jobs/${job.id}`)).json(); } catch { return; }
    const current = state.audio && state.audio.token === token
      && $('footage-folder').value.trim() === folder;     // not since removed or replaced
    if (s.status !== 'done' && s.status !== 'error') {
      if (current) status.textContent = `${s.message || 'Listening'}…`;
      return;
    }
    clearInterval(footagePolling);
    button.disabled = false;
    if (!current) return;                 // a different mix was chosen meanwhile
    if (s.status === 'error') {
      status.textContent = s.error || 'Looking through the footage failed.';
      if (!quiet) setError(s.error || 'Looking through the footage failed.');
      refreshExport();
      return;
    }
    state.footage = { audio: token, matches: s.footage.matches };
    showLog();
    status.textContent = footageSummary(s.footage);
    renderChips();                        // filmed clips now offer the footage
    drawTimeline();
    updateViewer();
    refreshExport();
  }, 400);
}

const VIDEO_FILE = /\.(mp4|mov|m4v)$/i;

/** Show the chosen folder (or none) on the footage box. */
function showFolder(path) {
  const effects = state.task === 'effects';
  if (!effects) $('footage-folder').value = path || '';
  const dropped = /\/dropped\/[0-9a-f]+$/.test(path || '');
  const parts = (path || '').split('/').filter(Boolean);
  const above = parts.slice(parts[0] === 'Volumes' ? 1 : 0, -1);
  const where = `${above.length > 2 ? '… › ' : ''}${above.slice(-2).join(' › ')}`;   // the nearest folders say most
  const names = dropped && state.clips && state.clips.names;
  $('footage-label').textContent = dropped ? (names && names.length === 1 ? names[0] : `${names ? names.length : 'Your'} videos`)
    : parts.length ? parts[parts.length - 1] : effects ? 'Choose videos' : 'Choose camera footage';
  $('footage-hint').textContent = dropped ? 'copied into the app' : parts.length ? (where || '/')
    : effects ? 'or drop them anywhere' : 'a folder: the mix is found in it';
  $('footage-drop').title = path || 'Click to choose the folder, or drop it anywhere on this page';
  $('footage-drop').classList.toggle('is-set', Boolean(path));
  show($('footage-actions'), Boolean(path));
}

/**
 * A folder was chosen or dropped: remember it. With a mix, look for the mix
 * in it; without, read its clips (just `names`, if some files were dropped).
 */
function useFolder(path, names = null) {
  chosenThisVisit = true;
  if (state.task === 'effects') state.clipsFolder = path;
  showFolder(path);
  if (names && names.length) {
    $('footage-label').textContent = names.length === 1 ? names[0] : `${names.length} clips`;
  }
  save();
  if (state.task === 'effects') readClips(path, names);
  else if (state.audio) findFootage();
  else $('footage-status').textContent = 'Add the mix: it’s looked for in this footage.';
}

/** Videos dropped or chosen for Effects: copied into the app, so they work from anywhere. */
async function useVideos(files) {
  setTask('effects');
  const total = files.reduce((sum, f) => sum + f.size, 0);
  if (total > 4 * 1024 ** 3) {                       // camera footage: read where it is instead
    locateDropped(null, files.slice(0, 6), files.map((f) => f.name));
    return;
  }
  chosenThisVisit = true;
  const label = $('footage-label'), hint = $('footage-hint');
  label.textContent = files.length === 1 ? files[0].name : `${files.length} videos`;
  try {
    const kept = [];
    for (const [i, file] of files.entries()) {
      hint.textContent = files.length > 1 ? `Copying ${i + 1} of ${files.length}…` : 'Copying…';
      kept.push({ token: (await upload('video', file)).token, name: file.name });
    }
    const { folder } = await (await postJSON('/api/divein/dropped', { files: kept })).json();
    useFolder(folder, files.map((f) => f.name));
  } catch (error) {
    showFolder(state.clipsFolder);
    setError(error.message);
  }
}

function removeFolder() {
  clearInterval(footagePolling);
  forgetClips();
  $('footage-btn').disabled = false;
  if (state.task === 'effects') state.clipsFolder = '';
  else $('footage-folder').value = '';
  showFolder('');
  save();
  state.footage = null;
  showLog();
  $('footage-status').textContent = '';
  renderChips();
  drawTimeline();
  updateViewer();
  refreshExport();
}

/** Click the box: the Mac's own folder chooser opens (the app runs on this Mac). */
let choosing = false;
async function chooseFolder() {
  if (choosing) return;
  choosing = true;
  const hint = $('footage-hint');
  const before = hint.textContent;
  hint.textContent = 'Choose it in the window that just opened…';
  try {
    const { folder } = await (await postJSON('/api/divein/choose-folder',
      { start: state.task === 'effects' ? state.clipsFolder : $('footage-folder').value })).json();
    if (folder) useFolder(folder); else hint.textContent = before;
  } catch (error) {
    hint.textContent = before;
    setError(error.message);
  } finally {
    choosing = false;
  }
}

/**
 * A browser never says where a dropped folder lives, only its name and what's
 * in it. So the app looks on this Mac's drives for that folder with those
 * exact videos (sizes to the byte).
 */
async function locateDropped(name, videos, names = null) {
  $('footage-label').textContent = name || 'Footage';
  $('footage-hint').textContent = 'Finding it on this Mac…';
  try {
    const { folder } = await (await postJSON('/api/divein/locate-folder', {
      name, files: videos.map((f) => ({ name: f.name, size: f.size })),
    })).json();
    useFolder(folder, names);
  } catch (error) {
    showFolder($('footage-folder').value);
    setError(error.message);
  }
}

async function dropFolder(entry) {
  let videos;
  try {
    const reader = entry.createReader();
    const entries = [];
    for (;;) {                            // handed over a hundred or so at a time
      const batch = await new Promise((ok, fail) => reader.readEntries(ok, fail));
      if (!batch.length) break;
      entries.push(...batch);
    }
    videos = await Promise.all(entries
      .filter((e) => e.isFile && !e.name.startsWith('.') && VIDEO_FILE.test(e.name))
      .slice(0, 6)
      .map((e) => new Promise((ok, fail) => e.file(ok, fail))));
  } catch {
    setError('Couldn’t read that folder.');
    return;
  }
  if (!videos.length) { setError('That folder has no videos in it (MP4 or MOV).'); return; }
  locateDropped(entry.name, videos);
}

function footageSummary(found) {
  const matches = found.matches || [];
  if (!matches.length) return 'This mix isn’t in that footage.';
  const videos = new Set(matches.map((m) => m.video)).size;
  const covered = matches.map((m) => `${timecode(m.mix_from)}–${timecode(m.mix_to)}`).join(', ');
  return `Filmed ${covered} · ${videos} video${videos === 1 ? '' : 's'}`;
}

/* ── the photo ───────────────────────────────────────────────────── */

async function usePhoto(file) {
  if (!file) return;
  chosenThisVisit = true;
  if (file.type && !file.type.startsWith('image/')) { setError('That isn’t a photo.'); return; }
  const name = file.name || 'Pasted photo';
  $('photo-label').textContent = 'Reading…';
  let info;
  try {
    info = await upload('photo', file);
  } catch (error) {
    $('photo-label').textContent = state.photo ? state.photo.name : 'Choose a photo';
    setError(error.message);
    return;
  }
  resetCrop();
  if (mode() === 'clips') state.format = 'square';    // the cover is what it's for
  await photoChosen({ ...info, name }, URL.createObjectURL(file));
}

/** A photo is ready on the server: show it and set up its quick drafts. */
async function photoChosen(info, url) {
  if (state.photoURL && state.photoURL.startsWith('blob:') && state.photoURL !== url) {
    URL.revokeObjectURL(state.photoURL);            // the old photo's copy in memory
  }
  state.photoURL = url;
  state.photo = { token: info.token, width: info.width, height: info.height, name: info.name };
  $('photo-label').textContent = info.name;
  $('photo-drop').classList.add('is-set');
  $('photo-thumb').innerHTML = `<img alt="" src="${url}">`;
  updateMode();
  designChanged(0);
  updateViewer();
  refreshExport();
  saveSession();
  const img = new Image();
  img.src = url;
  try {
    await img.decode();
    state.photoEl = img;
    prepareDraftSources();
  } catch { state.photoEl = null; state.srcBase = null; }
}

/** Take the photo away. */
function removePhoto() {
  pause();
  closeExact();
  chosenThisVisit = true;
  if (state.photoURL && state.photoURL.startsWith('blob:')) URL.revokeObjectURL(state.photoURL);
  Object.assign(state, { photo: null, photoURL: null, photoEl: null, srcBase: null, srcGhost: null });
  resetCrop();
  show($('draft'), false);
  $('photo-label').textContent = 'Choose a photo';
  $('photo-drop').classList.remove('is-set');
  $('photo-thumb').innerHTML = '<svg><use href="#i-photo"/></svg>';
  updateMode();
  updateViewer();
  refreshExport();
  saveSession();
}

/** Take the mix away: back to the footage clips on their own. */
function removeMix() {
  pause();
  closeExact();
  audioSeq += 1;
  $('soundcloud-link').disabled = false;
  clearInterval(footagePolling);
  state.audio = null;
  state.overview = null;
  state.detail = null;
  state.footage = null;
  state.starts = [];
  state.sources = [];
  state.framing = [];
  state.selected = 0;
  $('audio-label').textContent = 'Choose the mix';
  $('audio-hint').textContent = 'to cut clips from a DJ set';
  $('audio-drop').classList.remove('is-set');
  $('footage-status').textContent = '';
  updateMode();
  startsChanged();
}

/* ── dropping files anywhere ─────────────────────────────────────── */

function useDroppedFile(file) {
  if (!file) return;
  const isImage = (file.type || '').startsWith('image/') || /\.(jpe?g|png|webp|heic|tiff?)$/i.test(file.name);
  if (isImage) {
    if (state.task !== 'divein') setTask('cover');   // a photo is for a cover, or a Dive In
    usePhoto(file);
  } else {
    setTask('divein');                              // a sound file is a mix
    useAudio(file);
  }
}

function wireMedia() {
  $('audio-drop').addEventListener('click', () => $('audio-input').click());
  $('photo-drop').addEventListener('click', () => $('photo-input').click());
  $('photo-clear').addEventListener('click', removePhoto);
  $('audio-input').addEventListener('change', (e) => { useAudio(e.target.files[0]); e.target.value = ''; });
  $('photo-input').addEventListener('change', (e) => { usePhoto(e.target.files[0]); e.target.value = ''; });
  // Drop a mix or a photo anywhere on the page.
  let depth = 0;
  document.addEventListener('dragenter', (e) => { e.preventDefault(); depth += 1; $('stage').classList.add('is-over'); });
  document.addEventListener('dragover', (e) => e.preventDefault());
  document.addEventListener('dragleave', () => { depth -= 1; if (depth <= 0) { depth = 0; $('stage').classList.remove('is-over'); } });
  document.addEventListener('drop', (e) => {
    e.preventDefault();
    depth = 0;
    $('stage').classList.remove('is-over');
    // A folder, or some videos: the camera footage. Read now: the drop's
    // contents can't be read once this handler returns.
    const entry = e.dataTransfer?.items?.[0]?.webkitGetAsEntry?.();
    if (entry && entry.isDirectory) {
      if (state.task !== 'divein') setTask('effects');
      dropFolder(entry);
      return;
    }
    const files = [...(e.dataTransfer?.files || [])];
    if (files.length && files.every((f) => VIDEO_FILE.test(f.name))) {
      if (state.task === 'divein') locateDropped(null, files.slice(0, 6), files.map((f) => f.name));
      else useVideos(files);
      return;
    }
    useDroppedFile(files[0]);
  });
  const link = $('soundcloud-link');
  link.addEventListener('keydown', (e) => {
    if (e.key === 'Enter' && link.value.trim()) useSoundCloud(link.value.trim());
  });
  document.addEventListener('paste', (e) => {           // paste a photo or a link from anywhere...
    const items = [...(e.clipboardData?.items || [])];
    const typing = e.target.closest && e.target.closest('input, textarea');
    const words = (e.clipboardData?.getData('text/plain') || '').trim();
    if ((!typing || e.target === link) && SOUNDCLOUD.test(words)) {
      e.preventDefault();
      setTask('divein');
      useSoundCloud(words);
      return;
    }
    // ...except into a text box when there's text to paste.
    if (typing && items.some((i) => i.type === 'text/plain')) return;
    const item = items.find((i) => i.type.startsWith('image/'));
    if (item) { e.preventDefault(); if (state.task !== 'divein') setTask('cover'); usePhoto(item.getAsFile()); }
  });
  $('footage-drop').addEventListener('click', () => (state.task === 'effects' ? $('videos-input').click() : chooseFolder()));
  $('videos-input').addEventListener('change', (e) => { useVideos([...e.target.files]); e.target.value = ''; });
  $('footage-btn').addEventListener('click', () => {
    if (state.task !== 'effects') { if (state.audio) findFootage(); return; }
    const folder = state.clipsFolder;
    if (folder) readClips(folder, state.clips && state.clips.folder === folder ? state.clips.names : null);
  });
  $('footage-clear').addEventListener('click', removeFolder);
}

/* ── remembering the session ─────────────────────────────────────── */

let sessionTimer = null;

/** Remember the mix, photo, clips and framing, so a reload picks up where you were. */
function saveSession() {
  clearTimeout(sessionTimer);
  sessionTimer = setTimeout(() => {
    // Whatever's set aside while you work on something else is kept too.
    const mix = parked.divein || state, own = parked.effects || state;
    const clip = own.clips && own.clips.list[own.selected];
    try {
      localStorage.setItem(SESSION, JSON.stringify({
        audio: mix.audio, photo: state.photo, crop: state.crop,
        starts: mix.starts, sources: mix.sources, framing: mix.framing,
        footage_zoom: mix.footageZoom,
        selected: mix.selected, playhead: mix.playhead, view: mix.view,
        clips: own.clips && { folder: own.clips.folder, names: own.clips.names },
        clip_framing: own.clipFraming, clip_skip: [...(own.clipSkip || [])],
        clip_name: clip && clip.name, clip_time: own.clipTime,
      }));
    } catch { /* private window: fine */ }
  }, 300);
}

/** Pick up the last session, if the app still has its files. */
async function restoreSession() {
  let saved;
  try { saved = JSON.parse(localStorage.getItem(SESSION) || 'null'); } catch { saved = null; }
  // The clips in the Effects folder, on their own.
  const folder = state.clipsFolder;
  const clipsInstead = () => {
    if (chosenThisVisit || !folder) return;
    const same = saved && saved.clips && saved.clips.folder === folder;
    readClips(folder, same ? saved.clips.names : null, saved || {});
  };
  const photoToo = async () => {
    if (!saved || !saved.photo || !saved.photo.token || state.photo) return;
    const url = `/api/divein/photo?token=${encodeURIComponent(saved.photo.token)}`;
    const photo = await fetch(url).catch(() => null);
    if (chosenThisVisit && state.photo) return;         // you chose another meanwhile
    if (photo && photo.ok) {
      if (saved.crop) state.crop = saved.crop;
      await photoChosen(saved.photo, url);
    } else if (photo) notify('The photo from last time is gone: choose it again.', 'warn');
  };
  if (!saved || !saved.audio || !saved.audio.token) { clipsInstead(); await photoToo(); updateMode(); return; }
  // Ask for the mix's outline: if the app still has the file, it answers.
  const check = await fetch(`/api/divein/overview?audio=${encodeURIComponent(saved.audio.token)}`)
    .catch(() => null);
  if (!check || !check.ok || chosenThisVisit) { clipsInstead(); await photoToo(); updateMode(); return; }
  state.starts = (saved.starts || []).filter((s) => Number.isFinite(s));
  state.sources = saved.sources || [];
  state.framing = saved.framing || [];
  state.footageZoom = Number(saved.footage_zoom)
    || Number((state.framing.find((f) => f && f.zoom) || {}).zoom) || 1;   // older sessions zoomed per clip
  state.selected = Math.min(saved.selected || 0, Math.max(0, state.starts.length - 1));
  state.playhead = Number(saved.playhead) || 0;
  if (saved.view) state.view = { ...state.view, ...saved.view };
  if (saved.crop) state.crop = saved.crop;
  const working = state.task;
  state.task = 'divein';                             // the mix is Dive In's...
  await mixChosen(saved.audio, false);
  if (working !== 'divein') { park('divein'); state.task = working; }   // ...set aside if that's not open
  clipsInstead();
  await photoToo();
  updateMode();
  notify('Picked up where you left off.', 'ok');
}
