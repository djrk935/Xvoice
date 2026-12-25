'use strict';
// Voice Studio web UI. Talks to the engine only through the contract endpoints (/api/rpc, /api/voices).

const $ = (sel, root = document) => root.querySelector(sel);
const h = (tag, props = {}, ...kids) => { const n = Object.assign(document.createElement(tag), props); n.append(...kids); return n; };

const LANGS = { en: 'English', es: 'Spanish', fr: 'French', de: 'German', pt: 'Portuguese', it: 'Italian',
  zh: 'Chinese', ja: 'Japanese', sw: 'Swahili', ar: 'Arabic', hi: 'Hindi' };
const LANG_NAMES = new Intl.DisplayNames(['en'], { type: 'language' }); // the library's other codes (a designed 'nl')
const SOURCES = { imported: 'Imported', recorded: 'Recorded', uploaded: 'Uploaded', cloned: 'Cloned', designed: 'Designed' };
const FEATURES = { stt: 'Speech to text · Transcribe, Dictate, Clone, Analyze & Clone, Dub', tts: 'Speech in any voice · Narrate, Dub',
  'tts-hq': 'Slower, higher-quality speech for some languages · Narrate, Dub', analyze: 'Voices apart from noise, and who speaks when · Analyze & Clone, Dub',
  design: 'Voices from a description · Design', translate: 'Translation · Dub' };
const SOON = { // route: [title, milestone, what it will do]
};
const PLAIN = {
  too_short: 'That clip has less than 10 seconds of speech. Use a longer recording.',
  unreadable_audio: 'Voice Studio couldn’t find any audio in that file. Try another audio or video file.',
  ffmpeg_missing: 'Voice Studio needs ffmpeg to read audio and video. Install it, then try again.',
  file_too_large: 'That file is over 500 MB. Trim it, or export just the audio, and try again.',
  empty_name: 'Give the voice a name.',
  name_too_long: 'Use a name of 100 characters or fewer.',
  consent_required: 'Confirm you have permission to clone this voice.',
  bad_language: 'One of the chosen languages isn’t supported. Untick it and try again.',
  not_found: 'That voice is no longer in the library.',
  forbidden: 'Voice Studio refused the request. Reload the page and try again.',
  bad_params: 'Voice Studio didn’t understand the request. Reload the page and try again.',
  offline: 'Voice Studio isn’t responding. Check that it’s still running, then try again.',
  busy: 'Voice Studio is busy with a file. Dictate works again as soon as it’s done.',
  cancelled: 'Transcription cancelled.',
  too_long: 'That file is longer than 4 hours. Split it into shorter parts and transcribe each one.',
  bad_audio: 'The recording reached Voice Studio in a form it can’t read. Reload the page and try again.',
};
const MAX_UPLOAD = 500 * 1024 * 1024;
const CHECK = '<svg viewBox="0 0 16 16" aria-hidden="true"><path d="M3.5 8.5l3 3 6-7" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/></svg>';
const PLAY = '<svg viewBox="0 0 16 16" aria-hidden="true"><path d="M5.5 3.6v8.8a.6.6 0 0 0 .9.5l7-4.4a.6.6 0 0 0 0-1l-7-4.4a.6.6 0 0 0-.9.5z" fill="currentColor"/></svg>';
const PAUSE = '<svg viewBox="0 0 16 16" aria-hidden="true"><rect x="4" y="3.5" width="2.8" height="9" rx=".6" fill="currentColor"/><rect x="9.2" y="3.5" width="2.8" height="9" rx=".6" fill="currentColor"/></svg>';
const listOf = (items) => new Intl.ListFormat('en', { type: 'conjunction' }).format(items);

class Failure extends Error {
  constructor(err = {}) { super(err.message || 'Something went wrong.'); this.code = err.code; }
}
const plain = (e) => PLAIN[e.code] || e.message;
const bytes = (n) => n >= 1e9 ? `${(n / 1e9).toFixed(1)} GB` : `${(n / 1e6).toFixed(1)} MB`;

// POST /api/rpc answers NDJSON: event lines (progress, or the handler's own), then one {result} or {error} line.
async function rpc(method, params = {}, onProgress, { onEvent, signal, keepalive } = {}) {
  let res;
  try {
    res = await fetch('/api/rpc', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ method, params }), signal, keepalive });
  } catch { throw new Failure({ code: 'offline' }); }
  if (!res.ok) throw new Failure((await res.json().catch(() => ({}))).error);
  const reader = res.body.pipeThrough(new TextDecoderStream()).getReader();
  let buf = '';
  for (;;) {
    const { value, done } = await reader.read().catch(() => ({ done: true }));
    if (done) throw new Failure({ code: 'offline' });
    buf += value;
    for (let nl; (nl = buf.indexOf('\n')) >= 0; buf = buf.slice(nl + 1)) {
      const msg = JSON.parse(buf.slice(0, nl));
      if (msg.event === 'progress') onProgress?.(msg.fraction, msg.message);
      else if (msg.event) onEvent?.(msg);
      else if (msg.error) throw new Failure(msg.error);
      else return msg.result;
    }
  }
}

let toastTimer;
function announce(text) {
  const t = $('#toast');
  t.textContent = text;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { t.textContent = ''; }, 6000);
}

function banner(host, text, retry) {
  host.replaceChildren();
  if (!text) return;
  const box = h('div', { className: 'banner' }, h('p', { textContent: text }),
    h('button', { type: 'button', className: 'btn', textContent: 'Retry', onclick: retry }));
  box.setAttribute('role', 'alert');
  host.append(box);
}

/* Routing */
const ROUTES = ['library', 'models', 'transcribe', 'dictate', 'narrate', 'clone', 'analyze', 'changer', 'design', 'dub', ...Object.keys(SOON)];
let current = '';
function route(moveFocus) {
  const [hash, arg] = location.hash.replace(/^#\//, '').split('/'); // #/analyze/<id>, #/changer/<id>, #/design/<id>, #/dub/<id>: the job to show
  const r = ROUTES.includes(hash) ? hash : 'library';
  if (current === 'dictate' && r !== 'dictate' && take) stopTake(take); // leaving the page ends the take, keeping its text
  if (current === 'clone' && r !== 'clone' && clRec) clStop(clRec); // ... and on Clone, as if Record was pressed
  if (['narrate', 'analyze', 'changer', 'design', 'dub'].includes(current) && r !== current) nr.player.pause();
  if (current === 'analyze' && r !== 'analyze') clearTimeout(anTimer); // no polling unseen; coming back reads it again
  if (current === 'changer' && r !== 'changer') vcLeave();
  if (current === 'design' && r !== 'design') clearTimeout(dsTimer);
  if (current === 'dub' && r !== 'dub') duLeave();
  const from = current;
  current = r;
  window.webkit?.messageHandlers?.voiceStudio?.postMessage({ route: r }); // the Mac app's sidebar follows the page
  for (const a of document.querySelectorAll('[data-route]')) {
    if (a.dataset.route === r) a.setAttribute('aria-current', 'page'); else a.removeAttribute('aria-current');
  }
  for (const s of document.querySelectorAll('.screen')) s.hidden = true;
  let screen;
  if (r === 'library') { screen = $('#screen-library'); loadLibrary(); }
  else if (r === 'models') { screen = $('#screen-models'); loadModels(); }
  else if (r === 'transcribe' || r === 'dictate') { screen = $(`#screen-${r}`); checkWhisper(); fillLanguages(); }
  else if (r === 'narrate') { screen = $('#screen-narrate'); nrEnter(); }
  else if (r === 'clone') { screen = $('#screen-clone'); checkWhisper(); }
  else if (r === 'analyze') { screen = $('#screen-analyze'); anEnter(arg, from !== 'analyze'); }
  else if (r === 'changer') { screen = $('#screen-changer'); vcEnter(arg, from !== 'changer'); }
  else if (r === 'design') { screen = $('#screen-design'); dsEnter(arg, from !== 'design'); }
  else if (r === 'dub') { screen = $('#screen-dub'); duEnter(arg, from !== 'dub'); }
  else {
    const [title, milestone, what] = SOON[r];
    $('#h-soon').textContent = title;
    $('#soon-what').textContent = what;
    $('#soon-when').textContent = `Coming in milestone ${milestone}`;
    screen = $('#screen-soon');
  }
  screen.hidden = false;
  document.title = `${$('h1', screen).textContent} · Voice Studio`;
  if (moveFocus) $('h1', screen).focus();
}
window.addEventListener('hashchange', () => route(true));
// The skip link must not go through the router: "#main" isn't a route and would land on the library.
$('.skip').addEventListener('click', (e) => { e.preventDefault(); $('.screen:not([hidden]) h1').focus(); });

/* Models */
let models = [];
const downloads = new Map(); // model id -> fraction, while a download runs in this tab
const modelName = (id) => models.find((m) => m.id === id)?.name || id;
let hqLanguages = ''; // the languages that need the slower, higher-quality model: "Danish, Greek and Swahili"
const licence = (l) => l.replace(/^mit\b/, 'MIT').replace(/^apache-2\.0\b/, 'Apache 2.0').replace(/^openmdw-1\.1\b/, 'OpenMDW 1.1');

async function loadModels() {
  try {
    const [list, langs] = await Promise.all([rpc('models.list'), rpc('tts.languages').catch(() => [])]);
    models = list;
    hqLanguages = listOf(langs.filter((l) => l.backend === 'torch').map((l) => l.name));
    banner($('#models-banner'));
  } catch (e) {
    banner($('#models-banner'), `The engine didn’t list the models. ${plain(e)}`, loadModels);
    return;
  }
  renderModels();
  // A download still running from a closed or other tab: show its progress here too.
  for (const m of models) if (m.downloading && !m.installed && !downloads.has(m.id)) download(m.id, true);
}

function setProgress(bar, f) {
  const pct = Math.round(f * 100);
  bar.setAttribute('aria-valuenow', pct);
  $('.progress-fill', bar).style.setProperty('--f', f);
  $('.progress-pct', bar).textContent = `${pct}%`;
}

function statusCell(m) {
  if (m.installed) return h('span', { className: 'installed', innerHTML: `${CHECK}Installed` });
  if (downloads.has(m.id)) {
    const bar = h('div', { className: 'progress', tabIndex: -1 },
      h('div', { className: 'progress-track' }, h('div', { className: 'progress-fill' })), h('span', { className: 'progress-pct' }));
    for (const [k, v] of [['role', 'progressbar'], ['aria-label', `Downloading ${modelName(m.id)}`], ['aria-valuemin', 0], ['aria-valuemax', 100]]) bar.setAttribute(k, v);
    setProgress(bar, downloads.get(m.id));
    return bar;
  }
  const btn = h('button', { type: 'button', className: 'btn', textContent: 'Download', onclick: () => download(m.id) });
  btn.setAttribute('aria-label', `Download ${modelName(m.id)}`);
  return btn;
}

function renderModels() {
  $('#models-body').replaceChildren(...models.map((m) => {
    const tr = h('tr', {},
      h('td', {}, h('div', { className: 'model-name', textContent: m.name }),
        h('div', { className: 'model-feature', textContent: m.feature === 'tts-hq' && hqLanguages
          ? `Slower, higher-quality speech in ${hqLanguages} · Narrate, Dub` : FEATURES[m.feature] || m.feature })),
      h('td', { className: 'num model-size', textContent: bytes(m.approx_bytes) }),
      h('td', { className: 'model-licence', textContent: licence(m.license) }),
      h('td', { className: 'num' }, statusCell(m)));
    tr.dataset.id = m.id;
    return tr;
  }));
}

async function download(id, reattach = false) {
  const name = modelName(id);
  downloads.set(id, 0);
  banner($('#models-banner'));
  renderModels();
  if (!reattach) $(`tr[data-id="${id}"] .progress`)?.focus();
  announce(`Downloading ${name}…`);
  let failure = null;
  try {
    await rpc('models.download', { id }, (f) => {
      downloads.set(id, f);
      const bar = $(`tr[data-id="${id}"] .progress`);
      if (bar) setProgress(bar, f);
    });
  } catch (e) { failure = e; }
  downloads.delete(id);
  await loadModels(); // the engine, not this tab, says what is installed; this also clears old banners
  if (!failure) { announce(`${name} is installed.`); return; }
  console.error(failure);
  announce('');
  banner($('#models-banner'), `Couldn’t download ${name}. ${failure.code === 'download_failed' ? 'Check the internet connection, then retry.' : plain(failure)}`, () => download(id));
}

/* Voice Library */
let voices = [];
const peaks = new Map(); // voice id -> Promise of the waveform path
let focusVoice = null;  // id of a voice just saved elsewhere (Clone): its card takes focus once drawn

async function loadLibrary() {
  try {
    voices = await rpc('library.list');
    banner($('#library-banner'));
  } catch (e) {
    banner($('#library-banner'), `The library didn’t load. ${plain(e)}`, loadLibrary);
    return;
  }
  $('#library-empty').hidden = voices.length > 0;
  $('#library-count').textContent = voices.length
    ? `${voices.length} ${voices.length === 1 ? 'voice' : 'voices'}, ready for every tool.`
    : 'Voices you can use in every tool.';
  $('#voices').replaceChildren(...voices.map(card));
  if (focusVoice) $(`[data-id="${focusVoice}"] audio`)?.focus();
  focusVoice = null;
}

function card(v) {
  const li = $('#voice-card').content.firstElementChild.cloneNode(true);
  li.dataset.id = v.id;
  $('.card-name', li).textContent = v.name;
  $('.badge', li).textContent = SOURCES[v.source] || v.source;
  $('.card-langs', li).textContent = v.languages?.length ? v.languages.map((c) => LANGS[c] || LANG_NAMES.of(c)).join(', ') : 'No language set';
  $('.card-dur', li).textContent = `${Number(v.duration_s).toFixed(1)} s`;
  const audio = $('audio', li);
  audio.src = `/api/voices/${encodeURIComponent(v.id)}/audio`;
  audio.setAttribute('aria-label', `Preview ${v.name}`);
  $('[data-action="narrate"]', li).setAttribute('aria-label', `Use in Narrate, ${v.name}`);
  $('[data-action="rename"]', li).setAttribute('aria-label', `Rename ${v.name}`);
  $('[data-action="trash"]', li).setAttribute('aria-label', `Move to Trash, ${v.name}`);
  wave(li, audio);
  return li;
}

// The card's waveform, drawn from its own reference.wav; it fills with the accent as the preview plays.
function wave(li, audio) {
  const box = $('.wave', li);
  audio.addEventListener('timeupdate', () => box.style.setProperty('--played', `${(audio.currentTime / audio.duration) * 100 || 0}%`));
  box.addEventListener('click', (e) => {
    if (!audio.duration) return;
    audio.currentTime = (e.offsetX / box.clientWidth) * audio.duration;
    audio.play();
  });
  if (!peaks.has(li.dataset.id)) {
    peaks.set(li.dataset.id, fetch(audio.src).then((r) => r.arrayBuffer()).then(wavePath));
  }
  peaks.get(li.dataset.id).then((d) => { for (const p of box.querySelectorAll('path')) p.setAttribute('d', d); })
    .catch(() => { peaks.delete(li.dataset.id); box.hidden = true; });
}

async function wavePath(buf) {
  const data = (await new OfflineAudioContext(1, 1, 24000).decodeAudioData(buf)).getChannelData(0);
  const n = 96, step = Math.max(1, Math.floor(data.length / n)), tops = [];
  for (let i = 0; i < n; i++) {
    let top = 0;
    for (let j = i * step, end = Math.min(data.length, j + step); j < end; j++) top = Math.max(top, Math.abs(data[j]));
    tops.push(top);
  }
  const loudest = Math.max(...tops) || 1;
  return tops.map((t, i) => { const bar = Math.max(1, (t / loudest) * 30); return `M${i + 0.2} ${16 - bar / 2}h0.6v${bar}h-0.6z`; }).join('');
}

/* Import dialog */
const imp = { dlg: $('#import-dialog'), form: $('#import-form'), file: $('#import-file'), name: $('#import-name'),
  consent: $('#import-consent'), save: $('#import-save'), error: $('#import-error'), status: $('#import-status') };
let importJob = null, autoName = ''; // importJob: the upload in flight, if any

$('#import-langs').append(...Object.entries(LANGS).map(([code, label]) =>
  h('label', { className: 'chip' }, h('input', { type: 'checkbox', name: 'lang', value: code }), label)));

function validateImport() {
  const f = imp.file.files[0];
  imp.save.disabled = !(f && f.size <= MAX_UPLOAD && imp.name.value.trim() && imp.consent.checked);
}
imp.form.addEventListener('input', validateImport);
imp.form.addEventListener('change', validateImport);
imp.file.addEventListener('change', () => {
  const f = imp.file.files[0];
  $('#import-file-name').textContent = f ? `${f.name} · ${bytes(f.size)}` : '';
  imp.error.textContent = f && f.size > MAX_UPLOAD ? PLAIN.file_too_large : '';
  if (f && (!imp.name.value.trim() || imp.name.value === autoName)) {
    imp.name.value = autoName = f.name.replace(/\.[^.]+$/, '').slice(0, 100);
  }
  validateImport();
});
for (const drop of document.querySelectorAll('.drop')) {
  drop.addEventListener('dragenter', () => drop.classList.add('over'));
  for (const ev of ['dragleave', 'drop']) drop.addEventListener(ev, () => drop.classList.remove('over'));
}

function openImport() {
  if (location.hash !== '#/library') location.hash = '#/library';
  imp.form.reset();
  $('#import-file-name').textContent = imp.error.textContent = autoName = '';
  validateImport();
  imp.dlg.showModal();
}

// Save stays focusable while busy (aria-disabled, not disabled) so keyboard focus never drops to the page.
// The status line lives inside the dialog: a modal hides the page's toast from screen readers.
function setBusy(job) {
  importJob = job;
  for (const [el, attr] of [[imp.form, 'aria-busy'], [imp.save, 'aria-disabled']]) {
    if (job) el.setAttribute(attr, 'true'); else el.removeAttribute(attr);
  }
  imp.save.textContent = job ? 'Importing…' : 'Save voice';
  imp.status.textContent = job ? `Importing “${job.name}”. Voice Studio is taking the speech from the file.` : '';
}

// Closing the dialog mid-import (Cancel, Escape) means the person backed out.
imp.dlg.addEventListener('close', () => { if (importJob) { importJob.cancelled = true; setBusy(null); } });

imp.form.addEventListener('submit', async (e) => {
  e.preventDefault();
  validateImport();
  if (imp.save.disabled || importJob) return;
  const job = { name: imp.name.value.trim(), cancelled: false };
  const form = new FormData();
  form.append('file', imp.file.files[0]);
  form.append('name', job.name);
  form.append('languages', [...imp.form.querySelectorAll('[name="lang"]:checked')].map((c) => c.value).join(','));
  form.append('consent', 'true');
  imp.error.textContent = '';
  setBusy(job);
  try {
    const res = await fetch('/api/voices', { method: 'POST', body: form }).catch(() => { throw new Failure({ code: 'offline' }); });
    const body = await res.json().catch(() => ({}));
    if (job.cancelled) {
      // Not aborted: the server may already be saving, and only its answer says which voice to take back.
      if (res.ok) {
        await rpc('library.delete', { id: body.id }).catch(console.error);
        announce(`Import cancelled. “${job.name}” was moved to the Trash.`);
        await loadLibrary();
      }
      return;
    }
    if (!res.ok) throw new Failure(body.error || { code: res.status === 413 ? 'file_too_large' : undefined });
    setBusy(null); // first, so this close isn't taken for a cancel
    imp.dlg.close();
    announce(`Saved “${body.name}” to the library.`);
    await loadLibrary();
    $(`[data-id="${body.id}"] audio`)?.focus();
  } catch (err) {
    if (job.cancelled) return;
    setBusy(null);
    imp.error.textContent = plain(err); // the dialog's role=alert line speaks it
  }
});

/* Rename and Move to Trash */
let target = null;

function openRename(v) {
  target = v;
  $('#rename-name').value = v.name;
  $('#rename-error').textContent = '';
  $('#rename-dialog').showModal();
  $('#rename-name').select();
}
$('#rename-form').addEventListener('submit', async (e) => {
  e.preventDefault();
  const name = $('#rename-name').value.trim();
  if (!name) { $('#rename-error').textContent = PLAIN.empty_name; return; }
  try {
    const v = await rpc('library.rename', { id: target.id, name });
    $('#rename-dialog').close();
    announce(`Renamed to “${v.name}”.`);
    await loadLibrary();
    $(`[data-id="${v.id}"] [data-action="rename"]`)?.focus();
  } catch (err) { $('#rename-error').textContent = plain(err); }
});

function openTrash(v) {
  target = v;
  $('#trash-title').textContent = `Move “${v.name}” to the Trash?`;
  $('#trash-error').textContent = '';
  $('#trash-dialog').showModal();
}
$('#trash-form').addEventListener('submit', async (e) => {
  e.preventDefault();
  try {
    await rpc('library.delete', { id: target.id });
    $('#trash-dialog').close();
    announce(`Moved “${target.name}” to the Trash.`);
    await loadLibrary();
    $('#h-library').focus();
  } catch (err) { $('#trash-error').textContent = plain(err); }
});

document.addEventListener('click', (e) => {
  const el = e.target.closest('[data-action], [data-close]');
  if (!el) return;
  if (el.hasAttribute('data-close')) { el.closest('dialog').close(); return; }
  const v = voices.find((x) => x.id === el.closest('[data-id]')?.dataset.id);
  if (el.dataset.action === 'import') openImport();
  else if (v && el.dataset.action === 'narrate') { nrVoice = v.id; location.hash = '#/narrate'; }
  else if (v && el.dataset.action === 'rename') openRename(v);
  else if (v && el.dataset.action === 'trash') openTrash(v);
});

/* Shared by Transcribe and Dictate */
const WHISPER = 'whisper-large-v3-turbo';
const RATE = 16000; // what /api/stt takes: 16-bit PCM, mono, 16 kHz
let whisperMissing = false, sttLangs = null;
const langNames = new Map();

// Say up front that Whisper is missing, with the way to Models, rather than failing after an upload or a take.
async function checkWhisper() {
  const list = await rpc('models.list').catch(() => null);
  if (list) setWhisperMissing(!list.some((m) => m.id === WHISPER && m.installed));
}
function setWhisperMissing(missing) {
  whisperMissing = missing;
  for (const [host, tool] of [[$('#tx-notice'), 'Transcribe'], [$('#dc-notice'), 'Dictate'], [$('#cl-notice'), 'Clone']]) {
    host.replaceChildren();
    if (missing) {
      host.append(h('div', { className: 'notice' },
        h('p', { textContent: `${tool} needs the Whisper Large v3 Turbo model on this Mac${tool === 'Clone' ? ' to hear the consent sentence' : ''}. Download it once in Models; after that it works offline.` }),
        h('a', { className: 'btn', href: '#/models', textContent: 'Open Models' })));
    }
  }
  txValidate();
  setRec(dc.rec.dataset.state); // re-applied, not reset: a take may be starting or finishing
  clValidate();
}

function fillLanguages() {
  return sttLangs ??= rpc('stt.languages').then((list) => {
    for (const l of list) langNames.set(l.code, l.name);
    for (const sel of [$('#tx-lang'), $('#dc-lang'), $('#du-spoken')]) sel.append(...list.map((l) => h('option', { value: l.code, textContent: l.name })));
  }).catch(() => { sttLangs = null; }); // "Detect automatically" still works; the next visit retries
}

function confirmDialog(title, desc, keep, go) {
  const dlg = $('#confirm-dialog');
  $('#confirm-title').textContent = title;
  $('#confirm-desc').textContent = desc;
  $('#confirm-keep').textContent = keep;
  $('#confirm-go').textContent = go;
  dlg.returnValue = '';
  dlg.showModal();
  return new Promise((resolve) => dlg.addEventListener('close', () => resolve(dlg.returnValue === 'go'), { once: true }));
}

async function copyText(text, what) {
  try {
    await navigator.clipboard.writeText(text);
    announce(`Copied ${what}.`);
    return true;
  } catch {
    announce('Couldn’t copy. Select the text and press Command-C.');
    return false;
  }
}

// 0:05, 1:05, 1:02:05
function clock(seconds) {
  const s = Math.floor(seconds), parts = [Math.floor(s / 3600), Math.floor(s / 60) % 60, s % 60];
  return (parts[0] ? parts : parts.slice(1)).map((n, i) => (i ? String(n).padStart(2, '0') : n)).join(':');
}

/* Transcribe */
const tx = { form: $('#tx-form'), file: $('#tx-file'), lang: $('#tx-lang'), go: $('#tx-go'), run: $('#tx-run'),
  bar: $('#tx-progress'), message: $('#tx-message'), cancel: $('#tx-cancel'), error: $('#tx-error'), result: $('#tx-result') };
let txJob = null;  // the request in flight
let txDone = null; // the transcript on screen: { base, url, result, saved }

function txValidate() {
  const f = tx.file.files[0];
  tx.go.disabled = !f || f.size > MAX_UPLOAD || whisperMissing || !!txJob;
}
tx.file.addEventListener('change', () => {
  const f = tx.file.files[0];
  $('#tx-file-name').textContent = f ? `${f.name} · ${bytes(f.size)}` : '';
  tx.error.textContent = f && f.size > MAX_UPLOAD ? PLAIN.file_too_large : '';
  txValidate();
});

function txProgress(label, f) {
  tx.bar.setAttribute('aria-label', label);
  if (tx.message.textContent !== label) tx.message.textContent = label; // a live region: speak each stage once
  setProgress(tx.bar, f);
}

function txBusy(job) {
  txJob = job;
  tx.run.hidden = tx.bar.hidden = !job;
  tx.go.hidden = !!job;
  tx.file.disabled = tx.lang.disabled = !!job;
  txValidate();
}

tx.form.addEventListener('submit', async (e) => {
  e.preventDefault();
  const file = tx.file.files[0];
  if (tx.go.disabled || txJob) return;
  if (txDone && !txDone.saved && !(await confirmDialog('Replace the current transcript?',
    `The transcript of “${txDone.name}” hasn’t been copied or downloaded. Transcribing “${file.name}” replaces it.`,
    'Keep transcript', 'Replace'))) return;
  transcribe(file, tx.lang.value);
});

// XMLHttpRequest, not fetch: fetch can't report upload progress. The answer is NDJSON (progress lines, then one
// {result} or {error}), read as it grows. abort() closes the connection, which makes the engine stop the work.
function transcribe(file, language) {
  const xhr = new XMLHttpRequest();
  let seen = 0, final = null;
  const read = () => {
    const text = xhr.responseText;
    for (let nl; !final && (nl = text.indexOf('\n', seen)) >= 0; seen = nl + 1) {
      const msg = JSON.parse(text.slice(seen, nl));
      if (msg.event === 'progress') txProgress(msg.message, msg.fraction); else final = msg;
    }
  };
  const done = (result, failure) => {
    if (txJob !== xhr) return;
    txBusy(null);
    if (result) { showTranscript(file, result); return; }
    announce(failure ? '' : PLAIN.cancelled);
    if (failure?.code === 'model_missing') setWhisperMissing(true);
    else if (failure) tx.error.textContent = plain(failure);
    ($('#tx-notice a') || tx.go).focus();
  };
  xhr.upload.onprogress = (e) => { if (e.lengthComputable) txProgress('Uploading', e.loaded / e.total); };
  xhr.upload.onload = () => txProgress('Starting', 0);
  xhr.onprogress = () => { if (xhr.status === 200) read(); };
  xhr.onload = () => {
    if (xhr.status !== 200) {
      let err;
      try { err = JSON.parse(xhr.responseText).error; } catch { err = { code: xhr.status === 413 ? 'file_too_large' : 'offline' }; }
      return done(null, new Failure(err));
    }
    read();
    if (final?.result) done(final.result);
    else done(null, new Failure(final?.error || { code: 'offline' })); // the stream ended without its last line
  };
  xhr.onerror = () => done(null, new Failure({ code: 'offline' }));
  xhr.onabort = () => done(null, null);

  const form = new FormData();
  form.append('file', file);
  form.append('language', language);
  tx.error.textContent = '';
  txBusy(xhr);
  txProgress('Uploading', 0);
  tx.cancel.focus();
  announce(`Transcribing “${file.name}”…`);
  xhr.open('POST', '/api/transcribe');
  xhr.send(form);
}
tx.cancel.addEventListener('click', () => txJob?.abort());

function showTranscript(file, r) {
  if (txDone) URL.revokeObjectURL(txDone.url);
  const url = URL.createObjectURL(file);
  const player = h(file.type.startsWith('video/') ? 'video' : 'audio', { id: 'tx-player', controls: true, preload: 'metadata', src: url });
  player.setAttribute('aria-label', `Play ${file.name}`);
  // e.g. AIFF in Chrome: say so, and the timestamps stop offering to play
  player.addEventListener('error', () => {
    if (!player.isConnected) return; // a replaced player failing late (its URL revoked) isn't this transcript's
    player.hidden = true;
    $('#tx-noplay').hidden = false;
    for (const b of document.querySelectorAll('#tx-segments .stamp')) b.disabled = true;
  });
  $('#tx-noplay').hidden = true;
  $('#tx-player').replaceWith(player);
  txDone = { name: file.name, base: file.name.replace(/\.[^.]+$/, '') || 'transcript', url, result: r, saved: !r.segments.length };
  $('#tx-segments').replaceChildren(...r.segments.map((s) => {
    const stamp = h('button', { type: 'button', className: 'stamp', textContent: clock(s.start) });
    stamp.dataset.start = s.start;
    stamp.setAttribute('aria-label', `Play from ${clock(s.start)}`);
    return h('li', {}, stamp, h('span', { className: 'seg-text', textContent: s.text.trim() }));
  }));
  $('#tx-fulltext').textContent = r.text;
  $('#tx-empty').hidden = r.segments.length > 0;
  $('#tx-meta').textContent = [file.name, clock(r.duration_s), langNames.get(r.language)].filter(Boolean).join(' · ');
  for (const b of tx.result.querySelectorAll('.transcript-actions .btn')) b.disabled = !r.segments.length;
  tx.result.hidden = false;
  $('#h-tx-result').focus();
  announce(r.segments.length ? `Transcript ready: ${r.segments.length} ${r.segments.length === 1 ? 'segment' : 'segments'}.` : 'No speech found in that file.');
}

$('#tx-segments').addEventListener('click', (e) => {
  const stamp = e.target.closest('.stamp');
  if (!stamp) return;
  const player = $('#tx-player');
  player.currentTime = Number(stamp.dataset.start);
  player.play().catch(() => {});
});
for (const radio of document.querySelectorAll('[name="tx-view"]')) {
  radio.addEventListener('change', () => { $('#tx-fulltext').hidden = !($('#tx-segments').hidden = radio.value === 'text'); });
}
$('#tx-copy').addEventListener('click', async () => {
  if (await copyText(txDone.result.text, 'the transcript')) txDone.saved = true;
});
for (const b of document.querySelectorAll('[data-download]')) {
  b.addEventListener('click', () => {
    const kind = b.dataset.download, url = URL.createObjectURL(new Blob([txDone.result[kind]], { type: 'text/plain;charset=utf-8' }));
    h('a', { href: url, download: `${txDone.base}.${kind}` }).click();
    setTimeout(() => URL.revokeObjectURL(url), 60000);
    txDone.saved = true;
    announce(`Downloaded ${txDone.base}.${kind}.`);
  });
}

/* Microphone → AudioWorklet (pcm-worklet.js) → 16-bit samples at `rate` Hz, kept in t.chunks (t.n samples in all).
   Used by Dictate and Clone; t.node is set once the samples flow. */
async function micOpen(t, rate, audio, onEnded) {
  t.stream = await navigator.mediaDevices.getUserMedia({ audio });
  t.stream.getAudioTracks()[0]?.addEventListener('ended', onEnded); // unplugged mid-take
  t.ctx = new AudioContext();
  await t.ctx.audioWorklet.addModule('/static/pcm-worklet.js');
  const node = new AudioWorkletNode(t.ctx, 'pcm', { numberOfOutputs: 0, channelCount: 1, channelCountMode: 'explicit', processorOptions: { rate } });
  node.port.onmessage = (e) => { t.chunks.push(e.data); t.n += e.data.length; t.onChunk?.(e.data); };
  t.ctx.createMediaStreamSource(t.stream).connect(node);
  await t.ctx.resume();
  t.node = node;
}
function micClose(t) {
  t.stream?.getTracks().forEach((tr) => tr.stop());
  t.ctx?.close().catch(() => {});
}

/* Dictate: microphone → 16 kHz → WAV → /api/stt */
const dc = { lang: $('#dc-lang'), rec: $('#dc-record'), time: $('#dc-time'), status: $('#dc-status'),
  interim: $('#dc-interim'), text: $('#dc-text'), banner: $('#dc-banner') };
const INTERIM_MS = 2000, INTERIM_S = 30, MAX_TAKE_S = 600;
let take = null;          // the take being recorded
let dcFinishing = false;  // its final text is on the way

// 16-bit PCM mono WAV at `rate` Hz of the last `seconds` of the chunks (all of them by default).
function wav(chunks, total, seconds = Infinity, rate = RATE) {
  const n = Math.min(total, Math.round(seconds * rate)), buf = new ArrayBuffer(44 + n * 2), v = new DataView(buf);
  const tag = (at, s) => { for (let i = 0; i < 4; i++) v.setUint8(at + i, s.charCodeAt(i)); };
  tag(0, 'RIFF'); v.setUint32(4, 36 + n * 2, true); tag(8, 'WAVE');
  tag(12, 'fmt '); v.setUint32(16, 16, true); v.setUint16(20, 1, true); v.setUint16(22, 1, true);
  v.setUint32(24, rate, true); v.setUint32(28, rate * 2, true); v.setUint16(32, 2, true); v.setUint16(34, 16, true);
  tag(36, 'data'); v.setUint32(40, n * 2, true);
  const pcm = new Int16Array(buf, 44, n); // little-endian, like every Mac
  let skip = total - n, at = 0;
  for (const c of chunks) {
    const from = Math.min(skip, c.length);
    skip -= from;
    pcm.set(c.subarray(from), at);
    at += c.length - from;
  }
  return new Blob([buf], { type: 'audio/wav' });
}

async function sttRequest(blob, language) {
  let res;
  try {
    res = await fetch(`/api/stt?language=${encodeURIComponent(language)}`, { method: 'POST', headers: { 'Content-Type': 'audio/wav' }, body: blob });
  } catch { throw new Failure({ code: 'offline' }); }
  const body = await res.json().catch(() => ({}));
  if (!res.ok) throw new Failure(body.error || { code: res.status === 413 ? 'file_too_large' : 'offline' });
  return body;
}

function setRec(state) {
  dc.rec.dataset.state = state;
  dc.rec.setAttribute('aria-pressed', state === 'on' || state === 'starting');
  dc.rec.disabled = whisperMissing && state === 'off';
  if (state === 'finishing') dc.rec.setAttribute('aria-disabled', 'true'); else dc.rec.removeAttribute('aria-disabled');
  if (state !== 'on') dc.time.textContent = '';
}

function micProblem(e, instead = '') { // instead: what the page offers without a microphone, as a sentence
  if (e.name === 'NotAllowedError' || e.name === 'SecurityError') {
    if (document.documentElement.classList.contains('native')) { // the Mac app has no address bar
      return `Voice Studio can’t use the microphone. Allow it in System Settings › Privacy & Security › Microphone, then try again. ${instead}`.trim();
    }
    // An app's built-in browser (one with no address bar) may block the microphone outright, with nothing to allow
    return `Voice Studio isn’t allowed to use the microphone. Click the icon at the left of the address bar, set Microphone to Allow, then try again. If it’s already allowed, check System Settings › Privacy & Security › Microphone for this browser. If this window has no address bar, open ${location.host} in Safari or Chrome. ${instead}`.trim();
  }
  if (e.name === 'NotFoundError' || e.name === 'OverconstrainedError') return 'No microphone found. Connect one, or choose an input in System Settings › Sound, then try again.';
  if (e.name === 'NotReadableError') return 'The microphone is in use by another app or can’t start. Close that app, then try again.';
  return `The microphone didn’t start. ${e.message || ''}`.trim();
}

async function startTake(hold) {
  if (take || dcFinishing || whisperMissing) return;
  const t = take = { hold, lang: dc.lang.value, chunks: [], n: 0, inflight: false };
  banner(dc.banner);
  dc.status.textContent = 'Starting the microphone…';
  dc.interim.textContent = '';
  setRec('starting');
  try {
    // Unplugged mid-take: keep what was recorded, and don't leave Record on over silence.
    await micOpen(t, RATE, { channelCount: 1, echoCancellation: true, noiseSuppression: true },
      () => stopTake(t, 'The microphone stopped. Check that it’s connected, then press Record.'));
  } catch (e) {
    release(t);
    take = null;
    setRec('off');
    dc.status.textContent = '';
    console.error(e);
    banner(dc.banner, micProblem(e), () => { dc.rec.focus(); startTake(false); }); // focus off Retry before it's removed
    return;
  }
  if (t.stopRequested) { stopTake(t); return; } // Space came up while the microphone was starting
  setRec('on');
  dc.status.textContent = hold ? 'Recording. Let go of Space to stop.' : 'Recording. Press Record again to stop.';
  const t0 = Date.now();
  t.clock = setInterval(() => { dc.time.textContent = clock((Date.now() - t0) / 1000); }, 250);
  t.tick = setInterval(() => interim(t), INTERIM_MS);
  t.limit = setTimeout(() => stopTake(t, 'Stopped at the 10-minute limit. Press Record to go on.'), MAX_TAKE_S * 1000);
}

function release(t) {
  for (const timer of [t.clock, t.tick]) clearInterval(timer);
  clearTimeout(t.limit);
  micClose(t);
}

// While recording: the last 30 s, every 2 s, shown dimmed; skipped while the previous one is still out.
async function interim(t) {
  if (t.inflight || t.n < 0.3 * RATE) return;
  t.inflight = true;
  try {
    const r = await sttRequest(wav(t.chunks, t.n, INTERIM_S), t.lang);
    if (take === t) dc.interim.textContent = r.text;
  } catch (e) {
    if (take !== t) return;
    if (e.code === 'model_missing') { stopTake(t); setWhisperMissing(true); }
    else if (e.code === 'busy') dc.interim.textContent = 'Waiting for Voice Studio to finish a file. Your recording is kept.';
  } finally { t.inflight = false; }
}

function stopTake(t, note = '') {
  if (t !== take) return;
  if (!t.node) { t.stopRequested = true; return; } // still starting; startTake stops it once the microphone is up
  release(t);
  take = null;
  dc.interim.textContent = '';
  finishTake(t.n >= 0.3 * RATE ? wav(t.chunks, t.n) : null, t.lang, note);
}

async function finishTake(blob, language, note) {
  if (!blob) {
    setRec('off');
    dc.status.textContent = note || 'Nothing recorded. Hold Space or press Record, then speak.';
    return;
  }
  dcFinishing = true;
  setRec('finishing');
  dc.status.textContent = 'Transcribing…';
  banner(dc.banner);
  try {
    const { text } = await sttRequest(blob, language);
    dc.status.textContent = note || (text ? '' : 'No speech heard in that recording.');
    if (text) addDictation(text);
  } catch (e) {
    dc.status.textContent = note;
    if (e.code === 'model_missing') setWhisperMissing(true);
    else banner(dc.banner, `That recording wasn’t transcribed. ${plain(e)}`, () => { dc.rec.focus(); finishTake(blob, language, ''); });
  } finally {
    dcFinishing = false;
    setRec('off');
  }
}

function addDictation(text) {
  const box = dc.text.value.trimEnd();
  dc.text.value = box ? `${box} ${text}` : text;
  rememberDictation(text);
  announce(`Added: ${text}`);
}

// The history half of a take; the Mac app calls it for dictations made in other apps.
function rememberDictation(text) {
  dictations = loadHistory();
  dictations.unshift({ id: crypto.randomUUID(), text, at: Date.now() });
  dictations.length = Math.min(dictations.length, 200);
  saveHistory();
  renderHistory();
}

dc.rec.addEventListener('click', () => {
  if (dc.rec.getAttribute('aria-disabled') === 'true') return;
  if (take) stopTake(take); else startTake(false);
});

// Hold Space to talk, unless Space has a job where focus is (typing, or pressing another control).
const spaceTalks = () => {
  const el = document.activeElement;
  return current === 'dictate' && !$('dialog[open]') && (el === dc.rec || !el?.closest('input, textarea, select, button, a[href], summary, [contenteditable]'));
};
document.addEventListener('keydown', (e) => {
  if (e.code !== 'Space' || !spaceTalks()) return;
  e.preventDefault();
  if (!e.repeat && !take) startTake(true);
});
document.addEventListener('keyup', (e) => {
  if (e.code !== 'Space' || !take?.hold) return;
  e.preventDefault();
  stopTake(take);
});
window.addEventListener('blur', () => { if (take?.hold) stopTake(take); }); // the keyup would never come

$('#dc-copy').addEventListener('click', () => {
  if (dc.text.value.trim()) copyText(dc.text.value, 'the current text'); else announce('There’s no text to copy yet.');
});

/* Dictate history: localStorage on this Mac, newest first, at most 200. Other open tabs change it too:
   each change starts from what is stored now, and the 'storage' event redraws this tab's list. */
const HISTORY_KEY = 'voicestudio.dictate.history';
function loadHistory() {
  try {
    const list = JSON.parse(localStorage.getItem(HISTORY_KEY));
    return Array.isArray(list) ? list : [];
  } catch { return []; }
}
let dictations = loadHistory();
window.addEventListener('storage', (e) => {
  if (e.key !== HISTORY_KEY && e.key !== null) return; // null: storage was cleared
  const btn = document.activeElement?.closest('#dc-history .btn');
  const again = btn && `#dc-history li[data-id="${CSS.escape(btn.closest('li').dataset.id)}"] .btn:${btn.previousElementSibling ? 'last' : 'first'}-child`;
  dictations = loadHistory();
  renderHistory();
  if (again) ($(again) || $('#h-history')).focus(); // the redraw replaced the focused button
});

window.voiceStudio = Object.freeze({ rememberDictation, beforeQuit });

function saveHistory() {
  try { localStorage.setItem(HISTORY_KEY, JSON.stringify(dictations)); } catch (e) { console.error(e); announce('History couldn’t be saved: the browser’s storage for this page is full.'); }
}

function when(at) {
  const d = new Date(at), today = d.toDateString() === new Date().toDateString();
  return d.toLocaleString([], today ? { timeStyle: 'short' } : { dateStyle: 'medium', timeStyle: 'short' });
}

function renderHistory() {
  $('#dc-history').replaceChildren(...dictations.map((it) => {
    const stamp = when(it.at);
    const copy = h('button', { type: 'button', className: 'btn btn-quiet', textContent: 'Copy', onclick: () => copyText(it.text, 'the dictation') });
    const del = h('button', { type: 'button', className: 'btn btn-quiet btn-danger', textContent: 'Delete', onclick: () => deleteDictation(it.id) });
    copy.setAttribute('aria-label', `Copy, ${stamp}`);
    del.setAttribute('aria-label', `Delete, ${stamp}`);
    const li = h('li', { className: 'history-item' }, h('time', { dateTime: new Date(it.at).toISOString(), textContent: stamp }),
      h('p', { className: 'history-text', textContent: it.text }), h('div', { className: 'history-actions' }, copy, del));
    li.dataset.id = it.id;
    return li;
  }));
  $('#dc-clear').hidden = !dictations.length;
  $('#dc-history-empty').hidden = dictations.length > 0;
}

function deleteDictation(id) {
  dictations = loadHistory();
  const i = dictations.findIndex((it) => it.id === id);
  if (i >= 0) dictations.splice(i, 1); // else another tab deleted it first
  saveHistory();
  renderHistory();
  announce('Deleted from history.');
  // Focus moves to the item that took its place, or to the heading when none is left.
  ($(`#dc-history li:nth-child(${Math.min(i + 1, dictations.length)}) .btn`) || $('#h-history')).focus();
}

$('#dc-clear').addEventListener('click', async () => {
  if (!(await confirmDialog('Clear the dictation history?', `All ${dictations.length} ${dictations.length === 1 ? 'item' : 'items'} are removed from this Mac. This can’t be undone.`, 'Keep history', 'Clear history'))) return;
  dictations = [];
  saveHistory();
  renderHistory();
  $('#h-history').focus();
  announce('History cleared.');
});
renderHistory();

/* Narrate: text → narrate.create, which streams the narration, then each paragraph as it is done → one row each */
const nr = { form: $('#nr-form'), text: $('#nr-text'), count: $('#nr-count'), limit: $('#nr-limit'), voices: $('#nr-voices'),
  lang: $('#nr-lang'), langHint: $('#nr-lang-hint'), expr: $('#nr-expr'), go: $('#nr-go'), estimate: $('#nr-estimate'),
  run: $('#nr-run'), bar: $('#nr-progress'), message: $('#nr-message'), cancel: $('#nr-cancel'), error: $('#nr-error'),
  notice: $('#nr-notice'), result: $('#nr-result'), meta: $('#nr-meta'), paras: $('#nr-paras'), rest: $('#nr-rest'),
  player: $('#nr-player'), exportError: $('#nr-export-error') };
const MAX_TEXT = 20000;
// The engine's own sentences for these codes: the shared ones speak of voices and Transcribe
const nrPlain = (e) => (['not_found', 'busy', 'cancelled'].includes(e.code) ? e.message : plain(e));
let ttsLangs = new Map();   // code -> what tts.languages says about it
let installed = new Map();  // model id -> { name, installed }
let nrVoice = '';           // the voice picked: a library id, or '' for Studio Default
let narration = null;       // the narration on screen, as the engine last described it, plus .exported
let nrJob = null;           // the run in flight (Generate, or Generate the rest): { ctl }
let nrEdit = null;          // index of the paragraph whose text is being edited
const rowState = new Map(); // index -> 'waiting' | 'generating' | 'finishing': what the page expects to change
const rowError = new Map(); // index -> what went wrong last time, in plain words
const drafts = new Map();   // index -> edited text whose regeneration failed: the editor reopens with it
const takes = [];           // index -> times the paragraph changed (a new URL, so the browser never plays an old take)
const NR_KEY = 'voicestudio.narrate.current'; // { id, text } of the narration last started here: a reload shows it again
let nrRestored = false;     // that narration was shown again, or is gone: a later visit never puts it back over newer work

async function nrEnter() {
  try {
    const [langs, list, vs] = await Promise.all([rpc('tts.languages'), rpc('models.list'), rpc('library.list')]);
    installed = new Map(list.map((m) => [m.id, m]));
    if (!ttsLangs.size) {
      nr.lang.append(...langs.map((l) => h('option', { value: l.code, textContent: l.name
        + (l.backend === 'torch' ? ' (slower, higher quality)' : '') + (l.quality === 'limited' ? ' (limited quality)' : '') })));
      nr.lang.value = 'en';
    }
    ttsLangs = new Map(langs.map((l) => [l.code, l]));
    voices = vs;
    renderPicks();
    if (nr.error.dataset.load) nr.error.textContent = nr.error.dataset.load = '';
    if (!narration && !nrJob && !nrRestored) await nrRestore();
  } catch (e) {
    nr.error.textContent = nr.error.dataset.load = `Narrate didn’t load. ${nrPlain(e)}`;
  }
  nrValidate();
}

// The narration a reload or a closed tab left: its text, voice, language, expressiveness and rows, with the paragraph
// its run was still on shown "Finishing…" (that run stops after it: nothing follows it any more).
async function nrRestore() {
  let saved = null;
  try { saved = JSON.parse(localStorage.getItem(NR_KEY)); } catch { /* unreadable: nothing to restore */ }
  if (!saved?.id) { nrRestored = true; return; }
  let n;
  try { n = await rpc('narrate.get', { id: saved.id }); } catch (e) {
    if (e.code === 'not_found') { localStorage.removeItem(NR_KEY); nrRestored = true; } // an engine that didn't answer: next visit
    return;
  }
  if (narration || nrJob || nrRestored) return; // something started, or another visit restored it, while this one loaded
  nrRestored = true;
  if (nr.text.value.trim() && nr.text.value !== saved.text) return; // typed while it loaded: theirs wins
  nr.text.value = typeof saved.text === 'string' ? saved.text : '';
  nrVoice = n.voice_id || '';
  renderPicks();
  if (ttsLangs.has(n.language)) nr.lang.value = n.language;
  nr.expr.value = n.expressiveness;
  $('#nr-expr-out').value = Number(nr.expr.value).toFixed(2);
  narration = { ...n, exported: false };
  takes.length = 0;
  rowState.clear();
  rowError.clear();
  drafts.clear();
  nrEdit = null;
  if (Number.isInteger(n.running)) rowState.set(n.running, 'finishing');
  renderParas();
  if (Number.isInteger(n.running)) nrWatch(n.running);
}

function renderPicks() {
  if (nrVoice && !voices.some((v) => v.id === nrVoice)) nrVoice = '';
  voicePicks(nr.voices, 'nr-voice', nrVoice, (id) => { nrVoice = id; });
  $('#nr-voices-hint').hidden = voices.length > 0;
}
// A radio list of voices (Narrate, Voice Changer): Studio Default first, then the library, each with its clip's play button.
function voicePicks(ul, name, chosen, onPick) {
  const pick = (id, label, meta, url) => {
    const radio = h('input', { type: 'radio', name, value: id, checked: id === chosen, onchange: () => onPick(id) });
    const li = h('li', { className: 'pick' }, h('label', {}, radio, h('span', { className: 'pick-name', textContent: label }),
      h('span', { className: 'pick-meta', textContent: meta })));
    if (url) li.append(playButton(`v:${id}`, url, label));
    return li;
  };
  // shortcut: Studio Default has no preview; the engine serves no URL for its clip yet
  ul.replaceChildren(pick('', 'Studio Default', 'Built in', null), ...voices.map((v) => pick(v.id, v.name,
    [v.languages?.map((c) => LANGS[c] || ttsLangs.get(c)?.name || c).join(', '), SOURCES[v.source] || v.source].filter(Boolean).join(' · '),
    `/api/voices/${encodeURIComponent(v.id)}/audio`)));
}

function about(s) { // estimates: 5 s steps under a minute, whole minutes under 90, then half hours
  return s < 57.5 ? `${Math.max(5, Math.round(s / 5) * 5)} s` : s < 5370 ? `${Math.round(s / 60)} min` : `${Math.round(s / 1800) / 2} h`;
}

function nrValidate() {
  const n = [...nr.text.value].length, l = ttsLangs.get(nr.lang.value); // characters as the engine counts them
  const missing = l ? l.models.filter((id) => !installed.get(id)?.installed) : [];
  nr.count.textContent = `${n.toLocaleString('en')} / ${MAX_TEXT.toLocaleString('en')}`;
  nr.count.classList.toggle('over', n > MAX_TEXT);
  const limit = n > MAX_TEXT ? 'Use a text of 20,000 characters or fewer. Split a longer one into parts.' : '';
  if (!nr.limit.dataset.file && nr.limit.textContent !== limit) nr.limit.textContent = limit; // an alert: set once, not per key
  const names = listOf(missing.map((id) => installed.get(id)?.name || id));
  const anyLanguage = missing.some((id) => id !== 'chatterbox-multilingual');
  const need = !missing.length ? '' : anyLanguage
    ? `Narrate needs ${names} on this Mac. Download ${missing.length > 1 ? 'them' : 'it'} once in Models; after that it works offline.`
    : `${l.name} needs ${names} on this Mac. Download it once in Models, or choose another language.`;
  // The language's own needs go in the select's description too: that's what a screen reader says on choosing it
  nr.langHint.textContent = [!l ? '' : l.backend === 'torch' ? `${l.name} uses the slower, higher-quality engine.`
    : l.quality === 'limited' ? `${l.name} speech is of limited quality: some words may be hard to follow.` : '',
  anyLanguage ? '' : need].filter(Boolean).join(' ');
  nr.langHint.hidden = !nr.langHint.textContent;
  const chars = nr.text.value.trim().length;
  nr.estimate.textContent = chars && l && n <= MAX_TEXT && !missing.length ? `About ${about(chars * l.seconds_per_char)} to generate` : '';
  nr.go.disabled = !chars || n > MAX_TEXT || !l || !!nrJob;
  nr.go.setAttribute('aria-disabled', missing.length > 0); // still reachable, described by the notice: why it can't run
  if (nr.notice.dataset.need === need) return;
  nr.notice.dataset.need = need;
  nr.notice.replaceChildren(...(need ? [h('div', { className: 'notice' }, h('p', { textContent: need }),
    h('a', { className: 'btn', href: '#/models', textContent: 'Open Models' }))] : []));
}
nr.text.addEventListener('input', () => { nr.limit.dataset.file = ''; nrValidate(); });
nr.lang.addEventListener('change', nrValidate);
nr.expr.addEventListener('input', () => { $('#nr-expr-out').value = Number(nr.expr.value).toFixed(2); });

// Markdown → the words to speak: no "#", emphasis marks, link targets, bullets, rules, images or code blocks.
const unmark = (md) => md
  .replace(/^(```|~~~)[^\n]*\n[\s\S]*?^\1[^\n]*$/gm, '')                // fenced code: not prose
  .replace(/!\[[^\]]*\]\([^)]*\)[ \t]*/g, '')                            // images
  .replace(/\[([^\]]+)\]\([^)]*\)/g, '$1')                               // links: their words
  .replace(/^[ \t]*([-*_=])(?:[ \t]*\1){2,}[ \t]*$/gm, '')                // rules and heading underlines
  .replace(/^[ \t]*(?:#{1,6}[ \t]+|>[ \t]?|[-*+][ \t]+)/gm, '')         // heading, quote and bullet marks
  .replace(/(\*\*|__)(?=\S)([^\n]*?\S)\1/g, '$2').replace(/(^|[^\w*])\*(?=\S)([^*\n]*?\S)\*(?![\w*])/g, '$1$2')
  .replace(/(^|\W)_(?=\S)([^_\n]*?\S)_(?!\w)/g, '$1$2').replace(/`([^`\n]+)`/g, '$1')
  .replace(/\n{3,}/g, '\n\n').trim();

$('#nr-import-btn').addEventListener('click', () => $('#nr-import').click());
$('#nr-import').addEventListener('change', async (e) => {
  const f = e.target.files[0];
  e.target.value = '';
  if (!f) return;
  if (f.size > 1e6) { // far past 20,000 characters in any script; don't load it into the page
    nr.limit.textContent = `“${f.name}” is too long for one narration. Use a text of 20,000 characters or fewer.`;
    nr.limit.dataset.file = '1';
    return;
  }
  if (nr.text.value.trim() && !(await confirmDialog('Replace the text?', `The text in the box is replaced by the text of “${f.name}”.`, 'Keep text', 'Replace'))) return;
  const text = (await f.text()).replace(/^\uFEFF/, '');
  nr.text.value = /\.(md|markdown)$/i.test(f.name) ? unmark(text) : text;
  nr.limit.dataset.file = nr.limit.textContent = '';
  nrValidate();
  nr.text.focus();
  announce(`Imported “${f.name}”.`);
});

/* Playing a voice, a paragraph (Narrate) or a stretch of an analysis. One player for the page; each play button knows
   its key and URL. */
let playKey = null;
function playButton(key, url, label) {
  const b = h('button', { type: 'button', className: 'play' });
  Object.assign(b.dataset, { act: 'play', key, url, label });
  paintPlay(b);
  return b;
}
function paintPlay(b) {
  const on = b.dataset.key === playKey && !nr.player.paused;
  b.innerHTML = on ? PAUSE : PLAY;
  b.setAttribute('aria-label', `${on ? 'Pause' : 'Play'} ${b.dataset.label}`);
  b.toggleAttribute('data-playing', on); // the row's look follows it (CSS :has), attached or not
}
function togglePlay(b) {
  const p = nr.player;
  if (b.dataset.key === playKey && p.dataset.url === b.dataset.url && !p.paused) { p.pause(); return; }
  if (p.dataset.url !== b.dataset.url) p.src = p.dataset.url = b.dataset.url;
  playKey = b.dataset.key;
  p.play().catch((e) => { if (e.name !== 'AbortError') announce('That audio couldn’t be played.'); });
}
for (const ev of ['play', 'pause', 'ended', 'emptied']) {
  nr.player.addEventListener(ev, () => document.querySelectorAll('.play').forEach(paintPlay)); // Narrate's and Analyze's
}
$('#nr-voices').addEventListener('click', (e) => { const b = e.target.closest('.play'); if (b) togglePlay(b); });

/* Narrate: the paragraph rows */
function rowStatus(i) {
  const s = rowState.get(i);
  if (s) return s === 'finishing' ? 'generating' : s;
  const p = narration.paragraphs[i].status;
  return p === 'pending' ? 'stopped' : p; // pending with nothing on its way: Cancel stopped the run before it
}

function actionButton(act, text, label, className = 'btn btn-quiet') {
  const b = h('button', { type: 'button', className, textContent: text });
  b.dataset.act = act;
  if (label) b.setAttribute('aria-label', label);
  return b;
}

function fillRow(li, i) {
  const p = narration.paragraphs[i], s = rowStatus(i), n = i + 1;
  let state, action = null;
  if (s === 'done') {
    state = [playButton(`p:${i}`, `/api/narrations/${narration.id}/p/${i}.wav?take=${takes[i] || 0}`, `paragraph ${n}`),
      h('span', { textContent: `${Number(p.duration_s).toFixed(1)} s` })];
    action = actionButton('regenerate', 'Regenerate…', `Regenerate paragraph ${n}`);
  } else if (s === 'generating') state = [h('span', { className: 'spinner' }), rowState.get(i) === 'finishing' ? 'Finishing…' : 'Generating…'];
  else if (s === 'waiting') state = [h('span', { className: 'dot' }), 'Waiting'];
  else if (s === 'error') { state = [h('span', { className: 'dot' }), 'Failed']; action = actionButton('retry', 'Retry', `Retry paragraph ${n}`); }
  else { state = [h('span', { className: 'dot' }), 'Not generated']; action = actionButton('generate', 'Generate', `Generate paragraph ${n}`); }
  let body;
  if (nrEdit === i) {
    const ta = h('textarea', { id: `nr-edit-${i}`, rows: 3, value: drafts.get(i) ?? p.text });
    const err = h('p', { className: 'form-error', id: `nr-edit-error-${i}` });
    err.setAttribute('role', 'alert');
    ta.setAttribute('aria-describedby', err.id);
    body = h('div', { className: 'para-edit' }, h('label', { className: 'visually-hidden', htmlFor: ta.id, textContent: `Text of paragraph ${n}` }), ta, err,
      h('div', { className: 'para-edit-actions' }, actionButton('save', 'Regenerate', null, 'btn'), actionButton('cancel-edit', 'Cancel')));
    action = null;
  } else body = h('div', {}, h('p', { className: 'para-text', textContent: p.text }));
  if (rowError.has(i)) body.append(h('p', { className: 'para-error', textContent: rowError.get(i) }));
  li.dataset.status = s;
  li.replaceChildren(h('div', { className: 'para-status' }, ...state), body, h('div', { className: 'para-actions' }, ...(action ? [action] : [])));
}

function setRow(i) {
  const li = nr.paras.children[i];
  if (!li) return;
  const act = li.contains(document.activeElement) ? document.activeElement.dataset.act : null;
  fillRow(li, i);
  if (act) ($(`[data-act="${act}"]`, li) || li).focus(); // the redraw replaced the focused control
  nrSummary();
}

function renderParas() {
  if (nr.paras.dataset.id === narration.id && nr.paras.children.length === narration.paragraphs.length) {
    // The same narration again (a run ended): rows keep focus, and an open editor its text, caret and focus.
    narration.paragraphs.forEach((_, i) => { if (!(nrEdit === i && $(`#nr-edit-${i}`))) setRow(i); });
  } else {
    nr.paras.dataset.id = narration.id;
    nr.paras.replaceChildren(...narration.paragraphs.map((_, i) => {
      const li = h('li', { tabIndex: -1 });
      li.dataset.index = i;
      fillRow(li, i);
      return li;
    }));
  }
  nr.result.hidden = false;
  nrSummary();
}

// When a run ends, `el` takes focus only from the run row's Cancel (now hidden) or from nowhere: never from a
// paragraph being edited or played, or the text box.
function nrFocus(el) {
  const at = document.activeElement;
  if (!at || at === document.body || nr.run.contains(at)) el.focus();
}

// The heading's line, the export buttons and "Generate the rest", from the rows as they are now.
function nrSummary() {
  const ps = narration.paragraphs, done = ps.filter((p, i) => p.status === 'done' && !rowState.has(i));
  const voice = narration.voice_id ? voices.find((v) => v.id === narration.voice_id)?.name || 'A voice no longer in the library' : 'Studio Default';
  const length = done.reduce((t, p) => t + p.duration_s, 0) + 0.4 * Math.max(0, done.length - 1);
  nr.meta.textContent = [voice, ttsLangs.get(narration.language)?.name, `${ps.length} ${ps.length === 1 ? 'paragraph' : 'paragraphs'}`,
    done.length === ps.length ? clock(length) : `${done.length} ready`].filter(Boolean).join(' · ');
  const ready = done.length === ps.length && !nrJob;
  for (const b of document.querySelectorAll('[data-export]')) b.disabled = !ready;
  nr.rest.hidden = !!nrJob || done.length === ps.length || rowState.size > 0;
  nr.rest.textContent = `Generate the rest (${ps.length - done.length})`;
}

function nrBusy(job) {
  nrJob = job;
  nr.run.hidden = !job;
  nr.go.hidden = nr.estimate.hidden = !!job;
  nrValidate();
  if (narration) nrSummary();
}

function nrProgress(label, f) {
  nr.bar.setAttribute('aria-label', label);
  if (nr.message.textContent !== label) nr.message.textContent = label; // a live region: once per paragraph
  setProgress(nr.bar, f);
}

nr.form.addEventListener('submit', async (e) => {
  e.preventDefault();
  if (nr.go.disabled || nr.go.getAttribute('aria-disabled') === 'true' || nrJob) return;
  if (narration && !narration.exported && narration.paragraphs.some((p) => p.status === 'done')
    && !(await confirmDialog('Replace the current narration?', 'It hasn’t been exported. Generating again replaces it on this page.', 'Keep narration', 'Replace'))) return;
  nrCreate();
});

async function nrCreate() {
  const job = { ctl: new AbortController() };
  const params = { text: nr.text.value, voice_id: nrVoice || null, language: nr.lang.value, expressiveness: Number(nr.expr.value) };
  nr.error.textContent = nr.exportError.textContent = '';
  nrBusy(job);
  nrProgress('Starting', 0);
  nr.cancel.focus();
  announce('Generating the narration…');
  try {
    const result = await rpc('narrate.create', params, (f, m) => {
      if (m.startsWith('Waiting')) { // paragraph f × n waits for the model; its "paragraph i/n" comes again once it goes on
        nrProgress(m, f);
        if (narration) { const i = Math.round(f * narration.paragraphs.length); rowState.set(i, 'waiting'); setRow(i); }
        return;
      }
      const [, i, n] = /(\d+)\/(\d+)/.exec(m) || [];
      if (!i || !narration) return;
      nrProgress(`Paragraph ${i} of ${n}`, f);
      rowState.set(i - 1, 'generating');
      setRow(i - 1);
    }, { signal: job.ctl.signal, onEvent: (msg) => {
      if (msg.event === 'narration') {
        nr.player.pause();
        job.started = true;
        narration = { ...msg.narration, exported: false };
        try { localStorage.setItem(NR_KEY, JSON.stringify({ id: narration.id, text: params.text })); } catch (e) { console.error(e); }
        takes.length = 0;
        rowState.clear();
        rowError.clear();
        drafts.clear();
        nrEdit = null;
        narration.paragraphs.forEach((_, i) => rowState.set(i, 'waiting'));
        renderParas();
      } else if (msg.event === 'paragraph' && narration) {
        Object.assign(narration.paragraphs[msg.index], { status: 'done', duration_s: msg.duration_s });
        rowState.delete(msg.index);
        setRow(msg.index);
      }
    } });
    narration = { ...result, exported: false };
    rowState.clear();
    nrBusy(null);
    renderParas();
    nrFocus($('#h-nr-result'));
    announce(`Narration ready: ${nr.meta.textContent}.`);
  } catch (e) {
    nrBusy(null);
    if (job.ctl.signal.aborted) nrStopped();
    else nrFailed(e, job.started);
  }
}

// The run ended early on an error: say why, and show what the engine kept of the narration on screen if it is this
// run's (`sync`); `index` is the paragraph that failed, when known.
async function nrFailed(e, sync, index) {
  console.error(e);
  announce('');
  if (e.code === 'model_missing' || e.code === 'not_found') await nrEnter(); // the notice, or the voice gone from the list
  nr.error.textContent = nrPlain(e);
  if (sync && narration) {
    const n = await rpc('narrate.get', { id: narration.id }).catch(() => null);
    if (n && narration?.id === n.id) narration.paragraphs = n.paragraphs;
    rowState.clear();
    const failed = index ?? narration.paragraphs.findIndex((p) => p.status === 'error');
    if (failed >= 0) rowError.set(failed, nrPlain(e));
    renderParas();
  }
  nrFocus(nr.notice.querySelector('a') || nr.go);
}

// Cancel closed the request. The engine still finishes the paragraph it is on (a take is never cut short):
// that row shows "Finishing…" until it lands; the ones after it were never started.
function nrStopped() {
  const i = narration ? narration.paragraphs.findIndex((_, k) => rowState.get(k) === 'generating') : -1;
  for (const [k, s] of rowState) if (s === 'waiting') rowState.delete(k);
  if (i >= 0) rowState.set(i, 'finishing');
  if (narration) renderParas();
  nrFocus(nr.result.hidden ? nr.go : $('#h-nr-result'));
  announce('Stopped. The paragraph in progress still finishes.');
  if (i >= 0) nrWatch(i);
}

// Paragraph i is "Finishing…" in a run this page no longer follows (Cancel, or a reload): poll until it lands and the
// run is over, so "Generate the rest" never asks for a paragraph that run still holds (the engine would say busy).
async function nrWatch(i) {
  const id = narration.id, before = narration.paragraphs[i].status, l = ttsLangs.get(narration.language);
  const until = Date.now() + 1000 * (30 + 2 * (l?.seconds_per_char || 0.5) * narration.paragraphs[i].text.length);
  while (Date.now() < until && narration?.id === id) {
    await new Promise((r) => setTimeout(r, 2000));
    const n = await rpc('narrate.get', { id }).catch(() => null);
    if (!n || narration?.id !== id) continue;
    if (n.paragraphs[i].status !== before) {
      if (narration.paragraphs[i].status === before) takes[i] = (takes[i] || 0) + 1; // the first answer with the new take
      narration.paragraphs = n.paragraphs;
    }
    if (n.running == null) break; // the run is over: a paragraph cancelled while it waited for the model never lands
  }
  if (narration?.id !== id) return;
  rowState.delete(i);
  renderParas();
}

nr.cancel.addEventListener('click', () => nrJob?.ctl.abort());

// A paragraph's row says "Waiting" while its take waits for another narration or Analyze & Clone.
const nrWaiting = (i) => (f, m) => { rowState.set(i, m.startsWith('Waiting') ? 'waiting' : 'generating'); setRow(i); };

async function nrRegenerate(i, text) {
  const id = narration.id;
  rowState.set(i, 'generating');
  rowError.delete(i);
  setRow(i);
  try {
    const n = await rpc('narrate.regenerate', text === undefined ? { id, index: i } : { id, index: i, text }, nrWaiting(i));
    if (narration?.id !== id) return;
    narration.paragraphs = n.paragraphs;
    narration.exported = false;
    takes[i] = (takes[i] || 0) + 1;
    drafts.delete(i);
    announce(`Paragraph ${i + 1} is ready.`);
  } catch (e) {
    if (narration?.id !== id) return;
    console.error(e);
    if (text !== undefined) drafts.set(i, text);
    rowError.set(i, (e.code === 'busy' ? 'Voice Studio is still generating this narration. Try again in a moment.' : nrPlain(e))
      + (drafts.has(i) ? ' Your edited text is kept for the next try.' : ''));
    announce(`Paragraph ${i + 1} wasn’t generated.`);
    if (e.code === 'not_found') nrEnter();
  } finally {
    if (narration?.id === id) { rowState.delete(i); setRow(i); }
  }
}

nr.paras.addEventListener('click', (e) => {
  const b = e.target.closest('[data-act]');
  if (!b) return;
  const i = Number(b.closest('li').dataset.index);
  const act = b.dataset.act;
  if (act === 'play') togglePlay(b);
  else if (act === 'retry' || act === 'generate') nrRegenerate(i, drafts.get(i));
  else if (act === 'regenerate') {
    if (nrEdit !== null && nrEdit !== i) { const was = nrEdit; nrEdit = null; setRow(was); }
    nrEdit = i;
    setRow(i);
    $(`#nr-edit-${i}`).focus();
  } else if (act === 'cancel-edit') closeEdit(i);
  else if (act === 'save') {
    const text = $(`#nr-edit-${i}`).value.trim();
    if (!text) {
      $(`#nr-edit-error-${i}`).textContent = 'Type the paragraph’s new text, or press Cancel to keep it as it is.';
      $(`#nr-edit-${i}`).focus();
      return;
    }
    nrEdit = null;
    nrRegenerate(i, text);
  }
});
nr.paras.addEventListener('keydown', (e) => {
  if (e.key === 'Escape' && e.target.matches('.para-edit textarea')) { e.preventDefault(); closeEdit(nrEdit); }
});
function closeEdit(i) {
  nrEdit = null;
  if (drafts.delete(i)) rowError.delete(i); // Cancel after a failed try: keep the paragraph as it is
  setRow(i);
  $(`[data-act="regenerate"]`, nr.paras.children[i])?.focus();
}

// The paragraphs a stopped or failed run left behind, one after another, with the same progress row and Cancel.
nr.rest.addEventListener('click', async () => {
  const id = narration.id, todo = narration.paragraphs.map((_, i) => i).filter((i) => narration.paragraphs[i].status !== 'done');
  const job = { ctl: new AbortController() };
  todo.forEach((i) => { rowState.set(i, 'waiting'); rowError.delete(i); });
  nr.error.textContent = '';
  nrBusy(job);
  renderParas();
  nr.cancel.focus();
  for (const [k, i] of todo.entries()) {
    nrProgress(`Paragraph ${i + 1} (${k + 1} of ${todo.length})`, k / todo.length);
    rowState.set(i, 'generating');
    setRow(i);
    try {
      const n = await rpc('narrate.regenerate', drafts.has(i) ? { id, index: i, text: drafts.get(i) } : { id, index: i }, nrWaiting(i), { signal: job.ctl.signal });
      if (narration?.id !== id) return;
      narration.paragraphs = n.paragraphs;
      takes[i] = (takes[i] || 0) + 1;
      drafts.delete(i);
      rowState.delete(i);
      setRow(i);
    } catch (e) {
      nrBusy(null);
      if (narration?.id !== id) return;
      if (job.ctl.signal.aborted) { nrStopped(); return; }
      for (const j of todo) rowState.delete(j);
      nrFailed(e, true, i);
      return;
    }
  }
  nrBusy(null);
  narration.exported = false;
  nrFocus($('#h-nr-result'));
  announce(`Narration ready: ${nr.meta.textContent}.`);
});

function fileName(disposition) { // Content-Disposition: the UTF-8 name, else the plain one
  const utf8 = /filename\*=UTF-8''([^;]+)/i.exec(disposition || '');
  return utf8 ? decodeURIComponent(utf8[1]) : /filename="([^"]+)"/i.exec(disposition || '')?.[1];
}
for (const b of document.querySelectorAll('[data-export]')) {
  b.addEventListener('click', async () => {
    if (b.getAttribute('aria-disabled') === 'true' || !narration) return;
    const fmt = b.dataset.export, id = narration.id;
    b.setAttribute('aria-disabled', 'true');
    nr.exportError.textContent = '';
    announce(`Exporting ${fmt.toUpperCase()}…`);
    try {
      const res = await fetch(`/api/narrations/${id}/export?format=${fmt}`).catch(() => { throw new Failure({ code: 'offline' }); });
      if (!res.ok) throw new Failure((await res.json().catch(() => ({}))).error || { code: 'offline' });
      const name = fileName(res.headers.get('content-disposition')) || `narration.${fmt}`;
      const url = URL.createObjectURL(await res.blob());
      h('a', { href: url, download: name }).click();
      setTimeout(() => URL.revokeObjectURL(url), 60000);
      if (narration?.id === id) narration.exported = true;
      announce(`Exported ${name}.`);
    } catch (e) {
      console.error(e);
      announce('');
      nr.exportError.textContent = `That export didn’t work. ${nrPlain(e)}`;
    } finally { b.removeAttribute('aria-disabled'); }
  });
}

/* Clone (record): a name → the consent sentence read aloud and heard by Whisper → a 10–30 s sample → the library */
const cl = { steps: $('#cl-steps'), form1: $('#cl-1'), name: $('#cl-name'), error1: $('#cl-error1'), next1: $('#cl-next1'),
  phrase: $('#cl-phrase'), rec2: $('#cl-rec2'), time2: $('#cl-time2'), status2: $('#cl-status2'), heard: $('#cl-heard'),
  next2: $('#cl-next2'), passage: $('#cl-passage'), rec3: $('#cl-rec3'), time3: $('#cl-time3'), meter: $('#cl-meter'),
  status3: $('#cl-status3'), take: $('#cl-take'), error3: $('#cl-error3'), save: $('#cl-save'), banner: $('#cl-banner') };
const SAMPLE_MIN = 10, SAMPLE_MAX = 30, SAMPLE_RATE = 24000; // what the library keeps: 10–30 s, at the model's 24 kHz
const PASSAGES = {
  en: 'The morning light came in through the kitchen window as the kettle began to whistle. Outside, a few clouds drifted slowly over the hills, and at the end of the road a dog was barking at the postman. It was one of those calm, unhurried days that make you want to call an old friend, read a good book, or simply sit and listen.',
  es: 'La luz de la mañana entraba por la ventana de la cocina mientras la tetera empezaba a silbar. Afuera, unas nubes pasaban despacio sobre las colinas, y al final de la calle un perro le ladraba al cartero. Era uno de esos días tranquilos, sin prisa, en los que dan ganas de llamar a un viejo amigo, leer un buen libro o simplemente sentarse a escuchar.',
  fr: 'La lumière du matin entrait par la fenêtre de la cuisine pendant que la bouilloire commençait à siffler. Dehors, quelques nuages passaient lentement au-dessus des collines, et au bout de la rue, un chien aboyait après le facteur. C’était une de ces journées calmes, sans hâte, où l’on a envie d’appeler un vieil ami, de lire un bon livre ou simplement de s’asseoir pour écouter.',
  de: 'Das Morgenlicht fiel durch das Küchenfenster, während der Wasserkessel zu pfeifen begann. Draußen zogen ein paar Wolken langsam über die Hügel, und weiter unten an der Straße bellte ein Hund den Briefträger an. Es war einer dieser ruhigen Tage ohne Eile, an denen man einen alten Freund anrufen, ein gutes Buch lesen oder einfach dasitzen und zuhören möchte.',
  pt: 'A luz da manhã entrava pela janela da cozinha enquanto a chaleira começava a apitar. Lá fora, algumas nuvens passavam devagar sobre as colinas, e no fim da rua um cão latia para o carteiro. Era um daqueles dias calmos, sem pressa, em que dá vontade de ligar para um velho amigo, ler um bom livro ou simplesmente sentar e escutar.',
  it: 'La luce del mattino entrava dalla finestra della cucina mentre il bollitore cominciava a fischiare. Fuori, qualche nuvola passava lenta sopra le colline, e in fondo alla strada un cane abbaiava al postino. Era una di quelle giornate tranquille, senza fretta, in cui viene voglia di chiamare un vecchio amico, leggere un buon libro o semplicemente sedersi ad ascoltare.',
  zh: '早晨的阳光从厨房的窗户照进来，水壶开始轻轻地响。外面，几朵白云慢慢飘过山坡，远处一只狗正对着邮递员叫。这是那种安静、不慌不忙的日子，让人想给老朋友打个电话，读一本好书，或者只是坐下来，静静地听。',
  ja: '朝の光が台所の窓から差し込み、やかんが静かに鳴り始めました。外では、いくつかの雲がゆっくりと丘の上を流れ、遠くで犬が郵便屋さんに向かって吠えていました。古い友達に電話をしたり、好きな本を読んだり、ただ座って耳をすましたくなるような、静かでのんびりした一日でした。',
  sw: 'Mwanga wa asubuhi uliingia kupitia dirisha la jikoni wakati birika lilipoanza kupiga filimbi. Nje, mawingu machache yalipita polepole juu ya milima, na mwisho wa barabara mbwa alikuwa akimbwekea mpeleka barua. Ilikuwa mojawapo ya siku zile tulivu, bila haraka, ambazo unatamani kumpigia simu rafiki wa zamani, kusoma kitabu kizuri, au kukaa tu na kusikiliza.',
  ar: 'دخل ضوء الصباح من نافذة المطبخ بينما بدأ الإبريق يصفر. في الخارج، كانت بعض الغيوم تمر ببطء فوق التلال، وفي آخر الشارع كان كلب ينبح على ساعي البريد. كان واحدًا من تلك الأيام الهادئة التي لا عجلة فيها، والتي تدعوك إلى الاتصال بصديق قديم، أو قراءة كتاب جيد، أو مجرد الجلوس والإصغاء.',
  hi: 'सुबह की रोशनी रसोई की खिड़की से अंदर आ रही थी, और केतली सीटी बजाने लगी थी। बाहर कुछ बादल धीरे-धीरे पहाड़ियों के ऊपर से गुज़र रहे थे, और सड़क के उस पार एक कुत्ता डाकिए पर भौंक रहा था। यह उन शांत, बेफ़िक्र दिनों में से एक था, जब मन करता है कि किसी पुराने दोस्त को फ़ोन करें, कोई अच्छी किताब पढ़ें, या बस बैठकर सुनते रहें।',
};
let clone = {};  // what this voice has so far: name, langs, token, consentId, sample (a WAV Blob), sampleUrl
let clRec = null; // the take being recorded

$('#cl-langs').append(...Object.entries(LANGS).map(([code, label]) =>
  h('label', { className: 'chip' }, h('input', { type: 'checkbox', name: 'cl-lang', value: code }), label)));

function clValidate() {
  cl.next1.disabled = whisperMissing;
  cl.rec2.disabled = whisperMissing || !!clone.consentId;
}

// A banner speaks for the step it came from: gone when that step is left, and its Retry never acts from another.
function clBanner(btn, text, retry) {
  const shown = () => !btn.closest('.step').hidden;
  if (shown()) banner(cl.banner, text, () => { if (shown()) retry(); });
}

// A row of steps (Clone's, Analyze's stages): the ones before `at` done, `at` current (-1: none yet).
function markSteps(ol, at) {
  [...ol.children].forEach((li, k) => {
    if (k === at) li.setAttribute('aria-current', 'step'); else li.removeAttribute('aria-current');
    li.classList.toggle('done', k < at);
    $('.step-mark', li).innerHTML = k < at ? CHECK : '';
  });
}

function clStep(n, focus = true) {
  banner(cl.banner);
  for (const k of [1, 2, 3]) $(`#cl-${k}`).hidden = k !== n;
  markSteps(cl.steps, n - 1);
  if (focus) $(`#h-cl-${n}`).focus();
}

async function newPhrase() {
  const { phrase, token } = await rpc('clone.consent_phrase', { name: clone.name });
  clone.token = token;
  cl.phrase.textContent = phrase;
}

function clConsentReset() {
  clone.consentId = null;
  cl.status2.textContent = cl.heard.textContent = '';
  cl.status2.classList.remove('ok');
  cl.next2.hidden = true;
  clValidate();
}

cl.form1.addEventListener('submit', async (e) => {
  e.preventDefault();
  if (cl.next1.disabled || cl.next1.getAttribute('aria-disabled') === 'true') return;
  const name = cl.name.value.trim();
  cl.error1.textContent = '';
  if (!name) { cl.error1.textContent = PLAIN.empty_name; cl.name.focus(); return; }
  clone.name = name;
  clone.langs = [...cl.form1.querySelectorAll('[name="cl-lang"]:checked')].map((c) => c.value);
  cl.next1.setAttribute('aria-disabled', 'true');
  try {
    await newPhrase();
  } catch (err) {
    cl.error1.textContent = plain(err);
    return;
  } finally { cl.next1.removeAttribute('aria-disabled'); }
  clConsentReset();
  clStep(2);
});

$('#cl-back2').addEventListener('click', () => { if (clRec) clStop(clRec); clStep(1); });
cl.next2.addEventListener('click', () => {
  const code = clone.langs.find((c) => PASSAGES[c]) || 'en';
  cl.passage.textContent = PASSAGES[code];
  cl.passage.lang = code;
  clStep(3);
});
$('#cl-restart').addEventListener('click', () => {
  if (clRec) { clRec.discard = true; clStop(clRec); }
  clReset();
  clStep(1);
});
function clReset() {
  clDropSample();
  clone = {};
  clConsentReset();
  cl.form1.reset();
  cl.error1.textContent = cl.status3.textContent = '';
  banner(cl.banner);
}

function clRecState(btn, state) {
  btn.dataset.state = state;
  btn.setAttribute('aria-pressed', state === 'on' || state === 'starting');
  if (state === 'finishing') btn.setAttribute('aria-disabled', 'true'); else btn.removeAttribute('aria-disabled');
}

for (const btn of [cl.rec2, cl.rec3]) {
  btn.addEventListener('click', () => {
    if (btn.getAttribute('aria-disabled') === 'true') return;
    if (clRec) clStop(clRec); else clStart(btn === cl.rec2 ? 'consent' : 'sample');
  });
}

async function clStart(kind) {
  const consent = kind === 'consent', btn = consent ? cl.rec2 : cl.rec3, status = consent ? cl.status2 : cl.status3;
  const r = clRec = { kind, btn, status, time: consent ? cl.time2 : cl.time3, rate: consent ? RATE : SAMPLE_RATE, chunks: [], n: 0 };
  banner(cl.banner);
  if (consent) { cl.heard.textContent = ''; cl.status2.classList.remove('ok'); } else clDropSample();
  status.textContent = 'Starting the microphone…';
  clRecState(btn, 'starting');
  try {
    // Consent is for Whisper, so it is cleaned up like Dictate's; the sample is the voice itself, kept unprocessed.
    await micOpen(r, r.rate, consent ? { channelCount: 1, echoCancellation: true, noiseSuppression: true }
      : { channelCount: 1, echoCancellation: false, noiseSuppression: false },
    () => clStop(r, 'The microphone stopped. Check that it’s connected, then press Record.'));
  } catch (e) {
    micClose(r);
    clRec = null;
    clRecState(btn, 'off');
    status.textContent = '';
    console.error(e);
    clBanner(btn, micProblem(e), () => { btn.focus(); clStart(kind); }); // focus off Retry before it's removed
    return;
  }
  if (r.stopRequested) { clStop(r); return; }
  clRecState(btn, 'on');
  status.textContent = consent ? 'Recording. Read the sentence, then press Record again.' : `Recording. Keep going: at least ${SAMPLE_MIN} s.`;
  let peak = 0, level = 0;
  r.onChunk = (c) => {
    for (const v of c) peak = Math.max(peak, v < 0 ? -v : v);
    if (r.n >= SAMPLE_MAX * r.rate) clStop(r, 'limit');
  };
  r.clock = setInterval(() => {
    r.time.textContent = clock(r.n / r.rate);
    if (consent) return;
    level = meterLevel(level, peak);
    peak = 0;
    cl.meter.style.setProperty('--level', level.toFixed(3));
    if (r.n >= SAMPLE_MIN * r.rate && !r.enough) {
      r.enough = true;
      status.textContent = `Good. Stop when you’re ready, or keep going up to ${SAMPLE_MAX} s.`;
    }
  }, 100);
}

// Level: the loudest sample of the last 0.1 s on a 54 dB scale, falling back slowly like a real meter
const meterLevel = (level, peak) => Math.max(level * 0.8, Math.max(0, 1 + Math.log10(Math.max(peak, 1) / 32768) * 20 / 54));

function clStop(r, why = '') {
  if (r !== clRec) return;
  if (!r.node) { r.stopRequested = true; return; } // still starting; clStart stops it once the microphone is up
  clearInterval(r.clock);
  micClose(r);
  clRec = null;
  r.time.textContent = '';
  cl.meter.style.setProperty('--level', 0);
  const length = Math.min(r.n / r.rate, SAMPLE_MAX), blob = wav(r.chunks, r.n, SAMPLE_MAX, r.rate);
  if (r.discard) { clRecState(r.btn, 'off'); return; }
  if (r.kind === 'consent') sendConsent(blob, length, why);
  else { clRecState(r.btn, 'off'); keepSample(blob, length, why); }
}

// Whisper hears the recording; the engine says whether it is the sentence. Every miss gets a new sentence.
async function sendConsent(blob, length, note) {
  if (length < 0.5) {
    clRecState(cl.rec2, 'off');
    cl.status2.textContent = note || 'Nothing was recorded. Press Record, read the sentence aloud, then press Record again.';
    return;
  }
  clRecState(cl.rec2, 'finishing');
  cl.status2.textContent = 'Checking the recording…';
  let res = null, body = {};
  try {
    res = await fetch(`/api/clone/consent?token=${encodeURIComponent(clone.token)}`, { method: 'POST', headers: { 'Content-Type': 'audio/wav' }, body: blob });
    body = await res.json().catch(() => ({}));
  } catch { /* offline: below */ }
  clRecState(cl.rec2, 'off');
  cl.status2.textContent = '';
  if (!res?.ok) {
    const code = body.error?.code || (res?.status === 413 ? 'file_too_large' : 'offline');
    if (code === 'bad_token' || code === 'expired') {
      try {
        await newPhrase();
        cl.status2.textContent = code === 'expired' ? 'That sentence expired after 10 minutes. Read this new one.' : 'That sentence is no longer valid. Read this new one.';
      } catch (e) { clBanner(cl.rec2, `Voice Studio didn’t give a new sentence. ${plain(e)}`, () => { cl.rec2.focus(); newPhrase().then(() => banner(cl.banner)).catch(() => {}); }); }
    } else if (code === 'model_missing') setWhisperMissing(true);
    else {
      clBanner(cl.rec2, `That recording wasn’t checked. ${code === 'busy' ? 'Voice Studio is busy with a file; send it again when that’s done.' : plain(new Failure(body.error || { code }))}`,
        () => { cl.rec2.focus(); banner(cl.banner); sendConsent(blob, length, note); });
    }
    return;
  }
  cl.heard.textContent = body.heard ? `Heard: “${body.heard}”` : 'Voice Studio didn’t hear any speech.';
  if (body.ok) {
    clone.consentId = body.consent_id;
    cl.status2.innerHTML = `${CHECK}Consent recorded.`;
    cl.status2.classList.add('ok');
    cl.next2.hidden = false;
    clValidate();
    cl.next2.focus();
    return;
  }
  try {
    await newPhrase();
    cl.status2.textContent = 'That didn’t match the sentence. Read the new one above, then press Record.';
  } catch (e) {
    clBanner(cl.rec2, `That didn’t match the sentence, and Voice Studio didn’t give a new one. ${plain(e)}`, () => { cl.rec2.focus(); newPhrase().then(() => banner(cl.banner)).catch(() => {}); });
  }
}

function clDropSample() {
  if (clone.sampleUrl) URL.revokeObjectURL(clone.sampleUrl);
  clone.sample = clone.sampleUrl = null;
  cl.take.removeAttribute('src');
  cl.take.hidden = cl.save.hidden = true;
  cl.error3.textContent = '';
}

function keepSample(blob, length, why) {
  const note = why && why !== 'limit' ? `${why} ` : '';
  if (length < SAMPLE_MIN) {
    cl.status3.textContent = `${note}That take is ${length.toFixed(1)} s. Record at least ${SAMPLE_MIN} s.`;
    return;
  }
  clone.sample = blob;
  cl.take.src = clone.sampleUrl = URL.createObjectURL(blob);
  cl.take.hidden = cl.save.hidden = false;
  cl.status3.textContent = `${note}${why === 'limit' ? `Stopped at ${SAMPLE_MAX} s.` : `Recorded ${length.toFixed(1)} s.`} Listen to it, then save the voice, or press Record to try again.`;
}

cl.save.addEventListener('click', async () => {
  if (cl.save.getAttribute('aria-disabled') === 'true' || !clone.sample) return;
  const form = new FormData();
  form.append('file', clone.sample, 'sample.wav');
  form.append('name', clone.name);
  form.append('languages', clone.langs.join(','));
  form.append('consent_id', clone.consentId || '');
  cl.save.setAttribute('aria-disabled', 'true');
  cl.save.textContent = 'Saving…';
  cl.error3.textContent = '';
  try {
    const res = await fetch('/api/clone/voice', { method: 'POST', body: form }).catch(() => { throw new Failure({ code: 'offline' }); });
    const body = await res.json().catch(() => ({}));
    if (!res.ok) throw new Failure(body.error || { code: res.status === 413 ? 'file_too_large' : 'offline' });
    announce(`Saved “${body.name}” to the library.`);
    clReset();
    clStep(1, false);
    focusVoice = body.id;
    location.hash = '#/library';
  } catch (e) {
    console.error(e);
    if (e.code !== 'consent_required') { cl.error3.textContent = plain(e); return; }
    // The consent was used, or is over 10 minutes old: read a sentence again, keeping the sample.
    clConsentReset();
    clStep(2);
    try {
      await newPhrase();
      cl.status2.textContent = 'Consent lasts 10 minutes and one voice. Read this sentence again; your sample is kept.';
    } catch (err) { cl.status2.textContent = plain(err); }
  } finally {
    cl.save.removeAttribute('aria-disabled');
    cl.save.textContent = 'Save voice';
  }
});

/* Analyze & Clone: a file → POST /api/analyze → a background job, polled with analyze.get (so a reload picks it up:
   its id is in the URL) → speaker cards and the transcript → the chosen speaker's segments → the library */
const an = { notice: $('#an-notice'), form: $('#an-form'), file: $('#an-file'), go: $('#an-go'), upload: $('#an-upload'),
  uploadBar: $('#an-upload-bar'), uploadMessage: $('#an-upload-message'), uploadCancel: $('#an-upload-cancel'),
  error: $('#an-error'), recent: $('#an-recent'), list: $('#an-list'), job: $('#an-job'), stages: $('#an-stages'),
  message: $('#an-message'), bar: $('#an-progress'), cancel: $('#an-cancel'), result: $('#an-result'), new: $('#an-new'),
  speakers: $('#an-speakers'), chosen: $('#an-chosen'), pickStatus: $('#an-pick-status'), units: $('#an-units'),
  total: $('#an-total'), warnings: $('#an-warnings'), more: $('#an-more'), add: $('#an-add'), saveForm: $('#an-save-form'),
  name: $('#an-name'), langs: $('#an-langs'), consent: $('#an-consent'), save: $('#an-save'), saveError: $('#an-save-error') };
const MAX_ANALYZE = 4 * 1024 ** 3;
const STAGES = { decode: 'Reading the file', separate: 'Separating the voices', speakers: 'Finding the speakers',
  transcribe: 'Transcribing', score: 'Scoring each speaker’s speech' };
const AN_PLAIN = {
  file_too_large: 'That file is over 4 GB. Trim it, or export just the audio, and try again.',
  too_long: 'That file is longer than 60 minutes. Trim it, or split it and analyze each part.',
  interrupted: 'Voice Studio was closed while this ran. Analyze the file again.',
  not_found: 'That analysis is no longer on this Mac. Analyses are moved to the Trash after 7 days.',
  internal: 'Something went wrong while analyzing that file. Try again, or try another file.',
  pick_changed: 'These segments were changed in another window, so they’ve been joined again here. Listen, then save.',
};
const anPlain = (e) => AN_PLAIN[e.code] || plain(e);
let anId = null;         // the analysis on screen (its id is in the URL too)
let anData = null;       // what analyze.get last said about it
let anTimer = null;      // the next poll
let anUpload = null;     // the upload in flight (XMLHttpRequest)
let anCancelling = null; // id of the analysis whose Cancel was pressed
let anMissing = [];      // names of the models Analyze needs that aren't on this Mac
let anPick = null;       // the chosen speaker’s segments: { speaker, units: [[start, end]…], ready, warnings, status, seq, take, waiting }
let anQueue = Promise.resolve(); // analyze.pick calls, one at a time: each rewrites the same pick.wav
let anAbort = null;      // the analyze.pick in flight: aborted once its choice is out of date (the engine then stops it)
an.ref = playButton('a:ref', '', 'the chosen segments, joined'); // the assembled reference
$('#an-ref-slot').append(an.ref);

const spk = (k) => `var(--spk-${(k - 1) % 6 + 1})`;
const langName = (c) => langNames.get(c) || LANGS[c] || c;
const anAudio = (start, end) => `/api/analyze/${anId}/audio?start=${start}&end=${end}`;
const near = (a, b) => Math.abs(a - b) < 0.002;
const anLength = (units) => units.reduce((t, [a, b]) => t + b - a, 0) - 0.02 * Math.max(0, units.length - 1); // 20 ms crossfades
// Focus moves to `el` only when what had it is gone from view (a hidden panel's button) or nothing had it.
const anFocus = (el) => { const at = document.activeElement; if (!at || !at.offsetParent) el.focus(); };

function anEnter(id, fromElsewhere) {
  if (!id && anId && fromElsewhere) { history.replaceState(null, '', `#/analyze/${anId}`); id = anId; } // back from another tool
  anCheckModels();
  fillLanguages();
  if (id) anOpen(id); else anIdle();
}

async function anCheckModels() {
  const list = await rpc('models.list').catch(() => null);
  if (!list) return;
  anMissing = list.filter((m) => (m.feature === 'analyze' || m.id === WHISPER) && !m.installed).map((m) => m.name);
  const need = anMissing.length ? `Analyze & Clone needs ${listOf(anMissing)} on this Mac. Download ${anMissing.length > 1 ? 'them' : 'it'} once in Models; after that it works offline.` : '';
  if (an.notice.dataset.need !== need) {
    an.notice.dataset.need = need;
    an.notice.replaceChildren(...(need ? [h('div', { className: 'notice' }, h('p', { textContent: need }),
      h('a', { className: 'btn', href: '#/models', textContent: 'Open Models' }))] : []));
  }
  anValidate();
}

function anView(view) { // 'form' (drop zone and recent analyses), 'job' (stages) or 'result'
  an.form.hidden = view !== 'form';
  if (view !== 'form') an.recent.hidden = true;
  an.job.hidden = view !== 'job';
  an.result.hidden = view !== 'result';
  an.new.hidden = view === 'form';
  if (view !== 'result' && playKey?.startsWith('a:')) nr.player.pause();
}

function anIdle() {
  clearTimeout(anTimer);
  anAbort?.abort();
  anId = anData = anPick = null;
  anView('form');
  anRecent();
}

an.new.addEventListener('click', (e) => { e.preventDefault(); anId = null; location.hash = '#/analyze'; });

/* The drop zone and the upload */
function anValidate() {
  const f = an.file.files[0];
  an.go.disabled = !f || f.size > MAX_ANALYZE || anMissing.length > 0 || !!anUpload;
}
an.file.addEventListener('change', () => {
  const f = an.file.files[0];
  $('#an-file-name').textContent = f ? `${f.name} · ${bytes(f.size)}` : '';
  an.error.textContent = f && f.size > MAX_ANALYZE ? AN_PLAIN.file_too_large : '';
  anValidate();
});

function anUploading(xhr) {
  anUpload = xhr;
  an.upload.hidden = !xhr;
  an.go.hidden = an.file.disabled = !!xhr;
  anValidate();
}

// XMLHttpRequest, not fetch, for the upload's progress; abort() is Cancel. The answer is the new analysis's id.
an.form.addEventListener('submit', (e) => {
  e.preventDefault();
  if (an.go.disabled || anUpload) return;
  const file = an.file.files[0], xhr = new XMLHttpRequest(), form = new FormData();
  const step = (label, f) => {
    an.uploadBar.setAttribute('aria-label', label);
    if (an.uploadMessage.textContent !== label) an.uploadMessage.textContent = label;
    setProgress(an.uploadBar, f);
  };
  xhr.upload.onprogress = (ev) => { if (ev.lengthComputable) step('Uploading', ev.loaded / ev.total); };
  xhr.upload.onload = () => step('Starting', 1);
  xhr.onload = () => {
    if (anUpload !== xhr) return;
    anUploading(null);
    let body = {};
    try { body = JSON.parse(xhr.responseText); } catch { /* below */ }
    if (xhr.status === 201 && body.id) {
      an.form.reset();
      $('#an-file-name').textContent = '';
      anValidate();
      anId = body.id;
      announce(`Analyzing “${file.name}”…`);
      if (current !== 'analyze') return; // the page shows it on the way back
      history.replaceState(null, '', `#/analyze/${body.id}`);
      anOpen(body.id).then(() => anFocus(an.cancel));
      return;
    }
    const err = new Failure(body.error || { code: xhr.status === 413 ? 'file_too_large' : 'offline' });
    if (err.code === 'model_missing') anCheckModels();
    an.error.textContent = anPlain(err);
    anFocus(an.file);
  };
  xhr.onerror = () => { if (anUpload === xhr) { anUploading(null); an.error.textContent = plain({ code: 'offline' }); anFocus(an.file); } };
  xhr.onabort = () => { if (anUpload === xhr) { anUploading(null); announce('Upload cancelled.'); anFocus(an.go); } };
  form.append('file', file);
  an.error.textContent = '';
  anUploading(xhr);
  step('Uploading', 0);
  an.uploadCancel.focus();
  xhr.open('POST', '/api/analyze');
  xhr.send(form);
});
an.uploadCancel.addEventListener('click', () => anUpload?.abort());

/* Recent analyses, under the drop zone */
const AN_STATUS = { queued: 'Waiting', running: 'Analyzing', done: 'Done', cancelled: 'Cancelled', error: 'Didn’t finish' };
let anRecentTimer = null, anRecentShown = '';
async function anRecent(focusAt) {
  clearTimeout(anRecentTimer);
  const list = await rpc('analyze.list').catch(() => null);
  if (!list || current !== 'analyze' || anId) return;
  if (list.some((a) => a.status === 'queued' || a.status === 'running')) anRecentTimer = setTimeout(anRecent, 3000);
  an.recent.hidden = !list.length;
  if (focusAt === undefined && JSON.stringify(list) === anRecentShown) return;
  anRecentShown = JSON.stringify(list);
  const had = document.activeElement?.closest?.('#an-list li'), hadButton = document.activeElement?.matches('.btn');
  an.list.replaceChildren(...list.map((a) => {
    const open = ['done', 'queued', 'running'].includes(a.status)
      ? h('a', { className: 'an-open', href: `#/analyze/${a.id}`, textContent: a.file_name }) : h('span', { textContent: a.file_name });
    const del = h('button', { type: 'button', className: 'btn btn-quiet btn-danger', textContent: 'Move to Trash', onclick: () => anTrash(a) });
    del.setAttribute('aria-label', `Move to Trash, ${a.file_name}`);
    const li = h('li', { className: 'history-item' }, h('time', { dateTime: a.created_at, textContent: when(Date.parse(a.created_at)) }),
      h('p', { className: 'history-text' }, open, h('span', { className: 'an-state', textContent: ` · ${AN_STATUS[a.status] || a.status}` })),
      h('div', { className: 'history-actions' }, del));
    li.dataset.id = a.id;
    return li;
  }));
  if (focusAt !== undefined) ($(`li:nth-child(${Math.min(focusAt + 1, list.length)}) .btn`, an.list) || an.file).focus();
  else if (had) { const row = $(`li[data-id="${had.dataset.id}"]`, an.list); ((!hadButton && $('.an-open', row || an.list)) || $('.btn', row || an.list) || an.file).focus(); }
}

async function anTrash(a) {
  if (!(await confirmDialog(`Move “${a.file_name}” to the Trash?`, 'Its speakers, transcript and separated voices leave Voice Studio. Voices already saved to the library stay.',
    'Keep analysis', 'Move to Trash'))) return;
  const at = [...an.list.children].findIndex((li) => li.contains(document.activeElement));
  try {
    await rpc('analyze.delete', { id: a.id });
    announce(`Moved “${a.file_name}” to the Trash.`);
  } catch (e) { announce(anPlain(e)); }
  anRecent(Math.max(0, at));
}

/* The job: polled every second while it runs */
async function anOpen(id) {
  if (id !== anId) { anId = id; anData = anPick = null; }
  clearTimeout(anTimer);
  let a;
  try {
    a = await rpc('analyze.get', { id });
  } catch (e) {
    if (anId !== id || current !== 'analyze') return;
    if (e.code !== 'offline') { anGone(anPlain(e)); return; }
    an.message.textContent = 'Voice Studio isn’t responding. Trying again…';
    clearTimeout(anTimer); // another call may have set one while this one waited
    anTimer = setTimeout(() => anOpen(id), 3000);
    return;
  }
  if (anId !== id || current !== 'analyze') return;
  const was = anData?.status;
  anData = a;
  if (a.status === 'queued' || a.status === 'running') {
    anRunning(a);
    clearTimeout(anTimer);
    anTimer = setTimeout(() => anOpen(id), 1000);
  } else if (a.status === 'done') {
    if (was !== 'done') anDone(a, !!was);
  } else if (a.status === 'cancelled') {
    anGone('');
    announce('Analysis cancelled.');
  } else anGone(anPlain(a.error || {}));
}

// The analysis ended without a result, or isn't there: back to the drop zone, saying why.
function anGone(why) {
  anIdle();
  history.replaceState(null, '', '#/analyze');
  an.error.textContent = why;
  anFocus(an.file);
}

function anRunning(a) {
  anView('job');
  const names = Object.keys(STAGES), stopping = anCancelling === a.id;
  $('#h-an-job').textContent = a.file_name;
  $('#an-job-meta').textContent = a.duration_s ? `${clock(a.duration_s)} · About ${about(0.55 * a.duration_s)} for this file` : '';
  markSteps(an.stages, a.status === 'queued' ? -1 : names.indexOf(a.stage));
  const label = stopping ? 'Cancelling…' : a.status === 'queued' ? 'Waiting for another analysis to finish' : a.waiting || STAGES[a.stage];
  an.bar.setAttribute('aria-label', label);
  if (an.message.textContent !== label) an.message.textContent = label; // a live region: once per stage
  setProgress(an.bar, a.progress);
  if (stopping) an.cancel.setAttribute('aria-disabled', 'true'); else an.cancel.removeAttribute('aria-disabled');
}

// The engine stops at the end of the window it is on (8 s of audio); the next poll sees "cancelled".
an.cancel.addEventListener('click', async () => {
  if (an.cancel.getAttribute('aria-disabled') === 'true' || !anId) return;
  const id = anCancelling = anId;
  anRunning(anData);
  try {
    await rpc('analyze.cancel', { id });
  } catch (e) {
    anCancelling = null;
    announce(`That analysis didn’t stop. ${anPlain(e)}`);
  }
  if (anId === id) anOpen(id);
});

/* Done: one card per speaker, the transcript beside them */
function anDone(a, live) {
  anView('result');
  const n = a.speakers.length;
  $('#an-meta').textContent = [a.file_name, clock(a.duration_s), `${n} ${n === 1 ? 'speaker' : 'speakers'}`].join(' · ');
  $('#an-none').hidden = n > 0;
  const chosen = a.speakers.some((s) => s.id === a.pick?.speaker) ? a.pick.speaker : a.speakers[0]?.id;
  an.speakers.replaceChildren(...a.speakers.map((s) => {
    const name = `Speaker ${s.id}`;
    const warns = [...(s.enough ? [] : ['Not enough clean speech to clone.']), ...(a.clipped ? ['This recording may be clipped.'] : [])]
      .map((text, i) => h('p', { className: 'an-warn', id: `an-warn-${s.id}-${i}`, textContent: text }));
    const radio = h('input', { type: 'radio', name: 'an-speaker', value: s.id, checked: s.id === chosen });
    if (warns.length) radio.setAttribute('aria-describedby', warns.map((w) => w.id).join(' ')); // heard on reaching the speaker
    const li = h('li', { className: 'speaker' },
      h('label', { className: 'speaker-pick' }, radio,
        h('span', { className: 'speaker-name' }, h('span', { className: 'spk-dot' }), name),
        h('span', { className: 'speaker-meta', textContent: [`${clock(s.talk_s)} of speech`, langName(s.language), `Quality ${s.quality}`].filter(Boolean).join(' · ') })),
      ...(s.snippets.length ? [h('div', { className: 'snippets' }, ...s.snippets.map((p, i) => h('span', { className: 'snippet' },
        playButton(`a:s${s.id}:${i}`, anAudio(p.start, p.end), `snippet ${i + 1} of ${name}`), clock(p.start))))] : []),
      ...warns);
    li.style.setProperty('--spk', spk(s.id));
    return li;
  }));
  $('#an-segments').replaceChildren(...a.transcript.map((s) => {
    const li = h('li', {}, h('span', { className: 'seg-time', textContent: clock(s.start) }),
      h('div', {}, ...(s.speaker ? [h('span', { className: 'seg-speaker' }, h('span', { className: 'spk-dot' }), `Speaker ${s.speaker}`)] : []),
        h('p', { className: 'seg-text', textContent: s.text.trim() })));
    if (s.speaker) li.style.setProperty('--spk', spk(s.speaker));
    return li;
  }));
  const spoken = [...new Set(n ? a.speakers.map((s) => s.language) : [a.language])].filter(Boolean).map(langName);
  $('#an-tx-meta').textContent = [listOf(spoken), `${a.transcript.length} ${a.transcript.length === 1 ? 'segment' : 'segments'}`].filter(Boolean).join(' · ');
  $('#an-tx-empty').hidden = a.transcript.length > 0;
  $('#an-segments').hidden = $('#an-result .transcript-actions').hidden = !a.transcript.length;
  for (const l of document.querySelectorAll('[data-tx]')) l.href = `/api/analyze/${a.id}/transcript?format=${l.dataset.tx}`;
  an.name.value = '';
  an.consent.checked = false;
  an.saveError.textContent = '';
  an.chosen.hidden = !n;
  if (n) anChoose(chosen, a.pick?.speaker === chosen ? a.pick.units : null);
  if (live) {
    anFocus($('#h-an-result'));
    announce(`Analysis done: ${n} ${n === 1 ? 'speaker' : 'speakers'} found.`);
  }
}
an.speakers.addEventListener('change', (e) => { if (e.target.name === 'an-speaker') anChoose(Number(e.target.value)); });

/* Chosen segments: the engine's auto-pick (or the person's own choice), heard joined, then saved */
function anChoose(k, units) {
  const s = anData.speakers.find((x) => x.id === k);
  anAbort?.abort();
  anPick = { speaker: k, units: [], ready: false, warnings: [], status: '', seq: (anPick?.seq || 0) + 1, take: anPick?.take || 0 };
  $('#an-chosen-lede').textContent = s.enough
    ? `The cleanest stretches of Speaker ${k}, joined into one voice. Listen to each, remove any that don’t sound right, or add others.`
    : `Speaker ${k} doesn’t have enough clean speech to clone: under 10 seconds without music, noise or another voice. Choose another speaker, or analyze a recording with more of this person speaking alone.`;
  an.consent.checked = false; // the permission is for one person: never carried to another speaker
  // The library takes two-letter codes only: Cantonese (yue) counts as Chinese; Hawaiian (haw) is left to the person.
  const code = s.language === 'yue' ? 'zh' : /^[a-z]{2}$/.test(s.language) ? s.language : '';
  an.langs.replaceChildren(...Object.entries({ ...LANGS, ...(code && !LANGS[code] ? { [code]: langName(code) } : {}) }).map(([c, label]) =>
    h('label', { className: 'chip' }, h('input', { type: 'checkbox', name: 'an-lang', value: c, checked: c === code }), label)));
  if (!s.enough) anPick.status = 'none';
  else if (units) anSetUnits(units);
  else {
    anPick.status = 'picking';
    anPickCall(null);
  }
  anRender();
}

// One analyze.pick at a time; a call whose choice was changed again before its turn is skipped.
function anPickCall(units) {
  const p = anPick, seq = p.seq, id = anId;
  anQueue = anQueue.then(async () => {
    if (anPick !== p || p.seq !== seq) return;
    const ctrl = anAbort = new AbortController();
    try {
      const r = await rpc('analyze.pick', units ? { id, speaker: p.speaker, units } : { id, speaker: p.speaker }, (f, m) => {
        if (anPick === p && p.seq === seq && p.status === 'picking' && p.waiting !== m) { p.waiting = m; anRender(); }
      }, { signal: ctrl.signal });
      if (anPick !== p || p.seq !== seq) return;
      Object.assign(p, { units: r.units, ready: true, warnings: r.warnings, take: p.take + 1 });
      if (p.status === 'picking') {
        p.status = '';
        anRender();
        announce(`Chose ${anLength(p.units).toFixed(1)} s of Speaker ${p.speaker}. Listen to them joined, then save.`);
      } else anRefresh();
    } catch (e) {
      if (anPick !== p || p.seq !== seq) return;
      p.status = e.code === 'not_enough_speech' && !units ? 'short' : anPlain(e);
      anRender();
    }
  });
}

function anSetUnits(units) {
  anAbort?.abort();
  anPick.units = units.map((u) => [...u]); // in this order: the voice models hear the first segments most
  anPick.ready = false;
  anPick.warnings = [];
  anPick.seq += 1;
  if (anPick.status !== 'none') anPick.status = '';
  const t = anLength(anPick.units);
  if (t >= 10 && t <= 30) anPickCall(anPick.units);
}

const unitOf = (s, [a, b]) => s.units.find((u) => near(u.start, a) && near(u.end, b)) || { start: a, end: b, score: null };
function unitRow(u, chosen) {
  const span = `${clock(u.start)}–${clock(u.end)}`, key = `${u.start}-${u.end}`;
  const btn = actionButton(chosen ? 'remove' : 'add', chosen ? 'Remove' : 'Add', `${chosen ? 'Remove' : 'Add'} ${span}`);
  const li = h('li', { className: 'unit' }, playButton(`a:u${key}`, anAudio(u.start, u.end), span),
    h('span', { className: 'unit-time', textContent: span }), h('span', { className: 'unit-len', textContent: `${(u.end - u.start).toFixed(1)} s` }),
    h('span', { className: 'unit-score', textContent: u.score === null ? '' : `Quality ${Math.round(u.score * 100)}` }), btn);
  li.dataset.key = key;
  Object.assign(li.dataset, { start: u.start, end: u.end });
  return li;
}

function anRender() {
  const p = anPick, s = anData.speakers.find((x) => x.id === p.speaker);
  const open = p.status !== 'none' && (p.status !== 'picking' || !!p.waiting); // waiting: the person may choose by hand
  an.pickStatus.replaceChildren(...(p.status === 'picking' ? [h('span', { className: 'spinner' }),
    p.waiting ? `${p.waiting}. Or add segments below yourself, 10 to 30 seconds in all.` : 'Choosing the cleanest 10 to 20 seconds…']
    : p.status === 'short' ? ['Voice Studio couldn’t find 10 seconds of clear speech on its own. Add segments below, 10 to 30 seconds in all.']
      : p.status && p.status !== 'none' ? [p.status] : []));
  an.units.replaceChildren(...(open ? p.units.map((u) => unitRow(unitOf(s, u), true)) : []));
  const rest = open ? s.units.filter((u) => u.passed && !p.units.some(([a, b]) => near(a, u.start) && near(b, u.end))).sort((x, y) => y.score - x.score) : [];
  an.add.replaceChildren(...rest.map((u) => unitRow(u, false)));
  an.more.hidden = !rest.length;
  $('.an-total').hidden = an.saveForm.hidden = !open;
  anRefresh();
}

// What changes when a pick lands: the total, the reference's play button, the warnings and Save.
function anRefresh() {
  const p = anPick, t = anLength(p.units), total = $('#an-total');
  const rule = t < 10 ? `Add ${(10 - t).toFixed(1)} s more: a voice needs 10 to 30 s.` : t > 30 ? `Remove ${(t - 30).toFixed(1)} s: a voice needs 10 to 30 s.` : 'A voice needs 10 to 30 s.';
  total.textContent = `${t.toFixed(1)} s chosen. ${rule}`;
  total.classList.toggle('over', t < 10 || t > 30);
  if (playKey?.startsWith('a:ref') && playKey !== `a:ref${p.take}`) nr.player.pause();
  Object.assign(an.ref.dataset, { key: `a:ref${p.take}`, url: p.ready ? `/api/analyze/${anId}/pick.wav?take=${p.take}` : '' });
  if (p.ready) an.ref.removeAttribute('aria-disabled'); else an.ref.setAttribute('aria-disabled', 'true');
  paintPlay(an.ref);
  an.warnings.replaceChildren(...p.warnings.filter((w) => !/clipped/.test(w) || !anData.clipped).map((w) => h('li', { className: 'an-warn', textContent: w })));
  anSaveValidate();
}

function anSaveValidate() {
  an.save.disabled = !(anPick?.ready && an.name.value.trim() && an.consent.checked);
}
an.saveForm.addEventListener('input', anSaveValidate);
an.saveForm.addEventListener('change', anSaveValidate);

$('#screen-analyze').addEventListener('click', (e) => {
  const b = e.target.closest('[data-act]');
  if (!b || b.getAttribute('aria-disabled') === 'true') return;
  if (b.dataset.act === 'play') { togglePlay(b); return; }
  const li = b.closest('li'), unit = [Number(li.dataset.start), Number(li.dataset.end)];
  if (b.dataset.act === 'remove') anSetUnits(anPick.units.filter(([a, c]) => !(near(a, unit[0]) && near(c, unit[1]))));
  else if (b.dataset.act === 'add') anSetUnits([...anPick.units, unit]);
  else return;
  if (playKey === `a:u${li.dataset.key}`) nr.player.pause();
  anRender();
  // Focus follows the segment to its new list, where its button undoes the move.
  $(`li[data-key="${li.dataset.key}"] [data-act="${b.dataset.act === 'add' ? 'remove' : 'add'}"]`, an.chosen)?.focus();
  announce(`${b.dataset.act === 'add' ? 'Added' : 'Removed'} ${li.querySelector('.unit-time').textContent}. ${$('#an-total').textContent}`);
});

an.saveForm.addEventListener('submit', async (e) => {
  e.preventDefault();
  anSaveValidate();
  if (an.save.disabled || an.save.getAttribute('aria-disabled') === 'true') return;
  const id = anId, name = an.name.value.trim(), { speaker, units } = anPick;
  an.save.setAttribute('aria-disabled', 'true');
  an.save.textContent = 'Saving…';
  an.saveError.textContent = '';
  try {
    const res = await fetch(`/api/analyze/${id}/save`, { method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ name, languages: [...an.langs.querySelectorAll(':checked')].map((c) => c.value), consent: true, speaker, units }) })
      .catch(() => { throw new Failure({ code: 'offline' }); });
    const body = await res.json().catch(() => ({}));
    if (!res.ok) throw new Failure(body.error || { code: 'offline' });
    an.name.value = '';
    an.consent.checked = false; // the permission is for one voice
    announce(`Saved “${body.name}” to the library.`);
    focusVoice = body.id;
    location.hash = '#/library';
  } catch (err) {
    console.error(err);
    // pick.wav now holds another window's choice: make it this page's again before Save comes back
    if (err.code === 'pick_changed' && anId === id) { anSetUnits(anPick.units); anRender(); }
    an.saveError.textContent = err.code === 'not_ready' ? 'Choose 10 to 30 seconds of segments first.' : anPlain(err);
  } finally {
    an.save.removeAttribute('aria-disabled');
    an.save.textContent = 'Save voice';
    anSaveValidate();
  }
});

/* Voice Changer: a take (recorded raw at 44.1 kHz, or a file) → POST /api/changer → a background job, polled with
   changer.get (its id is in the URL, so a reload picks it up) → the original and the converted take, one after the
   other; another voice for the same take is changer.convert, with no new upload. */
const vc = { notice: $('#vc-notice'), banner: $('#vc-banner'), form: $('#vc-form'), again: $('#h-vc-again'),
  takeField: $('#vc-take-field'), rec: $('#vc-record'), time: $('#vc-time'), meter: $('#vc-meter'), status: $('#vc-status'),
  file: $('#vc-file'), fileName: $('#vc-file-name'), take: $('#vc-take'), takeNote: $('#vc-take-note'), voices: $('#vc-voices'),
  clean: $('#vc-clean'), go: $('#vc-go'), estimate: $('#vc-estimate'), upload: $('#vc-upload'), uploadBar: $('#vc-upload-bar'),
  uploadMessage: $('#vc-upload-message'), uploadCancel: $('#vc-upload-cancel'), error: $('#vc-error'), recent: $('#vc-recent'),
  list: $('#vc-list'), job: $('#vc-job'), jobMeta: $('#vc-job-meta'), message: $('#vc-message'), bar: $('#vc-progress'),
  cancel: $('#vc-cancel'), result: $('#vc-result'), meta: $('#vc-meta'), original: $('#vc-original'),
  outLabel: $('#vc-out-label'), out: $('#vc-out'), muted: $('#vc-muted'), exports: $('#vc-exports'), new: $('#vc-new') };
const CHANGER_RATE = 44100, CHANGER_MAX_S = 600; // the rate the engine decodes a take to; it refuses takes over 10 min
const VC_MODELS = ['chatterbox-mlx-v3', 's3tokenizer-v2', 'campplus-voxceleb'], KIM = 'kim-vocal-2-mlx'; // Kim only with noise removal on
const VC_STAGES = { decode: 'Reading the recording', clean: 'Removing background noise', convert: 'Converting' };
const VC_STATUS = { queued: 'Waiting', running: 'Converting', done: 'Done', cancelled: 'Cancelled', error: 'Didn’t finish' };
const VC_PLAIN = {
  too_long: 'That recording is longer than 10 minutes. Trim it, or split it and convert each part.',
  no_speech: 'No speech found in this recording.',
  interrupted: 'Voice Studio was closed while this ran. Convert it again.',
  internal: 'Something went wrong while converting. Try again, or try another recording.',
  busy: 'This recording is still being converted. Wait for it to finish, or cancel it.',
};
const vcPlain = (e) => VC_PLAIN[e.code] || plain(e);
const vcSeconds = (d, clean) => 0.4 * d * (clean ? 2 : 1) + 5; // measured speed; removal doubles it; 5 s to load
const vcPlayers = [vc.take, vc.original, vc.out];
let vcId = null;         // the conversion on screen (its id is in the URL too)
let vcData = null;       // what changer.get last said about it
let vcTimer = null;      // the next poll
let vcSeq = 0;           // the latest visit to the page: an older one's late answers are dropped
let vcTake = null;       // the take to upload: { blob, name, seconds, url }
let vcRec = null;        // the take being recorded
let vcUpload = null;     // the upload in flight (XMLHttpRequest)
let vcBusy = false;      // a changer.convert in flight
let vcCancelling = null; // id of the conversion whose Cancel was pressed
let vcVoice = '';        // the voice picked: a library id, or '' for Studio Default

async function vcEnter(id, fromElsewhere) {
  if (!id && vcId && fromElsewhere) { history.replaceState(null, '', `#/changer/${vcId}`); id = vcId; } // back from another tool
  const seq = ++vcSeq;
  const failed = await vcLoad(); // the voices first: a reopened conversion picks its own voice in the list
  if (seq !== vcSeq || current !== 'changer') return;
  await (id ? vcOpen(id) : vcIdle());
  if (failed) vcLoadBanner(failed); // after the view, which clears the banner
}

// Leaving the page ends the take being recorded, as if Record was pressed; nothing plays or polls unseen.
function vcLeave() {
  if (vcRec) vcStop(vcRec);
  clearTimeout(vcTimer);
  for (const p of vcPlayers) p.pause();
}

// The models (for the notice) and the voices; says what went wrong, if anything.
async function vcLoad() {
  let failed = '';
  try {
    const [list, vs] = await Promise.all([rpc('models.list'), rpc('library.list')]);
    installed = new Map(list.map((m) => [m.id, m]));
    voices = vs;
  } catch (e) { failed = `The voices didn’t load. ${plain(e)}`; }
  vcPicks();
  vcValidate();
  return failed;
}
const vcLoadBanner = (failed) => banner(vc.banner, failed, () => { $('#h-changer').focus(); vcLoad().then(vcLoadBanner); });

function vcPicks() {
  if (vcVoice && !voices.some((v) => v.id === vcVoice)) vcVoice = '';
  voicePicks(vc.voices, 'vc-voice', vcVoice, (id) => { vcVoice = id; });
  $('#vc-voices-hint').hidden = voices.length > 0;
}
vc.voices.addEventListener('click', (e) => { const b = e.target.closest('.play'); if (b) togglePlay(b); });
// One player at a time: the take, the original, the result and the voices' previews.
for (const p of [...vcPlayers, nr.player]) {
  p.addEventListener('play', () => { for (const q of [...vcPlayers, nr.player]) if (q !== p) q.pause(); });
}

function vcValidate() {
  const lacking = (ids) => ids.filter((id) => installed.has(id) && !installed.get(id).installed);
  const core = lacking(VC_MODELS), kim = vc.clean.checked ? lacking([KIM]) : [], all = [...core, ...kim];
  const names = listOf(all.map((id) => installed.get(id).name));
  const need = core.length ? `Voice Changer needs ${names} on this Mac. Download ${all.length > 1 ? 'them' : 'it'} once in Models; after that it works offline.`
    : kim.length ? `Removing background noise needs ${names} on this Mac. Download it once in Models, or turn noise removal off.` : '';
  const again = !!vcData && !vc.result.hidden, secs = again ? vcData.duration_s : vcTake?.seconds;
  vc.estimate.textContent = secs && !all.length && !vcUpload ? `About ${about(vcSeconds(secs, vc.clean.checked))} to convert` : '';
  vc.go.disabled = !!vcRec || (!again && !vcTake);
  vc.go.setAttribute('aria-disabled', all.length > 0); // still reachable, described by the notice: why it can't run
  vc.rec.disabled = !!vcUpload;
  vc.file.disabled = !!vcUpload || !!vcRec;
  if (vc.notice.dataset.need === need) return;
  vc.notice.dataset.need = need;
  const off = h('button', { type: 'button', className: 'btn', textContent: 'Turn off noise removal',
    onclick: () => { vc.clean.checked = false; vcValidate(); anFocus(vc.form.hidden ? vc.cancel : vc.clean); } });
  vc.notice.replaceChildren(...(need ? [h('div', { className: 'notice' }, h('p', { textContent: need }),
    h('div', { className: 'notice-actions' }, ...(kim.length ? [off] : []), h('a', { className: 'btn', href: '#/models', textContent: 'Open Models' })))] : []));
}
vc.clean.addEventListener('change', vcValidate);

function vcView(view) { // 'form' (a new take), 'job' (converting) or 'result' (the take, and what it became)
  if (view !== 'form' && vcRec) vcStop(vcRec);
  vc.job.hidden = view !== 'job';
  vc.result.hidden = vc.again.hidden = view !== 'result';
  vc.form.hidden = view === 'job';
  vc.takeField.hidden = view !== 'form';
  if (view !== 'form') { vc.recent.hidden = true; vc.take.pause(); }
  if (view !== 'result') { vc.original.pause(); vc.out.pause(); }
  if (view === 'job' && playKey?.startsWith('v:')) nr.player.pause();
  vc.new.hidden = view === 'form';
  vc.error.textContent = '';
  banner(vc.banner);
  vcValidate();
}

function vcIdle() {
  if (vcData) vc.clean.checked = true; // a new take starts with removal on, whatever the conversion shown used
  clearTimeout(vcTimer);
  vcId = vcData = null;
  vcView('form');
  vcRecent();
}

vc.new.addEventListener('click', (e) => { e.preventDefault(); vcId = null; location.hash = '#/changer'; });

/* The take: recorded here, or a file */
function vcSetTake(blob, name, seconds) {
  vcDropTake();
  vcTake = { blob, name, seconds, url: URL.createObjectURL(blob) };
  vc.take.src = vcTake.url;
  vc.take.hidden = false;
  vcValidate();
}
function vcDropTake() {
  if (vcTake) URL.revokeObjectURL(vcTake.url);
  vcTake = null;
  vc.take.pause();
  vc.take.removeAttribute('src');
  vc.take.hidden = vc.takeNote.hidden = true;
}
vc.take.addEventListener('loadedmetadata', () => { // a file's length, for the estimate
  if (vcTake && !vcTake.seconds && Number.isFinite(vc.take.duration)) { vcTake.seconds = vc.take.duration; vcValidate(); }
});
vc.take.addEventListener('error', () => { if (vcTake) { vc.take.hidden = true; vc.takeNote.hidden = false; } });

vc.file.addEventListener('change', () => {
  const f = vc.file.files[0], fits = f && f.size <= MAX_UPLOAD;
  vc.fileName.textContent = f ? `${f.name} · ${bytes(f.size)}` : '';
  vc.error.textContent = f && !fits ? PLAIN.file_too_large : '';
  vc.status.textContent = '';
  if (fits) vcSetTake(f, f.name, 0); else { vcDropTake(); vcValidate(); }
});

vc.rec.addEventListener('click', () => { if (vcRec) vcStop(vcRec); else vcStart(); });

async function vcStart() {
  const r = vcRec = { chunks: [], n: 0 };
  banner(vc.banner);
  vcDropTake();
  vc.file.value = vc.fileName.textContent = vc.error.textContent = '';
  vc.status.textContent = 'Starting the microphone…';
  clRecState(vc.rec, 'starting');
  vcValidate();
  try {
    // Raw, as Clone's sample: echo cancellation and noise suppression change the voice being converted
    await micOpen(r, CHANGER_RATE, { channelCount: 1, echoCancellation: false, noiseSuppression: false },
      () => vcStop(r, 'The microphone stopped. Check that it’s connected, then press Record.'));
  } catch (e) {
    micClose(r);
    vcRec = null;
    clRecState(vc.rec, 'off');
    vc.status.textContent = '';
    console.error(e);
    vcValidate();
    if (current === 'changer') banner(vc.banner, micProblem(e, 'You can also choose an audio or video file instead.'), () => { vc.rec.focus(); vcStart(); }); // focus off Retry before it's removed
    return;
  }
  if (r.stopRequested) { vcStop(r); return; }
  clRecState(vc.rec, 'on');
  vc.status.textContent = 'Recording. Press Record again to stop.';
  let peak = 0, level = 0;
  r.onChunk = (c) => {
    for (const v of c) peak = Math.max(peak, v < 0 ? -v : v);
    if (r.n >= CHANGER_MAX_S * CHANGER_RATE) vcStop(r, 'limit');
  };
  r.clock = setInterval(() => {
    vc.time.textContent = clock(r.n / CHANGER_RATE);
    level = meterLevel(level, peak);
    peak = 0;
    vc.meter.style.setProperty('--level', level.toFixed(3));
  }, 100);
}

function vcStop(r, why = '') {
  if (r !== vcRec) return;
  if (!r.node) { r.stopRequested = true; return; } // still starting; vcStart stops it once the microphone is up
  clearInterval(r.clock);
  micClose(r);
  vcRec = null;
  vc.time.textContent = '';
  vc.meter.style.setProperty('--level', 0);
  clRecState(vc.rec, 'off');
  const length = Math.min(r.n / CHANGER_RATE, CHANGER_MAX_S), note = why && why !== 'limit' ? `${why} ` : '';
  if (length < 1) vc.status.textContent = `${note}Nothing was recorded. Press Record and speak, then press Record again.`;
  else {
    vcSetTake(wav(r.chunks, r.n, CHANGER_MAX_S, CHANGER_RATE), 'Recording', length);
    vc.status.textContent = `${note}${why === 'limit' ? 'Stopped at 10 minutes.' : `Recorded ${clock(length)}.`} Listen to it, then pick a voice and press Convert.`;
  }
  vcValidate();
}

/* Convert: a new take is uploaded; the take on screen is converted again with another voice */
function vcUploading(xhr) {
  vcUpload = xhr;
  vc.upload.hidden = !xhr;
  vc.go.hidden = !!xhr;
  vcValidate();
}

// XMLHttpRequest, not fetch, for the upload's progress; abort() is Cancel. The answer is the new conversion's id.
vc.form.addEventListener('submit', (e) => {
  e.preventDefault();
  if (vc.go.disabled || vc.go.getAttribute('aria-disabled') === 'true' || vcUpload || vcBusy) return;
  if (vcData) { vcConvert(); return; }
  const take = vcTake, xhr = new XMLHttpRequest(), form = new FormData();
  const step = (label, f) => {
    vc.uploadBar.setAttribute('aria-label', label);
    if (vc.uploadMessage.textContent !== label) vc.uploadMessage.textContent = label;
    setProgress(vc.uploadBar, f);
  };
  xhr.upload.onprogress = (ev) => { if (ev.lengthComputable) step('Uploading', ev.loaded / ev.total); };
  xhr.upload.onload = () => step('Starting', 1);
  xhr.onload = () => {
    if (vcUpload !== xhr) return;
    vcUploading(null);
    let body = {};
    try { body = JSON.parse(xhr.responseText); } catch { /* below */ }
    if (xhr.status === 201 && body.id) {
      vcDropTake();
      vc.file.value = vc.fileName.textContent = vc.status.textContent = '';
      vcId = body.id;
      announce(`Converting “${take.name}”…`);
      if (current !== 'changer') return; // the page shows it on the way back
      history.replaceState(null, '', `#/changer/${body.id}`);
      vcOpen(body.id).then(() => anFocus(vc.cancel));
      return;
    }
    const err = new Failure(body.error || { code: xhr.status === 413 ? 'file_too_large' : 'offline' });
    if (err.code === 'model_missing' || err.code === 'not_found') vcLoad(); // the notice, or a voice gone from the list
    vc.error.textContent = vcPlain(err);
    anFocus(vc.go);
  };
  xhr.onerror = () => { if (vcUpload === xhr) { vcUploading(null); vc.error.textContent = plain({ code: 'offline' }); anFocus(vc.go); } };
  xhr.onabort = () => { if (vcUpload === xhr) { vcUploading(null); announce('Upload cancelled.'); anFocus(vc.go); } };
  form.append('voice_id', vcVoice);
  form.append('remove_noise', vc.clean.checked ? '1' : '0');
  form.append('file', take.blob, take.name);
  vc.error.textContent = '';
  vcUploading(xhr);
  step('Uploading', 0);
  vc.uploadCancel.focus();
  xhr.open('POST', '/api/changer');
  xhr.send(form);
});
vc.uploadCancel.addEventListener('click', () => vcUpload?.abort());

async function vcConvert() {
  const id = vcId, name = vcData.file_name;
  vcBusy = true;
  vc.error.textContent = '';
  try {
    await rpc('changer.convert', { id, voice_id: vcVoice, remove_noise: vc.clean.checked });
  } catch (e) {
    if (vcId !== id) return;
    if (e.code === 'model_missing' || e.code === 'not_found') vcLoad();
    vc.error.textContent = e.code === 'not_found' ? e.message : vcPlain(e); // the engine says whether the voice or the take is gone
    return;
  } finally { vcBusy = false; }
  vcCancelling = null;
  announce(`Converting “${name}”…`);
  if (vcId === id && current === 'changer') vcOpen(id).then(() => anFocus(vc.cancel));
}

/* Recent conversions, under the take */
let vcRecentTimer = null, vcRecentShown = '';
async function vcRecent(focusAt) {
  clearTimeout(vcRecentTimer);
  const list = await rpc('changer.list').catch(() => null);
  if (!list || current !== 'changer' || vcId) return;
  if (list.some((a) => a.status === 'queued' || a.status === 'running')) vcRecentTimer = setTimeout(vcRecent, 3000);
  vc.recent.hidden = !list.length;
  if (focusAt === undefined && JSON.stringify(list) === vcRecentShown) return;
  vcRecentShown = JSON.stringify(list);
  const had = document.activeElement?.closest?.('#vc-list li'), hadButton = document.activeElement?.matches('.btn');
  vc.list.replaceChildren(...list.map((a) => {
    const del = h('button', { type: 'button', className: 'btn btn-quiet btn-danger', textContent: 'Move to Trash', onclick: () => vcTrash(a) });
    del.setAttribute('aria-label', `Move to Trash, ${a.file_name}`);
    const li = h('li', { className: 'history-item' }, h('time', { dateTime: a.created_at, textContent: when(Date.parse(a.created_at)) }),
      h('p', { className: 'history-text' }, h('a', { className: 'an-open', href: `#/changer/${a.id}`, textContent: a.file_name }),
        h('span', { className: 'an-state', textContent: ` · ${[a.voice_name, VC_STATUS[a.status] || a.status].filter(Boolean).join(' · ')}` })),
      h('div', { className: 'history-actions' }, del));
    li.dataset.id = a.id;
    return li;
  }));
  if (focusAt !== undefined) ($(`li:nth-child(${Math.min(focusAt + 1, list.length)}) .btn`, vc.list) || vc.rec).focus();
  else if (had) { const row = $(`li[data-id="${had.dataset.id}"]`, vc.list); ((!hadButton && $('.an-open', row || vc.list)) || $('.btn', row || vc.list) || vc.rec).focus(); }
}

async function vcTrash(a) {
  if (!(await confirmDialog(`Move “${a.file_name}” to the Trash?`, 'Its recording and the converted audio leave Voice Studio. Files you exported stay where you saved them.',
    'Keep conversion', 'Move to Trash'))) return;
  const at = [...vc.list.children].findIndex((li) => li.contains(document.activeElement));
  try {
    await rpc('changer.delete', { id: a.id });
    announce(`Moved “${a.file_name}” to the Trash.`);
  } catch (e) { announce(e.code === 'not_found' ? `“${a.file_name}” is no longer on this Mac.` : `“${a.file_name}” wasn’t moved to the Trash. ${plain(e)}`); }
  vcRecent(Math.max(0, at));
}

/* The job: polled every second while it runs */
async function vcOpen(id) {
  if (id !== vcId) { vcId = id; vcData = null; }
  clearTimeout(vcTimer);
  let a;
  try {
    a = await rpc('changer.get', { id });
  } catch (e) {
    if (vcId !== id || current !== 'changer') return;
    if (e.code === 'not_found') { vcGone('That conversion is no longer on this Mac. Conversions are moved to the Trash after 7 days.'); return; }
    if (e.code !== 'offline') { vcGone(vcPlain(e)); return; }
    vc.message.textContent = 'Voice Studio isn’t responding. Trying again…';
    clearTimeout(vcTimer); // another call may have set one while this one waited
    vcTimer = setTimeout(() => vcOpen(id), 3000);
    return;
  }
  if (vcId !== id || current !== 'changer') return;
  const live = ['queued', 'running'].includes(vcData?.status);
  vcData = a;
  if (a.status === 'queued' || a.status === 'running') {
    vcRunning(a);
    clearTimeout(vcTimer);
    vcTimer = setTimeout(() => vcOpen(id), 1000);
    return;
  }
  vcCancelling = null; // the same take can run again (another voice)
  // A take the engine read can be converted again; one it never read, or refused to read, can't.
  if (a.duration_s && !['too_long', 'unreadable_audio'].includes(a.error?.code)) { vcResult(a, live); return; }
  if (a.status !== 'cancelled') vcGone(vcPlain(a.error || {}));
  else if (live) { vcGone(''); announce('Conversion cancelled.'); }
  else vcGone('That conversion was cancelled before Voice Studio read the recording.');
}

// The conversion ended without a take to convert again, or isn't there: back to a new take, saying why.
function vcGone(why) {
  vcIdle();
  history.replaceState(null, '', '#/changer');
  vc.error.textContent = why;
  anFocus(vc.rec);
}

function vcRunning(a) {
  if (vc.job.hidden) vcView('job');
  const stopping = vcCancelling === a.id;
  $('#h-vc-job').textContent = a.file_name;
  vc.jobMeta.textContent = [a.voice_name, a.duration_s && clock(a.duration_s),
    a.duration_s && `About ${about(vcSeconds(a.duration_s, a.remove_noise))} for this recording`].filter(Boolean).join(' · ');
  const label = stopping ? 'Cancelling…' : a.waiting || (a.status === 'queued' ? 'Starting' : VC_STAGES[a.stage] || 'Converting');
  vc.bar.setAttribute('aria-label', label);
  if (vc.message.textContent !== label) vc.message.textContent = label; // a live region: once per change
  setProgress(vc.bar, a.progress || 0);
  if (stopping) vc.cancel.setAttribute('aria-disabled', 'true'); else vc.cancel.removeAttribute('aria-disabled');
}

// The engine stops before the next chunk (at most 15 s of audio, changer.CHUNK_S); the next poll sees "cancelled".
vc.cancel.addEventListener('click', async () => {
  if (vc.cancel.getAttribute('aria-disabled') === 'true' || !vcId || !vcData) return;
  const id = vcCancelling = vcId;
  vcRunning(vcData);
  try {
    await rpc('changer.cancel', { id });
  } catch (e) {
    vcCancelling = null;
    if (e.code !== 'not_found') announce(`That conversion didn’t stop. ${vcPlain(e)}`); // gone: vcOpen below says so
  }
  if (vcId === id) vcOpen(id);
});

/* The take on the engine: the original and, when done, the converted take; the form below converts it again */
function vcResult(a, live) {
  vcView('result');
  const done = a.status === 'done', base = `/api/changer/${a.id}`, v = Date.now(); // v: another voice rewrites out.wav
  $('#h-vc-result').textContent = a.file_name;
  vc.meta.textContent = [clock(a.duration_s), done && a.voice_name, done && a.remove_noise && 'Background noise removed'].filter(Boolean).join(' · ');
  if (vc.original.getAttribute('src') !== `${base}/input.wav`) vc.original.src = `${base}/input.wav`;
  vc.outLabel.hidden = vc.out.hidden = vc.exports.hidden = !done;
  vc.outLabel.textContent = done ? a.voice_name : '';
  if (done) vc.out.src = `${base}/out.wav?v=${v}`; else vc.out.removeAttribute('src');
  for (const l of vc.exports.querySelectorAll('[data-vc]')) l.href = `${base}/export?format=${l.dataset.vc}&v=${v}`;
  const ranges = done ? (a.muted || []).map(([s, t]) => `${clock(s)}–${clock(t)}`) : [];
  vc.muted.textContent = ranges.length ? `Parts of the result came out as noise instead of speech, so they are silent: ${listOf(ranges)}.` : '';
  vc.muted.hidden = !ranges.length;
  vcVoice = a.voice_id || '';
  vc.clean.checked = !!a.remove_noise;
  vcPicks();
  vc.again.textContent = done ? 'Try another voice' : 'Convert again';
  const err = a.status === 'error' ? a.error || {} : null;
  vc.error.textContent = err ? `${vcPlain(err)}${err.code === 'no_speech' && !a.remove_noise ? ' Try turning on Remove background noise.' : ''}` : '';
  vcValidate();
  if (!live) return;
  anFocus($('#h-vc-result'));
  announce(done ? `Converted “${a.file_name}” to ${a.voice_name}.` : a.status === 'cancelled' ? 'Conversion cancelled.' : 'The conversion didn’t finish.');
}

/* Design: a description (words, four choices, or both) → design.create → a background job, polled with design.get (its
   id is in the URL, so a reload picks it up) → three voices, each shown as soon as it is written → design.save puts the
   one you like in the library. */
const ds = { notice: $('#ds-notice'), banner: $('#ds-banner'), form: $('#ds-form'), text: $('#ds-text'), count: $('#ds-count'),
  limit: $('#ds-limit'), examples: $('#ds-examples'), lang: $('#ds-lang'), go: $('#ds-go'), error: $('#ds-error'),
  job: $('#ds-job'), jobMeta: $('#ds-job-meta'), message: $('#ds-message'), run: $('#ds-run'), bar: $('#ds-progress'),
  cancel: $('#ds-cancel'), after: $('#ds-after'), again: $('#ds-again'), cands: $('#ds-cands'), jobError: $('#ds-job-error'),
  saveForm: $('#ds-save-form'), saveTitle: $('#h-ds-save'), name: $('#ds-name'), langs: $('#ds-langs'),
  saveError: $('#ds-save-error'), save: $('#ds-save'), saved: $('#ds-saved'), savedText: $('#ds-saved-text'),
  library: $('#ds-library'), new: $('#ds-new') };
const DS_MAX = 500, DS_CHOICES = ['gender', 'age', 'pitch', 'pace'];
const DS_PLAIN = {
  description_required: 'Describe the voice, or pick a gender, age, pitch or pace.',
  description_too_long: 'Use a description of 500 characters or fewer.',
  bad_language: 'Voice Studio can’t design a voice in that language. Choose another one.',
  not_found: 'That design is no longer on this Mac. Designs are moved to the Trash after 7 days.',
  interrupted: 'Voice Studio was closed while this ran. Generate again.',
  internal: 'Something went wrong while making the voices. Generate again, or change the description.',
  too_short: 'That voice came out under 10 seconds, too short to save. Use another one, or generate again.',
};
const dsPlain = (e) => DS_PLAIN[e.code] || plain(e);
const dsExamples = [...ds.examples.querySelectorAll('[data-example]')];
let dsId = null;          // the design on screen (its id is in the URL too)
let dsData = null;        // what design.get last said about it
let dsTimer = null;       // the next poll
let dsSeq = 0;            // the latest visit to the page: an older one's late answers are dropped
let dsBusy = false;       // a design.create in flight
let dsCancelling = null;  // id of the design whose Cancel was pressed
let dsPick = null;        // the voice being saved: 1, 2 or 3
let dsSaveFor = null;     // the design the save form's languages were ticked for
let dsAutoName = '';      // the name the save form suggested, replaced while it is left as it was
let dsLangs = new Map();  // code -> name: the languages a voice can be designed in (Narrate's)
const dsLacking = new Map(); // language -> the notice naming the model it needs (from model_missing), until the page is left
const dsSaved = new Map();   // "id:n" -> the name that voice was saved as

async function dsEnter(id, fromElsewhere) {
  if (!id && dsId && fromElsewhere) { history.replaceState(null, '', `#/design/${dsId}`); id = dsId; } // back from another tool
  const seq = ++dsSeq;
  dsLacking.clear(); // back from Models, perhaps: the next Generate finds out again
  const failed = await dsLoad();
  if (seq !== dsSeq || current !== 'design') return;
  await (id ? dsOpen(id) : dsIdle());
  if (failed) dsLoadBanner(failed); // after the view, which clears the banner
}

// The languages (filled in once) and the models (for the notice); says what went wrong, if anything.
async function dsLoad() {
  let failed = '';
  try {
    const [langs, list] = await Promise.all([rpc('tts.languages'), rpc('models.list')]);
    installed = new Map(list.map((m) => [m.id, m]));
    if (!dsLangs.size) {
      ds.lang.append(...langs.map((l) => h('option', { value: l.code, textContent: l.name })));
      ds.lang.value = 'en';
    }
    dsLangs = new Map(langs.map((l) => [l.code, l.name]));
  } catch (e) { failed = `Design didn’t load. ${plain(e)}`; }
  dsValidate();
  return failed;
}
const dsLoadBanner = (failed) => banner(ds.banner, failed, () => { $('#h-design').focus(); dsLoad().then(dsLoadBanner); });

// What designing needs that isn't on this Mac: every design model, or the one this language needs (as the engine said).
function dsNeed() {
  const all = [...installed.values()].filter((m) => m.feature === 'design'), lacking = all.filter((m) => !m.installed);
  if (lacking.length && lacking.length === all.length) {
    return `Design needs ${listOf(lacking.map((m) => m.name))} on this Mac. Download ${lacking.length > 1 ? 'them' : 'it'} once in Models; after that it works offline.`;
  }
  return dsLacking.get(ds.job.hidden ? ds.lang.value : dsData?.language) || '';
}

function dsValidate() {
  const n = [...ds.text.value.trim()].length, over = n > DS_MAX; // characters as the engine counts them, trimmed
  ds.count.textContent = `${n} / ${DS_MAX}`;
  ds.count.classList.toggle('over', over);
  const limit = over ? DS_PLAIN.description_too_long : '';
  if (ds.limit.textContent !== limit) ds.limit.textContent = limit; // an alert: set once, not per key
  ds.go.disabled = over || !ds.lang.value || !(n || DS_CHOICES.some((k) => ds.form.elements[`ds-${k}`].value));
  const need = dsNeed();
  // Still reachable while a request is out or a model is missing, described by the notice: why it can't run
  for (const b of [ds.go, ds.again]) b.setAttribute('aria-disabled', dsBusy || !!need);
  if (ds.notice.dataset.need === need) return;
  ds.notice.dataset.need = need;
  ds.notice.replaceChildren(...(need ? [h('div', { className: 'notice' }, h('p', { textContent: need }),
    h('a', { className: 'btn', href: '#/models', textContent: 'Open Models' }))] : []));
}
for (const ev of ['input', 'change']) ds.form.addEventListener(ev, dsValidate); // the text, the choices and the language

for (const b of dsExamples) b.title = b.dataset.example; // the whole example: on hover, and as the button's description
ds.examples.addEventListener('click', async (e) => {
  const b = e.target.closest('[data-example]'), text = ds.text.value.trim();
  if (!b) return;
  if (text && !dsExamples.some((x) => x.dataset.example === text)
    && !(await confirmDialog('Replace the description?', 'The description in the box is replaced by the example.', 'Keep description', 'Replace'))) return;
  ds.text.value = b.dataset.example;
  dsValidate();
  ds.text.focus();
});

const dsFormInputs = () => ({ description: ds.text.value.trim(), language: ds.lang.value, // "Any" is left out
  ...Object.fromEntries(DS_CHOICES.map((k) => [k, ds.form.elements[`ds-${k}`].value]).filter(([, v]) => v)) });
// What made a design, as design.get gives it back (an "Any" choice is null there)
const dsJobInputs = (a) => ({ description: a.description, language: a.language,
  ...Object.fromEntries(DS_CHOICES.map((k) => [k, a[k]]).filter(([, v]) => v)) });

ds.form.addEventListener('submit', (e) => { e.preventDefault(); if (!ds.go.disabled) dsCreate(dsFormInputs()); });
ds.again.addEventListener('click', () => { if (dsData) dsCreate(dsJobInputs(dsData)); });

async function dsCreate(inputs) {
  if (dsBusy || ds.go.getAttribute('aria-disabled') === 'true') return;
  const errors = ds.job.hidden ? ds.error : ds.jobError;
  dsBusy = true;
  errors.textContent = '';
  dsValidate();
  try {
    const { id } = await rpc('design.create', inputs);
    clearTimeout(dsTimer);
    dsId = id;
    dsData = null;
    if (current === 'design') { // otherwise the page shows it on the way back
      history.replaceState(null, '', `#/design/${id}`);
      dsOpen(id).then(() => anFocus(ds.cancel));
    }
  } catch (e) {
    if (e.code === 'model_missing') await dsMissing(inputs.language, e);
    else errors.textContent = dsPlain(e);
  } finally {
    dsBusy = false;
    dsValidate();
  }
}

// model_missing: the models list, read again, names the one model missing (both missing: the notice names them).
async function dsMissing(lang, e) {
  const list = await rpc('models.list').catch(() => null);
  if (list) installed = new Map(list.map((m) => [m.id, m]));
  const lacking = [...installed.values()].filter((m) => m.feature === 'design' && !m.installed);
  dsLacking.set(lang, lacking.length === 1
    ? `${dsLangs.get(lang) || lang} needs ${lacking[0].name} on this Mac. Download it once in Models, or choose another language.` : e.message);
}

function dsView(view) { // 'form' (the description) or 'job' (its three voices)
  ds.form.hidden = view !== 'form';
  ds.job.hidden = ds.new.hidden = view !== 'job';
  if (view !== 'job' && playKey?.startsWith('d:')) nr.player.pause();
  ds.error.textContent = ds.jobError.textContent = '';
  banner(ds.banner);
  dsValidate();
}

function dsIdle() {
  clearTimeout(dsTimer);
  dsId = dsData = null;
  dsView('form');
}

ds.new.addEventListener('click', (e) => { e.preventDefault(); dsId = null; location.hash = '#/design'; });

// The design can't be shown: back to the description, saying why.
function dsGone(why) {
  dsIdle();
  history.replaceState(null, '', '#/design');
  ds.error.textContent = why;
  anFocus(ds.text);
}

// A reload empties the form: put back what made the design on screen, so "Change the description" starts from it.
function dsFill(a) {
  if (ds.text.value.trim() || DS_CHOICES.some((k) => ds.form.elements[`ds-${k}`].value)) return;
  const p = dsJobInputs(a);
  ds.text.value = p.description;
  for (const k of DS_CHOICES) ds.form.elements[`ds-${k}`].value = p[k] || '';
  if (dsLangs.has(p.language)) ds.lang.value = p.language;
}

/* The job: polled every second while it runs */
async function dsOpen(id) {
  if (id !== dsId) { dsId = id; dsData = null; }
  clearTimeout(dsTimer);
  let a;
  try {
    a = await rpc('design.get', { id });
  } catch (e) {
    if (dsId !== id || current !== 'design') return;
    if (e.code !== 'offline') { dsGone(dsPlain(e)); return; }
    ds.message.textContent = 'Voice Studio isn’t responding. Trying again…';
    clearTimeout(dsTimer); // another call may have set one while this one waited
    dsTimer = setTimeout(() => dsOpen(id), 3000);
    return;
  }
  if (dsId !== id || current !== 'design') return;
  const live = ['queued', 'running'].includes(dsData?.status);
  if (!dsData) { // a design not on screen before: nothing of the last one stays
    dsPick = null;
    ds.saveForm.hidden = ds.saved.hidden = true;
    if (playKey?.startsWith('d:')) nr.player.pause();
    dsFill(a);
  }
  dsData = a;
  dsShow(a, live);
  if (a.status === 'queued' || a.status === 'running') {
    clearTimeout(dsTimer);
    dsTimer = setTimeout(() => dsOpen(id), 1000);
  }
}

function dsShow(a, live) {
  if (ds.job.hidden) dsView('job');
  const running = a.status === 'queued' || a.status === 'running', made = a.candidates.length;
  const next = [1, 2, 3].find((n) => !a.candidates.some((c) => c.n === n)); // the one being made
  ds.jobMeta.textContent = [dsLangs.get(a.language) || a.language, a.instruction].filter(Boolean).join(' · ');
  for (const li of ds.cands.children) dsRow(li, a, a.status === 'running' && !a.waiting ? next : 0);
  ds.run.hidden = !running;
  ds.after.hidden = running;
  let label = '';
  if (running) label = dsCancelling === a.id ? 'Cancelling…' : a.waiting || (a.status === 'queued' ? 'Starting' : `Generating voice ${next || 3} of 3`);
  else if (a.status === 'done') label = 'The voices are ready. Play each one, then use the one you like.';
  else if (a.status === 'cancelled') label = `Cancelled. ${made ? `${made} of 3 voices made.` : 'No voice was made.'}`;
  ds.bar.setAttribute('aria-label', running ? label : 'Generating');
  if (ds.message.textContent !== label) ds.message.textContent = label; // a live region: once per change
  setProgress(ds.bar, a.progress || 0);
  if (running && dsCancelling === a.id) ds.cancel.setAttribute('aria-disabled', 'true'); else ds.cancel.removeAttribute('aria-disabled');
  if (!running) dsCancelling = null;
  const err = a.status === 'error' ? dsPlain(a.error || { code: 'internal' }) : '';
  if (ds.jobError.textContent !== err) ds.jobError.textContent = err;
  dsValidate();
  if (live && !running) anFocus($('#h-ds-job')); // Cancel went away with the run row
}

// One row per voice, redrawn only when it changes, so a play button keeps its focus and its place.
function dsRow(li, a, making) {
  const n = Number(li.dataset.n), c = a.candidates.find((x) => x.n === n), saved = dsSaved.get(`${a.id}:${n}`) || '';
  const state = c ? 'ready' : n === making ? 'making' : ['queued', 'running'].includes(a.status) ? 'waiting' : 'none';
  const key = [a.id, state, saved].join(':');
  if (li.dataset.key === key) return;
  li.dataset.key = key;
  const act = li.contains(document.activeElement) && document.activeElement.dataset.act;
  const slot = h('span', { className: 'ds-slot' }, c ? playButton(`d:${a.id}:${n}`, `/api/design/${a.id}/candidate/${n}.wav`, `voice ${n}`)
    : h('span', { className: state === 'making' ? 'spinner' : 'dot' }));
  const meta = c ? [`${Number(c.duration_s).toFixed(1)} s`, saved && `Saved as “${saved}”`].filter(Boolean).join(' · ')
    : { making: 'Generating…', waiting: 'Waiting', none: 'Not generated' }[state];
  li.replaceChildren(slot, h('p', { className: 'ds-cand-text' }, h('span', { className: 'ds-cand-name', textContent: `Voice ${n}` }),
    h('span', { className: 'ds-cand-meta', textContent: meta })));
  if (c) {
    const use = h('button', { type: 'button', className: 'btn', textContent: 'Use this voice' });
    use.dataset.act = 'use';
    use.setAttribute('aria-label', `Use this voice, voice ${n}`);
    li.append(use);
  }
  if (act) $(`[data-act="${act}"]`, li)?.focus();
}

ds.job.addEventListener('click', (e) => {
  const b = e.target.closest('[data-act]');
  if (b?.dataset.act === 'play') togglePlay(b);
  else if (b?.dataset.act === 'use') dsUse(Number(b.closest('li').dataset.n));
});

// The engine stops between voices; the next poll sees "cancelled".
ds.cancel.addEventListener('click', async () => {
  if (ds.cancel.getAttribute('aria-disabled') === 'true' || !dsId || !dsData) return;
  const id = dsCancelling = dsId;
  dsShow(dsData, false);
  try {
    await rpc('design.cancel', { id });
  } catch (e) {
    dsCancelling = null;
    if (e.code !== 'not_found') announce(`That design didn’t stop. ${dsPlain(e)}`); // gone: dsOpen below says so
  }
  if (dsId === id) dsOpen(id);
});

/* Saving a voice: name and languages, then design.save */
// The name to start from: the description's first three words, without the punctuation after them.
function dsFirstWords(text) {
  const s = [...text.trim().split(/\s+/).slice(0, 3).join(' ')].slice(0, 40).join('').replace(/[\s\p{P}]+$/u, '');
  return s.charAt(0).toUpperCase() + s.slice(1);
}

function dsUse(n) {
  const a = dsData;
  if (dsSaveFor !== a.id) { // another design: a fresh name, and the language it was made in
    dsSaveFor = a.id;
    ds.name.value = '';
    ds.langs.replaceChildren(...[...dsLangs].map(([code, name]) => h('label', { className: 'chip' },
      h('input', { type: 'checkbox', name: 'ds-save-lang', value: code, checked: code === a.language }), name)));
  }
  dsPick = n;
  if (!ds.name.value.trim() || ds.name.value === dsAutoName) ds.name.value = dsAutoName = dsFirstWords(a.instruction);
  ds.saveTitle.textContent = `Save voice ${n}`;
  ds.saveForm.hidden = false;
  ds.saved.hidden = true;
  ds.saveError.textContent = '';
  dsSaveValidate();
  ds.name.focus();
  ds.name.select();
}

function dsSaveValidate() {
  ds.save.disabled = !ds.name.value.trim();
}
ds.saveForm.addEventListener('input', dsSaveValidate);

ds.saveForm.addEventListener('submit', async (e) => {
  e.preventDefault();
  dsSaveValidate();
  if (ds.save.disabled || ds.save.getAttribute('aria-disabled') === 'true') return;
  const id = dsId, n = dsPick, name = ds.name.value.trim();
  ds.save.setAttribute('aria-disabled', 'true');
  ds.save.textContent = 'Saving…';
  ds.saveError.textContent = '';
  try {
    const v = await rpc('design.save', { id, n, name, languages: [...ds.langs.querySelectorAll(':checked')].map((c) => c.value) });
    dsSaved.set(`${id}:${n}`, v.name);
    announce(`Saved “${v.name}” to the library.`);
    if (dsId !== id || current !== 'design') return;
    ds.name.value = dsAutoName = '';
    ds.saveForm.hidden = true;
    ds.savedText.innerHTML = CHECK;
    ds.savedText.append(`Saved “${v.name}” to the Voice Library.`);
    ds.library.dataset.voice = v.id;
    ds.saved.hidden = false;
    dsShow(dsData, false); // the row says what it was saved as
    ds.library.focus();
  } catch (err) {
    console.error(err);
    ds.saveError.textContent = err.code === 'bad_language' ? plain(err) : dsPlain(err);
  } finally {
    ds.save.removeAttribute('aria-disabled');
    ds.save.textContent = 'Save voice';
    dsSaveValidate();
  }
});
ds.library.addEventListener('click', () => { focusVoice = ds.library.dataset.voice; }); // its card takes focus there

/* Dub: a video or audio file → POST /api/dub → a background job of nine stages, polled with dub.get (its id is in the
   URL, so a reload picks it up) → the translation to check (dub.lines, saved as it is typed with dub.edit) → dub.speak →
   the dubbed file and its exports. "Edit lines" after it is done reopens the same table; only changed lines are spoken
   again. */
const du = { notice: $('#du-notice'), banner: $('#du-banner'), form: $('#du-form'), file: $('#du-file'), fileName: $('#du-file-name'),
  target: $('#du-target'), targetHint: $('#du-target-hint'), spoken: $('#du-spoken'), check: $('#du-check'), consent: $('#du-consent'),
  go: $('#du-go'), estimate: $('#du-estimate'), long: $('#du-long'), upload: $('#du-upload'), uploadBar: $('#du-upload-bar'),
  uploadMessage: $('#du-upload-message'), uploadCancel: $('#du-upload-cancel'), error: $('#du-error'), recent: $('#du-recent'),
  list: $('#du-list'), job: $('#du-job'), jobMeta: $('#du-job-meta'), stages: $('#du-stages'), message: $('#du-message'),
  run: $('#du-run'), bar: $('#du-progress'), cancel: $('#du-cancel'), stop: $('#du-stop'), resume: $('#du-resume'),
  jobError: $('#du-job-error'), result: $('#du-result'), meta: $('#du-meta'), video: $('#du-video'), audioLabel: $('#du-audio-label'),
  audio: $('#du-audio'), original: $('#du-original'), stale: $('#du-stale'), overruns: $('#du-overruns'),
  overrunsText: $('#du-overruns-text'), warnings: $('#du-warnings'), resultError: $('#du-result-error'), review: $('#du-review'),
  speakers: $('#du-speakers'), lines: $('#du-lines'), only: $('#du-only'), onlyLabel: $('#du-only-label'), none: $('#du-none'),
  reviewError: $('#du-review-error'), speak: $('#du-speak'), retarget: $('#du-retarget'), retargetLang: $('#du-retarget-lang'),
  retargetError: $('#du-retarget-error'), new: $('#du-new') };
const DU_MAX_S = 3600; // the engine refuses longer files once it has read them: say so before a 4 GB upload
const DU_STAGES = { decode: 'Reading the file', separate: 'Separating voices from the background', speakers: 'Finding the speakers',
  transcribe: 'Transcribing', voices: 'Copying each speaker’s voice', translate: 'Translating', review: 'Checking the translation',
  speak: 'Making the new speech', mix: 'Mixing' };
const DU_STATUS = { queued: 'Waiting', running: 'Dubbing', review: 'Ready to check', done: 'Done', cancelled: 'Cancelled', error: 'Didn’t finish' };
const DU_PLAIN = {
  file_too_large: AN_PLAIN.file_too_large,
  too_long: 'That file is longer than 60 minutes. Trim it, or split it and dub each part.',
  no_speech: 'No one speaks in this file, so there is nothing to dub.',
  consent_required: 'Confirm you have the right to re-voice the people in this file.',
  bad_language: 'Voice Studio can’t dub into that language. Choose another one.',
  same_language: 'The file is already in that language. Choose another language to dub into.',
  interrupted: 'Voice Studio was closed while this dub ran. Resume it to go on.',
  internal: 'Something went wrong while dubbing. Resume to try again, or try another file.',
  busy: 'This dub is still running. Wait for it to finish, or cancel it.',
  not_ready: 'That part of the dub isn’t ready yet. Wait for the translation to finish.',
  text_too_long: 'Use a translation of 1,000 characters or fewer.',
};
// The engine's own sentences for these codes: they name the models, the voice or the missing file
const duPlain = (e) => (['model_missing', 'not_found', 'cannot_resume', 'mux_failed'].includes(e.code) ? e.message : DU_PLAIN[e.code] || plain(e));
const duPlayers = [du.video, du.audio, du.original];
let duId = null;         // the dub on screen (its id is in the URL too)
let duData = null;       // what dub.get last said about it
let duLines = null;      // what dub.lines last said, while the lines table is open
let duTimer = null;      // the next poll
let duSeq = 0;           // the latest visit to the page: an older one's late answers are dropped
let duView = '';         // 'form', 'job', 'review' or 'result': what the page shows
let duFile = null;       // the file to upload: { file, seconds } (seconds as the browser reads them, 0 until then)
let duUpload = null;     // the upload in flight (XMLHttpRequest)
let duBusy = false;      // a dub.speak, dub.resume or dub.retarget in flight
let duCancelling = null; // id of the dub whose Cancel was pressed
let duEditing = false;   // the lines table is open under a finished dub ("Edit lines")
let duV = 0;             // changes whenever the job may have rewritten its audio: a new URL, so no old take is played
let duLangs = new Map(); // code -> what tts.languages says about it: the languages a dub can be made in
const duPending = { lines: new Map(), names: new Map() }; // typed, not saved yet: line n -> translation, speaker -> name
let duSaveTimer = null;
let duSaving = Promise.resolve(true); // dub.edit calls, one at a time; resolves to whether the last typed changes landed

const duLabel = (l) => l.name + (l.backend === 'torch' ? ' (slower, higher quality)' : '') + (l.quality === 'limited' ? ' (limited quality)' : '');
const duName = (code) => duLangs.get(code)?.name || langName(code);
// From measured speeds: separation, transcription and mixing (1.7), translation (1.0: the translator alone takes about
// as long as the audio, check batch 2), then speech (slower on torch)
const duSeconds = (d, target) => d * (2.7 + (duLangs.get(target)?.backend === 'torch' ? 4.6 : 1.0)) + 30;

async function duEnter(id, fromElsewhere) {
  if (!id && duId && fromElsewhere) { history.replaceState(null, '', `#/dub/${duId}`); id = duId; } // back from another tool
  const seq = ++duSeq;
  const failed = await duLoad(); // the voices first: the speakers' voice lists offer them
  if (seq !== duSeq || current !== 'dub') return;
  await (id ? duOpen(id) : duIdle());
  if (failed) duLoadBanner(failed); // after the view, which clears the banner
}

// Leaving the page saves what was typed; nothing plays or polls unseen.
function duLeave() {
  clearTimeout(duTimer);
  duFlush();
  for (const p of duPlayers) p.pause();
}

// The languages (filled in once), the models (for the notice) and the voices; says what went wrong, if anything.
async function duLoad() {
  let failed = '';
  try {
    const [langs, list, vs] = await Promise.all([rpc('tts.languages'), rpc('models.list'), rpc('library.list'), fillLanguages()]);
    installed = new Map(list.map((m) => [m.id, m]));
    voices = vs;
    if (!duLangs.size) du.target.append(...langs.map((l) => h('option', { value: l.code, textContent: duLabel(l) })));
    duLangs = new Map(langs.map((l) => [l.code, l]));
  } catch (e) { failed = `Dub didn’t load. ${plain(e)}`; }
  duValidate();
  return failed;
}
const duLoadBanner = (failed) => banner(du.banner, failed, () => { $('#h-dub').focus(); duLoad().then(duLoadBanner); });

function duValidate() {
  const lacking = (ids) => ids.filter((id) => installed.has(id) && !installed.get(id).installed);
  const l = duLangs.get(du.target.value);
  const core = lacking([...installed.values()].filter((m) => ['analyze', 'translate'].includes(m.feature) || m.id === WHISPER).map((m) => m.id));
  const all = [...core, ...(l ? lacking(l.models) : [])];
  const names = listOf(all.map((id) => installed.get(id).name));
  const translator = all.map((id) => installed.get(id)).find((m) => m.feature === 'translate');
  const need = !all.length ? '' : core.length || all.some((id) => id !== 'chatterbox-multilingual')
    ? `Dub needs ${names} on this Mac. Download ${all.length > 1 ? 'them' : 'it'} once in Models; after that it works offline.${translator ? ` The translator is a ${bytes(translator.approx_bytes)} download.` : ''}`
    : `${l.name} needs ${names} on this Mac. Download it once in Models, or choose another language.`;
  du.targetHint.textContent = !l ? '' : [l.backend === 'torch' ? `${l.name} uses the slower, higher-quality engine.`
    : l.quality === 'limited' ? `${l.name} speech is of limited quality: some words may be hard to follow.` : '',
  l.translation === 'limited' ? `Translations into ${l.name} are often wrong, so check each line before speech is made.` : '']
    .filter(Boolean).join(' ');
  du.targetHint.hidden = !du.targetHint.textContent;
  const f = duFile?.file, secs = duFile?.seconds || 0;
  const problem = !f ? '' : f.size > MAX_ANALYZE ? DU_PLAIN.file_too_large : secs > DU_MAX_S ? DU_PLAIN.too_long
    : du.spoken.value && du.spoken.value === du.target.value ? DU_PLAIN.same_language : '';
  if (du.error.dataset.problem !== problem) du.error.textContent = du.error.dataset.problem = problem; // an alert: once per change
  du.estimate.textContent = secs && l && !all.length && !problem && !duUpload ? `About ${about(duSeconds(secs, l.code))} to dub` : '';
  du.long.hidden = !(secs > 1800 && !problem);
  du.go.disabled = !f || !l || !du.consent.checked || !!problem || !!duUpload;
  du.go.setAttribute('aria-disabled', all.length > 0); // still reachable, described by the notice: why it can't run
  if (du.notice.dataset.need === need) return;
  du.notice.dataset.need = need;
  du.notice.replaceChildren(...(need ? [h('div', { className: 'notice' }, h('p', { textContent: need }),
    h('a', { className: 'btn', href: '#/models', textContent: 'Open Models' }))] : []));
}
for (const el of [du.target, du.spoken, du.consent]) el.addEventListener('change', duValidate);

du.file.addEventListener('change', () => {
  const f = du.file.files[0];
  du.fileName.textContent = f ? `${f.name} · ${bytes(f.size)}` : '';
  duFile = f ? { file: f, seconds: 0 } : null;
  if (f && f.size <= MAX_ANALYZE) { // its length, for the estimate, if this browser can read the file
    const pick = duFile, url = URL.createObjectURL(f), probe = h('video', { preload: 'metadata', muted: true });
    probe.onloadedmetadata = () => {
      URL.revokeObjectURL(url);
      if (duFile === pick && Number.isFinite(probe.duration)) { pick.seconds = probe.duration; duValidate(); }
    };
    probe.onerror = () => URL.revokeObjectURL(url);
    probe.src = url;
  }
  duValidate();
});

function duSetView(view) { // 'form' (a new file), 'job' (running or stopped), 'review' (the translation to check) or 'result'
  if (duView === view) return;
  duView = view;
  du.form.hidden = view !== 'form';
  if (view !== 'form') du.recent.hidden = true;
  du.job.hidden = view !== 'job';
  du.result.hidden = view !== 'result';
  du.review.hidden = view !== 'review'; // a finished or stopped dub opens it under its own panel (duShowReview)
  du.retarget.hidden = true;
  du.new.hidden = view === 'form';
  for (const p of duPlayers) p.pause();
  if (playKey?.startsWith('u:')) nr.player.pause();
  du.error.textContent = du.error.dataset.problem = '';
  for (const e of [du.jobError, du.resultError, du.reviewError, du.retargetError]) e.textContent = '';
  banner(du.banner);
  duValidate();
}

function duIdle() {
  clearTimeout(duTimer);
  duFlush();
  duId = duData = duLines = null;
  duEditing = false;
  duSetView('form');
  duRecent();
}

du.new.addEventListener('click', (e) => { e.preventDefault(); duFlush(); duId = null; location.hash = '#/dub'; });

/* The upload */
function duUploading(xhr) {
  duUpload = xhr;
  du.upload.hidden = !xhr;
  du.go.hidden = du.file.disabled = !!xhr;
  duValidate();
}

// XMLHttpRequest, not fetch, for the upload's progress; abort() is Cancel. The choices go in the query string, so the
// engine checks them before it reads a byte of the file. The answer is the new dub's id.
du.form.addEventListener('submit', (e) => {
  e.preventDefault();
  if (du.go.disabled || du.go.getAttribute('aria-disabled') === 'true' || duUpload) return;
  const file = duFile.file, xhr = new XMLHttpRequest(), form = new FormData();
  const query = new URLSearchParams({ target: du.target.value, spoken: du.spoken.value, review: du.check.checked ? '1' : '0', consent: '1' });
  const step = (label, f) => {
    du.uploadBar.setAttribute('aria-label', label);
    if (du.uploadMessage.textContent !== label) du.uploadMessage.textContent = label;
    setProgress(du.uploadBar, f);
  };
  xhr.upload.onprogress = (ev) => { if (ev.lengthComputable) step('Uploading', ev.loaded / ev.total); };
  xhr.upload.onload = () => step('Starting', 1);
  xhr.onload = () => {
    if (duUpload !== xhr) return;
    duUploading(null);
    let body = {};
    try { body = JSON.parse(xhr.responseText); } catch { /* below */ }
    if (xhr.status === 201 && body.id) {
      du.file.value = du.fileName.textContent = '';
      du.consent.checked = false; // the right to re-voice is for one file
      duFile = null;
      duValidate();
      duSwitch(body.id);
      announce(`Dubbing “${file.name}”…`);
      if (current !== 'dub') return; // the page shows it on the way back
      history.replaceState(null, '', `#/dub/${body.id}`);
      duOpen(body.id).then(() => anFocus(du.cancel));
      return;
    }
    const err = new Failure(body.error || { code: xhr.status === 413 ? 'file_too_large' : 'offline' });
    if (err.code === 'model_missing') duLoad();
    du.error.textContent = duPlain(err);
    anFocus(du.go);
  };
  xhr.onerror = () => { if (duUpload === xhr) { duUploading(null); du.error.textContent = plain({ code: 'offline' }); anFocus(du.go); } };
  xhr.onabort = () => { if (duUpload === xhr) { duUploading(null); announce('Upload cancelled.'); anFocus(du.go); } };
  form.append('file', file);
  du.error.textContent = du.error.dataset.problem = '';
  duUploading(xhr);
  step('Uploading', 0);
  du.uploadCancel.focus();
  xhr.open('POST', `/api/dub?${query}`);
  xhr.send(form);
});
du.uploadCancel.addEventListener('click', () => duUpload?.abort());

/* Recent dubs, under the form */
let duRecentTimer = null, duRecentShown = '';
async function duRecent(focusAt) {
  clearTimeout(duRecentTimer);
  const list = await rpc('dub.list').catch(() => null);
  if (!list || current !== 'dub' || duId) return;
  if (list.some((a) => a.status === 'queued' || a.status === 'running')) duRecentTimer = setTimeout(duRecent, 3000);
  du.recent.hidden = !list.length;
  if (focusAt === undefined && JSON.stringify(list) === duRecentShown) return;
  duRecentShown = JSON.stringify(list);
  const had = document.activeElement?.closest?.('#du-list li'), hadButton = document.activeElement?.matches('.btn');
  du.list.replaceChildren(...list.map((a) => {
    const del = h('button', { type: 'button', className: 'btn btn-quiet btn-danger', textContent: 'Move to Trash', onclick: () => duTrash(a) });
    del.setAttribute('aria-label', `Move to Trash, ${a.file_name}`);
    const li = h('li', { className: 'history-item' }, h('time', { dateTime: a.created_at, textContent: when(Date.parse(a.created_at)) }),
      h('p', { className: 'history-text' }, h('a', { className: 'an-open', href: `#/dub/${a.id}`, textContent: a.file_name }),
        h('span', { className: 'an-state', textContent: ` · ${duName(a.target)} · ${DU_STATUS[a.status] || a.status}` })),
      h('div', { className: 'history-actions' }, del));
    li.dataset.id = a.id;
    return li;
  }));
  if (focusAt !== undefined) ($(`li:nth-child(${Math.min(focusAt + 1, list.length)}) .btn`, du.list) || du.file).focus();
  else if (had) { const row = $(`li[data-id="${had.dataset.id}"]`, du.list); ((!hadButton && $('.an-open', row || du.list)) || $('.btn', row || du.list) || du.file).focus(); }
}

async function duTrash(a) {
  if (!(await confirmDialog(`Move “${a.file_name}” to the Trash?`, 'Its translation, voices and dubbed audio leave Voice Studio. Files you exported stay where you saved them.',
    'Keep dub', 'Move to Trash'))) return;
  const at = [...du.list.children].findIndex((li) => li.contains(document.activeElement));
  try {
    await rpc('dub.delete', { id: a.id });
    announce(`Moved “${a.file_name}” to the Trash.`);
  } catch (e) { announce(e.code === 'not_found' ? `“${a.file_name}” is no longer on this Mac.` : `“${a.file_name}” wasn’t moved to the Trash. ${plain(e)}`); }
  duRecent(Math.max(0, at));
}

// Another dub on screen: what was typed for the last one is saved, and none of its rows stay.
function duSwitch(id) {
  duFlush();
  duId = id;
  duData = duLines = null;
  duEditing = false;
  du.lines.replaceChildren();
  du.speakers.replaceChildren();
  du.lines.dataset.dub = du.speakers.dataset.key = '';
}

/* The job: polled every second while it runs */
async function duOpen(id) {
  if (id !== duId) duSwitch(id);
  clearTimeout(duTimer);
  let a;
  try {
    a = await rpc('dub.get', { id });
  } catch (e) {
    if (duId !== id || current !== 'dub') return;
    if (e.code === 'not_found') { duGone('That dub is no longer on this Mac. Dubs are moved to the Trash after 7 days.'); return; }
    if (e.code !== 'offline') { duGone(duPlain(e)); return; }
    du.message.textContent = 'Voice Studio isn’t responding. Trying again…';
    clearTimeout(duTimer); // another call may have set one while this one waited
    duTimer = setTimeout(() => duOpen(id), 3000);
    return;
  }
  if (duId !== id || current !== 'dub') return;
  const live = ['queued', 'running'].includes(duData?.status);
  if (!duData || live) duV = Date.now(); // first sight, or it ran since: its takes and mix may be new
  duData = a;
  if (a.status === 'queued' || a.status === 'running') {
    duRunning(a);
    clearTimeout(duTimer);
    duTimer = setTimeout(() => duOpen(id), 1000);
    return;
  }
  duCancelling = null;
  if (a.status === 'review') duReview(a, live);
  else if (a.status === 'done') duResult(a, live);
  else duStopped(a, live);
}

// The dub can't be shown: back to the form, saying why.
function duGone(why) {
  duIdle();
  history.replaceState(null, '', '#/dub');
  du.error.textContent = why;
  anFocus(du.file);
}

function duHideReview() {
  if (!du.review.hidden && playKey?.startsWith('u:')) nr.player.pause();
  du.review.hidden = true;
}

const duJobMeta = (a, estimate) => [a.language && a.language !== a.target ? `${langName(a.language)} to ${duName(a.target)}` : `Into ${duName(a.target)}`,
  a.duration_s && clock(a.duration_s), estimate && a.duration_s && `About ${about(duSeconds(a.duration_s, a.target))} for this file`].filter(Boolean).join(' · ');

function duRunning(a) {
  duSetView('job');
  duHideReview(); // resumed or speaking again: nothing to change while it runs
  du.retarget.hidden = du.stop.hidden = true;
  du.run.hidden = false;
  if (du.jobError.textContent) du.jobError.textContent = '';
  const stopping = duCancelling === a.id;
  $('#h-du-job').textContent = a.file_name;
  du.jobMeta.textContent = duJobMeta(a, true);
  markSteps(du.stages, a.status === 'queued' ? -1 : Object.keys(DU_STAGES).indexOf(a.stage));
  const label = stopping ? 'Cancelling…' : a.waiting || (a.status === 'queued' ? 'Starting' : DU_STAGES[a.stage] || 'Dubbing');
  du.bar.setAttribute('aria-label', label);
  if (du.message.textContent !== label) du.message.textContent = label; // a live region: once per change
  setProgress(du.bar, a.progress || 0);
  if (stopping) du.cancel.setAttribute('aria-disabled', 'true'); else du.cancel.removeAttribute('aria-disabled');
}

// The engine stops between lines, or at the end of the step it is on; the next poll sees "cancelled".
du.cancel.addEventListener('click', async () => {
  if (du.cancel.getAttribute('aria-disabled') === 'true' || !duId || !duData) return;
  const id = duCancelling = duId;
  duRunning(duData);
  try {
    await rpc('dub.cancel', { id });
  } catch (e) {
    duCancelling = null;
    if (e.code !== 'not_found') announce(`That dub didn’t stop. ${duPlain(e)}`); // gone: duOpen below says so
  }
  if (duId === id) duOpen(id);
});

// Cancelled, interrupted or failed: why, and the way on (Resume, another language, or only a new file).
function duStopped(a, live) {
  duSetView('job');
  const code = a.status === 'cancelled' ? 'cancelled' : a.error?.code || 'internal';
  du.run.hidden = true;
  du.stop.hidden = ['no_speech', 'unreadable_audio', 'too_long', 'same_language'].includes(code);
  $('#h-du-job').textContent = a.file_name;
  du.jobMeta.textContent = duJobMeta(a, false);
  markSteps(du.stages, Object.keys(DU_STAGES).indexOf(a.stage)); // the stage it stopped in
  const label = code === 'cancelled' ? 'Cancelled. Resume it to go on from where it stopped.' : '';
  if (du.message.textContent !== label) du.message.textContent = label;
  const why = code === 'cancelled' ? '' : code === 'same_language' ? `They already speak ${duName(a.target)}. Choose another language to dub into.`
    : code === 'not_found' ? `${a.error.message} Choose another voice for that speaker below, then press Generate speech.`
      : duPlain(a.error || { code });
  if (du.jobError.textContent !== why) du.jobError.textContent = why;
  du.retarget.hidden = code !== 'same_language';
  if (code === 'same_language') duRetargetFill(a);
  if (code === 'not_found') duShowReview(); else duHideReview();
  if (!live) return;
  anFocus($('#h-du-job'));
  announce(code === 'cancelled' ? 'Dub cancelled.' : 'The dub didn’t finish.');
}

du.resume.addEventListener('click', () => duAct('dub.resume', {}, du.jobError, 'Resuming the dub…'));

// dub.speak, dub.resume and dub.retarget each start the job again; the page then follows it.
async function duAct(method, params, errors, started) {
  if (duBusy || !duId) return;
  const id = duId;
  duBusy = true;
  errors.textContent = '';
  try {
    await rpc(method, { id, ...params });
  } catch (e) {
    if (duId !== id) return;
    if (e.code === 'model_missing') duLoad();
    errors.textContent = duPlain(e);
    return;
  } finally { duBusy = false; }
  duEditing = false;
  duCancelling = null;
  announce(started);
  if (duId === id && current === 'dub') duOpen(id).then(() => anFocus(du.cancel));
}

/* Checking the translation: speakers (name, voice) and the lines table, saved 800 ms after typing stops */
async function duReview(a, live) {
  duSetView('review');
  du.retarget.hidden = false;
  duRetargetFill(a);
  await duShowReview();
  if (!live || duId !== a.id) return;
  anFocus($('#h-du-review'));
  announce('The translation is ready to check.');
}

// The speakers and the lines, read again from the engine, under whatever the page shows.
async function duShowReview() {
  const id = duId;
  let lines;
  try {
    lines = await rpc('dub.lines', { id });
  } catch (e) {
    if (duId !== id) return;
    du.review.hidden = false;
    du.reviewError.textContent = `The lines didn’t load. ${duPlain(e)}`;
    return;
  }
  if (duId !== id || current !== 'dub') return;
  duLines = lines;
  du.review.hidden = false;
  du.reviewError.textContent = '';
  for (const s of du.lines.querySelectorAll('.du-saved')) s.textContent = '';
  duSpeakersFill();
  if (du.lines.dataset.dub === id && du.lines.children.length === lines.length) duLinesFill();
  else {
    du.lines.dataset.dub = id;
    du.lines.replaceChildren(...lines.map(duLineRow));
  }
  duFilter();
}

// One row per speaker, made once per dub; what changes is filled in place, so a name being typed keeps its caret.
function duSpeakersFill() {
  const list = duData.speakers || [], key = `${duId}:${list.map((s) => s.id).join()}`;
  if (du.speakers.dataset.key !== key) {
    du.speakers.dataset.key = key;
    du.speakers.replaceChildren(...list.map((s) => {
      const k = s.id, sel = h('select', { id: `du-voice-${k}` });
      sel.setAttribute('aria-describedby', `du-hint-${k}`);
      const li = h('li', { className: 'du-speaker' }, h('span', { className: 'spk-dot' }),
        h('label', { className: 'visually-hidden', htmlFor: `du-name-${k}`, textContent: `Name of speaker ${k}` }),
        h('input', { type: 'text', id: `du-name-${k}`, className: 'du-name', maxLength: 40, autocomplete: 'off', spellcheck: false }),
        h('span', { className: 'du-speaker-meta' }),
        h('div', { className: 'du-voice' }, h('label', { htmlFor: sel.id, textContent: 'Voice' }), sel, playButton(`u:v${k}`, '', 'voice')),
        h('p', { className: 'an-warn du-voice-hint', id: `du-hint-${k}` }));
      li.dataset.id = k;
      li.style.setProperty('--spk', spk(k));
      return li;
    }));
  }
  [...du.speakers.children].forEach((li, i) => duFillSpeaker(li, list[i]));
}

function duFillSpeaker(li, s) {
  const k = s.id, name = $('.du-name', li), sel = $('select', li), hint = $('.du-voice-hint', li);
  if (document.activeElement !== name && !duPending.names.has(k)) name.value = s.name;
  $('.du-speaker-meta', li).textContent = `${clock(s.talk_s)} of speech · ${s.lines} ${s.lines === 1 ? 'line' : 'lines'}`;
  // Their own voice when there is a sample of it; another speaker's (a merge the person makes); Studio Default; the library
  const own = [...(s.reference_s != null ? [['own', 'Their own voice']] : []),
    ...duData.speakers.filter((o) => o.id !== k && o.reference_s != null).map((o) => [`speaker:${o.id}`, `${o.name}’s voice`]),
    ['default', 'Studio Default']];
  const lib = voices.map((v) => [v.id, v.name]), known = [...own, ...lib].some(([v]) => v === s.voice);
  sel.replaceChildren(...own.map(([value, textContent]) => h('option', { value, textContent })),
    ...(lib.length ? [h('optgroup', { label: 'Voice Library' }, ...lib.map(([value, textContent]) => h('option', { value, textContent })))] : []),
    ...(known ? [] : [h('option', { value: s.voice, textContent: 'A voice no longer in the library' })]));
  sel.value = s.voice;
  duVoicePlay(li, s);
  hint.textContent = s.reference_s == null ? 'Not enough clean speech to copy this voice. Choose a voice.'
    : sel.value === 'own' && s.reference_s < 10 ? 'Short sample: the copy may be less close.' : '';
  hint.hidden = !hint.textContent;
}

// The play button beside a speaker's voice plays that voice's sample; Studio Default has none to play.
function duVoicePlay(li, s) {
  const k = s.id, v = $('select', li).value, b = $('.play', li), base = `/api/dub/${duId}`;
  const url = v === 'own' ? `${base}/ref/${k}.wav` : v.startsWith('speaker:') ? `${base}/ref/${v.slice(8)}.wav`
    : voices.some((x) => x.id === v) ? `/api/voices/${encodeURIComponent(v)}/audio` : '';
  const key = `u:v${k}:${v}`;
  if (playKey?.startsWith(`u:v${k}:`) && playKey !== key) nr.player.pause();
  Object.assign(b.dataset, { key, url, label: `the voice chosen for ${s.name}` });
  if (url) b.removeAttribute('aria-disabled'); else b.setAttribute('aria-disabled', 'true');
  paintPlay(b);
}

du.speakers.addEventListener('input', (e) => {
  if (!e.target.matches('.du-name')) return;
  duPending.names.set(Number(e.target.closest('li').dataset.id), e.target.value);
  duQueue();
});
du.speakers.addEventListener('change', (e) => {
  if (!e.target.matches('select')) return;
  const li = e.target.closest('li'), s = duData.speakers.find((x) => x.id === Number(li.dataset.id));
  duVoicePlay(li, s);
  duVoice(s.id, e.target.value);
});

// A voice is saved as soon as it is chosen; refused, the list goes back to what the engine has.
function duVoice(k, voice) {
  const id = duId;
  duSaving = duSaving.then(async (ok) => {
    try {
      const r = await rpc('dub.edit', { id, speakers: [{ id: k, voice }] });
      if (duId === id) duData.stale = r.stale;
    } catch (e) {
      if (duId === id) du.reviewError.textContent = `That voice wasn’t chosen. ${duPlain(e)}`;
    }
    if (duId === id) await duRefresh(true);
    return ok;
  });
}

function duLineRow(l) {
  const n = l.n, ta = h('textarea', { id: `du-t-${n}`, rows: 2, maxLength: 1000, value: duPending.lines.get(n) ?? l.translation ?? '' });
  ta.dataset.n = n;
  ta.setAttribute('aria-describedby', `du-flag-${n}`);
  // the engine serves at most 30 s of the original, inside it: a last word's end (16 kHz, to the ms) can pass duration_s
  const end = Math.min(l.end, l.start + 30, duData.duration_s);
  const tr = h('tr', {},
    h('td', { className: 'du-time' }, h('div', { className: 'du-at' },
      playButton(`u:o${n}`, `/api/dub/${duId}/audio?start=${l.start}&end=${end}`, `the original of line ${n}`), clock(l.start))),
    h('td', { className: 'du-who' }),
    h('td', { className: 'du-orig' }, h('p', { lang: duData.language || '', textContent: l.text })),
    h('td', { className: 'du-trans' }, h('label', { className: 'visually-hidden', htmlFor: ta.id, textContent: `Translation of line ${n}` }), ta,
      h('div', { className: 'du-note' }, h('p', { className: 'du-flag', id: `du-flag-${n}` }), h('span', { className: 'du-saved' }))),
    h('td', { className: 'du-dub' }));
  tr.dataset.n = n;
  duFillLine(tr, l);
  return tr;
}

// What the engine says about a line: who speaks it, whether it needs checking, and its new speech once spoken. The
// translation box is only rewritten while nobody is typing in it.
function duFillLine(tr, l) {
  const n = l.n, s = duData.speakers?.find((x) => x.id === l.speaker), ta = $('textarea', tr);
  tr.children[1].replaceChildren(h('span', { className: 'seg-speaker' }, h('span', { className: 'spk-dot' }), s?.name || `Speaker ${l.speaker}`));
  tr.style.setProperty('--spk', spk(l.speaker));
  ta.lang = duData.target; // a dub into another language keeps its rows
  if (document.activeElement !== ta && !duPending.lines.has(n) && ta.value !== (l.translation ?? '')) ta.value = l.translation ?? '';
  const flag = duFlag(l), p = $('.du-flag', tr);
  p.textContent = flag.text;
  p.className = `du-flag ${flag.check ? 'an-warn' : 'quiet'}`;
  tr.dataset.check = flag.check ? '1' : '';
  const cell = tr.children[4], old = cell.firstChild?.dataset.key, key = l.spoken ? `u:d${n}:${duV}` : undefined;
  if (old === key) return;
  if (playKey && playKey === old) nr.player.pause();
  cell.replaceChildren(...(l.spoken ? [playButton(key, `/api/dub/${duId}/line/${n}.wav?v=${duV}`, `the new speech of line ${n}`)] : []));
}

function duFlag(l) {
  const s = (x) => Number(x || 0).toFixed(1);
  if (l.flag === 'empty') return { check: true, text: l.failed ? 'Not translated: type a translation, or leave it empty to drop the line.' : 'Empty: this line is left out of the dub.' };
  if (l.flag === 'over') return { check: true, text: `Too long by ${s(l.over_s)} s: the next lines start late. Shorten it.` };
  if (l.flag === 'long') return { check: true, text: `Probably too long for its time (about ${s(l.est_s)} s for ${s(l.room_s)} s).` };
  if (l.skipped === 'unspeakable') return { check: true, text: 'Voice Studio couldn’t speak this line. Change its text.' };
  return { check: false, text: l.spoken && l.late_s >= 0.05 ? `Starts ${s(l.late_s)} s late` : '' }; // of the take it has now
}

function duLinesFill() {
  const rows = du.lines.children;
  duLines.forEach((l, i) => { if (rows[i]?.dataset.n === String(l.n)) duFillLine(rows[i], l); });
  du.onlyLabel.textContent = `Only lines to check (${duLines.filter((l) => duFlag(l).check).length})`;
}

// "Only lines to check" hides the others when it is ticked; a line fixed while it is on stays until it is ticked again.
function duFilter() {
  if (!duLines) return; // the lines didn't load
  du.onlyLabel.textContent = `Only lines to check (${duLines.filter((l) => duFlag(l).check).length})`;
  let shown = 0;
  for (const tr of du.lines.children) { tr.hidden = du.only.checked && !tr.dataset.check; shown += !tr.hidden; }
  du.none.hidden = !(du.only.checked && !shown);
}
du.only.addEventListener('change', duFilter);

du.lines.addEventListener('input', (e) => {
  if (!e.target.matches('textarea')) return;
  duPending.lines.set(Number(e.target.dataset.n), e.target.value);
  $('.du-saved', e.target.closest('tr')).textContent = '';
  duQueue();
});

function duQueue() {
  clearTimeout(duSaveTimer);
  duSaveTimer = setTimeout(duFlush, 800);
}

// Sends what was typed (translations and names) in one dub.edit, after any save already on its way; as the page goes
// away (`leaving`), at once and kept alive: a save queued behind another would never start.
function duFlush(leaving) {
  clearTimeout(duSaveTimer);
  const id = duId, lines = [...duPending.lines].map(([n, translation]) => ({ n, translation }));
  const speakers = [...duPending.names].map(([k, name]) => ({ id: k, name }));
  duPending.lines.clear();
  duPending.names.clear();
  if (id && (lines.length || speakers.length)) duSaving = leaving ? duEdit(id, lines, speakers, true) : duSaving.then(() => duEdit(id, lines, speakers));
  return duSaving;
}
addEventListener('pagehide', () => duFlush(true)); // a reload or a closed tab within 800 ms of the last key
// The Mac app's Quit, which fires no pagehide, waits for this before it stops the engine. In turn, so no older save
// lands after it, and not kept alive: the page stays open, and keepalive refuses a body over 64 KB
function beforeQuit() { return duFlush(); }

async function duEdit(id, lines, speakers, keepalive) {
  try {
    const r = await rpc('dub.edit', { id, ...(lines.length ? { lines } : {}), ...(speakers.length ? { speakers } : {}) }, null, { keepalive });
    if (duId !== id) return true;
    duData.stale = r.stale;
    du.reviewError.textContent = '';
    for (const { n } of lines) {
      const tr = du.lines.querySelector(`tr[data-n="${n}"]`);
      if (tr && !duPending.lines.has(n)) $('.du-saved', tr).textContent = 'Saved';
    }
    await duRefresh(speakers.length > 0);
    return true;
  } catch (e) {
    if (duId !== id) return false;
    // Kept for the next save (the next key, or Generate speech), unless newer text replaced them
    for (const { n, translation } of lines) if (!duPending.lines.has(n)) duPending.lines.set(n, translation);
    for (const { id: k, name } of speakers) if (!duPending.names.has(k)) duPending.names.set(k, name);
    du.reviewError.textContent = `Your changes weren’t saved. ${duPlain(e)}`;
    return false;
  }
}

// After a save: the lines' flags and takes, and after a speaker change, the speakers (names, voices) too.
async function duRefresh(withSpeakers) {
  const id = duId;
  const [lines, a] = await Promise.all([rpc('dub.lines', { id }), withSpeakers ? rpc('dub.get', { id }) : null]).catch(() => []);
  if (duId !== id || !lines) return;
  if (a) { duData = a; duSpeakersFill(); }
  duLines = lines;
  duLinesFill();
  du.stale.hidden = !(duData.status === 'done' && duData.stale);
}

// Generate speech: what was typed is saved first; a save that fails stops it (the reason is under the table).
async function duSpeak(errors) {
  if (duBusy || !(await duFlush())) return;
  duAct('dub.speak', {}, errors, 'Making the new speech…');
}
du.speak.addEventListener('click', () => duSpeak(du.reviewError));
$('#du-stale-speak').addEventListener('click', () => duSpeak(du.resultError));

/* Done: the dubbed file, the original, exports, and what to check */
function duResult(a, live) {
  duSetView('result');
  const base = `/api/dub/${a.id}`, n = a.speakers?.length || 0, media = a.video ? du.video : du.audio, src = `${base}/result?v=${duV}`;
  $('#h-du-result').textContent = a.file_name;
  du.meta.textContent = [`${langName(a.language)} to ${duName(a.target)}`, `${n} ${n === 1 ? 'speaker' : 'speakers'}`, clock(a.duration_s)].join(' · ');
  du.video.hidden = !a.video;
  du.audio.hidden = du.audioLabel.hidden = !!a.video;
  if (media.getAttribute('src') !== src) media.src = src;
  if (du.original.getAttribute('src') !== `${base}/input.wav`) du.original.src = `${base}/input.wav`;
  for (const l of du.result.querySelectorAll('[data-du]')) { // plain links: a dub's MP4 can be gigabytes, never held in the page
    const f = l.dataset.du;
    l.hidden = f === 'mp4' && !a.video;
    l.href = `${base}/${['srt', 'vtt'].includes(f) ? 'subtitles' : 'export'}?format=${f}&v=${duV}`;
  }
  const over = a.overruns.length;
  du.overruns.hidden = !over;
  du.overrunsText.textContent = over === 1 ? '1 line is too long for its time.' : `${over} lines are too long for their time.`;
  du.warnings.replaceChildren(...a.warnings.map((w) => h('li', { className: 'an-warn', textContent: w })));
  du.stale.hidden = !a.stale;
  du.retarget.hidden = false;
  duRetargetFill(a);
  if (duEditing) duShowReview(); else duHideReview();
  if (!live) return;
  anFocus($('#h-du-result'));
  announce(`Dubbed “${a.file_name}” into ${duName(a.target)}.`);
}

async function duOpenLines(only) {
  duEditing = true;
  if (only) du.only.checked = true;
  await duShowReview();
  $('#h-du-review').focus();
}
$('#du-edit').addEventListener('click', () => duOpenLines(false));
$('#du-check-lines').addEventListener('click', () => duOpenLines(true));

/* Another language: the transcript and the voices stay; the translation and the speech are made again */
function duRetargetFill(a) {
  const keep = du.retargetLang.value;
  du.retargetLang.replaceChildren(h('option', { value: '', textContent: 'Choose a language' }),
    ...[...duLangs.values()].filter((l) => l.code !== a.target && l.code !== a.language).map((l) => h('option', { value: l.code, textContent: duLabel(l) })));
  du.retargetLang.value = duLangs.has(keep) && keep !== a.target && keep !== a.language ? keep : '';
}

du.retarget.addEventListener('submit', async (e) => {
  e.preventDefault();
  const target = du.retargetLang.value, a = duData;
  if (!a || duBusy) return;
  if (!target) { du.retargetError.textContent = 'Choose the language to dub into.'; du.retargetLang.focus(); return; }
  const name = duName(target);
  if (a.error?.code !== 'same_language' && !(await confirmDialog(`Dub into ${name}?`,
    'The translation and the new speech are replaced. The transcript and the speakers’ voices are kept.', 'Keep this dub', `Dub into ${name}`))) return;
  duPending.lines.clear(); // translated again; the names typed are still saved below
  await duFlush();
  duAct('dub.retarget', { target }, du.retargetError, `Dubbing into ${name}…`);
});

// One player at a time: the dubbed file, the original and the play buttons (lines, voices).
for (const p of duPlayers) {
  p.addEventListener('play', () => { for (const q of [...duPlayers, ...vcPlayers, nr.player]) if (q !== p) q.pause(); });
}
nr.player.addEventListener('play', () => { for (const q of duPlayers) q.pause(); });
$('#screen-dub').addEventListener('click', (e) => {
  const b = e.target.closest('[data-act="play"]');
  if (b && b.getAttribute('aria-disabled') !== 'true' && b.dataset.url) togglePlay(b);
});

// First visit with no model installed lands on Models; otherwise on the library.
(async () => {
  if (!location.hash) {
    const list = await rpc('models.list').catch(() => []);
    history.replaceState(null, '', list.some((m) => m.installed) ? '#/library' : '#/models');
  }
  route(false);
})();
