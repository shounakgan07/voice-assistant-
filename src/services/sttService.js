const BACKEND_URL = "http://127.0.0.1:8000";
const SILENCE_THRESHOLD = 8; // volume level below which we count as "silence" (0-255 scale)
const SILENCE_DURATION_MS = 2000; // how long silence must persist to auto-stop

class LocalSTTService {
  constructor() {
    this.mediaRecorder = null;
    this.audioChunks = [];
    this.stream = null;
    this.audioContext = null;
    this.analyser = null;
    this.silenceCheckInterval = null;
  }

  isSupported() {
    return !!(navigator.mediaDevices && window.MediaRecorder);
  }

  async start({ onError, onAutoStop }) {
    if (!this.isSupported()) {
      onError?.("Audio recording not supported in this browser.");
      return;
    }

    try {
      this.stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      this.mediaRecorder = new MediaRecorder(this.stream);
      this.audioChunks = [];

      this.mediaRecorder.ondataavailable = (e) => {
        if (e.data.size > 0) this.audioChunks.push(e.data);
      };

      this.mediaRecorder.start();
      this._startSilenceDetection(onAutoStop);
    } catch (err) {
      onError?.(err.message || "Microphone access denied.");
    }
  }

  _startSilenceDetection(onAutoStop) {
    this.audioContext = new (window.AudioContext || window.webkitAudioContext)();
    const source = this.audioContext.createMediaStreamSource(this.stream);
    this.analyser = this.audioContext.createAnalyser();
    this.analyser.fftSize = 512;
    source.connect(this.analyser);

    const dataArray = new Uint8Array(this.analyser.frequencyBinCount);
    let silenceStart = null;

    this.silenceCheckInterval = setInterval(() => {
      this.analyser.getByteFrequencyData(dataArray);
      const avgVolume = dataArray.reduce((a, b) => a + b, 0) / dataArray.length;

      if (avgVolume < SILENCE_THRESHOLD) {
        if (silenceStart === null) {
          silenceStart = Date.now();
        } else if (Date.now() - silenceStart > SILENCE_DURATION_MS) {
          clearInterval(this.silenceCheckInterval);
          onAutoStop?.();
        }
      } else {
        silenceStart = null;
      }
    }, 200);
  }

  _stopSilenceDetection() {
    if (this.silenceCheckInterval) {
      clearInterval(this.silenceCheckInterval);
      this.silenceCheckInterval = null;
    }
    if (this.audioContext) {
      this.audioContext.close();
      this.audioContext = null;
    }
  }

  stopAndTranscribe() {
    return new Promise((resolve, reject) => {
      if (!this.mediaRecorder) {
        reject(new Error("No active recording."));
        return;
      }

      this._stopSilenceDetection();

      this.mediaRecorder.onstop = async () => {
        this.stream.getTracks().forEach((track) => track.stop());

        const audioBlob = new Blob(this.audioChunks, { type: "audio/webm" });
        const formData = new FormData();
        formData.append("audio", audioBlob, "recording.webm");

        try {
          const res = await fetch(`${BACKEND_URL}/api/transcribe`, {
            method: "POST",
            body: formData,
          });
          if (!res.ok) throw new Error(`Transcribe error: ${res.status}`);
          resolve(await res.json());
        } catch (err) {
          reject(err);
        }
      };

      this.mediaRecorder.stop();
    });
  }

  async fetchResponse(transcript, language) {
    const formData = new FormData();
    formData.append("transcript", transcript);
    formData.append("language", language);

    const res = await fetch(`${BACKEND_URL}/api/respond`, {
      method: "POST",
      body: formData,
    });
    if (!res.ok) throw new Error(`Respond error: ${res.status}`);
    return res.json();
  }
  // For typed input — skips STT, calls /api/respond directly.
  async fetchResponseForText(text, language = "en") {
    return this.fetchResponse(text, language);
  }
}

export const sttService = new LocalSTTService();