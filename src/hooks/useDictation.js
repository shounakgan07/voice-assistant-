import { useCallback, useEffect, useRef, useState } from 'react';
import { DictationService } from '../services/dictationService';

// idle -> recording -> transcribing -> review -> idle
export const STATUS = {
  IDLE: 'idle',
  RECORDING: 'recording',
  TRANSCRIBING: 'transcribing',
  REVIEW: 'review',
};

const EMPTY_RESULT = {
  transcript: '',
  rawTranscript: '',
  corrections: [],
  words: [],
  language: null,
  duration: 0,
};

/**
 * Owns one dictation at a time.
 *
 * The live text (`committed` / `tentative`) and the final `result` are held
 * separately and deliberately never merged. Live text is provisional and gets
 * thrown away the moment the authoritative transcript lands; keeping them in
 * one field would make it possible to edit draft text and have that edit
 * silently discarded.
 */
export function useDictation() {
  const [status, setStatus] = useState(STATUS.IDLE);
  const [committed, setCommitted] = useState('');
  const [tentative, setTentative] = useState('');
  const [level, setLevel] = useState(0);
  const [error, setError] = useState(null);
  const [result, setResult] = useState(EMPTY_RESULT);
  const [detectedLanguage, setDetectedLanguage] = useState(null);

  const serviceRef = useRef(null);

  const teardown = useCallback(() => {
    serviceRef.current?.finish();
    serviceRef.current = null;
    setLevel(0);
  }, []);

  const start = useCallback(async () => {
    if (serviceRef.current) return;

    setError(null);
    setCommitted('');
    setTentative('');
    setResult(EMPTY_RESULT);
    setDetectedLanguage(null);
    setStatus(STATUS.RECORDING);

    const service = new DictationService();
    serviceRef.current = service;

    service.on({
      draft: (message) => {
        setCommitted(message.committed || '');
        setTentative(message.tentative || '');
        if (message.language) setDetectedLanguage(message.language);
      },
      transcribing: () => setStatus(STATUS.TRANSCRIBING),
      final: (message) => {
        setResult({
          transcript: message.transcript || '',
          rawTranscript: message.raw_transcript || '',
          corrections: message.corrections || [],
          words: message.words || [],
          language: message.language || null,
          duration: message.duration || 0,
        });
        if (message.language) setDetectedLanguage(message.language);
        setStatus(STATUS.REVIEW);
        setTentative('');
        teardown();
      },
      error: (message) => {
        setError(typeof message === 'string' ? message : message.message);
        setStatus(STATUS.IDLE);
        teardown();
      },
      closed: () => {
        // Only a problem while still recording. After `final` the service has
        // already been torn down and this is the expected close.
        setStatus((current) => {
          if (current === STATUS.RECORDING || current === STATUS.TRANSCRIBING) {
            setError('Connection to the dictation server was lost.');
            return STATUS.IDLE;
          }
          return current;
        });
      },
      level: setLevel,
    });

    await service.start();
  }, [teardown]);

  const stop = useCallback(() => {
    if (!serviceRef.current) return;
    setStatus(STATUS.TRANSCRIBING);
    setLevel(0);
    serviceRef.current.stop();
  }, []);

  const cancel = useCallback(() => {
    serviceRef.current?.cancel();
    serviceRef.current = null;
    setStatus(STATUS.IDLE);
    setCommitted('');
    setTentative('');
    setLevel(0);
  }, []);

  const reset = useCallback(() => {
    setStatus(STATUS.IDLE);
    setResult(EMPTY_RESULT);
    setCommitted('');
    setTentative('');
    setError(null);
  }, []);

  useEffect(() => () => serviceRef.current?.cancel(), []);

  return {
    status,
    committed,
    tentative,
    level,
    error,
    result,
    detectedLanguage,
    isRecording: status === STATUS.RECORDING,
    isSupported: DictationService.isSupported(),
    start,
    stop,
    cancel,
    reset,
    setResult,
  };
}

/**
 * Keyboard control for the microphone.
 *
 * Two modes, following Handy (github.com/cjpais/Handy): hold-to-talk for a
 * quick correction, toggle for a long note. Toggle is the default here where
 * Handy defaults to hold — a clinical note runs minutes, and holding a key
 * that long is its own kind of hostile.
 *
 * Suppressed while a text field has focus so the shortcut cannot fire mid-edit
 * of a transcript.
 */
export function useDictationShortcut({ mode, isRecording, onStart, onStop, enabled = true }) {
  const heldRef = useRef(false);

  useEffect(() => {
    if (!enabled) return undefined;

    const isEditing = () => {
      const el = document.activeElement;
      if (!el) return false;
      return (
        el.tagName === 'INPUT' ||
        el.tagName === 'TEXTAREA' ||
        el.tagName === 'SELECT' ||
        el.isContentEditable
      );
    };

    const isShortcut = (event) => event.ctrlKey && event.code === 'Space';

    const handleKeyDown = (event) => {
      if (!isShortcut(event) || isEditing()) return;
      event.preventDefault();

      if (mode === 'hold') {
        if (heldRef.current) return; // ignore auto-repeat
        heldRef.current = true;
        if (!isRecording) onStart();
        return;
      }
      if (event.repeat) return;
      if (isRecording) onStop();
      else onStart();
    };

    const handleKeyUp = (event) => {
      if (mode !== 'hold' || !heldRef.current) return;
      // Fire on the modifier release too — releasing Ctrl before Space is a
      // normal way to let go of a chord, and without this the mic stays open.
      if (event.code !== 'Space' && event.key !== 'Control') return;
      heldRef.current = false;
      if (isRecording) onStop();
    };

    window.addEventListener('keydown', handleKeyDown);
    window.addEventListener('keyup', handleKeyUp);
    return () => {
      window.removeEventListener('keydown', handleKeyDown);
      window.removeEventListener('keyup', handleKeyUp);
    };
  }, [mode, isRecording, onStart, onStop, enabled]);
}
