export default function TextInputBar({ text, onTextChange, onSend, disabled, micSlot }) {
  const handleSend = () => {
    if (!text.trim()) return;
    onSend(text.trim());
  };

  const handleKeyDown = (e) => {
    if (e.key === "Enter") handleSend();
  };

  return (
    <div className="text-input-bar">
      <input
        type="text"
        value={text}
        onChange={(e) => onTextChange(e.target.value)}
        onKeyDown={handleKeyDown}
        placeholder="Type a message or tap the mic to speak..."
        disabled={disabled}
      />
      {micSlot}
      <button onClick={handleSend} disabled={disabled || !text.trim()}>
        Send
      </button>
    </div>
  );
}