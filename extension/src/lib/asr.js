/**
 * Whisper, running inside the browser.
 *
 * This is the piece that makes the extension standalone: no server, no Python,
 * no CUDA. transformers.js runs the ONNX export of Whisper on WebGPU where the
 * device has one and on the WASM CPU backend where it does not, so the same
 * unpacked extension works on a gaming laptop and on a clinic desktop with
 * integrated graphics.
 *
 * ## Accuracy, honestly
 *
 * The server runs large-v3 and primes the decoder with all 495 drug names via
 * `hotwords`, which is what makes it hear "Atorvastatin" rather than
 * "author vast statin". Neither is available here: the browser cannot hold
 * large-v3 comfortably, and transformers.js exposes no hotword biasing. The
 * models below are therefore smaller and unprimed, and more of the work falls
 * to corrector.js — which is why that file is a byte-exact port of the
 * server's rather than a simplified version. Expect the extension to need the
 * doctor's review more often than the web app does.
 *
 * ## Device selection
 *
 * WebGPU is attempted first and any failure demotes to WASM permanently for
 * the session. The demotion is deliberate rather than per-call: a GPU that
 * fails to allocate once will fail again, and retrying would stall every
 * subsequent dictation behind the same timeout.
 */

import { pipeline, env } from '@huggingface/transformers'

// Model weights are fetched from the Hugging Face CDN and cached by the
// browser. Local model files are meaningless in an extension, and leaving this
// on makes transformers.js probe for them and log 404s on every load.
env.allowLocalModels = false

/**
 * Whisper builds that have ONNX exports supporting both backends.
 *
 * `size` is the approximate first-run download at the dtype used below — it is
 * shown in the UI because a doctor on clinic wifi deserves to know before the
 * page starts pulling several hundred megabytes.
 */
export const MODELS = {
  base: { id: 'onnx-community/whisper-base', label: 'Fast', size: '85 MB', note: 'quickest; weakest on drug names' },
  small: { id: 'onnx-community/whisper-small', label: 'Balanced', size: '250 MB', note: 'the default with a GPU' },
  turbo: { id: 'onnx-community/whisper-large-v3-turbo', label: 'Accurate', size: '800 MB', note: 'best; needs WebGPU' },
}

/** Defaults per backend: the largest model each can run without being painful. */
export const DEFAULT_MODEL = { webgpu: 'small', wasm: 'base' }

/**
 * True when this browser can actually run WebGPU, not merely expose the object.
 *
 * `navigator.gpu` exists in browsers where no adapter is available (headless,
 * blocklisted drivers, some VMs), so requesting the adapter is the only honest
 * test. Failures here are expected, not exceptional — every one of them just
 * means CPU.
 */
export async function detectWebGPU() {
  if (typeof navigator === 'undefined' || !('gpu' in navigator)) return false
  try {
    const adapter = await navigator.gpu.requestAdapter()
    return adapter !== null
  } catch {
    return false
  }
}

let _state = {
  transcriber: null,
  device: null,
  modelKey: null,
  webgpuFailed: false,
}

/**
 * Configure where the ONNX runtime finds its WASM binaries.
 *
 * Manifest V3 forbids loading code from a remote origin, so the .wasm files
 * are copied into the extension at build time and pointed at here. Without
 * this transformers.js reaches for a CDN and the extension dies on the CSP.
 */
export function setRuntimePaths(wasmPath) {
  env.backends.onnx.wasm.wasmPaths = wasmPath
  // Multi-threading needs SharedArrayBuffer, which needs cross-origin
  // isolation. An extension page is not isolated by default, and turning it on
  // via COEP would block the model download itself, so single-threaded is the
  // correct trade rather than a limitation worth working around.
  env.backends.onnx.wasm.numThreads = typeof crossOriginIsolated !== 'undefined' && crossOriginIsolated
    ? Math.min(4, navigator.hardwareConcurrency || 1)
    : 1
}

function dtypeFor(device) {
  // q4 on the decoder is what makes the larger models fit in a browser at all;
  // the encoder stays higher precision because quantising it costs noticeably
  // more accuracy than quantising the decoder does.
  return device === 'webgpu'
    ? { encoder_model: 'fp32', decoder_model_merged: 'q4' }
    : { encoder_model: 'q8', decoder_model_merged: 'q8' }
}

/**
 * Load (or reuse) a transcriber.
 *
 * @param {object}   opts
 * @param {string}   [opts.model]     key into MODELS; defaults per device
 * @param {'auto'|'webgpu'|'wasm'} [opts.device]
 * @param {Function} [opts.onProgress] receives transformers.js progress events
 */
export async function loadTranscriber({ model, device = 'auto', onProgress } = {}) {
  let target = device
  if (target === 'auto') {
    target = !_state.webgpuFailed && (await detectWebGPU()) ? 'webgpu' : 'wasm'
  }
  if (target === 'webgpu' && _state.webgpuFailed) target = 'wasm'

  const modelKey = model || DEFAULT_MODEL[target] || 'base'
  if (!MODELS[modelKey]) throw new Error(`unknown model: ${modelKey}`)

  if (_state.transcriber && _state.device === target && _state.modelKey === modelKey) {
    return { transcriber: _state.transcriber, device: target, modelKey }
  }

  const build = async (dev) => {
    const t = await pipeline('automatic-speech-recognition', MODELS[modelKey].id, {
      device: dev,
      dtype: dtypeFor(dev),
      progress_callback: onProgress,
    })
    _state = { transcriber: t, device: dev, modelKey, webgpuFailed: _state.webgpuFailed }
    return { transcriber: t, device: dev, modelKey }
  }

  try {
    return await build(target)
  } catch (err) {
    if (target !== 'webgpu') throw err
    // A GPU that fails to initialise once will fail again. Demote for the rest
    // of the session so the next dictation does not pay the same timeout.
    console.warn('WebGPU unavailable, falling back to CPU:', err)
    _state.webgpuFailed = true
    const fallbackKey = model || DEFAULT_MODEL.wasm
    if (!MODELS[fallbackKey]) throw err
    _state.modelKey = null
    const t = await pipeline('automatic-speech-recognition', MODELS[fallbackKey].id, {
      device: 'wasm',
      dtype: dtypeFor('wasm'),
      progress_callback: onProgress,
    })
    _state = { transcriber: t, device: 'wasm', modelKey: fallbackKey, webgpuFailed: true }
    return { transcriber: t, device: 'wasm', modelKey: fallbackKey, demoted: true }
  }
}

/**
 * Load the model before it is needed.
 *
 * Called when the panel opens. Model construction is several seconds even from
 * cache, and paying it at the end of the first dictation is the worst possible
 * moment — it lands on top of the transcription wait and reads as the whole
 * thing being slow.
 */
export async function warmup({ model, onProgress } = {}) {
  return loadTranscriber({ model, device: 'auto', onProgress })
}

// Whisper's receptive field. Audio at or under this decodes in one pass; only
// longer input needs the chunked long-form path, which costs noticeably more
// per second of audio and is pure overhead on a short segment.
const WHISPER_WINDOW_S = 30

/**
 * Transcribe 16 kHz mono float samples.
 *
 * `language: null` lets Whisper detect, which is what the Hindi/Marathi case
 * needs. Pinning it is better when the doctor knows — detection on a short
 * utterance is unreliable, and a wrong guess garbles the whole transcript.
 */
export async function transcribe(samples, { language = null, onProgress } = {}) {
  const { transcriber, device, modelKey } = await loadTranscriber({ onProgress })

  const seconds = samples.length / 16000
  const options = {
    language: language || null,
    task: 'transcribe',
    return_timestamps: false,
  }

  // Only reach for the chunker when the audio genuinely exceeds one window.
  // The recorder cuts at pauses well before this, so the common path is a
  // single pass; the branch exists for audio that arrived some other way.
  if (seconds > WHISPER_WINDOW_S - 2) {
    options.chunk_length_s = 30
    options.stride_length_s = 5
  }

  const started = performance.now()
  const output = await transcriber(samples, options)
  const elapsed = (performance.now() - started) / 1000

  const text = (Array.isArray(output) ? output[0]?.text : output?.text) ?? ''
  return {
    text: text.trim(),
    device,
    modelKey,
    elapsed,
    // Above 1 means it decodes faster than the audio arrives, which is the
    // condition for keeping up with live dictation rather than falling behind.
    realtimeFactor: seconds > 0 ? seconds / elapsed : 0,
  }
}

/** What the UI shows about the current backend. */
export function currentBackend() {
  return { device: _state.device, model: _state.modelKey, webgpuFailed: _state.webgpuFailed }
}
