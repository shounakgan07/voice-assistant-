import { useEffect, useRef } from "react";

export default function ChatWindow({ messages, isTyping }) {
  const bottomRef = useRef(null);

  useEffect(() => {
    bottomRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [messages, isTyping]);

  return (
    <div className="chat-window">
      {messages.length === 0 && (
        <div className="chat-empty">Start speaking to begin the conversation.</div>
      )}

      {messages.map((msg) => (
        <div key={msg.id} className={`chat-row ${msg.role}`}>
          <div className={`chat-bubble ${msg.role}`}>
            <p>{msg.text}</p>
            <span className="chat-timestamp">
              {msg.timestamp.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}
            </span>
          </div>
        </div>
      ))}

      {isTyping && (
        <div className="chat-row assistant">
          <div className="chat-bubble assistant typing">
            <span className="dot" />
            <span className="dot" />
            <span className="dot" />
          </div>
        </div>
      )}

      <div ref={bottomRef} />
    </div>
  );
}