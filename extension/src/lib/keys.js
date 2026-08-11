/**
 * Which keypresses belong to a running dictation.
 *
 * Shared by the panel and the content script because they must agree exactly.
 * The two run in different bundles and different worlds — one is an extension
 * page, the other is injected into someone else's site — and if the rule for
 * "is this key ours?" were written twice it would drift, leaving space
 * pausing in one place and typing a space in the other.
 *
 * ## The rule
 *
 * A bare key is only ours while a dictation is running *and* the keypress has
 * nowhere better to go. Space and Enter are the two most overloaded keys on
 * the keyboard: space scrolls pages and types, Enter submits forms and adds
 * newlines. The whole flow asks the doctor to click into the field they want
 * the note in, so their focus is usually somewhere those meanings matter.
 * Taking the key unconditionally would break typing across the entire browser.
 */

/** Elements where a keystroke is text, not a command. */
export function isTypingTarget(el) {
  if (!el) return false
  const tag = el.tagName
  if (tag === 'TEXTAREA' || tag === 'INPUT' || tag === 'SELECT') return true
  return el.isContentEditable === true
}

/** Elements that act on Space or Enter themselves. */
const INTERACTIVE = 'button, a[href], select, [role="button"], [role="link"], summary'

export function isInteractiveTarget(el) {
  return Boolean(el?.closest?.(INTERACTIVE))
}

/**
 * What this keypress means for a running dictation.
 *
 * @param {KeyboardEvent} event
 * @returns {'toggle-pause'|'stop'|null} null when the key is not ours
 */
export function dictationKey(event) {
  // Any modifier means the user is reaching for something else — a browser
  // shortcut, a site shortcut, Shift+Enter for a soft newline.
  if (event.ctrlKey || event.altKey || event.metaKey || event.shiftKey) return null
  // Holding a key down is not repeated intent to pause.
  if (event.repeat) return null

  if (isTypingTarget(event.target) || isInteractiveTarget(event.target)) return null

  if (event.code === 'Space' || event.key === ' ') return 'toggle-pause'
  if (event.code === 'Enter' || event.code === 'NumpadEnter' || event.key === 'Enter') return 'stop'
  return null
}
