// Exports the current session's conversation history as downloadable
// JSON or plain text — useful for QA, review, and later feeding
// transcripts into training/evaluation of the real AI agent.

export function exportAsJSON(history) {
  const blob = new Blob([JSON.stringify(history, null, 2)], {
    type: "application/json",
  });
  downloadBlob(blob, `voice-assistant-session-${Date.now()}.json`);
}

export function exportAsText(history) {
  const lines = history.map((turn, i) => {
    return [
      `Turn ${i + 1} [${turn.language}]`,
      `User: ${turn.transcript}`,
      `Intent: ${turn.intentId} (confidence: ${Math.round(turn.confidence * 100)}%)`,
      `Assistant: ${turn.responseText}`,
      "",
    ].join("\n");
  });

  const blob = new Blob([lines.join("\n")], { type: "text/plain" });
  downloadBlob(blob, `voice-assistant-session-${Date.now()}.txt`);
}

function downloadBlob(blob, filename) {
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  document.body.removeChild(a);
  URL.revokeObjectURL(url);
}