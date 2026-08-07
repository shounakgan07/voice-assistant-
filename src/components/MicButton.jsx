export default function MicButton({ isListening, status, onClick, disabled, compact = false }) {
  return (
    <button
      className={`mic-button ${compact ? "mic-button-compact" : ""} ${
        isListening ? "listening" : ""
      } ${status === "processing" ? "processing" : ""}`}
      onClick={onClick}
      disabled={disabled || status === "processing"}
      aria-label={isListening ? "Stop recording" : "Start recording"}
    >
      <svg
        className="mic-icon-svg"
        viewBox="0 0 24 24"
        fill="none"
        xmlns="http://www.w3.org/2000/svg"
      >
        <path
          d="M12 15c1.66 0 3-1.34 3-3V6c0-1.66-1.34-3-3-3S9 4.34 9 6v6c0 1.66 1.34 3 3 3z"
          fill="currentColor"
        />
        <path
          d="M17 12c0 2.76-2.24 5-5 5s-5-2.24-5-5H5c0 3.53 2.61 6.43 6 6.92V21h2v-2.08c3.39-.49 6-3.39 6-6.92h-2z"
          fill="currentColor"
        />
      </svg>
      {!compact && (
        <span>
          {status === "processing" ? "Processing..." : isListening ? "Listening..." : "Tap to Speak"}
        </span>
      )}
    </button>
  );
}