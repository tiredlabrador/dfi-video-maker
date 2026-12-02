/*
 * Making the files: a rendered preview of one clip, and the export of all of
 * them (plus the 1:1 JPG). Export opens its own panel: what will be made,
 * progress, then the downloads with each footage clip's measured sync.
 */
'use strict';

/* ── the export panel ────────────────────────────────────────────── */

function exportOpen() {
  return $('export-panel').classList.contains('is-open');
}

function openExport() {
  pause();
  renderExportList();
  const panel = $('export-panel');
  panel.inert = false;
  panel.classList.add('is-open');
  $('export-btn').setAttribute('aria-expanded', 'true');
  if (!$('export-go').disabled) $('export-go').focus({ preventScroll: true, focusVisible: false });
}

function closeExport() {
  const panel = $('export-panel');
  if (!exportOpen()) return;
  if (panel.contains(document.activeElement)) $('export-btn').focus({ focusVisible: false });
  panel.classList.remove('is-open');
  panel.inert = true;
  $('export-btn').setAttribute('aria-expanded', 'false');
}

/** The top bar's buttons: only when there's something to make. */
function updateActions() {
  const cover = state.task === 'cover';
  const ready = cover ? Boolean(state.photo) : mode() === 'clips' || (mode() === 'mix' && state.starts.length > 0);
  $('export-btn').textContent = cover ? 'Export cover' : 'Export';
  $('cover-btn').disabled = Boolean(state.busy);
  $('preview-btn').disabled = !ready || Boolean(state.busy);
  $('export-btn').disabled = !ready;
  const why = cover ? 'Choose a photo first' : state.task === 'effects' ? 'Choose some videos first'
    : !state.audio ? 'Choose the mix first' : 'Add a clip first: double-click the timeline';
  $('export-btn').title = ready ? '' : why;
  $('preview-btn').title = ready ? 'Render a few seconds from the playhead, small, with sound and every effect' : why;
  if (!ready || cover) closeExport();
}

/** Keep the open panel up to date as clips, the photo or the footage change. */
function refreshExport() {
  updateActions();
  if (exportOpen()) renderExportList();
}

/**
 * The footage folder is set but its footage isn't loaded (still looking, the
 * drive is unplugged, or the app restarted). Clips that would use it mustn't
 * quietly turn into photo clips.
 */
function footageMissing() {
  return Boolean($('footage-folder').value.trim()) && !state.footage;
}

/** What will be made: one line per clip, and anything that would stop it. */
function renderExportList() {
  if (mode() === 'clips') { renderClipsExportList(); return; }
  const list = $('export-list');
  list.innerHTML = '';
  const accent = ACCENTS[state.colour] || ACCENTS.yellow;
  let blocked = '';
  state.starts.forEach((start, i) => {
    const li = document.createElement('li');
    const source = clipSource(i);
    const problem = source === 'photo' && !state.photo ? 'needs a photo' : '';
    if (problem && !blocked) blocked = `Clip ${i + 1} uses the photo: choose one, or move it into the filmed part.`;
    li.innerHTML = `<span class="num" style="background:${accent}">${i + 1}</span>`
      + `<span class="when">${timecode(start)} – ${timecode(start + clipLength())}</span>`
      + `<span class="${problem ? 'problem' : 'src'}">${problem || (source === 'video' ? 'Footage' : 'Photo')}</span>`;
    list.append(li);
  });
  if (!state.starts.length) {
    blocked = state.audio ? 'Add a clip first: double-click the timeline, or press “+ Clip”.'
      : 'Choose the mix first.';
  } else if (footageMissing() && state.starts.some((_, i) => state.sources[i] !== 'photo')) {
    blocked = 'The footage isn’t loaded (is the drive plugged in?). Press Look again '
      + 'under Footage, or Remove the footage to make photo clips.';
  }
  const go = $('export-go');
  go.disabled = Boolean(blocked) || state.busy;
  const n = state.starts.length;
  go.textContent = `Export ${n} clip${n === 1 ? '' : 's'}`;
  go.title = blocked;
  explainExport(blocked);
}

/** Under the list: why it can't be exported yet. */
function explainExport(blocked) {
  $('export-blocked').textContent = blocked;
  show($('export-blocked'), Boolean(blocked) && !state.busy);
  if (!state.busy) show($('export-progress'), false);
}

/* ── running a job ───────────────────────────────────────────────── */

function setBusy(busy) {
  state.busy = busy;
  $('export-go').disabled = busy;
  updateActions();
}

/** Ask the server to make something, and follow it until it's done. */
async function runJob(kind, body, onProgress, onDone) {
  setBusy(true);
  let job;
  try {
    job = await (await postJSON(`/api/divein/${kind}`, body)).json();
  } catch (error) {
    setBusy(false);
    onDone(null, error.message);
    return;
  }
  clearInterval(state.polling);
  state.polling = setInterval(async () => {
    let s;
    try { s = await (await fetch(`/api/divein/jobs/${job.id}`)).json(); } catch { return; }
    onProgress(s.progress || 0, s.message || 'Working…');
    if (s.status === 'done' || s.status === 'error') {
      clearInterval(state.polling);
      setBusy(false);
      onDone(s, s.status === 'error' ? (s.error || 'That failed.') : '');
    }
  }, 400);
}

/** Render the clip under the playhead, small and short, with every effect. */
function previewClip() {
  if (mode() === 'clips') { previewOwnClip(); return; }
  const clip = clipAtTime(state.playhead) >= 0 ? clipAtTime(state.playhead) : state.selected;
  if (!state.audio) { setError('Choose the mix first.'); return; }
  if (!state.starts.length) { setError('Add a clip first: double-click the timeline, or press “+ Clip”.'); return; }
  if (footageMissing() && state.sources[clip] !== 'photo') {
    setError('The footage isn’t loaded (is the drive plugged in?). Press Look again under Footage.');
    return;
  }
  if (clipSource(clip) === 'photo' && !state.photo) {
    setError(`Clip ${clip + 1} uses the photo: choose one, or move it into the filmed part.`);
    return;
  }
  pause();
  const button = $('preview-btn');
  const label = button.textContent;
  runJob('preview', design({ preview_index: clip }),
    (f) => { button.textContent = `Rendering ${Math.round(f * 100)}%`; },
    (job, error) => {
      button.textContent = label;
      if (error) { setError(error); return; }
      const sync = (job.sync || [])[0];
      if (sync && !sync.in_sync) notify(syncNote(sync, `Clip ${clip + 1}`), 'warn');
      if (job.files && job.files[0]) playExact(job.files[0].url);
    });
}

/** Render a few seconds of the clip on show, from the playhead, small, with every effect. */
function previewOwnClip() {
  if (!currentClip()) { setError('Choose the footage first.'); return; }
  pause();
  const button = $('preview-btn');
  const label = button.textContent;
  runJob('preview', clipsDesign({ preview_index: state.selected, preview_from: state.clipTime }),
    (f) => { button.textContent = `Rendering ${Math.round(f * 100)}%`; },
    (job, error) => {
      button.textContent = label;
      if (error) { setError(error); return; }
      if (job.files && job.files[0]) playExact(job.files[0].url);
    });
}

/** The 1:1 cover, on its own: straight to where files go. */
function exportCover() {
  if (state.busy || !state.photo) return;
  const button = $('cover-btn');
  const label = button.textContent;
  button.textContent = 'Making it…';
  runJob('cover', design(), () => {}, (job, error) => {
    button.textContent = label;
    if (error) { setError(error); return; }
    if (job.files && job.files.length) {
      deliver(job);
      if (!saver.folder) notify('Cover downloaded.', 'ok');
    }
  });
}

function startExport() {
  if (state.busy) return;
  const own = mode() === 'clips';
  if (own && !chosenClips().length) return;
  show($('files'), false);
  show($('export-progress'), true);
  show($('export-blocked'), false);
  $('progress-fill').style.transform = 'scaleX(0)';
  $('progress-text').textContent = 'Starting…';
  runJob('export', own ? clipsDesign({ include: chosenClips() })
    : design(),
    (f, message) => {
      $('progress-fill').style.transform = `scaleX(${f})`;
      $('progress-text').textContent = message;
      document.title = `${Math.round(f * 100)}% · Video Processor`;
    },
    (job, error) => {
      show($('export-progress'), false);
      document.title = 'Video Processor · DFI Video Maker';
      explainExport(error);
      if (error) setError(error);
      if (job && job.files && job.files.length) {
        showFiles(job);
        deliver(job);
      }
    });
}

/** What was made, to where it goes: the chosen folder, or Downloads (one zip, if several). `only`: one file's number. */
function deliver(job, only = null) {
  const one = job.files[only ?? 0];
  const all = only === null && job.zip_url;
  const download = () => downloadNow(all || one.url, all ? '' : one.name);
  if (!saver.folder) { download(); return; }
  const which = only === null ? job.files.map((_, i) => i) : [only];
  saver.save(which.map((index) => ({ job: job.id, index })), download);
}

/** The finished files' links say what they'll do. */
function saverChanged() {
  for (const el of document.querySelectorAll('#file-list [data-save]')) el.textContent = saver.folder ? 'Save' : 'Download';
  $('zip-link').textContent = saver.folder ? 'Save all' : 'Download all';
}

let saver = null;

/* ── the results ─────────────────────────────────────────────────── */

function syncNote(s, name) {
  if (s.in_sync) return `${name}: measured in sync.`;
  if (s.checked) {
    return `${name}: ${Math.abs(s.off_by).toFixed(2)}s out of sync (the sound is `
      + `${s.off_by > 0 ? 'late' : 'early'}). Try moving the clip slightly.`;
  }
  return `${name}: the camera’s sound was too unclear to check the sync. Watch it before posting.`;
}

/**
 * The app forgets an export (and deletes its files) when it's closed or
 * restarted, but this page keeps showing the links. Check before following
 * one, or the browser saves the app's "No such job" message as the file.
 */
async function stillThere(jobId) {
  try {
    const response = await fetch(`/api/divein/jobs/${jobId}`);
    if (response.ok) return true;
  } catch { /* the app isn't running */ }
  show($('files'), false);
  notify('These files are gone: the app was closed or restarted since they were made. Export again.', 'error');
  return false;
}

/** Follow a download link only once the files are known to be there. */
function guardDownload(link, job, only = null) {
  link.addEventListener('click', async (e) => {
    e.preventDefault();
    if (await stillThere(job.id)) deliver(job, only);
  });
}

function showFiles(job) {
  const list = $('file-list');
  list.innerHTML = '';
  const syncs = new Map((job.sync || []).map((s) => [s.clip, s]));
  job.files.forEach((f, i) => {
    const li = document.createElement('li');
    const name = document.createElement('span');
    name.className = 'fname';
    name.textContent = f.name;
    name.title = f.name;
    const top = document.createElement('div');
    top.className = 'top';
    const size = document.createElement('span');
    size.className = 'size';
    size.textContent = `${(f.size / 1048576).toFixed(1)} MB`;
    top.append(size);
    if (f.name.endsWith('.mp4')) {
      const play = document.createElement('button');
      play.type = 'button';
      play.textContent = 'Watch';
      play.addEventListener('click', async () => { if (await stillThere(job.id)) playExact(f.url); });
      top.append(play);
    }
    const link = document.createElement('a');
    link.href = f.url;
    link.download = f.name;
    link.dataset.save = '';
    guardDownload(link, job, i);
    top.append(link);
    li.append(name, top);
    const number = Number((f.name.match(/ - (\d+)\.mp4$/) || [])[1] || (f.name.endsWith('.mp4') ? 1 : 0));
    const s = syncs.get(number);
    if (s) {
      const note = document.createElement('p');
      note.className = `sync${s.in_sync ? '' : ' bad'}`;
      note.textContent = s.in_sync ? 'Footage measured in sync' : syncNote(s, 'This clip').replace('This clip: ', '');
      li.append(note);
    }
    list.append(li);
  });
  const old = $('zip-link');
  const zip = old.cloneNode(true);                  // drops the last export's click check
  old.replaceWith(zip);
  if (job.zip_url) {
    zip.href = job.zip_url;
    zip.download = mode() === 'clips' ? 'Clips.zip' : 'Dive In.zip';
    guardDownload(zip, job);
  }
  show(zip, Boolean(job.zip_url));
  saverChanged();
  show($('files'), true);
}

function wireExport() {
  saver = makeSaver('divein-save-folder', $('save-to'), saverChanged);
  $('export-btn').addEventListener('click', () => {
    if (state.task === 'cover') exportCover();
    else if (exportOpen()) closeExport(); else openExport();
  });
  $('export-close').addEventListener('click', closeExport);
  $('export-go').addEventListener('click', startExport);
  $('cover-btn').addEventListener('click', exportCover);
  $('preview-btn').addEventListener('click', previewClip);
  $('exact-close').addEventListener('click', closeExact);
}
