import { STATUS } from '../hooks/useDictation';

const LABEL = {
  [STATUS.IDLE]: 'Start dictation',
  [STATUS.RECORDING]: 'Stop and transcribe',
  [STATUS.TRANSCRIBING]: 'Transcribing…',
  [STATUS.REVIEW]: 'Dictate again',
};

/** Microphone button, live level meter, and the hold/toggle mode switch. */
export default function MicControl({ status, level, mode, onModeChange, onStart, onStop, disabled }) {
  const isRecording = status === STATUS.RECORDING;
  const isBusy = status === STATUS.TRANSCRIBING;

  // rms is small for speech; scale it into something a meter can show without
  // pinning at either end.
  const meter = Math.min(1, level * 6);

  return (
    <div className="mic-control">
      <button
        type="button"
        className={`mic-button ${isRecording ? 'recording' : ''}`}
        onClick={isRecording ? onStop : onStart}
        disabled={disabled || isBusy}
        aria-pressed={isRecording}
      >
        <span className="mic-icon" aria-hidden="true">
          {isBusy ? '◌' : isRecording ? '■' : '●'}
        </span>
        <span>{LABEL[status]}</span>
      </button>

      <div className="mic-meta">
        <div className="level-meter" aria-hidden="true">
          <div className="level-fill" style={{ transform: `scaleX(${meter})` }} />
        </div>
        <div className="mode-switch" role="group" aria-label="Microphone mode">
          {[
            { id: 'toggle', label: 'Toggle', hint: 'Ctrl+Space starts and stops' },
            { id: 'hold', label: 'Hold', hint: 'Hold Ctrl+Space while speaking' },
          ].map((option) => (
            <button
              key={option.id}
              type="button"
              className={mode === option.id ? 'active' : ''}
              onClick={() => onModeChange(option.id)}
              title={option.hint}
              disabled={isRecording || isBusy}
            >
              {option.label}
            </button>
          ))}
        </div>
        <kbd className="shortcut-hint">Ctrl</kbd>
        <span className="shortcut-plus">+</span>
        <kbd className="shortcut-hint">Space</kbd>
      </div>
    </div>
  );
}
