export default function ConversationHistory({ history }) {
  if (history.length === 0) return null;

  return (
    <div className="conversation-history">
      <h3>Conversation Log</h3>
      {history.map((turn, i) => (
        <div key={i} className="history-turn">
          <div className="history-user">
            <span className="tag">You</span> {turn.transcript}
          </div>
          <div className="history-meta">
            Intent: <strong>{turn.intentId}</strong> · Confidence:{" "}
            <strong>{Math.round(turn.confidence * 100)}%</strong>
          </div>
          <div className="history-assistant">
            <span className="tag tag-assistant">Assistant</span> {turn.responseText}
          </div>
        </div>
      ))}
    </div>
  );
}