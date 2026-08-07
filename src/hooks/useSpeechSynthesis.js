import { useCallback } from "react";
import { ttsService } from "../services/ttsService";

export function useSpeechSynthesis() {
  const playResponseAudio = useCallback((base64Audio) => {
    ttsService.playFromBase64(base64Audio);
  }, []);

  const stopSpeaking = useCallback(() => {
    ttsService.stop();
  }, []);

  return { playResponseAudio, stopSpeaking, isSupported: ttsService.isSupported() };
}