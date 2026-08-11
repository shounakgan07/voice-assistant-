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

/**
 * Whether a dictation is currently running.
 *
 * Held here rather than only in the panel because the content scripts need it
 * synchronously: the spacebar handler has to decide whether to preventDefault
 * in the same tick as the keypress, and an async round-trip to ask would be
 * too late to stop the page scrolling. The worker pushes this to every tab on
 * change so each one can answer locally.
 */
let dictationActive = false

async function broadcastState() {
  const tabs = await chrome.tabs.query({})
  await Promise.all(tabs.map((tab) =>
    tab.id === undefined
      ? null
      // Tabs with no content script (chrome://, the Web Store, tabs loaded
      // before install) reject. That is expected, not an error.
      : chrome.tabs.sendMessage(tab.id, { type: 'DICTATION_STATE', active: dictationActive })
        .catch(() => {}),
  ))
}

/**
 * Notice when the panel goes away.
 *
 * Closing the panel mid-dictation destroys its document and the recorder with
 * it, but nothing would have told the pages that. They would go on swallowing
 * the spacebar for the rest of the session, on every tab, with no dictation
 * running and no way for the doctor to work out why space had stopped working.
 * A port is the only reliable close signal an extension page has.
 */
chrome.runtime.onConnect.addListener((port) => {
  if (port.name !== 'panel') return
  port.onDisconnect.addListener(() => {
    if (!dictationActive) return
    dictationActive = false
    broadcastState()
  })
})

// The keyboard shortcuts. A command handler counts as a user gesture, which is
// what lets sidePanel.open() succeed here but not from a timer or a message.
chrome.commands.onCommand.addListener(async (command) => {
  if (command !== 'open-dictation' && command !== 'start-dictation') return

  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true })
  if (!tab) return

  // Set before opening, not after. The panel reads this as it boots, and a
  // panel that is already open is told directly below — between them both
  // cases are covered without the panel having to poll.
  if (command === 'start-dictation') {
    await chrome.storage.session.set({ autoStart: true })
  }

  try {
    await chrome.sidePanel.open({ tabId: tab.id })
  } catch (err) {
    // Chrome rejects the open on pages the extension cannot attach to
    // (chrome://, the Web Store). Nothing useful to do but say so.
    console.warn('could not open side panel:', err)
  }

  if (command === 'start-dictation') {
    // Reaches a panel that was already open. Fails harmlessly when the panel
    // is still booting, because that path uses the storage flag instead.
    chrome.runtime.sendMessage({ type: 'START_DICTATION' }).catch(() => {})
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

  // The panel telling us whether it is recording, so the pages can decide
  // whether the spacebar belongs to them or to us.
  if (msg?.type === 'DICTATION_STATE') {
    dictationActive = Boolean(msg.active)
    broadcastState()
    return undefined
  }

  // A content script asking on load — it may have been injected after the
  // last broadcast went out.
  if (msg?.type === 'GET_DICTATION_STATE') {
    sendResponse({ active: dictationActive })
    return undefined
  }

  // Space or Enter pressed on the page. Deliberately not relayed: a content
  // script's runtime.sendMessage is delivered to every extension context, so
  // the panel has already received these directly. Relaying would toggle pause
  // twice and cancel itself out.
  if (msg?.type === 'TOGGLE_PAUSE' || msg?.type === 'STOP_DICTATION') return undefined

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
