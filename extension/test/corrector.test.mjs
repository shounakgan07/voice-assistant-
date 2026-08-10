/**
 * The Python correction suite, re-run against the JavaScript port.
 *
 * Every assertion below is copied from server/test_corrector.py, deliberately
 * unchanged. That is the whole point: the extension corrects prescriptions
 * without a server, so the only way to know it is as safe as the backend is to
 * hold it to the backend's own tests. A divergence here means a doctor would
 * see a different drug name in the extension than in the web app.
 *
 * The negative cases carry more weight than the positive ones. A missed
 * correction leaves the doctor's own words on screen for them to fix. A wrong
 * correction silently swaps one real drug for another, and the doctor has no
 * signal that anything happened.
 *
 * Run: node extension/test/corrector.test.mjs
 */

import { correct } from '../src/lib/corrector.js'
import { backendInfo } from '../src/lib/corrector.js'

const results = []

function check(name, condition, detail = '') {
  results.push([Boolean(condition), name, detail])
}

function expectContains(name, spoken, expected) {
  const out = correct(spoken).text
  check(name, out.includes(expected), `${JSON.stringify(spoken)} -> ${JSON.stringify(out)} (wanted ${JSON.stringify(expected)})`)
}

function expectAbsent(name, spoken, forbidden) {
  const out = correct(spoken).text
  check(name, !out.toLowerCase().includes(forbidden.toLowerCase()),
    `${JSON.stringify(spoken)} -> ${JSON.stringify(out)} (must not contain ${JSON.stringify(forbidden)})`)
}

function expectUnchanged(name, spoken) {
  const result = correct(spoken)
  const drugEdits = result.corrections.filter((c) => c.kind === 'phonetic' || c.kind === 'alias')
  check(name, drugEdits.length === 0,
    `${JSON.stringify(spoken)} -> ${JSON.stringify(result.text)}; unexpected ${JSON.stringify(drugEdits.map((c) => [c.original, c.corrected]))}`)
}

// --------------------------------------------------------------------------
// Positive: mishearings that must be recovered
// --------------------------------------------------------------------------

expectContains('metformin from \'met foreman\'',
  'tab met foreman five hundred mg b.d', 'Metformin')
expectContains('amoxicillin from \'a moxie sillin\'',
  'a moxie sillin 500mg t.d.s', 'Amoxicillin')
expectContains('pantoprazole from \'panto puzzle\'',
  'panto puzzle forty mg o.d', 'Pantoprazole')
expectContains('atorvastatin from \'author vast statin\'',
  'author vast statin twenty mg h.s', 'Atorvastatin')
expectContains('paracetamol from \'para seat a mole\'',
  'para seat a mole six fifty mg s.o.s', 'Paracetamol')
expectContains('telmisartan from \'tell me sartan\'',
  'tell me sartan forty mg od', 'Telmisartan')

// Dose and shorthand normalisation
expectContains('\'five hundred\' digitised', 'amoxicillin five hundred mg', '500')
expectContains('\'six fifty\' reads as 650', 'paracetamol six fifty mg', '650')
expectContains('t.d.s normalised', 'metformin 500 mg t.d.s', 'TDS')
expectContains('b.i.d folds to BD', 'metformin 500 mg bid', 'BD')
expectContains('unit spacing', 'pantoprazole 40mg od', '40 mg')
expectContains('milligram word to symbol', 'pantoprazole forty milligram', '40 mg')

// Devanagari drug names become Latin script, as a prescription requires
expectContains('devanagari amoxicillin', 'टैब अमॉक्सिसिलिन 500 mg', 'Amoxicillin')
expectContains('devanagari pantoprazole', 'पैंटोप्राजोल 40 mg', 'Pantoprazole')
expectContains('devanagari metformin', 'मेटफॉर्मिन 500 mg', 'Metformin')

// --------------------------------------------------------------------------
// Negative: things that must survive untouched
// --------------------------------------------------------------------------

// Drug-class morphemes standing alone must never resolve to a specific drug.
expectAbsent('bare \'statin\' is not Nystatin', 'patient is on a statin', 'Nystatin')
expectAbsent('bare \'cillin\' is not a drug', 'allergic to cillin group', 'Penicillin V')
expectAbsent('\'acid\' is not an acid drug', 'complains of acid reflux', 'Folic acid')

// Hindi function words must not become drugs.
expectAbsent('\'में तीन\' is not Memantine', 'दिन में तीन बार', 'Memantine')
expectUnchanged('hindi symptom sentence untouched', 'मरीज को तीन दिन से बुखार है')
expectUnchanged('marathi symptom sentence untouched', 'रुग्णाला तीन दिवसांपासून ताप आहे')

// Ordinary clinical English must not be rewritten into drug names.
expectUnchanged('plain symptom sentence', 'patient has fever and cough since three days')
expectUnchanged('examination findings', 'chest clear, no added sounds, abdomen soft non tender')
expectUnchanged('plan wording', 'review after five days and repeat the blood count')
expectUnchanged('common words', 'take one tablet after food with plenty of water')

// Correctly spelled drugs must pass through without being reported as edits.
expectUnchanged('already-correct amoxicillin', 'Amoxicillin 500 mg TDS')
expectUnchanged('already-correct pantoprazole', 'Pantoprazole 40 mg OD')

// --------------------------------------------------------------------------
// Glued dosage forms
//
// Vocabulary priming makes Whisper spell the drug right but it frequently drops
// the word boundary, emitting "Tabamoxicillin". Observed directly against
// faster-whisper `tiny` on synthesised speech, not hypothetical.
// --------------------------------------------------------------------------

expectContains('glued Tab is split', 'Tabamoxicillin 500mg', 'Tab Amoxicillin')
expectContains('glued Cap is split', 'Capgabapentin 300 mg hs', 'Cap Gabapentin')
// Glued *and* misheard *and* split mid-name, all at once. Whisper `tiny`
// produced exactly this from synthesised speech for "Tab Atorvastatin 20 mg".
expectContains('glued plus misheard plus split name',
  'Advise Tabatorvestat in 20mg at bedtime', 'Tab Atorvastatin')

// The form itself must survive. A span match on "Cap Gabapentin" scores high
// against "Gabapentin" alone and used to swallow the capsule.
for (const [form, line] of [['Tab', 'Tabamoxicillin 500mg'], ['Cap', 'Capgabapentin 300 mg'],
  ['Inj', 'Inj Ceftriaxone 1 g iv'], ['Syp', 'Syp Paracetamol 5 ml tds']]) {
  check(`${form} survives correction`, correct(line).text.includes(form),
    `${JSON.stringify(line)} -> ${JSON.stringify(correct(line).text)}`)
}

// Voiced/unvoiced confusion on the form. Whisper produced "Tapamoxicillin"
// from real audio; the final consonant of Tab/Cap is unvoiced in speech and ASR
// routinely picks the wrong one.
expectContains('misheard \'Tap\' glued', 'Tapamoxicillin 500 mg', 'Tab Amoxicillin')
expectContains('misheard \'Tap\' separate', 'Tap Amoxicillin 500 mg', 'Tab Amoxicillin')
expectContains('misheard \'Cab\' glued', 'Cabgabapentin 300 mg', 'Cap Gabapentin')
expectContains('misheard \'Sip\' becomes Syp', 'Sip Paracetamol 5 ml', 'Syp Paracetamol')

// ...but only when a drug follows. These form words are ordinary English too.
expectUnchanged('\'injection\' is not split', 'take the injection now')
expectUnchanged('\'capsules\' is not split', 'two capsules daily')
check('\'tap water\' is not a dosage form', !correct('turn on the tap water').text.includes('Tab'),
  correct('turn on the tap water').text)

// Dose and route must survive a drug correction.
check('dose survives', correct('Tab met foreman 500 bd').text.includes('500'),
  correct('Tab met foreman 500 bd').text)
check('route survives', correct('Inj Ceftriaxone 1 g iv bd').text.includes('IV'),
  correct('Inj Ceftriaxone 1 g iv bd').text)

// Casing is normalised to the canonical form without being reported as an edit.
const _case = correct('amoxicillin 500 mg tds')
check('lowercase drug is canonicalised', _case.text.includes('Amoxicillin'), _case.text)
check('casing alone is not reported',
  _case.corrections.filter((c) => c.kind === 'phonetic' || c.kind === 'alias').length === 0,
  `corrections=${JSON.stringify(_case.corrections.map((c) => [c.original, c.corrected]))}`)

// --------------------------------------------------------------------------
// Review flagging
// --------------------------------------------------------------------------

const _od = correct('metformin 500 mg od')
check('ambiguous OD is flagged for review',
  _od.corrections.some((c) => c.original.toLowerCase().replace(/^\.+|\.+$/g, '') === 'od' && !c.confident),
  `corrections=${JSON.stringify(_od.corrections.map((c) => [c.original, c.corrected, c.confident]))}`)

const _offsets = correct('tab met foreman 500 mg bd')
check('correction offsets point at the right text',
  _offsets.corrections.every((c) => _offsets.text.slice(c.start, c.end) === c.corrected),
  `text=${JSON.stringify(_offsets.text)} corrections=${JSON.stringify(_offsets.corrections.map((c) => [c.corrected, c.start, c.end]))}`)

// --------------------------------------------------------------------------

const failures = results.filter(([ok]) => !ok)
for (const [ok, name, detail] of results) {
  if (!ok) console.log(`  FAIL  ${name}\n        ${detail}`)
}
console.log(`\n${results.length - failures.length}/${results.length} passed`)
if (failures.length === 0) console.log(JSON.stringify(backendInfo()))
process.exit(failures.length ? 1 : 0)
