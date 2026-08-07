class LocalTTSService {
  constructor() {
    this.audio = null;
  }

  isSupported() {
    return true;
  }

  playFromBase64(base64Audio) {
    if (!base64Audio) return;

    if (this.audio) {
      this.audio.pause();
    }

    const audioSrc = `data:audio/wav;base64,${base64Audio}`;
    this.audio = new Audio(audioSrc);
    this.audio.play().catch((err) => {
      console.error("Audio playback failed:", err);
    });
  }

  stop() {
    if (this.audio) {
      this.audio.pause();
      this.audio.currentTime = 0;
    }
  }
}

export const ttsService = new LocalTTSService();