/**
 * Post-ASR correction for medical dictation, in the browser.
 *
 * Port of server/corrector.py. Whisper hears general English; this layer maps
 * what it heard onto what a clinician actually said, in four passes:
 *
 *     1. Spoken numbers to digits      "five hundred"  -> "500"
 *     2. Shorthand normalisation       "t.d.s"         -> "TDS"
 *     3. Drug-name correction          "met foreman"   -> "Metformin"
 *     4. Dose formatting               "500mg"         -> "500 mg"
 *
 * The design rule throughout is that a wrong correction is worse than no
 * correction. Silently swapping one real drug for another is the single most
 * dangerous thing this file could do, so every substitution must clear a high
 * similarity bar, ordinary English words are never candidates, and anything
 * below CONFIDENT_SCORE is applied but flagged for the doctor rather than
 * applied quietly.
 *
 * Every change is returned in `corrections` with character offsets, so the UI
 * can show exactly what was altered and let the doctor reject it.
 *
 * Kept a faithful port rather than an idiomatic rewrite: the thresholds were
 * tuned against the Python implementation's exact scores, and test/corrector
 * .test.mjs re-runs the Python suite's assertions against this file to prove
 * the two still agree.
 */

import { getVocabulary } from './vocab.js'
import { hasDevanagari, normalizeForMatch, phoneticKey } from './phonetics.js'

// server/config.py defaults. Not env-driven here: an extension has no env, and
// these are safety thresholds rather than preferences.
export const MIN_SCORE = 82.0
export const CONFIDENT_SCORE = 92.0

// --------------------------------------------------------------------------
// Fuzzy ratio
// --------------------------------------------------------------------------

/**
 * rapidfuzz's fuzz.ratio, reimplemented exactly.
 *
 * That function is normalised Indel similarity: the Indel distance between two
 * strings is len(a) + len(b) - 2*LCS, so the similarity reduces to
 * 200*LCS/(len(a)+len(b)). Matching it exactly matters — the 82 and 92 cutoffs
 * above are calibrated to this scale, and a merely "similar" string metric
 * would move real drug substitutions across the line in both directions.
 */
export function ratio(a, b) {
  const n = a.length
  const m = b.length
  if (n === 0 && m === 0) return 100.0
  if (n === 0 || m === 0) return 0.0

  // Rolling two-row LCS. Terms here are drug names, so this stays small.
  let prev = new Uint16Array(m + 1)
  let cur = new Uint16Array(m + 1)
  for (let i = 1; i <= n; i++) {
    const ai = a.charCodeAt(i - 1)
    cur[0] = 0
    for (let j = 1; j <= m; j++) {
      cur[j] = ai === b.charCodeAt(j - 1)
        ? prev[j - 1] + 1
        : (prev[j] >= cur[j - 1] ? prev[j] : cur[j - 1])
    }
    const swap = prev
    prev = cur
    cur = swap
  }
  return (200.0 * prev[m]) / (n + m)
}

// --------------------------------------------------------------------------
// Guards
// --------------------------------------------------------------------------

// Ordinary words that share a phonetic skeleton with some drug and would
// otherwise be "corrected" into it. "acid" alone collides with every -acid drug
// in the list; "pan" is both a real brand and a common word.
const NEVER_CORRECT = new Set([
  // Drug-class morphemes. Whisper frequently splits a long drug name at a
  // syllable boundary, leaving one of these standing alone. They must never
  // be matched on their own: a bare "statin" scores 85 against Nystatin, a
  // real antifungal, which is precisely the silent-wrong-drug substitution
  // this layer exists to prevent. The multi-token span catches the full name
  // before these are ever considered.
  'statin', 'statins', 'cillin', 'cillins', 'mycin', 'micin', 'azole',
  'sartan', 'sartans', 'pril', 'prils', 'olol', 'dipine', 'prazole',
  'floxacin', 'oxacin', 'cycline', 'penem', 'profen', 'codone', 'zepam',
  'tidine', 'setron', 'gliptin', 'flozin', 'parin', 'vastatin', 'triptan',
  'formin', 'amol', 'actam', 'navir', 'vudine', 'tinib', 'mab', 'ximab',
  // Ordinary words that collide phonetically with some drug in the list.
  'acid', 'and', 'the', 'for', 'with', 'after', 'before', 'food', 'water',
  'days', 'day', 'week', 'weeks', 'month', 'months', 'times', 'time',
  'take', 'taken', 'give', 'given', 'start', 'stop', 'continue', 'review',
  'patient', 'history', 'pain', 'fever', 'cough', 'cold', 'chest', 'test',
  'left', 'right', 'also', 'please', 'next', 'each', 'every', 'once',
  'twice', 'thrice', 'morning', 'night', 'evening', 'noon', 'dose', 'doses',
  'tablet', 'tablets', 'capsule', 'capsules', 'syrup', 'drops', 'injection',
  'one', 'two', 'three', 'four', 'five', 'six', 'seven', 'eight', 'nine',
  'ten', 'half', 'full', 'same', 'old', 'new', 'some', 'any', 'not', 'no',
])

// Grammatical filler. Kept separate from NEVER_CORRECT because these are not
// phonetic hazards in themselves — they matter only when deciding whether a
// multi-word span carries any real content. See hasNovelContent.
const FUNCTION_WORDS = new Set([
  'a', 'an', 'the', 'on', 'in', 'of', 'to', 'is', 'was', 'are', 'were',
  'at', 'by', 'as', 'it', 'he', 'she', 'they', 'his', 'her', 'this', 'that',
  'has', 'have', 'had', 'been', 'be', 'am', 'or', 'if', 'but', 'so', 'then',
  'from', 'up', 'out', 'off', 'over', 'under', 'into', 'onto', 'per',
])

// A token shorter than this is never phonetically corrected — too little signal.
const MIN_TOKEN_LEN = 4

// Devanagari must come first in this alternation. The letter class excludes the
// combining-mark category, so a plain letters-or-not split shreds "अमॉक्सिसिलिन"
// into 15 fragments (each matra its own token) and no lookup can ever succeed.
// Matching the Devanagari block explicitly keeps each word intact.
const TOKEN_RE = /[ऀ-ॿ]+|[\p{L}\p{N}_]+|[^\p{L}\p{N}_]+/gu

// A multi-token span may not cross clause punctuation. Whitespace tokens are
// part of a span, so "clopidogrel, and" is offered to the matcher as one phrase
// — and it scored 87.7 against Clopidogrel, so the substitution deleted the
// comma and the conjunction with it. Same class of destruction as the digit
// guard: the match is arguably right about the drug and still wrong about the
// text. Hyphen and slash are deliberately absent, because they occur inside real
// drug names (Amoxicillin-Clavulanate, sacubitril/valsartan).
const SPAN_PUNCT_RE = /[,.;:!?()[\]{}"'\n\r]/

const LETTERS_RE = /[\p{L}]+/gu
const IS_ALNUM_RE = /^[\p{L}\p{N}]+$/u
const HAS_ALPHA_RE = /\p{L}/u
const HAS_DIGIT_RE = /\p{Nd}/u

function tokenize(text) {
  return text.match(TOKEN_RE) ?? []
}

function isSpace(tok) {
  return tok.length > 0 && !/\S/.test(tok)
}

// --------------------------------------------------------------------------
// Pass 1 — spoken numbers to digits
// --------------------------------------------------------------------------

const UNITS = {
  zero: 0, one: 1, two: 2, three: 3, four: 4, five: 5,
  six: 6, seven: 7, eight: 8, nine: 9, ten: 10, eleven: 11,
  twelve: 12, thirteen: 13, fourteen: 14, fifteen: 15,
  sixteen: 16, seventeen: 17, eighteen: 18, nineteen: 19,
}
const TENS = {
  twenty: 20, thirty: 30, forty: 40, fourty: 40, fifty: 50,
  sixty: 60, seventy: 70, eighty: 80, ninety: 90,
}
const SCALES = { hundred: 100, thousand: 1000 }
const NUMBER_WORDS = new Set([...Object.keys(UNITS), ...Object.keys(TENS), ...Object.keys(SCALES)])

/**
 * Fold a run of number words into an integer.
 *
 * Handles the standard forms ("five hundred" -> 500, "twenty five" -> 25) plus
 * one idiom that is near-universal in Indian prescribing: a unit digit followed
 * by a tens word means the digits are read out, not summed — "six fifty" is
 * 650 mg of paracetamol, not 56.
 */
function parseNumberRun(words) {
  if (words.length === 0) return null

  if (
    words.length === 2 &&
    words[0] in UNITS && UNITS[words[0]] >= 1 &&
    words[1] in TENS
  ) {
    return UNITS[words[0]] * 100 + TENS[words[1]]
  }

  let total = 0
  let current = 0
  let seen = false
  for (const w of words) {
    if (w in UNITS) {
      current += UNITS[w]
    } else if (w in TENS) {
      current += TENS[w]
    } else if (w in SCALES) {
      const scale = SCALES[w]
      current = (current || 1) * scale
      if (scale >= 1000) {
        total += current
        current = 0
      }
    } else {
      return null
    }
    seen = true
  }
  return seen ? total + current : null
}

function digitiseNumbers(text, corrections) {
  const tokens = tokenize(text)
  const out = []
  let outLen = 0
  let i = 0

  while (i < tokens.length) {
    const tok = tokens[i]
    if (NUMBER_WORDS.has(tok.toLowerCase())) {
      const runWords = []
      const runRaw = []
      let j = i
      while (j < tokens.length) {
        if (NUMBER_WORDS.has(tokens[j].toLowerCase())) {
          runWords.push(tokens[j].toLowerCase())
          runRaw.push(tokens[j])
          j += 1
        } else if (
          isSpace(tokens[j]) &&
          j + 1 < tokens.length &&
          NUMBER_WORDS.has(tokens[j + 1].toLowerCase())
        ) {
          runRaw.push(tokens[j])
          j += 1
        } else {
          break
        }
      }
      const value = parseNumberRun(runWords)
      if (value !== null) {
        const original = runRaw.join('')
        const digits = String(value)
        corrections.push({
          original, corrected: digits, start: outLen, end: outLen + digits.length,
          score: 100.0, kind: 'number', confident: true,
        })
        out.push(digits)
        outLen += digits.length
        i = j
        continue
      }
    }
    out.push(tok)
    outLen += tok.length
    i += 1
  }
  return out.join('')
}

// --------------------------------------------------------------------------
// Pass 2 — shorthand normalisation
// --------------------------------------------------------------------------

// Word-boundary match allowing internal periods and slashes (T.D.S, K/C/O).
const ABBREV_RE = /\b[A-Za-z](?:[./]?[A-Za-z0-9]){0,5}\b/g

function normaliseAbbreviations(text, corrections) {
  const { abbreviations } = getVocabulary()

  return text.replace(ABBREV_RE, (raw, offset) => {
    const key = raw.replace(/[./]/g, '').toLowerCase()
    const entry = abbreviations[key]
    if (!entry) return raw
    const canonical = entry.canonical
    if (canonical === raw) return raw
    corrections.push({
      original: raw, corrected: canonical, start: offset,
      end: offset + canonical.length, score: 100.0, kind: 'abbreviation',
      // OD is genuinely ambiguous: once daily, or oculus dexter in an
      // ophthalmic note. Flag it rather than pretend otherwise.
      confident: key !== 'od',
    })
    return canonical
  })
}

// --------------------------------------------------------------------------
// Pass 3 — drug-name correction
// --------------------------------------------------------------------------

const _keyCache = new Map()
function cachedKey(text) {
  let k = _keyCache.get(text)
  if (k === undefined) {
    k = phoneticKey(text)
    _keyCache.set(text, k)
  }
  return k
}

/**
 * Blend spelling similarity with phonetic-skeleton similarity.
 *
 * Spelling alone is the wrong measure for ASR errors. Whisper does not
 * misspell — it substitutes homophones, so "panto puzzle" is far off
 * "pantoprazole" in letters (78) but close in consonant skeleton (92). The
 * skeleton is weighted higher because it is the signal that actually carries
 * through a mishearing, while spelling still matters enough to break ties
 * between drugs that share a skeleton.
 */
function score(phraseNorm, phraseKey, term) {
  const termNorm = normalizeForMatch(term).split(' ').join('')
  const spelling = ratio(phraseNorm, termNorm)
  const phonetic = ratio(phraseKey, cachedKey(term))
  return 0.4 * spelling + 0.6 * phonetic
}

const _candidateCache = new Map()

/** Highest-scoring vocabulary term for a phrase, via phonetic blocking. */
function bestCandidate(phrase) {
  const hit = _candidateCache.get(phrase)
  if (hit !== undefined) return hit

  const result = computeBestCandidate(phrase)
  _candidateCache.set(phrase, result)
  return result
}

function computeBestCandidate(phrase) {
  const vocab = getVocabulary()

  const exact = vocab.lookupExact(phrase)
  if (exact) return [exact, 100.0]

  // Devanagari gets the curated alias map and nothing else. Fuzzy matching
  // romanised Hindi/Marathi against an English drug list is not safe: ordinary
  // function words romanise into strings that collide with real drugs —
  // "में तीन" ("in three") scores 88 against Memantine. There is no threshold
  // that separates those from genuine drug mentions, so the fuzzy path is
  // closed entirely for this script. Adding a line to drug_aliases.tsv is the
  // supported way to teach a new Devanagari form.
  if (hasDevanagari(phrase)) return [null, 0.0]

  const normalised = normalizeForMatch(phrase).split(' ').join('')
  const key = cachedKey(phrase)
  if (key.length < 3) return [null, 0.0]

  let candidates = vocab.phoneticIndex.get(key)
  candidates = candidates ? candidates.slice() : []

  // Widen to nearby skeletons. A mishearing can drop or invent a consonant, so
  // allow a length gap of 2: "author vast statin" keys to `atrvststn` against
  // Atorvastatin's `atrvstn`, a gap of exactly 2. Without this the full phrase
  // finds nothing and the bare morpheme "statin" gets matched instead — the
  // wrong-drug failure the stoplist above also guards.
  if (candidates.length === 0) {
    for (const [otherKey, terms] of vocab.phoneticIndex) {
      if (Math.abs(otherKey.length - key.length) <= 2 && ratio(key, otherKey) >= 80) {
        candidates.push(...terms)
      }
    }
  }

  let best = null
  let bestScore = 0.0
  for (const term of candidates) {
    const s = score(normalised, key, term)
    if (s > bestScore) {
      best = term
      bestScore = s
    }
  }
  return [best, bestScore]
}

// Spoken dosage forms and the ways Whisper renders them. "tap"/"cab" are not
// typos: the final consonant of "Tab"/"Cap" is unvoiced in speech, and ASR
// routinely picks the wrong one. They only ever resolve to a form when a drug
// name follows, so "tap water" is unaffected.
const FORM_FIXES = {
  tab: 'Tab', tabs: 'Tab', tap: 'Tab', taps: 'Tab', tablet: 'Tab',
  tablets: 'Tab', tob: 'Tab',
  cap: 'Cap', caps: 'Cap', cab: 'Cap', capsule: 'Cap', capsules: 'Cap',
  syp: 'Syp', syr: 'Syp', syrup: 'Syp', sip: 'Syp',
  inj: 'Inj', injs: 'Inj', injection: 'Inj',
  susp: 'Susp', suspension: 'Susp',
}

const FORM_ALTERNATION = Object.keys(FORM_FIXES)
  .sort((a, b) => b.length - a.length || (a < b ? -1 : a > b ? 1 : 0))
  .join('|')
const GLUED_FORM_RE = new RegExp(`\\b(${FORM_ALTERNATION})([a-z]{5,})\\b`, 'gi')
const SEPARATE_FORM_RE = new RegExp(`\\b(${FORM_ALTERNATION})\\s+([A-Za-z]{5,})\\b`, 'gi')

function resolvesToDrug(word) {
  const [candidate, s] = bestCandidate(word)
  // The correction floor, not the confident bar: the drug name is often
  // misheard as well as glued, so it scores lower than a clean name
  // ("Tabatorvestat in" -> "atorvestat", 88.1). Splitting is also the safer
  // error — a wrong split leaves both halves readable, and the span matcher
  // rejoins them if they belong together ("atorvestat in" -> Atorvastatin,
  // 96.7). The margin against real words is wide: "ection", from "injection",
  // scores 70.9 and "ception" 42.1.
  return Boolean(candidate) && s >= MIN_SCORE
}

/**
 * Fix dosage forms fused to, or misheard before, a drug name.
 *
 * Priming makes Whisper spell the drug right but it frequently drops the word
 * boundary ("Tabamoxicillin"). Joined, the token keys to `tbmksln` rather than
 * `amksln` and never reaches its entry.
 *
 * Both rewrites are gated on the following word actually resolving to a drug.
 * Without that gate a blind regex turns "injection" into "Inj ection" and
 * "tap water" into "Tab water".
 */
function splitGluedForms(text) {
  const glued = text.replace(GLUED_FORM_RE, (whole, form, tail) => {
    if (resolvesToDrug(tail)) return `${FORM_FIXES[form.toLowerCase()]} ${tail}`
    return whole
  })

  return glued.replace(SEPARATE_FORM_RE, (whole, form, word) => {
    const canonical = FORM_FIXES[form.toLowerCase()]
    if (form !== canonical && resolvesToDrug(word)) return `${canonical} ${word}`
    return whole
  })
}

/**
 * True if the phrase contains a word that could plausibly be a drug name.
 *
 * Guards the multi-word path. The single-token stoplist stops a bare "statin"
 * from resolving to Nystatin, but "on a statin" is three tokens and slipped
 * straight past it. A span built entirely from function words and drug-class
 * morphemes carries no drug name, whatever it scores.
 *
 *     "on a statin"        -> false  (on/a filler, statin a class morpheme)
 *     "author vast statin" -> true   ("author", "vast" are novel)
 */
function hasNovelContent(phrase) {
  const words = (phrase.match(LETTERS_RE) ?? []).map((w) => w.toLowerCase())
  return words.some((w) => !NEVER_CORRECT.has(w) && !FUNCTION_WORDS.has(w))
}

function correctDrugs(text, corrections) {
  const vocab = getVocabulary()
  const recognitionOnly = new Set(vocab.recognitionOnly.map((t) => normalizeForMatch(t)))

  const tokens = tokenize(text)
  const out = []
  let outLen = 0
  let i = 0

  while (i < tokens.length) {
    const tok = tokens[i]
    if (!IS_ALNUM_RE.test(tok) && !HAS_ALPHA_RE.test(tok)) {
      out.push(tok)
      outLen += tok.length
      i += 1
      continue
    }

    // Longest phrase first. Whisper can split one drug name across four words
    // ("para seat a mole" -> Paracetamol), which is seven tokens once the
    // separating whitespace is counted.
    let matched = false
    for (const span of [7, 5, 3, 1]) {
      const end = Math.min(i + span, tokens.length)
      const phrase = tokens.slice(i, end).join('').trim()
      if (!phrase || !HAS_ALPHA_RE.test(phrase)) continue

      // A span containing a digit is never a drug name, and matching one anyway
      // is destructive rather than merely wrong: "Amoxicillin 500" scores high
      // against "Amoxicillin" and the substitution deletes the dose from the
      // prescription.
      if (HAS_DIGIT_RE.test(phrase)) continue

      // See SPAN_PUNCT_RE. A span that swallows a comma takes the sentence
      // structure with it.
      if (SPAN_PUNCT_RE.test(phrase)) continue

      // A span must not start on a dosage form, route or frequency. Those are
      // separate prescription fields, and letting a span absorb one destroys
      // it: "Cap Gabapentin" scores high against "Gabapentin" alone, and the
      // substitution silently drops the capsule. Same failure as the digit
      // guard above.
      const firstWord = /^[\p{L}]+/u.exec(phrase.trim())
      if (firstWord && firstWord[0].toLowerCase() in vocab.abbreviations) continue

      const lowered = phrase.toLowerCase()
      if (NEVER_CORRECT.has(lowered) || recognitionOnly.has(normalizeForMatch(phrase))) continue
      if (phrase.split(' ').join('').length < MIN_TOKEN_LEN) continue
      if (!hasNovelContent(phrase)) continue

      const [candidate, s] = bestCandidate(phrase)
      if (candidate && s >= MIN_SCORE) {
        const alreadyRight = normalizeForMatch(candidate) === normalizeForMatch(phrase)
        if (alreadyRight && candidate === phrase) break
        // Casing-only differences are normalised to the canonical form but not
        // reported: "amoxicillin" -> "Amoxicillin" is not a change the doctor
        // needs to review, and listing it would bury the substitutions that do
        // matter.
        if (!alreadyRight) {
          corrections.push({
            original: phrase, corrected: candidate, start: outLen,
            end: outLen + candidate.length, score: Math.round(s * 10) / 10,
            kind: s === 100.0 ? 'alias' : 'phonetic',
            confident: s >= CONFIDENT_SCORE,
          })
        }
        out.push(candidate)
        outLen += candidate.length
        i = end
        matched = true
        break
      }
    }

    if (!matched) {
      out.push(tok)
      outLen += tok.length
      i += 1
    }
  }

  return out.join('')
}

// --------------------------------------------------------------------------
// Pass 4 — dose formatting
// --------------------------------------------------------------------------

const UNIT_WORDS = {
  milligram: 'mg', milligrams: 'mg', milligramme: 'mg',
  microgram: 'mcg', micrograms: 'mcg',
  gram: 'g', grams: 'g', gm: 'g',
  millilitre: 'mL', milliliter: 'mL', millilitres: 'mL', milliliters: 'mL',
  ml: 'mL', cc: 'mL',
  unit: 'U', units: 'U',
  'international unit': 'IU', 'international units': 'IU',
}

const UNIT_WORD_RE = new RegExp(
  '\\b(' +
    Object.keys(UNIT_WORDS)
      .sort((a, b) => b.length - a.length || (a < b ? -1 : a > b ? 1 : 0))
      .join('|') +
    ')\\b',
  'gi',
)

function formatDoses(text) {
  // Spell out unit words to their symbols.
  let out = text.replace(UNIT_WORD_RE, (word) => UNIT_WORDS[word.toLowerCase()] ?? word)

  // Separate a number from its unit: "500mg" -> "500 mg".
  out = out.replace(/(\d)\s*(mg|mcg|g|mL|IU|U)\b/g, '$1 $2')

  // "x 5 days" / "for 5 days" -> a consistent duration marker.
  out = out.replace(/\bfor\s+(\d+)\s+(day|days|week|weeks|month|months)\b/gi, 'for $1 $2')
  return out
}

// --------------------------------------------------------------------------
// Entry point
// --------------------------------------------------------------------------

/**
 * Run every correction pass over a transcript.
 *
 * Drug names are corrected to Latin script regardless of the dictation
 * language, which is what a prescription requires. Symptom words in Hindi and
 * Marathi are left untouched by design — see vocab.js.
 *
 * @returns {{text: string, corrections: Array, needsReviewCount: number}}
 */
export function correct(text) {
  if (!text || !text.trim()) {
    return { text: text || '', corrections: [], needsReviewCount: 0 }
  }

  const corrections = []
  let result = splitGluedForms(text)
  result = digitiseNumbers(result, corrections)
  result = correctDrugs(result, corrections)
  result = normaliseAbbreviations(result, corrections)
  result = formatDoses(result)
  result = result.replace(/[ \t]{2,}/g, ' ').trim()

  return {
    text: result,
    corrections,
    needsReviewCount: corrections.filter((c) => !c.confident).length,
  }
}

export function backendInfo() {
  return { fuzz_backend: 'lcs-indel', ...getVocabulary().stats() }
}
