import { useState, useCallback } from "react";
import { sttService } from "../services/sttService";

export function useSpeechRecognition() {
  const [isRecording, setIsRecording] = useState(false);
  const [isTranscribing, setIsTranscribing] = useState(false);
  const [isResponding, setIsResponding] = useState(false);
  const [error, setError] = useState(null);

  const startRecording = useCallback(async () => {
    setError(null);
    await sttService.start({ onError: (err) => setError(err) });
    setIsRecording(true);
  }, []);

  const stopAndTranscribe = useCallback(async () => {
    setIsRecording(false);
    setIsTranscribing(true);
    try {
      const result = await sttService.stopAndTranscribe();
      setIsTranscribing(false);
      return result; // { transcript, detected_language }
    } catch (err) {
      setError(err.message || "Transcription failed.");
      setIsTranscribing(false);
      return null;
    }
  }, []);

  const fetchResponse = useCallback(async (transcript, language) => {
    setIsResponding(true);
    try {
      const result = await sttService.fetchResponse(transcript, language);
      setIsResponding(false);
      return result; // { response, audio }
    } catch (err) {
      setError(err.message || "Response generation failed.");
      setIsResponding(false);
      return null;
    }
  }, []);

  return {
    isRecording,
    isTranscribing,
    isResponding,
    error,
    startRecording,
    stopAndTranscribe,
    fetchResponse,
    isSupported: sttService.isSupported(),
  };
}