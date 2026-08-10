/**
 * Opens the dictation panel and routes text to the page.
 *
 * The service worker does almost nothing on purpose. Whisper cannot run here —
 * MV3 workers are killed after ~30 s idle and have no WebGPU — so all the real
 * work lives in the side panel, which stays alive as long as it is open. This
 * file exists to own the two things only the worker can do: the keyboard
 * command and cross-context messaging.
 */

// Clicking the toolbar icon opens the panel. Set once at install rather than
// handled per-click, because the API refuses to open a panel outside a user
// gesture and this route is exempt.
chrome.runtime.onInstalled.addListener(() => {
  chrome.sidePanel.setPanelBehavior({ openPanelOnActionClick: true }).catch(() => {})
})

// The keyboard shortcut. A command handler counts as a user gesture, which is
// what lets sidePanel.open() succeed here but not from a timer or a message.
chrome.commands.onCommand.addListener(async (command) => {
  if (command !== 'open-dictation') return
  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true })
  if (!tab) return
  try {
    await chrome.sidePanel.open({ tabId: tab.id })
  } catch (err) {
    // Chrome rejects the open on pages the extension cannot attach to
    // (chrome://, the Web Store). Nothing useful to do but say so.
    console.warn('could not open side panel:', err)
  }
})

/**
 * Which frame last held an editable field, per tab.
 *
 * Hospital software is iframe-heavy and a content script runs in every frame.
 * Without this the insert would be broadcast and whichever frame replied first
 * would win, which is a coin flip rather than a decision. Frames report their
 * focus changes here and the insert is addressed to the one that reported last.
 *
 * A plain Map is correct despite the worker being killed when idle: losing it
 * costs one fallback to the top frame, and the doctor's next click into a
 * field repopulates it.
 */
const focusedFrame = new Map() // tabId -> frameId

chrome.tabs.onRemoved.addListener((tabId) => focusedFrame.delete(tabId))

/**
 * Insert text into the active tab's focused field.
 *
 * Routed through the worker rather than sent from the panel directly, so that
 * a failure to reach the content script has one place to report from. The
 * content script is not present on restricted pages, and the doctor needs to
 * be told that rather than watching text vanish.
 */
chrome.runtime.onMessage.addListener((msg, sender, sendResponse) => {
  if (msg?.type === 'FOCUS_CHANGED') {
    if (sender.tab?.id !== undefined && sender.frameId !== undefined) {
      focusedFrame.set(sender.tab.id, sender.frameId)
    }
    return undefined
  }

  if (msg?.type !== 'INSERT_TEXT') return undefined

  ;(async () => {
    const [tab] = await chrome.tabs.query({ active: true, currentWindow: true })
    if (!tab?.id) {
      sendResponse({ ok: false, reason: 'no active tab' })
      return
    }
    const frameId = focusedFrame.get(tab.id) ?? 0
    try {
      const result = await chrome.tabs.sendMessage(
        tab.id,
        { type: 'INSERT_TEXT', text: msg.text },
        { frameId },
      )
      sendResponse(result ?? { ok: false, reason: 'click into a text field on the page first' })
    } catch {
      sendResponse({
        ok: false,
        reason: 'this page does not allow extensions (chrome:// and the Web Store are blocked)',
      })
    }
  })()

  return true // keep the message channel open for the async reply
})
