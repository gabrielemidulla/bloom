/**
 * @fileoverview Voice's page: record or upload, then read the notes Voice
 * makes and hear them read aloud. The open note is the page's route,
 * `/notes/<id>`.
 */

import {connect} from '/sdk/v1/bloom.js';

import {icon} from './icons.js';

const bloom = await connect();

/** @const */
const view = {
  app: document.querySelector('.app'),
  capture: document.getElementById('capture'),
  idle: document.getElementById('capture-idle'),
  recording: document.getElementById('capture-recording'),
  busy: document.getElementById('capture-busy'),
  record: document.getElementById('record'),
  upload: document.getElementById('upload'),
  file: document.getElementById('file'),
  hint: document.getElementById('capture-hint'),
  level: document.getElementById('level'),
  timer: document.getElementById('timer'),
  notes: document.getElementById('notes'),
  detail: document.getElementById('detail'),
};

/** What people read when a model cannot help, by problem code. */
const PROBLEMS = {
  model_not_downloaded: [
    'A model Voice needs is still downloading.',
    'Try again once it is ready. An admin can follow the download on the ' +
      'Models page.',
  ],
  role_not_bound: [
    'A model Voice needs is not set up.',
    'An admin can choose one on the Models page.',
  ],
  insufficient_memory: [
    'There is not enough memory to run the model right now.',
    'Try again when the machine is less busy.',
  ],
  queue_full: ['The models are busy.', 'Try again in a moment.'],
  engine_failed: [
    'A model could not start.',
    'Try again. If it keeps failing, an admin can look at the Models page.',
  ],
  engine_error: [
    'A model stopped while working.',
    'Try again. If it keeps failing, an admin can look at the Models page.',
  ],
  no_speech: [
    'No speech was heard in this recording.',
    'Check the microphone, then record again.',
  ],
  not_audio: [
    'That file is not a recording.',
    'Choose an audio file, such as .mp3, .m4a, .wav, .ogg or .webm.',
  ],
  offline: [
    'Bloom cannot be reached.',
    'Check your connection, then try again.',
  ],
};

/** Problems the Models page can explain or fix. */
const MODEL_PROBLEMS = new Set([
  'model_not_downloaded',
  'role_not_bound',
  'engine_failed',
  'engine_error',
]);

const STEPS = [
  ['transcribing', 'Writing down what was said'],
  ['summarizing', 'Summing it up'],
];

/** Media types for files the browser does not label. */
const TYPES = {
  '.m4a': 'audio/mp4',
  '.mp3': 'audio/mpeg',
  '.wav': 'audio/wav',
  '.ogg': 'audio/ogg',
  '.opus': 'audio/ogg',
  '.webm': 'audio/webm',
  '.flac': 'audio/flac',
};

const state = {
  /** @type {!Array<!Object>} */
  notes: [],
  /** @type {?string} */
  current: null,
  /** @type {?MediaRecorder} */
  recorder: null,
  /** @type {?{audio: !HTMLAudioElement, button: !HTMLButtonElement}} */
  player: null,
  /** @type {!Map<string, string>} Spoken summaries, as object URLs. */
  speech: new Map(),
  poll: 0,
  /** @type {?string} The note the detail shows. */
  shown: null,
};

const processing = note =>
  note.status === 'transcribing' || note.status === 'summarizing';

/**
 * Creates an element with a class and optional text.
 * @param {string} tag
 * @param {string} className
 * @param {string=} text
 * @return {!HTMLElement}
 */
function el(tag, className, text) {
  const node = document.createElement(tag);
  node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

/**
 * Creates a button with an icon and a label.
 * @param {string} className
 * @param {string} iconName
 * @param {string} label
 * @param {function()} onClick
 * @return {!HTMLButtonElement}
 */
function button(className, iconName, label, onClick) {
  const node = el('button', className);
  node.type = 'button';
  node.append(icon(iconName), el('span', '', label));
  node.addEventListener('click', onClick);
  return node;
}

/**
 * Says what went wrong, from a problem document.
 * @param {?{code: string, detail: string}} problem
 * @return {!Array<string>} A title and a hint.
 */
function explain(problem) {
  return (
    PROBLEMS[problem?.code] ?? [
      'Something went wrong.',
      problem?.detail || 'Try again in a moment.',
    ]
  );
}

/**
 * Reads the problem document of a failed response.
 * @param {!Response} response
 * @return {!Promise<{code: string, detail: string}>}
 */
async function problemOf(response) {
  try {
    return await response.json();
  } catch {
    return {code: 'offline', detail: ''};
  }
}

/**
 * Formats when a note was made: the time today, else the date.
 * @param {string} iso
 * @param {boolean=} long
 * @return {string}
 */
function when(iso, long = false) {
  const date = new Date(iso);
  const today = date.toDateString() === new Date().toDateString();
  const options = long
    ? {dateStyle: 'long', timeStyle: 'short'}
    : today
      ? {timeStyle: 'short'}
      : {month: 'short', day: 'numeric'};
  return new Intl.DateTimeFormat(bloom.locale, options).format(date);
}

/** Stops whatever is playing. */
function stopPlaying() {
  const player = state.player;
  if (!player) return;
  player.audio.pause();
  state.player = null;
  player.button.dispatchEvent(new Event('stopped'));
}

/**
 * Plays audio from a button that toggles between play and stop.
 * @param {!HTMLButtonElement} control It names its idle icon in
 *     `data-icon`.
 * @param {function(): !Promise<string>} source Gives the audio's URL.
 * @param {!Array<string>} labels The button's idle, loading and playing
 *     labels.
 */
async function toggleAudio(control, source, labels) {
  const [idle, loading, playing] = labels;
  const show = (iconName, label) =>
    control.replaceChildren(icon(iconName), el('span', '', label));
  const start = async audio => {
    try {
      await audio.play();
      show('stop', playing);
    } catch {
      // The browser wants another click before it plays sound.
      show('play', 'Play');
    }
  };
  if (state.player?.button === control) {
    if (state.player.audio.paused) await start(state.player.audio);
    else stopPlaying();
    return;
  }
  stopPlaying();
  control.disabled = true;
  show(control.dataset.icon, loading);
  let url;
  try {
    url = await source();
  } catch (error) {
    bloom.toast(explain(error.problem).join(' '), 'error');
    show(control.dataset.icon, idle);
    return;
  } finally {
    control.disabled = false;
  }
  const audio = new Audio(url);
  state.player = {audio, button: control};
  control.addEventListener('stopped', () => show(control.dataset.icon, idle), {
    once: true,
  });
  audio.addEventListener('ended', () => {
    if (state.player?.audio === audio) stopPlaying();
  });
  await start(audio);
}

/**
 * Fetches audio from the module as an object URL.
 * @param {string} path
 * @param {!RequestInit=} init
 * @return {!Promise<string>}
 */
async function audioUrl(path, init) {
  let response;
  try {
    response = await bloom.fetch(path, init);
  } catch {
    throw Object.assign(new Error('offline'), {problem: {code: 'offline'}});
  }
  if (!response.ok) {
    throw Object.assign(new Error('failed'), {
      problem: await problemOf(response),
    });
  }
  return URL.createObjectURL(await response.blob());
}

function renderList() {
  const items = state.notes.map(note => {
    const item = el('li', 'note-item');
    if (note.id === state.current) item.setAttribute('aria-current', 'page');
    const link = el('button', 'note-link');
    link.type = 'button';
    const head = el('div', 'note-head');
    const title = processing(note)
      ? 'New recording'
      : note.title || (note.status === 'failed' ? 'Not transcribed' : 'Note');
    head.append(
      el('span', 'note-title', title),
      el('time', 'muted', when(note.created_at)),
    );
    const line = processing(note)
      ? el(
          'span',
          'note-status',
          note.status === 'transcribing' ? 'Transcribing…' : 'Summarizing…',
        )
      : note.status === 'failed'
        ? el('span', 'note-status failed', explain(note.error)[0])
        : el('span', 'note-summary muted', note.summary);
    link.append(head, line);
    link.addEventListener('click', () => bloom.navigate(`/notes/${note.id}`));
    item.append(link);
    return item;
  });
  if (!items.length) {
    items.push(el('li', 'muted notes-empty', 'Your notes appear here.'));
  }
  view.notes.replaceChildren(...items);
}

/**
 * Builds a section of the note: a label and a body of text.
 * @param {string} label
 * @param {string} text
 * @param {string} className
 * @return {!HTMLElement}
 */
function section(label, text, className) {
  const node = el('section', `note-section ${className}`);
  node.append(el('h2', 'label', label), el('p', '', text));
  return node;
}

function renderDetail() {
  const note = state.notes.find(n => n.id === state.current);
  view.app.classList.toggle('has-note', Boolean(note));
  if (!note) {
    const empty = el('div', 'detail-empty');
    empty.append(
      el('h1', '', state.notes.length ? 'Pick a note' : 'No notes yet'),
      el(
        'p',
        'muted',
        state.notes.length
          ? 'Its summary and transcript show here.'
          : 'Record or upload something. Its transcript and a summary ' +
              'show here.',
      ),
    );
    view.detail.replaceChildren(empty);
    stopPlaying();
    state.shown = null;
    bloom.setTitle('Voice');
    return;
  }
  if (state.shown !== note.id) stopPlaying();
  state.shown = note.id;
  const back = button('ghost back', 'back', 'Notes', () => bloom.navigate('/'));
  const header = el('header', 'detail-header');
  const title = processing(note) ? 'New recording' : note.title || 'Note';
  header.append(
    el('h1', '', title),
    el('p', 'muted', when(note.created_at, true)),
  );
  bloom.setTitle(title);
  const parts = [back, header];

  if (processing(note)) {
    const steps = el('ol', 'steps');
    const at = STEPS.findIndex(([status]) => status === note.status);
    STEPS.forEach(([, label], index) => {
      const step = el('li', index < at ? 'done' : index === at ? 'active' : '');
      step.append(el('span', 'step-mark'), el('span', '', label));
      steps.append(step);
    });
    parts.push(steps);
  } else if (note.status === 'failed') {
    const [what, hint] = explain(note.error);
    const notice = el('div', 'notice');
    notice.setAttribute('role', 'alert');
    const again = el('button', 'secondary', 'Try again');
    again.type = 'button';
    again.addEventListener('click', () => retry(note));
    const actions = el('div', 'notice-actions');
    actions.append(again);
    if (MODEL_PROBLEMS.has(note.error?.code)) {
      const models = el('button', 'secondary', 'Open Models');
      models.type = 'button';
      models.addEventListener('click', () =>
        bloom.navigate('/models?tab=roles', {host: true}),
      );
      actions.append(models);
    }
    notice.append(el('strong', '', what), el('p', 'muted', hint), actions);
    parts.push(notice);
  }

  const actions = el('div', 'actions');
  if (note.status === 'ready') {
    const read = button('', 'speaker', 'Read aloud', () =>
      toggleAudio(read, () => speak(note), [
        'Read aloud',
        'Preparing…',
        'Stop reading',
      ]),
    );
    read.dataset.icon = 'speaker';
    actions.append(read);
  }
  const play = button('secondary', 'play', 'Play recording', () =>
    toggleAudio(play, () => audioUrl(`/notes/${note.id}/audio`), [
      'Play recording',
      'Loading…',
      'Stop',
    ]),
  );
  play.dataset.icon = 'play';
  const remove = button('ghost delete', 'trash', 'Delete', () =>
    deleteNote(note),
  );
  remove.setAttribute('aria-label', 'Delete note');
  actions.append(play, remove);
  parts.push(actions);

  if (note.summary) parts.push(section('Summary', note.summary, 'summary'));
  if (note.transcript) {
    parts.push(section('Transcript', note.transcript, 'transcript'));
  }
  view.detail.replaceChildren(...parts);
}

/**
 * Speaks a note's summary, once; later plays reuse the audio.
 * @param {!Object} note
 * @return {!Promise<string>}
 */
async function speak(note) {
  const key = `${note.id}:${note.summary}`;
  if (!state.speech.has(key)) {
    const url = await audioUrl('/speech', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({text: `${note.title}. ${note.summary}`}),
    });
    state.speech.set(key, url);
  }
  return state.speech.get(key);
}

/** @param {!Object} note */
async function retry(note) {
  try {
    replace(await bloom.api.post(`/notes/${note.id}/retry`));
  } catch {
    bloom.toast('Could not try again. Reload the page.', 'error');
  }
  schedulePoll();
}

/** @param {!Object} note */
async function deleteNote(note) {
  const confirmed = await bloom.confirm({
    title: 'Delete this note?',
    message: 'Its recording, transcript and summary are deleted for good.',
    confirmLabel: 'Delete',
    destructive: true,
  });
  if (!confirmed) return;
  try {
    await bloom.api.delete(`/notes/${note.id}`);
  } catch {
    bloom.toast('Could not delete the note.', 'error');
    return;
  }
  stopPlaying();
  state.notes = state.notes.filter(n => n.id !== note.id);
  bloom.navigate('/', {replace: true});
  render();
}

/**
 * Puts a fresher copy of a note in the list.
 * @param {!Object} note
 */
function replace(note) {
  const index = state.notes.findIndex(n => n.id === note.id);
  if (index < 0) state.notes.unshift(note);
  else state.notes[index] = note;
  render();
}

function render() {
  renderList();
  renderDetail();
}

/** Refreshes the notes while Voice is working on some. */
function schedulePoll() {
  clearTimeout(state.poll);
  if (!state.notes.some(processing)) return;
  state.poll = setTimeout(async () => {
    try {
      const notes = await bloom.api.get('/notes');
      const changed = JSON.stringify(notes) !== JSON.stringify(state.notes);
      state.notes = notes;
      if (changed) render();
    } catch {
      // Try again on the next round.
    }
    schedulePoll();
  }, 1500);
}

/**
 * Shows one state of the capture card.
 * @param {string} which `idle`, `recording` or `busy`.
 */
function showCapture(which) {
  view.idle.hidden = which !== 'idle';
  view.recording.hidden = which !== 'recording';
  view.busy.hidden = which !== 'busy';
}

/**
 * Uploads a recording and opens the note being made of it.
 * @param {!Blob} audio
 * @param {string} name A file name, for its extension.
 */
async function upload(audio, name) {
  const extension = /\.\w+$/.exec(name)?.[0].toLowerCase() ?? '';
  const type = audio.type || TYPES[extension] || 'application/octet-stream';
  showCapture('busy');
  try {
    const response = await bloom.fetch(
      `/notes?filename=${encodeURIComponent(name)}`,
      {method: 'POST', headers: {'Content-Type': type}, body: audio},
    );
    if (!response.ok) {
      const [what, hint] = explain(await problemOf(response));
      bloom.toast(`${what} ${hint}`, 'error');
      return;
    }
    const note = await response.json();
    replace(note);
    bloom.navigate(`/notes/${note.id}`);
    schedulePoll();
  } catch {
    bloom.toast(explain({code: 'offline'}).join(' '), 'error');
  } finally {
    showCapture('idle');
  }
}

/** Whether this frame may ask for the microphone at all. */
function microphoneAllowed() {
  // The host records for us, as a sandboxed frame may not.
  if (bloom.recordAudio) return true;
  if (!navigator.mediaDevices?.getUserMedia || !window.MediaRecorder) {
    return false;
  }
  // Chromium refuses the microphone to opaque origins, which a sandboxed frame
  // without allow-same-origin has. startRecording still copes if another
  // browser refuses too.
  if (self.origin === 'null') return false;
  const policy = document.permissionsPolicy ?? document.featurePolicy;
  return policy?.allowsFeature ? policy.allowsFeature('microphone') : true;
}

function recordingUnavailable(reason) {
  view.record.hidden = true;
  view.upload.classList.remove('secondary');
  view.hint.textContent = reason;
}

/**
 * Names a recording after its media type, so the backend can tell it apart.
 * @param {string} type
 * @return {string}
 */
function recordingName(type) {
  const extension = type.includes('mp4')
    ? '.m4a'
    : type.includes('ogg')
      ? '.ogg'
      : '.webm';
  return `recording${extension}`;
}

/** Records through the host, which shows its own recorder. */
async function recordThroughHost() {
  let blob;
  try {
    blob = await bloom.recordAudio();
  } catch (error) {
    // The host has already said why when the microphone was refused.
    if (error.code !== 'cancelled' && error.code !== 'denied') {
      bloom.toast('Could not record. Upload a recording instead.', 'error');
    }
    return;
  }
  upload(blob, recordingName(blob.type || 'audio/webm'));
}

async function startRecording() {
  if (bloom.recordAudio) return recordThroughHost();
  let stream;
  try {
    stream = await navigator.mediaDevices.getUserMedia({audio: true});
  } catch (error) {
    recordingUnavailable(
      error.name === 'NotFoundError'
        ? 'No microphone was found. Upload a recording instead.'
        : 'Voice may not use the microphone here. Upload a recording ' +
            'instead.',
    );
    return;
  }
  const recorder = new MediaRecorder(stream);
  const chunks = [];
  state.recorder = recorder;
  recorder.addEventListener('dataavailable', event => chunks.push(event.data));

  // A dot that swells with the voice, so people see they are heard.
  const context = new AudioContext();
  const analyser = context.createAnalyser();
  analyser.fftSize = 512;
  context.createMediaStreamSource(stream).connect(analyser);
  const samples = new Uint8Array(analyser.fftSize);
  const started = Date.now();
  let frame = 0;
  const tick = () => {
    analyser.getByteTimeDomainData(samples);
    let peak = 0;
    for (const sample of samples) peak = Math.max(peak, Math.abs(sample - 128));
    view.level.style.transform = `scale(${1 + Math.min(peak / 48, 1.2)})`;
    const seconds = Math.floor((Date.now() - started) / 1000);
    const clock = String(seconds % 60).padStart(2, '0');
    view.timer.textContent = `${Math.floor(seconds / 60)}:${clock}`;
    frame = requestAnimationFrame(tick);
  };
  tick();

  recorder.addEventListener('stop', () => {
    cancelAnimationFrame(frame);
    context.close();
    stream.getTracks().forEach(track => track.stop());
    state.recorder = null;
    if (recorder.keep) {
      const type = recorder.mimeType || 'audio/webm';
      upload(new Blob(chunks, {type}), recordingName(type));
    } else {
      showCapture('idle');
    }
  });
  recorder.start();
  showCapture('recording');
}

/**
 * Ends the recording, keeping or dropping it.
 * @param {boolean} keep
 */
function stopRecording(keep) {
  if (!state.recorder) return;
  state.recorder.keep = keep;
  state.recorder.stop();
}

/**
 * Returns the note id in a route, or null.
 * @param {string} route
 * @return {?string}
 */
function noteOf(route) {
  return /^\/notes\/(\w+)$/.exec(route)?.[1] ?? null;
}

view.record.prepend(icon('mic'));
view.upload.prepend(icon('upload'));
view.record.addEventListener('click', startRecording);
view.upload.addEventListener('click', () => view.file.click());
view.file.addEventListener('change', () => {
  const [file] = view.file.files;
  view.file.value = '';
  if (file) upload(file, file.name);
});
document
  .getElementById('stop-recording')
  .addEventListener('click', () => stopRecording(true));
document
  .getElementById('cancel-recording')
  .addEventListener('click', () => stopRecording(false));
view.capture.addEventListener('dragover', event => {
  event.preventDefault();
  view.capture.classList.add('dropping');
});
view.capture.addEventListener('dragleave', () =>
  view.capture.classList.remove('dropping'),
);
view.capture.addEventListener('drop', event => {
  event.preventDefault();
  view.capture.classList.remove('dropping');
  const [file] = event.dataTransfer.files;
  if (file) upload(file, file.name);
});
if (!microphoneAllowed()) {
  recordingUnavailable(
    'Choose a recording, such as a voice memo or a meeting. Voice writes ' +
      'it down and sums it up, on this machine.',
  );
}

bloom.onRouteChange(route => {
  state.current = noteOf(route);
  render();
});

state.current = noteOf(bloom.route);
try {
  state.notes = await bloom.api.get('/notes');
} catch {
  bloom.toast('Could not load your notes.', 'error');
}
if (state.current && !state.notes.some(n => n.id === state.current)) {
  bloom.navigate('/', {replace: true});
  state.current = null;
}
render();
schedulePoll();
