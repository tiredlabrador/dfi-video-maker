/*
 * What's being made: Effects on videos, a Dive In from a mix, or a Cover.
 * Each shows only what it needs. What belongs to the others is set aside,
 * not lost, and comes back when you switch back.
 */
'use strict';

const parked = {};                        // task -> what it had, while another is open

const MIX_KEYS = ['audio', 'starts', 'sources', 'framing', 'footageZoom', 'selected', 'playhead',
                  'view', 'overview', 'detail', 'transitions', 'footage'];
const CLIP_KEYS = ['clips', 'clipFraming', 'clipSkip', 'selected', 'clipTime'];
const EMPTY = { audio: null, overview: null, detail: null, transitions: [], footage: null, starts: [],
                sources: [], framing: [], selected: 0, playhead: 0, clips: null, clipTime: 0 };

/** Set aside what `task` has, so another can use the page. */
function park(task) {
  const keys = task === 'divein' ? MIX_KEYS : task === 'effects' ? CLIP_KEYS : [];
  if (!keys.length || (task === 'divein' ? !state.audio : !state.clips)) return;
  parked[task] = Object.fromEntries(keys.map((k) => [k, state[k]]));
  for (const k of keys) state[k] = k in EMPTY ? EMPTY[k] : state[k];
  if (task === 'divein') audioSeq += 1;              // a mix still arriving isn't wanted now
  else clipsRequest += 1;
}

function unpark(task) {
  const kept = parked[task];
  delete parked[task];
  if (kept) Object.assign(state, kept);
  else if (task === 'effects' && state.clipsFolder && !state.clips) readClips(state.clipsFolder);
}

/** Switch to making something else. */
function setTask(task) {
  if (task === state.task) return;
  pause();
  closeExact();
  closeExport();
  if (state.task) park(state.task);
  state.task = task;
  unpark(task);
  if (task === 'cover') state.format = 'square';
  else if (state.format === 'square') state.format = 'portrait';
  $('footage-status').textContent = task === 'effects' && state.clips ? clipsSummary(state.clips)
    : task === 'divein' && state.footage ? footageSummary(state.footage) : '';
  save();
  updateMode();
  renderClipStrip();
  renderChips();
  setSegment('format-choice', state.format === 'square' ? 'square' : state.aspect);
  prepareDraftSources();
  drawTimeline();
  updateViewer();
  refreshExport();
  saveSession();
}

/** With nothing chosen yet: what to do, and the buttons to do it. */
function taskEmpty() {
  const actions = $('empty-actions');
  actions.innerHTML = '';
  const add = (label, run, ghost = false) => {
    const b = document.createElement('button');
    b.type = 'button';
    b.className = `btn${ghost ? ' btn--ghost' : ''}`;
    b.textContent = label;
    b.addEventListener('click', run);
    actions.append(b);
  };
  show($('tasks'), !state.task);
  if (!state.task) return ['What are you making?', ''];
  if (state.task === 'effects') {
    add('Choose videos', () => $('videos-input').click());
    add('Choose a folder', chooseFolder, true);
    return ['Drop your videos here', 'One or several. Each is made whole, with its own sound.'];
  }
  if (state.task === 'divein') {
    add('Choose the mix', () => $('audio-input').click());
    return ['Start with the mix', 'Drop it here, or paste its SoundCloud link (unlisted ones work).'];
  }
  add('Choose a photo', () => $('photo-input').click());
  return ['Drop the photo here', 'Then fill in the artist and episode, and frame it.'];
}

function wireTasks() {
  wireSegment('task-choice', setTask);
  for (const card of document.querySelectorAll('.task-card')) {
    card.addEventListener('click', () => setTask(card.dataset.task));
  }
}
