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
 */

import { correct } from '../lib/corrector.js'
import { Recorder } from '../lib/recorder.js'
import { MODELS, DEFAULT_MODEL, detectWebGPU, loadTranscriber, setRuntimePaths, transcribe } from '../lib/asr.js'

setRuntimePaths(chrome.runtime.getURL('ort/'))

const el = (id) => document.getElementById(id)
const ui = {
  backend: el('backend'), model: el('model'), language: el('language'),
  progress: el('progress'), progressFill: el('progress-fill'), progressLabel: el('progress-label'),
  record: el('record'), recordLabel: el('record-label'), level: el('level'), hint: el('hint'),
  result: el('result'), transcript: el('transcript'),
  corrections: el('corrections'), correctionsHead: el('corrections-head'), correctionsList: el('corrections-list'),
  insert: el('insert'), copy: el('copy'), status: el('status'),
}

let recorder = null
let recording = false
let busy = false
let device = 'wasm'

// --------------------------------------------------------------------------
// Setup
// --------------------------------------------------------------------------

async function init() {
  const hasGPU = await detectWebGPU()
  device = hasGPU ? 'webgpu' : 'wasm'

  const stored = await chrome.storage.local.get(['model', 'language'])
  const defaultModel = stored.model || DEFAULT_MODEL[device]

  for (const [key, meta] of Object.entries(MODELS)) {
    const option = document.createElement('option')
    option.value = key
    option.textContent = `${key} (${meta.size}) — ${meta.note}`
    if (key === defaultModel) option.selected = true
    ui.model.append(option)
  }
  if (stored.language !== undefined) ui.language.value = stored.language

  ui.backend.textContent = hasGPU
    ? 'WebGPU — using the graphics card'
    : 'CPU — no WebGPU on this device, transcription will be slower'
  ui.backend.classList.toggle('cpu', !hasGPU)

  ui.model.addEventListener('change', () => chrome.storage.local.set({ model: ui.model.value }))
  ui.language.addEventListener('change', () => chrome.storage.local.set({ language: ui.language.value }))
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
    ui.progressLabel.textContent = `downloading model — ${mean.toFixed(0)}%  (first run only, then it is cached)`
  } else if (event.status === 'ready' || event.status === 'done') {
    if (fileProgress.size && [...fileProgress.values()].every((v) => v >= 99.5)) {
      ui.progress.hidden = true
    }
  }
}

// --------------------------------------------------------------------------
// Recording
// --------------------------------------------------------------------------

function setRecordingUI(on) {
  ui.record.classList.toggle('on', on)
  ui.recordLabel.textContent = on ? 'Stop and transcribe' : 'Start dictation'
  ui.record.disabled = false
}

async function startRecording() {
  ui.status.textContent = ''
  ui.result.hidden = true

  recorder = new Recorder({
    workletUrl: chrome.runtime.getURL('pcm-worklet.js'),
    onLevel: (rms) => {
      // Loudness is logarithmic; a linear bar sits near zero for normal speech.
      const pct = Math.min(100, Math.round(Math.sqrt(rms) * 180))
      ui.level.style.width = `${pct}%`
    },
  })

  try {
    await recorder.start()
  } catch (err) {
    recorder = null
    ui.hint.textContent =
      err?.name === 'NotAllowedError'
        ? 'Microphone blocked. Allow it for this extension in Chrome’s site settings.'
        : `Could not open the microphone: ${err?.message || err}`
    ui.hint.classList.add('error')
    return
  }

  recording = true
  setRecordingUI(true)
  ui.hint.classList.remove('error')
  ui.hint.textContent = 'Listening… speak the prescription, then stop.'
}

async function stopRecording() {
  if (!recorder) return
  recording = false
  busy = true
  ui.record.disabled = true
  ui.level.style.width = '0%'

  const samples = await recorder.stop()
  recorder = null

  if (samples.length < 16000 * 0.4) {
    ui.hint.textContent = 'Too short to transcribe — hold the button and speak.'
    busy = false
    setRecordingUI(false)
    return
  }

  ui.recordLabel.textContent = 'Transcribing…'
  ui.hint.textContent = `${samples.length / 16000 | 0} s of audio — running Whisper on ${device === 'webgpu' ? 'the GPU' : 'the CPU'}.`

  try {
    // Honour the model picker before transcribing, so a change takes effect on
    // the next dictation rather than the one after.
    await loadTranscriber({ model: ui.model.value, device: 'auto', onProgress })

    const started = performance.now()
    const { text, device: used, modelKey } = await transcribe(samples, {
      language: ui.language.value || null,
      onProgress,
    })
    const seconds = ((performance.now() - started) / 1000).toFixed(1)

    device = used
    ui.backend.textContent = `${used === 'webgpu' ? 'WebGPU' : 'CPU'} · ${modelKey} · ${seconds}s`
    ui.backend.classList.toggle('cpu', used !== 'webgpu')

    showResult(text)
  } catch (err) {
    console.error(err)
    ui.hint.classList.add('error')
    ui.hint.textContent = `Transcription failed: ${err?.message || err}`
  } finally {
    busy = false
    ui.progress.hidden = true
    setRecordingUI(false)
  }
}

// --------------------------------------------------------------------------
// Result
// --------------------------------------------------------------------------

function showResult(rawText) {
  const result = correct(rawText)

  ui.transcript.value = result.text
  ui.result.hidden = false
  ui.hint.textContent = 'Check the text, then insert it.'
  ui.hint.classList.remove('error')

  ui.correctionsList.replaceChildren()
  const notable = result.corrections.filter((c) => c.kind === 'phonetic' || c.kind === 'alias' || !c.confident)

  if (notable.length === 0) {
    ui.corrections.hidden = true
    return
  }

  ui.corrections.hidden = false
  ui.correctionsHead.textContent =
    result.needsReviewCount > 0
      ? `${notable.length} correction${notable.length > 1 ? 's' : ''} — ${result.needsReviewCount} need${result.needsReviewCount > 1 ? '' : 's'} your check`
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

// --------------------------------------------------------------------------

ui.record.addEventListener('click', () => {
  if (busy) return
  if (recording) stopRecording()
  else startRecording()
})
ui.insert.addEventListener('click', insertIntoPage)
ui.copy.addEventListener('click', copyText)

init()
