/**
 * Devanagari romanisation and a phonetic key tuned for drug names.
 *
 * A line-for-line port of server/vocab/phonetics.py. It has to stay a faithful
 * port rather than an idiomatic rewrite: the extension and the server must
 * agree on what a mishearing corrects to, and the thresholds in corrector.js
 * were tuned against the exact keys this produces. Any drift here changes
 * which drug a doctor sees on screen.
 *
 * The key is a blocking strategy, not a decision: it narrows hundreds of terms
 * down to a handful, and the fuzzy scorer then ranks them. A collision costs a
 * few extra comparisons, never a wrong answer.
 */

// --------------------------------------------------------------------------
// Devanagari romanisation
//
// Devanagari is an abugida: a bare consonant carries an inherent 'a', a matra
// replaces that vowel, and virama (U+094D) suppresses it. Handling those three
// rules covers effectively all drug-name transcription.
// --------------------------------------------------------------------------

const INDEPENDENT_VOWELS = {
  'अ': 'a', 'आ': 'aa', 'इ': 'i', 'ई': 'ii', 'उ': 'u', 'ऊ': 'uu',
  'ऋ': 'ri', 'ए': 'e', 'ऐ': 'ai', 'ओ': 'o', 'औ': 'au',
  'ऍ': 'e', 'ऑ': 'o', 'ऎ': 'e', 'ऒ': 'o',
}

const MATRAS = {
  'ा': 'aa', 'ि': 'i', 'ी': 'ii', 'ु': 'u', 'ू': 'uu', 'ृ': 'ri',
  'े': 'e', 'ै': 'ai', 'ो': 'o', 'ौ': 'au',
  'ॅ': 'e', 'ॉ': 'o', 'ॆ': 'e', 'ॊ': 'o',
}

const CONSONANTS = {
  'क': 'k', 'ख': 'kh', 'ग': 'g', 'घ': 'gh', 'ङ': 'ng',
  'च': 'ch', 'छ': 'chh', 'ज': 'j', 'झ': 'jh', 'ञ': 'ny',
  'ट': 't', 'ठ': 'th', 'ड': 'd', 'ढ': 'dh', 'ण': 'n',
  'त': 't', 'थ': 'th', 'द': 'd', 'ध': 'dh', 'न': 'n',
  'प': 'p', 'फ': 'ph', 'ब': 'b', 'भ': 'bh', 'म': 'm',
  'य': 'y', 'र': 'r', 'ल': 'l', 'व': 'v', 'ळ': 'l',
  'श': 'sh', 'ष': 'sh', 'स': 's', 'ह': 'h',
  // Nukta forms, common in transliterated pharmaceutical names.
  'क़': 'q', 'ख़': 'kh', 'ग़': 'gh', 'ज़': 'z', 'ड़': 'r', 'ढ़': 'rh', 'फ़': 'f',
}

const VIRAMA = '्'
const ANUSVARA = 'ं'
const CHANDRABINDU = 'ँ'
const VISARGA = 'ः'
const NUKTA = '़'

const DEVANAGARI_DIGITS = {
  '०': '0', '१': '1', '२': '2', '३': '3', '४': '4',
  '५': '5', '६': '6', '७': '7', '८': '8', '९': '9',
}

// U+0900–U+097F exactly, matching the Python r"[ऀ-ॿ]". Deliberately not
// widened to Devanagari Extended: the two implementations must agree on what
// counts as Devanagari, because that single test decides whether a phrase is
// eligible for fuzzy matching at all.
const DEVANAGARI_RE = /[ऀ-ॿ]/

export function hasDevanagari(text) {
  return DEVANAGARI_RE.test(text)
}

/** Transliterate Devanagari to Latin. Non-Devanagari passes through. */
export function romanize(text) {
  if (!hasDevanagari(text)) return text

  // Fold precomposed nukta characters so both encodings hit the same table.
  const s = text.normalize('NFC')

  const out = []
  let i = 0
  const n = s.length

  while (i < n) {
    const ch = s[i]

    // Consonant + optional nukta, then decide the trailing vowel.
    let base = ch
    if (i + 1 < n && s[i + 1] === NUKTA) {
      const combined = (ch + NUKTA).normalize('NFC')
      if (combined in CONSONANTS) base = combined
      i += 1
    }

    if (base in CONSONANTS) {
      out.push(CONSONANTS[base])
      const nxt = i + 1 < n ? s[i + 1] : ''
      if (nxt === VIRAMA) {
        i += 2 // dead consonant: no vowel at all
        continue
      }
      if (nxt in MATRAS) {
        out.push(MATRAS[nxt])
        i += 2
        continue
      }
      out.push('a') // inherent vowel
      i += 1
      continue
    }

    if (ch in INDEPENDENT_VOWELS) {
      out.push(INDEPENDENT_VOWELS[ch])
    } else if (ch in MATRAS) {
      out.push(MATRAS[ch]) // stray matra, best effort
    } else if (ch === ANUSVARA || ch === CHANDRABINDU) {
      out.push('n')
    } else if (ch === VISARGA) {
      out.push('h')
    } else if (ch in DEVANAGARI_DIGITS) {
      out.push(DEVANAGARI_DIGITS[ch])
    } else if (ch === VIRAMA) {
      // dropped
    } else {
      out.push(ch)
    }
    i += 1
  }

  return out.join('')
}

// --------------------------------------------------------------------------
// Phonetic key
// --------------------------------------------------------------------------

// Applied in order, before vowel stripping. Order matters: the two-letter rules
// must fire before the single-letter ones that would otherwise consume them.
const DIGRAPHS = [
  ['ph', 'f'],
  ['gh', 'g'],
  ['ck', 'k'],
  ['ch', 'k'], // "cephalexin"/"chloramphenicol" behave as k in this domain
  ['sh', 's'],
  ['th', 't'],
  ['wh', 'w'],
  ['qu', 'k'],
  ['sch', 'sk'],
  ['tion', 'sn'],
  ['sion', 'sn'],
  ['cy', 'si'],
  ['ce', 'se'],
  ['ci', 'si'],
  ['ge', 'je'],
  ['gi', 'ji'],
  ['gy', 'ji'],
]

// Silent or near-silent onsets.
const ONSETS = [['kn', 'n'], ['gn', 'n'], ['pn', 'n'], ['ps', 's'], ['wr', 'r'], ['mn', 'n']]

const VOWELS = new Set(['a', 'e', 'i', 'o', 'u'])
const SINGLE_FOLD = { c: 'k', q: 'k', z: 's', j: 's', y: 'i' }

/**
 * Collapse a term to a consonant skeleton.
 *
 *     Metformin        -> mtfrmn
 *     "met foreman"    -> mtfrmn      (exact)
 *     Amoxicillin      -> amksln
 *     "a moxie sillin" -> amksln      (exact)
 *     Pantoprazole     -> pntprsl
 *     "panto puzzle"   -> pntpsl      (near; the fuzzy scorer closes the gap)
 */
export function phoneticKey(text) {
  let s = romanize(text).toLowerCase()
  s = s.replace(/[^a-z0-9]/g, '')
  if (!s) return ''

  for (const [src, dst] of ONSETS) {
    if (s.startsWith(src)) {
      s = dst + s.slice(src.length)
      break
    }
  }

  for (const [src, dst] of DIGRAPHS) {
    s = s.split(src).join(dst)
  }

  // Remaining single-letter equivalences. j folds to s because Devanagari ज
  // routinely stands in for /z/ in transliterated drug names — it is what
  // every -azole ends in (Pantoprazole, Metronidazole, Fluconazole).
  s = s.replace(/[cqzjy]/g, (c) => SINGLE_FOLD[c])
  s = s.split('x').join('ks')

  // Collapse runs of the same letter ("cefotaxime" vs "ceffotaxime").
  s = s.replace(/(.)\1+/g, '$1')

  // Drop vowels, but record that the term *started* with one — that
  // distinguishes Amoxicillin from Moxifloxacin. The specific vowel is not
  // kept: transliteration is unreliable about which one it was (Atorvastatin
  // arrives from Devanagari as "etoravaastetina"), so all leading vowels
  // collapse to a single marker.
  const head = VOWELS.has(s[0]) ? 'a' : ''
  const body = Array.from(s).filter((c) => !VOWELS.has(c)).join('')
  let key = head + body

  // Re-collapse across removed vowels ("aa" -> "a" after stripping).
  key = key.replace(/(.)\1+/g, '$1')
  return key
}

/** Lowercased, romanised, alphanumeric-only form used for exact lookups. */
export function normalizeForMatch(text) {
  const s = romanize(text).toLowerCase()
  return s.replace(/[^a-z0-9]+/g, ' ').trim()
}
