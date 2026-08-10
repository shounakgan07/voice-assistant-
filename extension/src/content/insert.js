/**
 * Inserts dictated text into whatever field the doctor was last typing in.
 *
 * ## Why the last-focused element is remembered rather than read on demand
 *
 * The moment the doctor clicks Stop in the side panel, focus leaves the page.
 * `document.activeElement` at insertion time is therefore useless — it reports
 * the body. The target has to be captured while the doctor still had it,
 * which is what the focusin listener below is for.
 *
 * ## Why frames are reported to the service worker
 *
 * Hospital software is iframe-heavy, and a content script runs in every frame
 * independently. Broadcasting the insert would let whichever frame answered
 * first win, which is a coin flip. Instead each frame reports focus changes up
 * to the worker, which remembers the most recent one and addresses the insert
 * to that frame specifically.
 */

let lastEditable = null

function isEditable(el) {
  if (!el || el.disabled || el.readOnly) return false
  const tag = el.tagName
  if (tag === 'TEXTAREA') return true
  if (tag === 'INPUT') {
    // Only the free-text input types. Inserting a prescription into a date or
    // colour picker is never what was meant.
    return /^(text|search|url|tel|email|password|number|)$/i.test(el.type || '')
  }
  return el.isContentEditable === true
}

document.addEventListener(
  'focusin',
  (event) => {
    const el = event.target
    if (!isEditable(el)) return
    lastEditable = el
    // Tell the worker this frame owns the caret now.
    chrome.runtime.sendMessage({ type: 'FOCUS_CHANGED' }).catch(() => {})
  },
  true,
)

/**
 * Put `text` into `el` at the caret.
 *
 * execCommand is tried first despite being deprecated: it is still the only
 * call that produces a genuine beforeinput/input pair, respects the existing
 * selection, and lands in the browser's native undo stack. Frameworks that
 * track their own state — React in particular — accept it without any special
 * handling. The manual paths below are the fallback for the cases where it
 * returns false.
 */
function insertAtCaret(el, text) {
  el.focus()

  if (document.execCommand('insertText', false, text)) return true

  if (el.tagName === 'INPUT' || el.tagName === 'TEXTAREA') {
    const start = el.selectionStart ?? el.value.length
    const end = el.selectionEnd ?? el.value.length
    const next = el.value.slice(0, start) + text + el.value.slice(end)

    // React installs its own value setter on the element instance and uses it
    // to detect changes. Assigning through the prototype setter is what makes
    // the framework see a real edit rather than silently reverting on the next
    // render.
    const proto = el.tagName === 'TEXTAREA' ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype
    const setter = Object.getOwnPropertyDescriptor(proto, 'value')?.set
    if (setter) setter.call(el, next)
    else el.value = next

    const caret = start + text.length
    el.setSelectionRange?.(caret, caret)
    el.dispatchEvent(new InputEvent('input', { bubbles: true, data: text, inputType: 'insertText' }))
    el.dispatchEvent(new Event('change', { bubbles: true }))
    return true
  }

  if (el.isContentEditable) {
    const selection = window.getSelection()
    if (selection && selection.rangeCount > 0) {
      const range = selection.getRangeAt(0)
      range.deleteContents()
      const node = document.createTextNode(text)
      range.insertNode(node)
      range.setStartAfter(node)
      range.collapse(true)
      selection.removeAllRanges()
      selection.addRange(range)
    } else {
      el.append(document.createTextNode(text))
    }
    el.dispatchEvent(new InputEvent('input', { bubbles: true, data: text, inputType: 'insertText' }))
    return true
  }

  return false
}

function describe(el) {
  const label =
    el.getAttribute?.('aria-label') ||
    el.getAttribute?.('name') ||
    el.getAttribute?.('placeholder') ||
    el.id
  const tag = el.tagName.toLowerCase()
  return label ? `${tag} "${label}"` : tag
}

chrome.runtime.onMessage.addListener((msg, _sender, sendResponse) => {
  if (msg?.type !== 'INSERT_TEXT') return undefined

  // isConnected guards the single-page-app case: the doctor's field can be
  // unmounted and replaced while the panel is transcribing, leaving a detached
  // node that accepts text nobody will ever see.
  const target = lastEditable && lastEditable.isConnected ? lastEditable : null
  if (!target) {
    sendResponse({ ok: false, reason: 'click into a text field on the page first' })
    return true
  }

  try {
    const ok = insertAtCaret(target, msg.text)
    sendResponse(ok ? { ok: true, target: describe(target) } : { ok: false, reason: 'the field rejected the text' })
  } catch (err) {
    sendResponse({ ok: false, reason: String(err?.message || err) })
  }
  return true
})
