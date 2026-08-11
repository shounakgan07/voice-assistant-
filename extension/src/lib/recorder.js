/**
 * Microphone capture that emits speech segments as they finish.
 *
 * Produces exactly what Whisper wants: 16 kHz mono float samples. The
 * AudioContext is constructed at 16 kHz so the browser's own resampler does
 * the rate conversion, which is both better and cheaper than doing it here.
 *
 * An extension page is a secure context by origin, so getUserMedia works with
 * no TLS certificate involved. That is the single biggest practical advantage
 * the extension has over the web app, where every non-localhost device needs a
 * certificate accepted before the microphone will even turn on.
 *
 * ## Why it segments rather than handing back one buffer
 *
 * Transcribing only after the doctor stops means the wait scales with how long
 * they spoke: a two-minute passage was taking 40-50 s, all of it after the last
 * word. Cutting the audio at pauses and transcribing each piece while the next
 * is still being spoken moves nearly all of that cost under the dictation, so
 * the wait at the end is one short segment rather than the whole recording.
 *
 * Cuts land in silence, which is what makes this safe. A fixed-interval chunker
 * would slice through the middle of "Atorvastatin" and hand Whisper two
 * fragments it has no chance of recovering, so the cut point is chosen by
 * listening for a gap rather than by watching a clock.
 */

import { Segmenter } from './segmenter.js'

const TARGET_SAMPLE_RATE = 16000

export class Recorder {
  constructor({ workletUrl, onLevel, onSegment }) {
    this.workletUrl = workletUrl
    this.onLevel = onLevel
    this.onSegment = onSegment

    this.context = null
    this.stream = null
    this.node = null
    this.source = null

    /** @type {Float32Array[]} audio for the segment being accumulated */
    this.blocks = []
    this.segmenter = new Segmenter({ sampleRate: TARGET_SAMPLE_RATE })
    this.totalSamples = 0
    this.paused = false
    this.segmentIndex = 0
  }

  get seconds() {
    return this.totalSamples / TARGET_SAMPLE_RATE
  }

  async start() {
    this.stream = await navigator.mediaDevices.getUserMedia({
      audio: {
        channelCount: 1,
        // Whisper was trained on real-world audio, but a doctor dictating next
        // to a busy OPD desk is a harder case than anything in that data. The
        // browser's own cleanup is cheap and helps more than it hurts.
        echoCancellation: true,
        noiseSuppression: true,
        autoGainControl: true,
      },
    })

    this.context = new AudioContext({ sampleRate: TARGET_SAMPLE_RATE })
    await this.context.audioWorklet.addModule(this.workletUrl)

    this.source = this.context.createMediaStreamSource(this.stream)
    this.node = new AudioWorkletNode(this.context, 'pcm-collector')
    this.node.port.onmessage = ({ data }) => this.#onBlock(data)

    // The worklet has no output, but Chrome suspends a graph with no path to
    // the destination. Connecting through keeps it scheduled; the node emits
    // nothing, so there is no feedback loop.
    this.source.connect(this.node)
    this.node.connect(this.context.destination)
  }

  #onBlock({ samples, rms }) {
    if (this.paused) return

    this.blocks.push(samples)
    this.totalSamples += samples.length
    this.onLevel?.(rms)

    this.#cut(this.segmenter.push(rms))
  }

  /**
   * Act on a segmenter decision: transcribe the blocks, or drop them.
   *
   * Dropping matters. A window with no speech in it is not harmless to send —
   * Whisper answers silence with stock subtitle phrases rather than with
   * nothing, so a doctor who leaves the microphone running would find words
   * they never said in the transcript.
   */
  #cut({ count, speech }) {
    if (count <= 0) return
    if (speech) {
      this.#emit(count)
    } else {
      this.blocks = this.blocks.slice(count)
    }
  }

  /** Hand blocks[0..count) to the consumer and keep the remainder. */
  #emit(count) {
    const taken = this.blocks.slice(0, count)
    this.blocks = this.blocks.slice(count)

    let length = 0
    for (const b of taken) length += b.length
    if (length === 0) return

    const merged = new Float32Array(length)
    let offset = 0
    for (const b of taken) {
      merged.set(b, offset)
      offset += b.length
    }

    this.onSegment?.({
      samples: merged,
      index: this.segmentIndex++,
      seconds: length / TARGET_SAMPLE_RATE,
    })
  }

  /**
   * Stop consuming audio without ending the session.
   *
   * The current segment is flushed rather than held, so the pause doubles as a
   * natural cut point — the doctor has stopped talking, which is exactly the
   * boundary the silence detector is looking for anyway. The microphone track
   * stays live so resuming does not re-prompt for permission.
   */
  pause() {
    if (this.paused) return
    this.paused = true
    this.#flush()
  }

  resume() {
    this.paused = false
  }

  /** Emit whatever is buffered, however short. */
  #flush() {
    this.#cut(this.segmenter.flush())
  }

  /** End the session. The final partial segment is emitted before returning. */
  async stop() {
    this.paused = true
    if (this.node?.port) this.node.port.onmessage = null
    this.#flush()

    this.source?.disconnect()
    this.node?.disconnect()
    this.stream?.getTracks().forEach((t) => t.stop())
    await this.context?.close().catch(() => {})

    this.context = this.stream = this.node = this.source = null
    this.blocks = []
  }
}
