/**
 * The medical vocabulary and the indexes the corrector needs.
 *
 * Port of server/vocab/loader.py. The data itself is compiled in by
 * scripts/build-vocab.mjs; everything below is index construction, which is
 * deliberately done at runtime so it goes through the same phoneticKey() the
 * matcher uses. Precomputing the keys in the build script would let the two
 * drift the moment phonetics.js changed.
 *
 * Rewritable vs recognition-only is the load-bearing distinction. Drug names
 * are rewritable: turning "पैंटोप्राजोल" into "Pantoprazole" is unambiguously
 * right, because a prescription is written in Latin script. Symptom words are
 * recognition-only and are never substituted, because rewriting a doctor's
 * Hindi description would change the record of what was said.
 */

import data from './vocab-data.js'
import { normalizeForMatch, phoneticKey } from './phonetics.js'

let _vocab = null

function build() {
  const drugs = data.drugs
  const recognitionOnly = data.recognitionOnly
  const abbreviations = data.abbreviations

  // variant (normalised) -> canonical. A later duplicate overwrites, matching
  // the Python dict assignment.
  const aliases = new Map()
  for (const [variant, canonical] of data.aliases) {
    aliases.set(normalizeForMatch(variant), canonical)
  }

  const phoneticIndex = new Map()
  const exactIndex = new Map()

  const addPhonetic = (key, term) => {
    if (key.length < 3) return
    let bucket = phoneticIndex.get(key)
    if (!bucket) {
      bucket = []
      phoneticIndex.set(key, bucket)
    }
    if (!bucket.includes(term)) bucket.push(term)
  }

  for (const term of drugs) {
    const norm = normalizeForMatch(term)
    // setdefault: the first term to claim a normalised form keeps it.
    if (norm && !exactIndex.has(norm)) exactIndex.set(norm, term)
    // Index the whole term, and each word of a multi-word term, so
    // "Ferrous sulphate" is reachable from a spoken "ferrous" alone.
    for (const piece of new Set([term, ...term.split(/\s+/)])) {
      addPhonetic(phoneticKey(piece), term)
    }
  }

  for (const [variant, canonical] of aliases) {
    if (!exactIndex.has(variant)) exactIndex.set(variant, canonical)
    addPhonetic(phoneticKey(variant), canonical)
  }

  return {
    drugs,
    recognitionOnly,
    abbreviations,
    aliases,
    phoneticIndex,
    exactIndex,

    lookupExact(token) {
      return exactIndex.get(normalizeForMatch(token)) ?? null
    },

    stats() {
      return {
        drugs: drugs.length,
        aliases: aliases.size,
        recognition_only: recognitionOnly.length,
        abbreviations: Object.keys(abbreviations).length,
        phonetic_keys: phoneticIndex.size,
      }
    },
  }
}

/** Module-wide singleton; built once on first use. */
export function getVocabulary() {
  if (_vocab === null) _vocab = build()
  return _vocab
}
