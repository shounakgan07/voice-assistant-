/**
 * Tests for the live-audio cut policy.
 *
 * This decides where a doctor's speech is sliced before Whisper sees it, and a
 * bad cut is not a cosmetic problem: severing "Atorvastatin" across two calls
 * gives Whisper two fragments it cannot recover, and the corrector then has a
 * plausible-looking half-word to match against a real drug. The negative cases
 * — refusing to cut when it should not — matter as much as the positive ones.
 *
 * Run: node extension/test/segmenter.test.mjs
 */

import {
  Segmenter, MIN_SEGMENT_S, MAX_SEGMENT_S, SILENCE_HOLD_S,
} from '../src/lib/segmenter.js'

const results = []
const check = (name, condition, detail = '') => results.push([Boolean(condition), name, detail])

const RATE = 16000
const BLOCK = 2048
const PER_SECOND = RATE / BLOCK // 7.8125 blocks per second
const secondsToBlocks = (s) => Math.ceil(s * PER_SECOND)

const SPEECH = 0.09 // typical voiced loudness
const QUIET = 0.001 // room tone

/**
 * Feed a script of [loudness, seconds].
 *
 * `cuts` counts only what would actually be transcribed; windows the segmenter
 * marks as speechless are collected separately, because sending those and
 * dropping them are very different behaviours.
 */
function run(script, { segmenter = new Segmenter() } = {}) {
  const cuts = []
  const dropped = []
  let block = 0
  for (const [rms, seconds] of script) {
    for (let i = 0; i < secondsToBlocks(seconds); i++) {
      const { count, speech } = segmenter.push(rms)
      block += 1
      if (count > 0) {
        ;(speech ? cuts : dropped).push({ blocks: count, seconds: count / PER_SECOND, atBlock: block })
      }
    }
  }
  return { cuts, dropped, segmenter }
}

// --------------------------------------------------------------------------
// Cuts at pauses
// --------------------------------------------------------------------------

{
  const { cuts } = run([[SPEECH, 10], [QUIET, 1]])
  check('a pause after long speech produces one cut', cuts.length === 1, `cuts=${cuts.length}`)
  check('the cut covers the speech plus the pause',
    cuts[0] && cuts[0].seconds > 10 && cuts[0].seconds < 12, `${cuts[0]?.seconds.toFixed(1)}s`)
}

{
  // Two sentences with a breath between them, then a final pause.
  const { cuts } = run([[SPEECH, 8], [QUIET, 1], [SPEECH, 8], [QUIET, 1]])
  check('two pauses produce two cuts', cuts.length === 2, `cuts=${cuts.length}`)
}

// --------------------------------------------------------------------------
// Refuses to cut when it should not
// --------------------------------------------------------------------------

{
  // A comma-length gap inside a sentence. Cutting here would hand Whisper a
  // three-word fragment with no context.
  const { cuts } = run([[SPEECH, 3], [QUIET, 1], [SPEECH, 3]])
  check('a pause before the minimum length does not cut', cuts.length === 0, `cuts=${cuts.length}`)
}

{
  // Long speech, but the gap is a breath rather than a stop.
  const { cuts } = run([[SPEECH, 10], [QUIET, 0.3], [SPEECH, 3]])
  check('a gap shorter than the hold does not cut', cuts.length === 0, `cuts=${cuts.length}`)
}

{
  // An open microphone in an empty room. Whisper answers silence with stock
  // subtitle phrases, so these windows must be dropped rather than sent.
  const { cuts, dropped } = run([[QUIET, 30]])
  check('silence is never sent to transcription', cuts.length === 0, `cuts=${cuts.length}`)
  check('silent windows are dropped rather than buffered forever',
    dropped.length > 0, `dropped=${dropped.length}`)
}

{
  // A single stray noise — a door, a cough into the desk — is not speech.
  const { cuts } = run([[QUIET, 12], [0.4, 0.1], [QUIET, 14]])
  check('an isolated click is not treated as speech', cuts.length === 0, `cuts=${cuts.length}`)
}

// --------------------------------------------------------------------------
// The forced cut
// --------------------------------------------------------------------------

{
  // Someone reading a long passage without pausing. Whisper cannot see past
  // 30 s, so a cut has to happen whether there is a gap or not.
  const { cuts } = run([[SPEECH, 40]])
  check('unbroken speech is force-cut', cuts.length >= 1, `cuts=${cuts.length}`)
  check('the forced cut stays inside Whisper’s 30 s window',
    cuts.every((c) => c.seconds <= MAX_SEGMENT_S + 0.5),
    `longest=${Math.max(...cuts.map((c) => c.seconds)).toFixed(1)}s`)
}

{
  // A dip in loudness near the boundary is where a word is most likely to end,
  // so the forced cut should prefer it over the hard limit.
  const seg = new Segmenter()
  let cut = 0
  const blocks = secondsToBlocks(MAX_SEGMENT_S + 1)
  const dipAt = secondsToBlocks(MAX_SEGMENT_S - 0.7)
  for (let i = 0; i < blocks && cut === 0; i++) {
    cut = seg.push(i === dipAt ? 0.02 : SPEECH).count
  }
  check('the forced cut lands on the quietest nearby block',
    cut === dipAt + 1, `cut at block ${cut}, dip at ${dipAt + 1}`)
}

// --------------------------------------------------------------------------
// Adaptive threshold
// --------------------------------------------------------------------------

{
  // A noisy room: the "silence" between sentences is louder than a quiet
  // room's speech. A fixed floor would never fire here.
  const LOUD_ROOM_SPEECH = 0.5
  const LOUD_ROOM_QUIET = 0.04 // above SILENCE_FLOOR_RMS, but far below speech
  const { cuts } = run([[LOUD_ROOM_SPEECH, 10], [LOUD_ROOM_QUIET, 1]])
  check('a noisy room still cuts, because the threshold tracks the peak',
    cuts.length === 1, `cuts=${cuts.length}`)
}

{
  // A very quiet speaker. Their speech must not be mistaken for silence.
  const { cuts } = run([[0.02, 10], [0.02, 5]])
  check('quiet but steady speech is not read as silence', cuts.length === 0, `cuts=${cuts.length}`)
}

// --------------------------------------------------------------------------
// flush
// --------------------------------------------------------------------------

{
  const { segmenter } = run([[SPEECH, 3]])
  const flushed = segmenter.flush()
  check('flush returns the short tail that a cut would have refused',
    flushed.count === secondsToBlocks(3), `flushed=${flushed.count}`)
  check('a flushed tail of real speech is marked for transcription', flushed.speech)
  check('flush leaves nothing buffered', segmenter.pendingBlocks === 0,
    `pending=${segmenter.pendingBlocks}`)
  check('flushing an empty buffer returns nothing', segmenter.flush().count === 0)
}

{
  // Nothing may be lost across a cut: every block is accounted for exactly
  // once, whether it was transcribed or dropped.
  const seg = new Segmenter()
  let accounted = 0
  const total = secondsToBlocks(50)
  for (let i = 0; i < total; i++) {
    // 9 s of speech, 1 s of quiet, repeating.
    const inQuiet = Math.floor(i / PER_SECOND) % 10 === 9
    accounted += seg.push(inQuiet ? QUIET : SPEECH).count
  }
  accounted += seg.flush().count
  check('every block is accounted for exactly once', accounted === total, `${accounted} of ${total}`)
}

// --------------------------------------------------------------------------
// Latency claim
// --------------------------------------------------------------------------

{
  // The point of all this: after the doctor stops, only the tail is left to
  // transcribe. Simulate two minutes of natural speech and check what remains.
  const seg = new Segmenter()
  let lastCutAt = 0
  let block = 0
  const total = secondsToBlocks(120)
  for (let i = 0; i < total; i++) {
    const inQuiet = Math.floor(i / PER_SECOND) % 12 >= 10 // 2 s pause every 12 s
    block += 1
    if (seg.push(inQuiet ? QUIET : SPEECH).count > 0) lastCutAt = block
  }
  const tailSeconds = (block - lastCutAt) / PER_SECOND
  check('after two minutes, the untranscribed tail is short',
    tailSeconds <= MIN_SEGMENT_S + SILENCE_HOLD_S + 1,
    `tail=${tailSeconds.toFixed(1)}s of 120s`)
}

// --------------------------------------------------------------------------

const failures = results.filter(([ok]) => !ok)
for (const [ok, name, detail] of results) {
  if (!ok) console.log(`  FAIL  ${name}\n        ${detail}`)
}
console.log(`\n${results.length - failures.length}/${results.length} passed`)
process.exit(failures.length ? 1 : 0)
