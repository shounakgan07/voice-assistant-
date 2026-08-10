/**
 * Microphone capture for the side panel.
 *
 * Produces exactly what Whisper wants: 16 kHz mono float samples. The
 * AudioContext is constructed at 16 kHz so the browser's own resampler does
 * the rate conversion, which is both better and cheaper than doing it here.
 *
 * An extension page is a secure context by origin, so getUserMedia works with
 * no TLS certificate involved. That is the single biggest practical advantage
 * the extension has over the web app, where every non-localhost device needs a
 * certificate accepted before the microphone will even turn on.
 *
 * Samples accumulate for the whole recording rather than streaming, because
 * there is no live draft pass here — the browser cannot afford to run a second
 * model concurrently, so the only transcript is the final one.
 */

const TARGET_SAMPLE_RATE = 16000

export class Recorder {
  constructor({ workletUrl, onLevel }) {
    this.workletUrl = workletUrl
    this.onLevel = onLevel
    this.context = null
    this.stream = null
    this.node = null
    this.source = null
    this.chunks = []
    this.totalSamples = 0
  }

  get seconds() {
    return this.totalSamples / TARGET_SAMPLE_RATE
  }

  async start() {
    this.stream = await navigator.mediaDevices.getUserMedia({
      audio: {
        channelCount: 1,
        // Whisper was trained on real-world audio, but a doctor dictating next
        // to a busy OPD desk is a harder case than anything in that data. The
        // browser's own cleanup is cheap and helps more than it hurts.
        echoCancellation: true,
        noiseSuppression: true,
        autoGainControl: true,
      },
    })

    this.context = new AudioContext({ sampleRate: TARGET_SAMPLE_RATE })
    await this.context.audioWorklet.addModule(this.workletUrl)

    this.source = this.context.createMediaStreamSource(this.stream)
    this.node = new AudioWorkletNode(this.context, 'pcm-collector')
    this.node.port.onmessage = ({ data }) => {
      this.chunks.push(data.samples)
      this.totalSamples += data.samples.length
      this.onLevel?.(data.rms)
    }

    // The worklet has no output, but Chrome suspends a graph with no path to
    // the destination. Connecting through keeps it scheduled; the node emits
    // nothing, so there is no feedback loop.
    this.source.connect(this.node)
    this.node.connect(this.context.destination)
  }

  /** Stop capture and return every sample as one Float32Array. */
  async stop() {
    if (this.node?.port) this.node.port.onmessage = null
    this.source?.disconnect()
    this.node?.disconnect()
    this.stream?.getTracks().forEach((t) => t.stop())
    await this.context?.close().catch(() => {})

    const merged = new Float32Array(this.totalSamples)
    let offset = 0
    for (const chunk of this.chunks) {
      merged.set(chunk, offset)
      offset += chunk.length
    }

    this.context = this.stream = this.node = this.source = null
    this.chunks = []
    return merged
  }
}
