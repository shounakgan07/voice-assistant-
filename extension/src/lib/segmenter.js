/**
 * Decides where to cut live audio into transcribable segments.
 *
 * Split out from the Recorder so it can be tested without a browser. This is
 * the piece the whole latency fix rests on — if it cuts in the wrong place a
 * drug name is severed across two Whisper calls and neither half recovers it —
 * and testing it through getUserMedia and an AudioWorklet is not a serious
 * option. It takes a stream of loudness values and returns cut points; there
 * is nothing browser-shaped about that.
 *
 * The rule: cut when speech has run long enough and then goes quiet. Falling
 * back to a fixed interval would be simpler and wrong, because the boundary it
 * picks is unrelated to where words end.
 */

// A segment is cut when speech has run at least MIN_SEGMENT_S and then goes
// quiet for SILENCE_HOLD_S. The minimum stops every comma-length pause from
// producing a two-word segment, which costs more in per-call overhead than it
// saves and gives Whisper too little context to decode well.
export const MIN_SEGMENT_S = 6
export const SILENCE_HOLD_S = 0.6

// Whisper's receptive field is 30 s. Cutting at 24 leaves room for the tail of
// a word plus the padding the feature extractor adds.
export const MAX_SEGMENT_S = 24

// Absolute floor for "silence", and the fraction of recent peak loudness below
// which we also call it silence. The relative test is what makes this work in
// both a quiet room and a noisy OPD: a fixed threshold is either deaf in one or
// permanently triggered in the other.
export const SILENCE_FLOOR_RMS = 0.005
export const SILENCE_PEAK_RATIO = 0.12
const PEAK_DECAY = 0.9995 // per block

// A window has to contain at least this much voiced audio to be worth
// transcribing. Below it the window is dropped rather than sent: Whisper
// hallucinates on silence — it emits stock phrases like "Thank you." learned
// from subtitle data — so feeding it a silent buffer does not produce nothing,
// it produces text the doctor never said.
const MIN_VOICED_S = 0.3

const NOTHING = { count: 0, speech: false }

export class Segmenter {
  constructor({ sampleRate = 16000, blockSamples = 2048 } = {}) {
    this.blocksPerSecond = sampleRate / blockSamples
    this.rms = [] // loudness of each pending block, oldest first
    this.silenceBlocks = 0
    this.voicedBlocks = 0
    this.peak = 0
  }

  get pendingBlocks() {
    return this.rms.length
  }

  get pendingSeconds() {
    return this.rms.length / this.blocksPerSecond
  }

  /**
   * Feed one block of audio.
   *
   * @param {number} rms loudness of this block
   * @returns {{count: number, speech: boolean}} how many leading blocks to take,
   *   and whether they contain enough voiced audio to be worth transcribing.
   *   `count: 0` means keep buffering. A cut with `speech: false` should be
   *   discarded, not sent.
   */
  push(rms) {
    this.rms.push(rms)

    this.peak = Math.max(rms, this.peak * PEAK_DECAY)
    const threshold = Math.max(SILENCE_FLOOR_RMS, this.peak * SILENCE_PEAK_RATIO)
    if (rms < threshold) {
      this.silenceBlocks += 1
    } else {
      this.silenceBlocks = 0
      this.voicedBlocks += 1
    }

    const heldSilence = this.silenceBlocks / this.blocksPerSecond

    if (this.pendingSeconds >= MIN_SEGMENT_S && heldSilence >= SILENCE_HOLD_S) {
      return this.#take(this.rms.length)
    }

    if (this.pendingSeconds >= MAX_SEGMENT_S) {
      // Nobody paused for 24 seconds. Cut at the quietest block in the last
      // ~1.5 s instead of at the hard boundary — mid-word is unavoidable here,
      // but the quietest point is the least bad place for it.
      const window = Math.min(this.rms.length - 1, Math.round(1.5 * this.blocksPerSecond))
      let cut = this.rms.length
      let quietest = Infinity
      for (let i = this.rms.length - window; i < this.rms.length; i++) {
        if (this.rms[i] < quietest) {
          quietest = this.rms[i]
          cut = i + 1
        }
      }
      return this.#take(cut)
    }

    return NOTHING
  }

  /** Cut everything buffered, however short. Used at pause and at stop. */
  flush() {
    return this.rms.length > 0 ? this.#take(this.rms.length) : NOTHING
  }

  #take(count) {
    const speech = this.voicedBlocks >= MIN_VOICED_S * this.blocksPerSecond
    this.rms = this.rms.slice(count)
    this.silenceBlocks = 0
    this.voicedBlocks = 0
    return { count, speech }
  }
}
