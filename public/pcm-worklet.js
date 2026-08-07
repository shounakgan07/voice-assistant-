// AudioWorklet that collects microphone PCM for the dictation WebSocket.
//
// Lives in public/ rather than src/ because addModule() needs a real URL and
// the worklet runs in a separate global scope — Vite must not bundle it into
// the main graph.
//
// The old MediaRecorder path could not be reused for streaming: it emits webm
// chunks where only the first carries container headers, so no later chunk is
// independently decodable. Raw PCM has no such problem, and Whisper wants
// float samples anyway.

const DEFAULT_CHUNK = 2048; // 128 ms at 16 kHz

class PCMCollector extends AudioWorkletProcessor {
  constructor(options) {
    super();
    this.chunkSize = options?.processorOptions?.chunkSize ?? DEFAULT_CHUNK;
    this.buffer = new Float32Array(this.chunkSize);
    this.offset = 0;
  }

  process(inputs) {
    const channel = inputs[0]?.[0];
    if (!channel) return true;

    for (let i = 0; i < channel.length; i += 1) {
      this.buffer[this.offset] = channel[i];
      this.offset += 1;

      if (this.offset === this.chunkSize) {
        // Root mean square rides along so the level meter reflects the samples
        // actually being sent, rather than a second analyser node reading the
        // stream separately and drifting out of step with them.
        let sum = 0;
        for (let j = 0; j < this.chunkSize; j += 1) sum += this.buffer[j] * this.buffer[j];
        const rms = Math.sqrt(sum / this.chunkSize);

        const copy = this.buffer.slice(0);
        this.port.postMessage({ samples: copy, rms }, [copy.buffer]);
        this.offset = 0;
      }
    }
    return true;
  }
}

registerProcessor('pcm-collector', PCMCollector);
