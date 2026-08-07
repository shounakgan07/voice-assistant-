export default function TranscriptPanel({ finalText, interimText, onSpeak, ttsSupported }) {
  return (
    <div className="transcript-panel">
      <div className="transcript-header">
        <h3>Live Transcript</h3>
        {ttsSupported && finalText && (
          <button className="speak-button" onClick={onSpeak}>
            🔊 Read Back
          </button>
        )}
      </div>
      <div className="transcript-body">
        <span className="final-text">{finalText}</span>{" "}
        <span className="interim-text">{interimText}</span>
        {!finalText && !interimText && (
          <span className="placeholder">Transcribed speech will appear here...</span>
        )}
      </div>
    </div>
  );
}