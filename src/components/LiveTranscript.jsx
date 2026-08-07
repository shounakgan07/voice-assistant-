import { STATUS } from '../hooks/useDictation';

/**
 * Live text while the doctor speaks.
 *
 * `committed` has been agreed by two consecutive passes and will not change;
 * `tentative` is still moving. The visual split is the point — solid text has
 * settled, greyed text has not, and rendering them identically would invite
 * the doctor to read words that are about to be rewritten.
 *
 * None of this is the record. It is replaced wholesale by the authoritative
 * transcript, which is why the panel says so rather than looking like a result.
 */
export default function LiveTranscript({ status, committed, tentative, language }) {
  if (status !== STATUS.RECORDING && status !== STATUS.TRANSCRIBING) return null;

  const empty = !committed && !tentative;

  return (
    <section className="live-transcript" aria-live="polite">
      <header className="panel-header">
        <span className="recording-dot" aria-hidden="true" />
        <h2>{status === STATUS.TRANSCRIBING ? 'Transcribing' : 'Listening'}</h2>
        {language && <span className="chip">{language}</span>}
        <span className="panel-note">draft only — not the final transcript</span>
      </header>

      <p className="live-text">
        {empty ? (
          <span className="placeholder">Speak now…</span>
        ) : (
          <>
            <span className="committed">{committed}</span>
            {tentative && <span className="tentative"> {tentative}</span>}
          </>
        )}
      </p>

      {status === STATUS.TRANSCRIBING && (
        <p className="panel-note">
          Re-transcribing the full recording at high accuracy. This replaces the draft above.
        </p>
      )}
    </section>
  );
}
