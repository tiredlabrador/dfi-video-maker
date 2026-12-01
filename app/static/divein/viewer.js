/*
 * The viewer: whatever moment the playhead is on.
 *
 * Inside a clip it shows that clip as it will be made (its footage with its
 * framing and the look, or the designed photo). Outside a clip it shows the
 * camera footage at that moment, so you can browse it to find good bits.
 */
'use strict';

/* ── what to show ────────────────────────────────────────────────── */

/** The clip the moment `t` falls in (the selected one if two overlap), or -1. */
function clipAtTime(t) {
  const len = clipLength();
  const inside = (i) => state.starts[i] !== undefined && t >= state.starts[i] && t < state.starts[i] + len;
  if (inside(state.selected)) return state.selected;
  for (let i = 0; i < state.starts.length; i++) if (inside(i)) return i;
  return -1;
}

/** Whether all of clip `i` was filmed. */
function clipFilmed(i) {
  const start = state.starts[i];
  if (start === undefined || !state.footage || !state.audio
      || state.footage.audio !== state.audio.token) return false;
  return state.footage.matches.some((m) => m.mix_from - 0.01 <= start
    && start + clipLength() <= m.mix_to + 0.01);
}

/** What clip `i` will be made from: 'video' (the footage) or 'photo'. */
function clipSource(i) {
  while (state.sources.length < state.starts.length) state.sources.push('auto');
  state.sources.length = state.starts.length;
  if (!clipFilmed(i)) return 'photo';
  return state.sources[i] === 'photo' ? 'photo' : 'video';
}

/** Where moment `t` of the mix is in the footage: {video, time, log}, or null if unfilmed. */
function footageAt(t) {
  if (!state.footage || !state.audio || state.footage.audio !== state.audio.token) return null;
  const m = state.footage.matches.find((f) => t >= f.mix_from && t < f.mix_to);
  return m ? { video: m.video, time: m.offset + m.rate * t, log: Boolean(m.log) } : null;
}

/** What the viewer should show for the playhead: {t, clip, source, at}. */
function viewerTarget() {
  if (mode() === 'clips') return clipsTarget();
  const t = state.playhead;
  const clip = clipAtTime(t);
  const at = footageAt(t);
  let source;
  if (state.format === 'square') source = 'photo';               // the 1:1 JPG is the photo's
  else if (clip >= 0) source = clipSource(clip);
  else source = at ? 'video' : 'photo';
  return { t, clip, source, at: source === 'video' ? at : null };
}

/* ── the viewer, brought up to date ──────────────────────────────── */

/**
 * Show the moment under the playhead. `rough` while dragging: the nearest
 * keyframe of the footage is enough and much quicker.
 */
function updateViewer(rough = false) {
  updateHead();
  updateTime();
  if (state.exact) return;                                       // a rendered preview has the stage
  const v = viewerTarget();
  state.viewing = v;
  $('stage').classList.toggle('is-square', state.format === 'square');
  $('stage').classList.toggle('is-reel', state.format !== 'square' && state.aspect === '9:16');
  showFootage(v, rough);
  if (!v.at) {
    if (state.photo && v.source === 'photo') {
      show($('stage-empty'), false);
      show($('frame'), true);
      if (!state.playing) scheduleStill(rough ? 120 : 60);
    } else {
      show($('frame'), false);
      explainEmpty(v);
    }
  }
  updateFrameTools(v);
}

/** The bar above the viewer: the clip under the playhead and what it's made from. */
function updateHead() {
  if (mode() === 'clips') {
    const c = currentClip();
    if (state.format === 'square') {
      setText('clip-title', 'Cover');
      setText('clip-range', '');
      for (const id of ['source-seg', 'delete-clip', 'add-here']) show($(id), false);
      return;
    }
    setText('clip-title', c ? c.name.replace(/\.(mp4|mov|m4v)$/i, '') : '');
    setText('clip-range', `${state.selected + 1} of ${state.clips.list.length}`);
    for (const id of ['source-seg', 'delete-clip', 'add-here']) show($(id), false);
    return;
  }
  const clip = state.audio ? clipAtTime(state.playhead) : -1;
  const len = clipLength();
  if (!state.audio) {
    setText('clip-title', state.photo ? 'Cover' : '');
    setText('clip-range', '');
  } else if (clip >= 0) {
    const s = state.starts[clip];
    setText('clip-title', `Clip ${clip + 1}`);
    setText('clip-range', `${timecode(s)} – ${timecode(s + len)}`);
  } else {
    setText('clip-title', timecode(state.playhead, true));
    setText('clip-range', state.starts.length ? 'between clips' : '');
  }
  show($('source-seg'), clip >= 0);
  show($('delete-clip'), clip >= 0);
  show($('add-here'), Boolean(state.audio) && clip < 0);
  if (clip >= 0) {
    const filmed = clipFilmed(clip);
    const footageButton = $('source-seg').querySelector('[data-value=video]');
    footageButton.disabled = !filmed;
    footageButton.title = filmed ? '' : 'Not all of this clip was filmed';
    setSegment('source-seg', clipSource(clip));
  }
}

/** Change a label only when its words change: rewriting it every tick costs the page a re-layout. */
function setText(id, text) {
  const el = $(id);
  if (el.textContent !== text) el.textContent = text;
}

function updateTime() {
  if (mode() === 'clips') {
    const c = currentClip();
    setText('time-now', timecode(state.clipTime, true));
    setText('time-total', timecode(c ? c.duration : 0));
    return;
  }
  setText('time-now', timecode(state.playhead, true));
  setText('time-total', timecode(duration()));
}

/** When there's nothing to show, say why and what to do, rather than look broken. */
function explainEmpty(v) {
  show($('stage-empty'), true);
  show($('empty-actions'), mode() === 'none');
  let title = 'Drop footage or a mix here';
  let text = 'Clips on their own are each made whole. Add a mix (a file or a SoundCloud link) to cut clips from a DJ set.';
  if (mode() === 'clips') {
    title = 'That clip can’t be shown';
    text = 'Is the drive still plugged in? Choose the footage again.';
  } else if (state.audio && state.format === 'square') {
    title = 'The 1:1 cover is made from the photo';
    text = 'Choose a photo on the left.';
  } else if (state.audio && !state.footage && !state.photo) {
    title = 'Find the footage, or add a photo';
    text = 'Drop the camera footage’s folder anywhere on this page, or choose a photo.';
  } else if (state.audio && v.clip >= 0 && clipFilmed(v.clip)) {
    title = `Clip ${v.clip + 1} is set to the photo`;
    text = 'Choose a photo on the left, or switch the clip to Footage.';
  } else if (state.audio && state.footage) {
    const covered = state.footage.matches
      .map((m) => `${timecode(m.mix_from)}–${timecode(m.mix_to)}`).join(' and ');
    title = covered ? 'The camera didn’t film this part' : 'This mix wasn’t found in that footage';
    text = covered
      ? `It has ${covered}: the white strip on the timeline. Move there, or choose a photo.`
      : 'Check the folder, or choose a photo.';
  }
  $('empty-title').textContent = title;
  $('empty-text').textContent = text;
}

/** The zoom and reset over the picture: for the clip's footage, or the photo. */
function updateFrameTools(v) {
  const footage = Boolean(v.at) && v.clip >= 0;
  const photo = !v.at && v.source === 'photo' && Boolean(state.photo) && !state.exact;
  show($('frame-tools'), (footage || photo) && !state.playing);
  $('stage').classList.toggle('can-frame', footage);
  const zoom = $('frame-zoom');
  show($('frame-whole'), footage);
  $('frame-reset').textContent = footage ? 'Fill' : 'Reset';
  $('frame-reset').title = footage ? 'Fill the frame, centred' : 'Back to the whole photo, centred';
  if (footage) {
    zoom.min = String(footageMinZoom(v.clip));
    zoom.max = String(MAX_FOOTAGE_ZOOM);
    zoom.value = String(framingOf(v.clip).zoom);
  } else if (photo) {
    zoom.min = '1';
    zoom.max = '3';
    zoom.value = String(state.crop.zoom);
  }
}

/* ── the camera footage ──────────────────────────────────────────── */

function showFootage(v, rough = false) {
  const el = $('footage');
  const at = v.at;
  $('stage').classList.toggle('is-footage', Boolean(at));
  if (at) { applyFraming(v.clip); applyLook(); } else clearInterval(grainTimer);
  updateGrade(at);
  if (!at) { el.pause(); return; }
  const src = footageSrc(at);
  if (el.getAttribute('src') !== src) el.src = src;
  if (state.playing) return;                    // playing keeps it in step itself
  el.pause();
  if (rough && el.fastSeek) el.fastSeek(at.time);
  else if (Math.abs(el.currentTime - at.time) > 0.02) el.currentTime = at.time;
}

/* ── framing the footage (per clip) ──────────────────────────────── */

const MAX_FOOTAGE_ZOOM = 2;

/**
 * Clip i's framing: cx/cy 0..1 (left/top to right/bottom), each clip its own;
 * zoom (1 fills the frame), the same for every clip.
 */
function framingOf(i) {
  if (mode() === 'clips') return ownFraming(i);
  const f = state.framing[i];
  return { cx: f ? f.cx : 0.5, cy: f ? f.cy : 0.5, zoom: state.footageZoom };
}

/**
 * The part of the video that's the picture: all of it, or (clips with black
 * bars) the part inside them. {x, y, w, h} in the video's pixels, plus its size.
 */
function pictureOf(i = state.framedClip) {
  const el = $('footage');
  const vw = el.videoWidth, vh = el.videoHeight;
  if (!vw || !vh) return null;
  const b = boxOf(i ?? -1);
  if (b && b[0] + b[2] <= vw && b[1] + b[3] <= vh) return { x: b[0], y: b[1], w: b[2], h: b[3], vw, vh };
  return { x: 0, y: 0, w: vw, h: vh, vw, vh };
}

/** How far out the footage zooms: the whole picture just fits across the frame. */
function footageMinZoom(i = state.framedClip) {
  const p = pictureOf(i);
  if (!p) return 1;
  const [W, H] = canvasSize();
  const a = W / p.w, b = H / p.h;
  return Math.min(a, b) / Math.max(a, b);
}

/**
 * Where the picture goes, by the export's own sums (footage_clip.layout), as
 * fractions: source = the part of the video used, dest = where in the frame.
 * Zoomed out, the picture is smaller than the frame: a blurred copy fills the rest.
 */
function footageLayout(f, i = state.framedClip) {
  const p = pictureOf(i);
  if (!p) return null;
  const iw = p.w, ih = p.h;
  const [W, H] = canvasSize();
  const cover = Math.max(W / iw, H / ih);
  const s = cover * Math.min(Math.max(f.zoom, footageMinZoom(i)), MAX_FOOTAGE_ZOOM);
  const dw = Math.min(W, iw * s), dh = Math.min(H, ih * s);
  const sw = Math.min(iw, dw / s), sh = Math.min(ih, dh / s);
  return {
    source: [(p.x + (iw - sw) * f.cx) / p.vw, (p.y + (ih - sh) * f.cy) / p.vh, sw / p.vw, sh / p.vh],
    dest: [(W - dw) / 2 / W, (H - dh) / 2 / H, dw / W, dh / H],
    backdrop: dw < W - 1 || dh < H - 1,
  };
}

/**
 * Show a clip's framing on the plain video, exactly as the export crops it:
 * the video is sized and placed so the part used lands on its place in the
 * frame, and everything else is clipped away. Zoomed out, the picture sits
 * in its smaller box over the blurred copy.
 */
function applyFraming(i) {
  state.framedClip = i;
  const f = framingOf(i);
  const el = $('footage');
  const box = footageLayout(f, i);
  const [sx, sy, sw, sh] = box ? box.source : [0, 0, 1, 1];
  const [dx, dy, dw, dh] = box ? box.dest : [0, 0, 1, 1];
  const w = dw / sw, h = dh / sh;                    // the whole video's size, in frames
  Object.assign(el.style, {
    left: `${(dx - sx * w) * 100}%`, top: `${(dy - sy * h) * 100}%`,
    width: `${w * 100}%`, height: `${h * 100}%`, objectFit: 'fill', transform: '',
    clipPath: box ? `inset(${sy * 100}% ${(1 - sx - sw) * 100}% ${(1 - sy - sh) * 100}% ${sx * 100}%)` : '',
  });
  Object.assign($('graded').style, { left: `${dx * 100}%`, top: `${dy * 100}%`,
                                     width: `${dw * 100}%`, height: `${dh * 100}%` });
  const out = Boolean(box && box.backdrop);
  if (out && !copyBehind.on) {
    copyBehind.loop = {};
    const loop = copyBehind.loop;
    requestAnimationFrame(() => backdropLoop(loop));
  }
  copyBehind.on = out;
  show($('footage-backdrop'), out);
  copyBehind.drawn = '';
  grade.drawn = '';                              // the corrected picture redraws too
}

/* ── the blurred copy behind zoomed-out footage ──────────────────── */

const copyBehind = { on: false, drawn: '', loop: null };

/**
 * Draw the backdrop: the frame-filling cut of the picture, small, blurred
 * and dimmed. From the colour-corrected picture when that's showing (drawn
 * straight after it), else from the video itself.
 */
function drawBackdrop(source) {
  const el = $('footage'), c = $('footage-backdrop');
  if (!copyBehind.on || !el.videoWidth) return;
  const f = framingOf(state.framedClip ?? -1);
  const full = footageLayout({ ...f, zoom: 1 });
  const shown = footageLayout(f);
  if (!full || !shown) return;
  const w = Math.max(2, Math.round(c.clientWidth / 4)), h = Math.max(2, Math.round(c.clientHeight / 4));
  if (c.width !== w || c.height !== h) { c.width = w; c.height = h; }
  let [sx, sy, sw, sh] = full.source;
  let sourceW = el.videoWidth, sourceH = el.videoHeight;
  if (source !== el) {                           // the corrected canvas holds only the part shown
    const [px, py, pw, ph] = shown.source;
    [sx, sy, sw, sh] = [(sx - px) / pw, (sy - py) / ph, sw / pw, sh / ph];
    sourceW = source.width; sourceH = source.height;
  }
  const sigma = setting('backdrop.blur', 40) / 1080 * w;
  const margin = 2 * sigma;                      // blur fades at the edges: draw past them
  const ctx = c.getContext('2d');
  ctx.filter = `blur(${sigma}px) brightness(${setting('backdrop.brightness', 0.6)})`;
  ctx.drawImage(source, sx * sourceW, sy * sourceH, sw * sourceW, sh * sourceH,
                -margin, -margin, w + 2 * margin, h + 2 * margin);
  const look = source === el ? el.style.filter : $('graded').style.filter;
  if (c.style.filter !== look) c.style.filter = look;
}

/** While zoomed out on the plain video: redraw the backdrop on each new frame. */
function backdropLoop(loop) {
  if (copyBehind.loop !== loop || !copyBehind.on) return;   // filling the frame: nothing to redraw
  const el = $('footage');
  if (copyBehind.on && $('graded').hidden) {
    const key = `${el.currentTime}|${el.readyState}|${state.framedClip}`
      + `|${JSON.stringify(framingOf(state.framedClip ?? -1))}|${el.style.filter}`;
    if (key !== copyBehind.drawn && el.readyState >= 2) { drawBackdrop(el); copyBehind.drawn = key; }
  }
  requestAnimationFrame(() => backdropLoop(loop));
}

function setFraming(i, change) {
  if (i < 0) return;
  const f = { ...framingOf(i), ...change };
  f.cx = Math.min(1, Math.max(0, f.cx));
  f.cy = Math.min(1, Math.max(0, f.cy));
  f.zoom = Math.min(MAX_FOOTAGE_ZOOM, Math.max(footageMinZoom(i), f.zoom));
  if (mode() === 'clips') setOwnFraming(i, f);
  else {
    state.framing[i] = { cx: f.cx, cy: f.cy };
    state.footageZoom = f.zoom;
  }
  applyFraming(i);
  $('frame-zoom').value = String(f.zoom);
  saveSession();
}

function wireFraming() {
  const box = $('footage-frame');
  // The picture's size decides how far out it zooms and where it sits.
  $('footage').addEventListener('loadedmetadata', () => {
    if (state.framedClip != null && $('stage').classList.contains('is-footage')) applyFraming(state.framedClip);
    updateFrameTools(state.viewing || viewerTarget());
  });
  let drag = null;
  box.addEventListener('pointerdown', (e) => {
    const v = state.viewing;
    if (!v || v.clip < 0 || !$('footage').videoWidth) return;
    drag = { x: e.clientX, y: e.clientY, clip: v.clip, start: framingOf(v.clip) };
    box.setPointerCapture(e.pointerId);
    box.classList.add('is-dragging');
  });
  box.addEventListener('pointermove', (e) => {
    if (!drag) return;
    const p = pictureOf(drag.clip), w = box.clientWidth, h = box.clientHeight;
    if (!p) return;
    // How far the picture can travel each way at this zoom, in screen pixels.
    const s = Math.max(w / p.w, h / p.h) * Math.max(drag.start.zoom, footageMinZoom(drag.clip));
    const roomX = p.w * s - w, roomY = p.h * s - h;
    setFraming(drag.clip, {
      cx: roomX > 0 ? drag.start.cx - (e.clientX - drag.x) / roomX : drag.start.cx,
      cy: roomY > 0 ? drag.start.cy - (e.clientY - drag.y) / roomY : drag.start.cy,
    });
  });
  const end = () => { drag = null; box.classList.remove('is-dragging'); };
  box.addEventListener('pointerup', end);
  box.addEventListener('pointercancel', end);
  box.addEventListener('wheel', (e) => {
    const v = state.viewing;
    if (!v || v.clip < 0) return;
    e.preventDefault();
    setFraming(v.clip, { zoom: framingOf(v.clip).zoom * Math.exp(-e.deltaY * 0.002) });
  }, { passive: false });

  // The zoom slider and reset act on whatever the viewer is framing.
  $('frame-zoom').addEventListener('input', () => {
    const v = state.viewing, zoom = Number($('frame-zoom').value) || 1;
    if (v && v.at && v.clip >= 0) setFraming(v.clip, { zoom });
    else zoomAt(zoom);
  });
  $('frame-whole').addEventListener('click', () => {
    const v = state.viewing;
    if (v && v.at && v.clip >= 0) setFraming(v.clip, { cx: 0.5, cy: 0.5, zoom: footageMinZoom(v.clip) });
  });
  $('frame-reset').addEventListener('click', () => {
    const v = state.viewing;
    if (v && v.at && v.clip >= 0) setFraming(v.clip, { cx: 0.5, cy: 0.5, zoom: 1 });
    else { resetCrop(); nudged(); }
  });
}

/* ── the photo: the exact still (drawn by the server) ────────────── */

let stillSeq = 0;
let stillTimer = null;
let stillController = null;
// Identifies this open page, so the server counts its requests separately
// from any page it replaced (a reload starts the count again from 1).
const CLIENT = Math.random().toString(36).slice(2) + Date.now().toString(36);

function scheduleStill(delay = 120) {
  clearTimeout(stillTimer);
  stillTimer = setTimeout(refreshStill, delay);
}

async function refreshStill() {
  if (!state.photo) return;
  const seq = ++stillSeq;
  if (stillController) stillController.abort();
  stillController = new AbortController();
  show($('busy'), true);

  // Inside a photo clip, paused part-way: show the rings at that moment.
  const extra = { format: state.format, seq, client: CLIENT };
  const v = state.viewing;
  if (v && v.clip >= 0 && state.format === 'portrait' && state.audio) {
    extra.preview_index = v.clip;
    const into = state.playhead - state.starts[v.clip];
    if (into > 0.05 && $('rings-on').checked) extra.time = into;
  }
  try {
    const response = await fetch('/api/divein/still', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(design(extra)), signal: stillController.signal,
    });
    if (response.status === 204) return;         // superseded by a newer request
    if (!response.ok) {
      const payload = await response.json().catch(() => ({}));
      throw new Error(payload.error || 'The preview could not be drawn.');
    }
    const warning = decodeURIComponent(response.headers.get('X-Divein-Warning') || '');
    const blob = await response.blob();
    if (seq !== stillSeq) return;
    setWarning(warning);
    const img = $('still');
    const old = img.src;
    img.onload = () => {
      if (!state.interacting && seq === stillSeq) show($('draft'), false);
    };
    img.src = URL.createObjectURL(blob);
    if (old.startsWith('blob:')) URL.revokeObjectURL(old);
  } catch (error) {
    if (error.name !== 'AbortError') setError(error.message);
  } finally {
    if (seq === stillSeq) show($('busy'), false);
  }
}

/* ── the photo: a quick draft drawn here while dragging ──────────── */

let layersSeq = 0;
let layersTimer = null;

function scheduleLayers(delay = 150) {
  clearTimeout(layersTimer);
  layersTimer = setTimeout(refreshLayers, delay);
}

async function refreshLayers() {
  const seq = ++layersSeq;
  try {
    const response = await postJSON('/api/divein/layers', design({ format: state.format }));
    const blob = await response.blob();
    if (seq !== layersSeq) return;
    const img = new Image();
    img.src = URL.createObjectURL(blob);
    await img.decode();
    if (seq !== layersSeq) return;
    if (state.layers) URL.revokeObjectURL(state.layers.src);
    state.layers = img;
  } catch { /* the exact still will report any problem */ }
}

function canvasSize() {
  if (state.format === 'square') return [1080, 1080];
  return state.aspect === '9:16' ? [1080, 1920] : [1080, 1350];
}

function prepareDraftSources() {
  const img = state.photoEl;
  if (!img) return;
  const [W, H] = canvasSize();
  const k = Math.min(1, 2400 / Math.max(img.naturalWidth, img.naturalHeight));
  const w = Math.round(img.naturalWidth * k), h = Math.round(img.naturalHeight * k);
  const make = (filter) => {
    const c = document.createElement('canvas');
    c.width = w; c.height = h;
    const ctx = c.getContext('2d');
    ctx.filter = filter;
    ctx.drawImage(img, 0, 0, w, h);
    return c;
  };
  const coverScale = Math.max(W / img.naturalWidth, H / img.naturalHeight);
  const blur = setting('ghost.blur', 5) * k / coverScale;
  state.srcScale = k;
  state.srcBase = make(`grayscale(1) contrast(${setting('photo.contrast', 1.35)}) brightness(${setting('photo.brightness', 0.9)})`);
  state.srcGhost = make(`grayscale(1) contrast(${setting('ghost.contrast', 1.6)}) brightness(${setting('ghost.brightness', 1.3)}) blur(${blur}px)`);
}

function cropWindow() {
  const [W, H] = canvasSize();
  const { width: iw, height: ih } = state.photo;
  const scale = Math.max(W / iw, H / ih) * state.crop.zoom;
  const ww = W / scale, wh = H / scale;
  const cx = Math.min(iw - ww / 2, Math.max(ww / 2, state.crop.cx * iw));
  const cy = Math.min(ih - wh / 2, Math.max(wh / 2, state.crop.cy * ih));
  return { x0: cx - ww / 2, y0: cy - wh / 2, ww, wh, scale };
}

function drawDraft() {
  state.draftQueued = false;
  if (!state.srcBase || !state.photo) return;
  const canvas = $('draft');
  const [W, H] = canvasSize();
  const cw = W / 2, ch = H / 2;
  if (canvas.width !== cw || canvas.height !== ch) { canvas.width = cw; canvas.height = ch; }
  const ctx = canvas.getContext('2d');
  const k = state.srcScale;
  const { x0, y0, ww, wh } = cropWindow();
  ctx.globalCompositeOperation = 'source-over';
  ctx.globalAlpha = 1;
  ctx.fillStyle = '#000';
  ctx.fillRect(0, 0, cw, ch);
  ctx.drawImage(state.srcBase, x0 * k, y0 * k, ww * k, wh * k, 0, 0, cw, ch);
  if (setting('ghost.enabled', true)) {
    const dx = setting('ghost.offset_x', 22) * cw / W, dy = setting('ghost.offset_y', -10) * ch / H;
    ctx.globalCompositeOperation = 'screen';
    ctx.globalAlpha = setting('ghost.opacity', 0.45);
    ctx.drawImage(state.srcGhost, x0 * k, y0 * k, ww * k, wh * k, dx, dy, cw, ch);
    ctx.globalCompositeOperation = 'source-over';
    ctx.globalAlpha = 1;
  }
  if (state.layers) ctx.drawImage(state.layers, 0, 0, cw, ch);
  show(canvas, true);
}

function requestDraft() {
  if (state.draftQueued) return;
  state.draftQueued = true;
  requestAnimationFrame(drawDraft);
}

/** You're moving something: draw drafts now, the exact still once you stop. */
function nudged() {
  state.interacting = true;
  requestDraft();
  clearTimeout(state.idleTimer);
  state.idleTimer = setTimeout(() => { state.interacting = false; scheduleStill(0); save(); saveSession(); }, 180);
}

/* ── the photo's framing: drag and zoom (all photo clips) ────────── */

function clampCrop() {
  if (!state.photo) return;
  const [W, H] = canvasSize();
  const { width: iw, height: ih } = state.photo;
  const scale = Math.max(W / iw, H / ih) * state.crop.zoom;
  const halfW = W / scale / 2 / iw, halfH = H / scale / 2 / ih;
  state.crop.cx = Math.min(1 - halfW, Math.max(halfW, state.crop.cx));
  state.crop.cy = Math.min(1 - halfH, Math.max(halfH, state.crop.cy));
}

function resetCrop() {
  state.crop = { zoom: 1, cx: 0.5, cy: 0.5 };
  $('frame-zoom').value = 1;
}

/** Zoom to `zoom`, keeping the photo point under (fx, fy) of the frame still. */
function zoomAt(zoom, fx = 0.5, fy = 0.5) {
  if (!state.photo) return;
  zoom = Math.min(3, Math.max(1, zoom));
  const before = cropWindow();
  const px = before.x0 + fx * before.ww, py = before.y0 + fy * before.wh;
  state.crop.zoom = zoom;
  const after = cropWindow();
  const { width: iw, height: ih } = state.photo;
  state.crop.cx = (px - fx * after.ww + after.ww / 2) / iw;
  state.crop.cy = (py - fy * after.wh + after.wh / 2) / ih;
  clampCrop();
  $('frame-zoom').value = zoom;
  nudged();
}

function wirePhotoDrag() {
  const frame = $('frame');
  let last = null;
  frame.addEventListener('pointerdown', (e) => {
    if (!state.photo) return;
    last = { x: e.clientX, y: e.clientY };
    frame.setPointerCapture(e.pointerId);
    frame.classList.add('is-dragging');
  });
  frame.addEventListener('pointermove', (e) => {
    if (!last) return;
    const [W] = canvasSize();
    const { width: iw, height: ih } = state.photo;
    const { scale } = cropWindow();
    const perScreenPx = W / frame.clientWidth;
    state.crop.cx -= (e.clientX - last.x) * perScreenPx / scale / iw;
    state.crop.cy -= (e.clientY - last.y) * perScreenPx / scale / ih;
    last = { x: e.clientX, y: e.clientY };
    clampCrop();
    nudged();
  });
  const end = () => { last = null; frame.classList.remove('is-dragging'); };
  frame.addEventListener('pointerup', end);
  frame.addEventListener('pointercancel', end);
  frame.addEventListener('wheel', (e) => {
    if (!state.photo) return;
    e.preventDefault();
    const box = frame.getBoundingClientRect();
    const fx = (e.clientX - box.left) / box.width, fy = (e.clientY - box.top) / box.height;
    const rate = e.ctrlKey ? 0.01 : 0.0025;       // pinch arrives as ctrl+wheel
    zoomAt(state.crop.zoom * Math.exp(-e.deltaY * rate), fx, fy);
  }, { passive: false });
}

/** The design itself changed (not just the framing): redraw both, and the graphics over the footage. */
function designChanged(delay = 250) {
  save();
  scheduleStill(delay);
  scheduleLayers(delay);
  scheduleFootageGraphics(delay);
}

/* ── the graphics over the live footage (the rings shown at rest) ── */

let footageGraphicsSeq = 0;
let footageGraphicsTimer = null;

function scheduleFootageGraphics(delay = 150) {
  clearTimeout(footageGraphicsTimer);
  footageGraphicsTimer = setTimeout(refreshFootageGraphics, delay);
}

async function refreshFootageGraphics() {
  const seq = ++footageGraphicsSeq;
  const img = $('footage-graphics');
  try {
    const response = await postJSON('/api/divein/layers', design({ format: 'portrait', footage: true }));
    const blob = await response.blob();
    if (seq !== footageGraphicsSeq) return;
    const old = img.src;
    img.src = URL.createObjectURL(blob);
    if (old.startsWith('blob:')) URL.revokeObjectURL(old);
    show(img, true);
  } catch { show(img, false); }
}

/** The format buttons: the video's shape (4:5 or 9:16), or the 1:1 JPG to look at. */
function setFormat(value) {
  if (value === 'square') state.format = 'square';
  else { state.format = 'portrait'; state.aspect = value === '9:16' ? '9:16' : '4:5'; }
  pause();
  clampCrop();
  show($('draft'), false);
  prepareDraftSources();
  updateViewer();
  designChanged(0);
}

/* ── a rendered preview, played in the viewer ────────────────────── */

function playExact(url) {
  pause();
  state.exact = true;
  $('stage').classList.remove('is-footage');
  $('footage').pause();
  updateGrade(null);
  show($('frame'), false);
  show($('stage-empty'), false);
  show($('frame-tools'), false);
  const player = $('player');
  player.src = url;
  show(player, true);
  show($('exact-bar'), true);
  player.play().catch(() => {});
}

function closeExact() {
  if (!state.exact) return;
  state.exact = false;
  const player = $('player');
  player.pause();
  show(player, false);
  show($('exact-bar'), false);
  updateViewer();
}
