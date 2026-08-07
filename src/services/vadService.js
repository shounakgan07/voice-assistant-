// Lightweight, event-driven Voice Activity Detection (VAD)-like behavior.
//
// Current implementation: a silence timer that resets every time
// registerActivity() is called (we call this on every interim/final
// SpeechRecognition result). If no activity comes in within
// `silenceTimeoutMs`, onSilence() fires — the caller stops recognition
// and processes whatever transcript was captured.
//
// This is intentionally decoupled from SpeechRecognition internals.
// To later swap in real Silero VAD (running on raw PCM via Web Audio
// API + WebAssembly), you only need to replace what's INSIDE this
// class — start()/registerActivity()/stop() must keep the same
// signatures so useSpeechRecognition.js doesn't need to change.

const DEFAULT_SILENCE_TIMEOUT_MS = 2500;

class VADService {
  constructor(silenceTimeoutMs = DEFAULT_SILENCE_TIMEOUT_MS) {
    this.silenceTimeoutMs = silenceTimeoutMs;
    this.timer = null;
    this.onSilence = null;
    this.active = false;
  }

  start(onSilence) {
    this.onSilence = onSilence;
    this.active = true;
    this._resetTimer();
  }

  // Call every time speech activity is detected (interim or final result).
  registerActivity() {
    if (!this.active) return;
    this._resetTimer();
  }

  stop() {
    this.active = false;
    if (this.timer) clearTimeout(this.timer);
    this.timer = null;
  }

  _resetTimer() {
    if (this.timer) clearTimeout(this.timer);
    this.timer = setTimeout(() => {
      if (this.active) this.onSilence?.();
    }, this.silenceTimeoutMs);
  }
}

export function createVADService(silenceTimeoutMs) {
  return new VADService(silenceTimeoutMs);
}