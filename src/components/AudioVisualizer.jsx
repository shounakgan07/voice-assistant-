import { useEffect, useRef } from "react";

// Draws real-time mic amplitude using the Web Audio API's AnalyserNode.
// This is genuine signal data, not a decorative CSS animation.
export default function AudioVisualizer({ isListening }) {
  const canvasRef = useRef(null);
  const streamRef = useRef(null);
  const audioCtxRef = useRef(null);
  const rafRef = useRef(null);

  useEffect(() => {
    if (!isListening) {
      cleanup();
      return;
    }

    let analyser;
    let dataArray;

    async function setup() {
      try {
        const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
        streamRef.current = stream;

        const audioCtx = new (window.AudioContext || window.webkitAudioContext)();
        audioCtxRef.current = audioCtx;

        const source = audioCtx.createMediaStreamSource(stream);
        analyser = audioCtx.createAnalyser();
        analyser.fftSize = 256;
        source.connect(analyser);

        dataArray = new Uint8Array(analyser.frequencyBinCount);

        draw();
      } catch (err) {
        console.error("Mic visualizer error:", err);
      }
    }

    function draw() {
      const canvas = canvasRef.current;
      if (!canvas || !analyser) return;

      const ctx = canvas.getContext("2d");
      const width = canvas.width;
      const height = canvas.height;

      analyser.getByteFrequencyData(dataArray);

      ctx.clearRect(0, 0, width, height);

      const barCount = 32;
      const barWidth = width / barCount;

      for (let i = 0; i < barCount; i++) {
        const value = dataArray[i] || 0;
        const barHeight = (value / 255) * height;

        ctx.fillStyle = `rgba(15, 76, 129, ${0.4 + value / 400})`;
        ctx.fillRect(
          i * barWidth + 1,
          height - barHeight,
          barWidth - 2,
          barHeight
        );
      }

      rafRef.current = requestAnimationFrame(draw);
    }

    setup();

    return () => cleanup();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [isListening]);

  function cleanup() {
    if (rafRef.current) cancelAnimationFrame(rafRef.current);
    if (streamRef.current) {
      streamRef.current.getTracks().forEach((track) => track.stop());
    }
    if (audioCtxRef.current) {
      audioCtxRef.current.close();
    }
  }

  return (
    <div className="visualizer-container">
      <canvas ref={canvasRef} width={280} height={60} className="visualizer-canvas" />
      {!isListening && <div className="visualizer-idle">Mic idle</div>}
    </div>
  );
}