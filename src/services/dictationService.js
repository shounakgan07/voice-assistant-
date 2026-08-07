// Microphone capture and the dictation WebSocket.
//
// Wire protocol (see server/main.py):
//   client -> server  binary frames of little-endian int16 PCM, mono, 16 kHz
//                     text frame {"type":"stop"} to finish
//   server -> client  {type:"ready"} {type:"draft"} {type:"transcribing"}
//                     {type:"final"} {type:"error"}
//
// Nothing this file produces is authoritative. `draft` messages exist so the
// doctor can see the microphone is working; the `final` message carries the
// transcript from the full-accuracy pass and replaces everything shown before.

// Both the scheme and the host follow the page.
//
// Scheme: an https page cannot open a ws:// socket — the browser blocks it as
// mixed content — so the hardcoded ws:// broke the moment the app was served
// over TLS. TLS is not optional here either: getUserMedia is unavailable
// outside a secure context, so a page reached at anything other than localhost
// must be https, and the socket must therefore be wss.
//
// Host: defaulting to the page's own hostname means a device opening
// https://10.147.17.78:5173 talks to the backend on the same address without
// any per-device configuration. VITE_BACKEND_HOST overrides it when the
// backend lives elsewhere.
const SECURE = typeof window !== 'undefined' && window.location.protocol === 'https:';
const DEFAULT_HOST =
  typeof window !== 'undefined' ? `${window.location.hostname}:8000` : '127.0.0.1:8000';
const BACKEND_HOST = import.meta.env.VITE_BACKEND_HOST ?? DEFAULT_HOST;

const WS_URL = `${SECURE ? 'wss' : 'ws'}://${BACKEND_HOST}/ws/dictate`;
export const HTTP_URL = `${SECURE ? 'https' : 'http'}://${BACKEND_HOST}`;

const TARGET_SAMPLE_RATE = 16000;

function floatToInt16(input) {
  const out = new Int16Array(input.length);
  for (let i = 0; i < input.length; i += 1) {
    const s = Math.max(-1, Math.min(1, input[i]));
    out[i] = s < 0 ? s * 0x8000 : s * 0x7fff;
  }
  return out;
}

// Fallback only. The AudioContext is requested at 16 kHz so the browser
// resamples at the source, which is both higher quality and free; this runs
// only where that request is refused and the context comes back at 44.1/48 kHz.
function resampleLinear(input, fromRate, toRate) {
  if (fromRate === toRate) return input;
  const ratio = fromRate / toRate;
  const out = new Float32Array(Math.floor(input.length / ratio));
  for (let i = 0; i < out.length; i += 1) {
    const pos = i * ratio;
    const idx = Math.floor(pos);
    const frac = pos - idx;
    const a = input[idx];
    const b = idx + 1 < input.length ? input[idx + 1] : a;
    out[i] = a + (b - a) * frac;
  }
  return out;
}

export class DictationService {
  constructor() {
    this.socket = null;
    this.stream = null;
    this.audioContext = null;
    this.workletNode = null;
    this.sourceNode = null;
    this.handlers = {};
    this.active = false;
  }

  static isSupported() {
    return Boolean(
      navigator.mediaDevices?.getUserMedia &&
        window.AudioContext &&
        window.AudioWorklet &&
        window.WebSocket,
    );
  }

  on(handlers) {
    this.handlers = { ...this.handlers, ...handlers };
  }

  _emit(event, payload) {
    this.handlers[event]?.(payload);
  }

  async start() {
    if (this.active) return;
    this.active = true;

    try {
      this.stream = await navigator.mediaDevices.getUserMedia({
        audio: {
          channelCount: 1,
          // Noise suppression and AGC help far more than they hurt for a
          // clinician speaking across a desk. Echo cancellation is on because
          // the browser may still be playing a previous read-back.
          echoCancellation: true,
          noiseSuppression: true,
          autoGainControl: true,
        },
      });
    } catch (error) {
      this.active = false;
      this._emit('error', `Microphone access denied: ${error.message}`);
      return;
    }

    // Asking for 16 kHz up front avoids resampling in JS and matches what
    // Whisper expects. Browsers may decline and hand back their native rate,
    // which resampleLinear then covers.
    this.audioContext = new AudioContext({ sampleRate: TARGET_SAMPLE_RATE });
    const actualRate = this.audioContext.sampleRate;
    if (actualRate !== TARGET_SAMPLE_RATE) {
      console.warn(
        `AudioContext returned ${actualRate} Hz, not ${TARGET_SAMPLE_RATE}; resampling in JS.`,
      );
    }

    try {
      await this.audioContext.audioWorklet.addModule('/pcm-worklet.js');
    } catch (error) {
      this.active = false;
      await this._teardownAudio();
      this._emit('error', `Could not load audio worklet: ${error.message}`);
      return;
    }

    await this._openSocket();
    if (!this.active) return;

    this.sourceNode = this.audioContext.createMediaStreamSource(this.stream);
    this.workletNode = new AudioWorkletNode(this.audioContext, 'pcm-collector', {
      processorOptions: { chunkSize: 2048 },
    });

    this.workletNode.port.onmessage = ({ data }) => {
      this._emit('level', data.rms);
      if (this.socket?.readyState !== WebSocket.OPEN) return;
      const resampled = resampleLinear(data.samples, actualRate, TARGET_SAMPLE_RATE);
      this.socket.send(floatToInt16(resampled).buffer);
    };

    this.sourceNode.connect(this.workletNode);
    // The worklet emits no audio, but Chrome will not pull from a node that
    // reaches no destination, so the graph must terminate somewhere.
    this.workletNode.connect(this.audioContext.destination);
  }

  _openSocket() {
    return new Promise((resolve) => {
      this.socket = new WebSocket(WS_URL);
      this.socket.binaryType = 'arraybuffer';

      this.socket.onopen = () => resolve();
      this.socket.onerror = () => {
        this._emit('error', `Could not reach the dictation server at ${WS_URL}.`);
        resolve();
      };
      this.socket.onclose = () => {
        if (this.active) this._emit('closed');
      };
      this.socket.onmessage = ({ data }) => {
        let message;
        try {
          message = JSON.parse(data);
        } catch {
          return;
        }
        this._emit(message.type, message);
      };
    });
  }

  /** Ask the server to finish. The `final` message arrives afterwards. */
  stop() {
    if (!this.active) return;
    if (this.socket?.readyState === WebSocket.OPEN) {
      this.socket.send(JSON.stringify({ type: 'stop' }));
    }
    // The microphone is released immediately, but the socket stays open: the
    // final transcript is still coming and closing now would discard it.
    this._teardownAudio();
  }

  /** Abandon the dictation without waiting for a transcript. */
  cancel() {
    this.active = false;
    this._teardownAudio();
    this.socket?.close();
    this.socket = null;
  }

  finish() {
    this.active = false;
    this.socket?.close();
    this.socket = null;
  }

  async _teardownAudio() {
    if (this.workletNode?.port) {
      this.workletNode.port.onmessage = null;
    }
    this.workletNode?.disconnect();
    this.sourceNode?.disconnect();
    this.stream?.getTracks().forEach((track) => track.stop());
    if (this.audioContext && this.audioContext.state !== 'closed') {
      await this.audioContext.close().catch(() => {});
    }
    this.workletNode = null;
    this.sourceNode = null;
    this.stream = null;
    this.audioContext = null;
  }
}

export async function buildNote(transcript, language = 'en') {
  const body = new FormData();
  body.append('transcript', transcript);
  body.append('language', language);

  const response = await fetch(`${HTTP_URL}/api/note`, { method: 'POST', body });
  const payload = await response.json().catch(() => ({}));
  if (!response.ok) {
    throw new Error(payload.error || `Note generation failed (${response.status})`);
  }
  return payload;
}

export async function fetchHealth() {
  const response = await fetch(`${HTTP_URL}/health`);
  if (!response.ok) throw new Error(`Backend unhealthy (${response.status})`);
  return response.json();
}
