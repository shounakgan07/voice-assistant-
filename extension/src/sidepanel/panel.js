/**
 * The side panel: capture, transcribe, correct, insert.
 *
 * A side panel rather than a popup, and that is a functional requirement not a
 * style choice. A popup closes the instant focus moves — including when the
 * doctor clicks the field they want the text in — which would make
 * insert-into-page impossible. The panel stays open alongside the page.
 *
 * Everything here runs in the panel's own document: Whisper cannot live in the
 * service worker (killed when idle, no WebGPU) and must not live in a content
 * script (a fresh model load per page).
 *
 * ## The latency design
 *
 * Transcription overlaps speech. The recorder cuts the audio at pauses and
 * hands over each segment as it completes; those are transcribed one at a time
 * in a queue while the doctor keeps talking, and the text appears as it lands.
 * By the time Stop is pressed, everything but the final segment is already
 * done, so the wait at the end is one segment rather than the whole recording.
 *
 * The queue is strictly sequential. Two concurrent calls into the same
 * transcriber would interleave badly, and on WebGPU they contend for the same
 * device — running them one after another is both correct and no slower.
 */

import { correct } from '../lib/corrector.js'
import { Recorder } from '../lib/recorder.js'
import { MODELS, DEFAULT_MODEL, detectWebGPU, setRuntimePaths, transcribe, warmup } from '../lib/asr.js'

setRuntimePaths(chrome.runtime.getURL('ort/'))

// A port whose only job is to die with this document, so the worker can tell
// the pages to stop treating the spacebar as ours when the panel is closed
// mid-dictation. Nothing is ever sent over it.
chrome.runtime.connect({ name: 'panel' })

const el = (id) => document.getElementById(id)
const ui = {
  backend: el('backend'),
  progress: el('progress'), progressFill: el('progress-fill'), progressLabel: el('progress-label'),
  record: el('record'), recordLabel: el('record-label'), pause: el('pause'),
  level: el('level'), hint: el('hint'),
  result: el('result'), transcript: el('transcript'),
  corrections: el('corrections'), correctionsHead: el('corrections-head'), correctionsList: el('corrections-list'),
  insert: el('insert'), copy: el('copy'), clear: el('clear'), status: el('status'),
  model: el('model'), language: el('language'), modelNote: el('model-note'),
}

let recorder = null
let state = 'idle' // idle | recording | paused | finishing
let device = 'wasm'

/** Raw Whisper output per segment, in order. Corrections are derived, never stored. */
let rawSegments = []
/** Set once the doctor edits the box, after which we stop overwriting it. */
let transcriptDirty = false

// Sequential transcription queue.
let queue = Promise.resolve()
let pending = 0
let lastRealtimeFactor = null

// --------------------------------------------------------------------------
// Setup
// --------------------------------------------------------------------------

async function init() {
  const hasGPU = await detectWebGPU()
  device = hasGPU ? 'webgpu' : 'wasm'

  const stored = await chrome.storage.local.get(['model', 'language'])
  const chosen = stored.model && MODELS[stored.model] ? stored.model : DEFAULT_MODEL[device]

  for (const [key, meta] of Object.entries(MODELS)) {
    const option = document.createElement('option')
    option.value = key
    option.textContent = `${meta.label} — ${meta.size}`
    if (key === chosen) option.selected = true
    ui.model.append(option)
  }
  if (stored.language !== undefined) ui.language.value = stored.language
  showModelNote()

  ui.model.addEventListener('change', async () => {
    await chrome.storage.local.set({ model: ui.model.value })
    showModelNote()
    // Load the new model now rather than at the end of the next dictation.
    warmModel()
  })
  ui.language.addEventListener('change', () => chrome.storage.local.set({ language: ui.language.value }))

  setBackendLine(hasGPU ? 'WebGPU' : 'CPU', hasGPU ? null : 'no WebGPU here — slower')
  warmModel()
}

function showModelNote() {
  ui.modelNote.textContent = MODELS[ui.model.value]?.note ?? ''
}

function setBackendLine(name, detail) {
  ui.backend.textContent = detail ? `${name} · ${detail}` : name
  ui.backend.classList.toggle('cpu', name !== 'WebGPU')
}

/**
 * Load the model in the background so the first dictation does not pay for it.
 * Failures are deliberately quiet: the same load is retried at transcription
 * time, where there is a real error surface to report into.
 */
async function warmModel() {
  try {
    ui.hint.textContent = 'Preparing the model…'
    const { device: used, modelKey } = await warmup({ model: ui.model.value, onProgress })
    device = used
    setBackendLine(used === 'webgpu' ? 'WebGPU' : 'CPU', `${MODELS[modelKey]?.label ?? modelKey} ready`)
    ui.progress.hidden = true
    if (state === 'idle') ui.hint.textContent = 'Click a text field on the page, then start.'
  } catch (err) {
    console.warn('warmup failed, will retry on first use:', err)
    ui.progress.hidden = true
    if (state === 'idle') ui.hint.textContent = 'Click a text field on the page, then start.'
  }
}

// --------------------------------------------------------------------------
// Progress
// --------------------------------------------------------------------------

const fileProgress = new Map()

function onProgress(event) {
  if (event.status === 'progress' && event.file) {
    fileProgress.set(event.file, event.progress ?? 0)
    const values = [...fileProgress.values()]
    const mean = values.reduce((a, b) => a + b, 0) / values.length
    ui.progress.hidden = false
    ui.progressFill.style.width = `${mean.toFixed(1)}%`
    ui.progressLabel.textContent = `downloading model — ${mean.toFixed(0)}% (first run only, then cached)`
  }
}

// --------------------------------------------------------------------------
// Transcription queue
// --------------------------------------------------------------------------

function enqueue(segment) {
  pending += 1
  updateWorkingHint()

  queue = queue.then(async () => {
    try {
      const result = await transcribe(segment.samples, { language: ui.language.value || null, onProgress })
      lastRealtimeFactor = result.realtimeFactor
      if (result.text) {
        rawSegments[segment.index] = result.text
        render()
      }
      setBackendLine(
        result.device === 'webgpu' ? 'WebGPU' : 'CPU',
        `${result.realtimeFactor.toFixed(1)}× realtime`,
      )
    } catch (err) {
      console.error('segment failed:', err)
      ui.hint.classList.add('error')
      ui.hint.textContent = `Transcription failed: ${err?.message || err}`
    } finally {
      pending -= 1
      updateWorkingHint()
    }
  })
  return queue
}

function updateWorkingHint() {
  if (ui.hint.classList.contains('error')) return
  if (pending > 0) {
    ui.hint.textContent = state === 'recording'
      ? `Listening… (${pending} chunk${pending > 1 ? 's' : ''} transcribing)`
      : `Finishing ${pending} chunk${pending > 1 ? 's' : ''}…`
  } else if (state === 'recording') {
    ui.hint.textContent = 'Listening… speak naturally. Space pauses.'
  } else if (state === 'paused') {
    ui.hint.textContent = 'Paused. Space or Resume continues the same note.'
  }
}

// --------------------------------------------------------------------------
// Rendering
// --------------------------------------------------------------------------

function render() {
  const raw = rawSegments.filter(Boolean).join(' ').replace(/\s+/g, ' ').trim()
  if (!raw) return

  const result = correct(raw)
  ui.result.hidden = false

  // Never clobber the doctor's own edit. Once they have touched the box it is
  // theirs; later segments would otherwise silently revert a correction they
  // just made by hand, which is the one thing a review step must never do.
  if (!transcriptDirty) {
    ui.transcript.value = result.text
    ui.transcript.scrollTop = ui.transcript.scrollHeight
  }

  renderCorrections(result)
}

function renderCorrections(result) {
  ui.correctionsList.replaceChildren()
  const notable = result.corrections.filter((c) => c.kind === 'phonetic' || c.kind === 'alias' || !c.confident)

  if (notable.length === 0) {
    ui.corrections.hidden = true
    return
  }

  ui.corrections.hidden = false
  ui.correctionsHead.textContent = result.needsReviewCount > 0
    ? `${notable.length} correction${notable.length > 1 ? 's' : ''} — ${result.needsReviewCount} to check`
    : `${notable.length} correction${notable.length > 1 ? 's' : ''} applied`

  for (const c of notable) {
    const li = document.createElement('li')
    li.className = c.confident ? '' : 'review'
    const from = document.createElement('span')
    from.className = 'from'
    from.textContent = c.original
    const to = document.createElement('span')
    to.className = 'to'
    to.textContent = c.corrected
    const score = document.createElement('span')
    score.className = 'score'
    score.textContent = c.confident ? `${c.score}` : `${c.score} — check`
    li.append(from, document.createTextNode(' → '), to, score)
    ui.correctionsList.append(li)
  }
}

// --------------------------------------------------------------------------
// Recording
// --------------------------------------------------------------------------

/**
 * Tell the worker whether we are recording, so pages know whether the spacebar
 * is ours. Sent on every transition rather than polled, because the content
 * scripts need the answer synchronously when the key is pressed.
 */
function publishState() {
  chrome.runtime.sendMessage({
    type: 'DICTATION_STATE',
    active: state === 'recording' || state === 'paused',
  }).catch(() => {})
}

function setControls() {
  const recording = state === 'recording' || state === 'paused'
  ui.record.classList.toggle('on', recording)
  ui.recordLabel.textContent = state === 'finishing'
    ? 'Finishing…'
    : recording ? 'Stop' : 'Start dictation'
  ui.record.disabled = state === 'finishing'
  ui.pause.hidden = !recording
  ui.pause.textContent = state === 'paused' ? 'Resume' : 'Pause'
}

async function start() {
  ui.status.textContent = ''
  ui.hint.classList.remove('error')

  recorder = new Recorder({
    workletUrl: chrome.runtime.getURL('pcm-worklet.js'),
    onLevel: (rms) => {
      // Loudness is logarithmic; a linear bar sits near zero for normal speech.
      ui.level.style.width = `${Math.min(100, Math.round(Math.sqrt(rms) * 180))}%`
    },
    onSegment: enqueue,
  })

  try {
    await recorder.start()
  } catch (err) {
    recorder = null
    ui.hint.classList.add('error')
    ui.hint.textContent = err?.name === 'NotAllowedError'
      ? 'Microphone blocked. Allow it for this extension in Chrome’s site settings.'
      : `Could not open the microphone: ${err?.message || err}`
    return
  }

  state = 'recording'
  setControls()
  publishState()
  updateWorkingHint()
}

function togglePause() {
  if (!recorder) return
  if (state === 'recording') {
    recorder.pause()
    state = 'paused'
  } else if (state === 'paused') {
    recorder.resume()
    state = 'recording'
  }
  setControls()
  updateWorkingHint()
  ui.level.style.width = '0%'
}

async function stop() {
  if (!recorder) return
  state = 'finishing'
  setControls()
  ui.level.style.width = '0%'

  await recorder.stop() // flushes the tail into the queue
  recorder = null
  publishState()

  updateWorkingHint()
  await queue // drain

  state = 'idle'
  setControls()

  if (!ui.hint.classList.contains('error')) {
    const rtf = lastRealtimeFactor ? ` (${lastRealtimeFactor.toFixed(1)}× realtime)` : ''
    ui.hint.textContent = rawSegments.filter(Boolean).length
      ? `Done${rtf}. Check the text, then insert it.`
      : 'Nothing was heard — check the microphone.'
  }
}

// --------------------------------------------------------------------------
// Output
// --------------------------------------------------------------------------

async function insertIntoPage() {
  const text = ui.transcript.value.trim()
  if (!text) return

  ui.insert.disabled = true
  try {
    const response = await chrome.runtime.sendMessage({ type: 'INSERT_TEXT', text })
    if (response?.ok) {
      ui.status.className = 'status ok'
      ui.status.textContent = `Inserted into ${response.target}.`
    } else {
      ui.status.className = 'status error'
      ui.status.textContent = `${response?.reason || 'insert failed'} — use Copy instead.`
    }
  } finally {
    ui.insert.disabled = false
  }
}

async function copyText() {
  const text = ui.transcript.value.trim()
  if (!text) return
  await navigator.clipboard.writeText(text)
  ui.status.className = 'status ok'
  ui.status.textContent = 'Copied.'
}

function clearAll() {
  rawSegments = []
  transcriptDirty = false
  ui.transcript.value = ''
  ui.result.hidden = true
  ui.corrections.hidden = true
  ui.status.textContent = ''
}

// --------------------------------------------------------------------------

ui.record.addEventListener('click', () => {
  if (state === 'idle') start()
  else if (state === 'recording' || state === 'paused') stop()
})
ui.pause.addEventListener('click', togglePause)
ui.transcript.addEventListener('input', () => { transcriptDirty = true })
ui.insert.addEventListener('click', insertIntoPage)
ui.copy.addEventListener('click', copyText)
ui.clear.addEventListener('click', clearAll)

// --------------------------------------------------------------------------
// Keyboard
// --------------------------------------------------------------------------

/**
 * Spacebar pauses and resumes while the panel has focus.
 *
 * Excluded inside the transcript box and on the buttons, where space already
 * means something — typing a space and activating the focused control. The
 * page-side half of this lives in the content script, which applies the same
 * rule to whatever the doctor has focused over there.
 */
document.addEventListener('keydown', (event) => {
  if (event.code !== 'Space' && event.key !== ' ') return
  if (event.ctrlKey || event.altKey || event.metaKey || event.shiftKey || event.repeat) return

  const target = event.target
  if (target === ui.transcript || target instanceof HTMLButtonElement ||
      target instanceof HTMLSelectElement || target instanceof HTMLTextAreaElement ||
      target instanceof HTMLInputElement) {
    return
  }
  if (state !== 'recording' && state !== 'paused') return

  event.preventDefault()
  togglePause()
})

// Spacebar relayed from a page, and the start command from the toolbar hotkey.
chrome.runtime.onMessage.addListener((msg) => {
  if (msg?.type === 'TOGGLE_PAUSE') {
    if (state === 'recording' || state === 'paused') togglePause()
  } else if (msg?.type === 'START_DICTATION') {
    if (state === 'idle') start()
  }
})

/**
 * Start immediately when opened with the record hotkey.
 *
 * The flag is consumed rather than read, so reopening the panel later by hand
 * does not surprise the doctor by recording unasked. It exists because a panel
 * that is still booting cannot receive the message the worker sends for the
 * already-open case.
 */
async function consumeAutoStart() {
  const { autoStart } = await chrome.storage.session.get('autoStart')
  if (!autoStart) return
  await chrome.storage.session.remove('autoStart')
  if (state === 'idle') start()
}

init().then(consumeAutoStart)
