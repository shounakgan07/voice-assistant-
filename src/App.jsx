import { useCallback, useState } from 'react';
import { STATUS, useDictation, useDictationShortcut } from './hooks/useDictation';
import { buildNote } from './services/dictationService';
import { exportNoteAsText, exportNoteAsJSON } from './utils/exportSession';
import BackendStatus from './components/BackendStatus';
import MicControl from './components/MicControl';
import LiveTranscript from './components/LiveTranscript';
import TranscriptReview from './components/TranscriptReview';
import SoapNotePanel from './components/SoapNotePanel';
import './App.css';

export default function App() {
  const dictation = useDictation();
  const [mode, setMode] = useState('toggle');
  const [note, setNote] = useState(null);
  const [noteError, setNoteError] = useState(null);
  const [noteBusy, setNoteBusy] = useState(false);
  const [transcript, setTranscript] = useState('');

  const { status, start, stop, reset, result } = dictation;

  const handleStart = useCallback(() => {
    setNote(null);
    setNoteError(null);
    setTranscript('');
    start();
  }, [start]);

  useDictationShortcut({
    mode,
    isRecording: dictation.isRecording,
    onStart: handleStart,
    onStop: stop,
    enabled: dictation.isSupported,
  });

  const handleBuildNote = async (text) => {
    setNoteBusy(true);
    setNoteError(null);
    setNote(null);
    try {
      setNote(await buildNote(text, result.language || 'en'));
    } catch (error) {
      setNoteError(error.message);
    } finally {
      setNoteBusy(false);
    }
  };

  const activeTranscript = transcript || result.transcript;

  return (
    <div className="app">
      <header className="app-header">
        <div>
          <h1>Clinical Dictation</h1>
          <p className="subtitle">
            Speak a prescription or consultation note. Everything runs on this machine.
          </p>
        </div>
      </header>

      <BackendStatus />

      {!dictation.isSupported && (
        <div className="status-banner error">
          This browser cannot capture audio. Chrome, Edge or Firefox are required.
        </div>
      )}

      {dictation.error && <div className="status-banner error">{dictation.error}</div>}

      <MicControl
        status={status}
        level={dictation.level}
        mode={mode}
        onModeChange={setMode}
        onStart={handleStart}
        onStop={stop}
        disabled={!dictation.isSupported}
      />

      <LiveTranscript
        status={status}
        committed={dictation.committed}
        tentative={dictation.tentative}
        language={dictation.detectedLanguage}
      />

      {status === STATUS.REVIEW && (
        <TranscriptReview
          result={result}
          onChange={setTranscript}
          onBuildNote={handleBuildNote}
          onExport={(text) => exportNoteAsText(text, null)}
          noteBusy={noteBusy}
        />
      )}

      <SoapNotePanel
        note={note}
        error={noteError}
        onChange={setNote}
        onDiscard={() => {
          setNote(null);
          setNoteError(null);
        }}
      />

      {(note || activeTranscript) && (
        <footer className="app-actions">
          <button
            type="button"
            className="ghost"
            onClick={() => exportNoteAsText(activeTranscript, note)}
          >
            Export as text
          </button>
          <button
            type="button"
            className="ghost"
            onClick={() => exportNoteAsJSON(activeTranscript, note, result)}
          >
            Export as JSON
          </button>
          <button type="button" className="ghost" onClick={() => { reset(); setNote(null); setTranscript(''); }}>
            Clear
          </button>
        </footer>
      )}

      <p className="footnote">
        Audio is never written to disk and nothing leaves this machine. This is a prototype — it has
        no authentication, encryption or audit logging, and must not be used with real patient data.
      </p>
    </div>
  );
}
