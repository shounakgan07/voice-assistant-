/**
 * Tests for which keys a running dictation is allowed to take.
 *
 * The blast radius here is the whole browser. This rule runs in a content
 * script on every page, and getting it wrong does not break dictation — it
 * breaks *typing*, everywhere, in a way nobody would connect back to a
 * dictation extension. So the negative cases are the point: almost every
 * assertion below is "leave this key alone".
 *
 * Run: node extension/test/keys.test.mjs
 */

import { dictationKey, isTypingTarget, isInteractiveTarget } from '../src/lib/keys.js'

const results = []
const check = (name, condition, detail = '') => results.push([Boolean(condition), name, detail])

/** Minimal stand-in for a DOM element — enough for the predicates under test. */
function element(tagName, { contentEditable = false, matches = [] } = {}) {
  const el = {
    tagName: tagName.toUpperCase(),
    isContentEditable: contentEditable,
    closest(selector) {
      // Crude but faithful: the element "is inside" whatever it was told it is.
      return matches.some((m) => selector.includes(m)) ? el : null
    },
  }
  return el
}

const BODY = element('body')
const TEXTAREA = element('textarea')
const INPUT = element('input')
const SELECT = element('select')
const EDITABLE_DIV = element('div', { contentEditable: true })
const BUTTON = element('button', { matches: ['button'] })
const LINK = element('a', { matches: ['a[href]'] })

function key(code, target = BODY, modifiers = {}) {
  return {
    code,
    key: code === 'Space' ? ' ' : code === 'Enter' ? 'Enter' : code,
    target,
    repeat: false,
    ctrlKey: false, altKey: false, metaKey: false, shiftKey: false,
    ...modifiers,
  }
}

// --------------------------------------------------------------------------
// The keys we do take
// --------------------------------------------------------------------------

check('space on the page background pauses', dictationKey(key('Space')) === 'toggle-pause')
check('enter on the page background stops', dictationKey(key('Enter')) === 'stop')
check('numpad enter stops too', dictationKey(key('NumpadEnter')) === 'stop')

// --------------------------------------------------------------------------
// The keys we must not take — this is the part that matters
// --------------------------------------------------------------------------

check('space in a textarea is a space', dictationKey(key('Space', TEXTAREA)) === null)
check('space in an input is a space', dictationKey(key('Space', INPUT)) === null)
check('space in a contenteditable is a space', dictationKey(key('Space', EDITABLE_DIV)) === null)
check('enter in a textarea is a newline', dictationKey(key('Enter', TEXTAREA)) === null)
check('enter in an input submits the form', dictationKey(key('Enter', INPUT)) === null)
check('enter in a contenteditable is a newline', dictationKey(key('Enter', EDITABLE_DIV)) === null)

check('space on a button activates it', dictationKey(key('Space', BUTTON)) === null)
check('enter on a button activates it', dictationKey(key('Enter', BUTTON)) === null)
check('enter on a link follows it', dictationKey(key('Enter', LINK)) === null)
check('space on a select opens it', dictationKey(key('Space', SELECT)) === null)

// Modifiers mean the user is reaching for a browser or site shortcut.
for (const mod of ['ctrlKey', 'altKey', 'metaKey', 'shiftKey']) {
  check(`space with ${mod} is not ours`, dictationKey(key('Space', BODY, { [mod]: true })) === null)
  check(`enter with ${mod} is not ours`, dictationKey(key('Enter', BODY, { [mod]: true })) === null)
}

check('a held key does not repeat the action',
  dictationKey({ ...key('Space'), repeat: true }) === null)

// Everything else is somebody else's key.
for (const code of ['KeyA', 'Escape', 'Tab', 'ArrowDown', 'Backspace', 'F5']) {
  check(`${code} is left alone`, dictationKey(key(code)) === null)
}

// --------------------------------------------------------------------------
// The predicates themselves
// --------------------------------------------------------------------------

check('textarea is a typing target', isTypingTarget(TEXTAREA))
check('contenteditable is a typing target', isTypingTarget(EDITABLE_DIV))
check('body is not a typing target', !isTypingTarget(BODY))
check('null is not a typing target', !isTypingTarget(null))
check('button is interactive', isInteractiveTarget(BUTTON))
check('body is not interactive', !isInteractiveTarget(BODY))
check('a missing element is not interactive', !isInteractiveTarget(null))

// --------------------------------------------------------------------------

const failures = results.filter(([ok]) => !ok)
for (const [ok, name, detail] of results) {
  if (!ok) console.log(`  FAIL  ${name}\n        ${detail}`)
}
console.log(`\n${results.length - failures.length}/${results.length} passed`)
process.exit(failures.length ? 1 : 0)
