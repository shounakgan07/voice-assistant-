import { useEffect, useMemo, useRef, useState } from 'react';

/**
 * Split the transcript into plain and corrected runs.
 *
 * Corrections carry exact character offsets into the corrected text, so these
 * highlights are precise. Low-confidence words are deliberately NOT highlighted
 * inline: their offsets refer to the raw transcript, and after correction the
 * two strings no longer line up. A highlight drawn on the wrong word is worse
 * than no highlight, so those are listed separately instead.
 */
function segment(text, corrections) {
  const spans = [...corrections]
    .filter((c) => c.start >= 0 && c.end <= text.length && c.end > c.start)
    .sort((a, b) => a.start - b.start);

  const out = [];
  let cursor = 0;
  for (const span of spans) {
    if (span.start < cursor) continue; // overlapping; keep the earlier one
    if (span.start > cursor) out.push({ text: text.slice(cursor, span.start) });
    out.push({ text: text.slice(span.start, span.end), correction: span });
    cursor = span.end;
  }
  if (cursor < text.length) out.push({ text: text.slice(cursor) });
  return out;
}

export default function TranscriptReview({ result, onChange, onBuildNote, onExport, noteBusy }) {
  const [text, setText] = useState(result.transcript);
  const [editing, setEditing] = useState(false);
  const textareaRef = useRef(null);

  useEffect(() => {
    setText(result.transcript);
    setEditing(false);
  }, [result.transcript]);

  useEffect(() => {
    if (editing) textareaRef.current?.focus();
  }, [editing]);

  const edited = text !== result.transcript;
  const segments = useMemo(
    () => segment(text, edited ? [] : result.corrections),
    [text, edited, result.corrections],
  );

  const needsReview = result.corrections.filter((c) => !c.confident);
  const uncertainWords = result.words.filter((w) => w.low_confidence);

  const commit = (value) => {
    setText(value);
    onChange?.(value);
  };

  if (!result.transcript && !edited) return null;

  return (
    <section className="transcript-review">
      <header className="panel-header">
        <h2>Transcript</h2>
        <span className="chip record-badge">verbatim record</span>
        {result.language && <span className="chip subtle">{result.language}</span>}
        {result.duration > 0 && <span className="chip subtle">{result.duration}s</span>}
        <div className="spacer" />
        <button type="button" className="ghost" onClick={() => setEditing((v) => !v)}>
          {editing ? 'Done editing' : 'Edit'}
        </button>
      </header>

      {editing ? (
        <textarea
          ref={textareaRef}
          className="transcript-editor"
          value={text}
          rows={Math.max(4, Math.ceil(text.length / 80) + 1)}
          onChange={(e) => commit(e.target.value)}
          spellCheck={false}
        />
      ) : (
        <p className="transcript-text" onDoubleClick={() => setEditing(true)}>
          {segments.map((seg, i) =>
            seg.correction ? (
              <mark
                key={i}
                className={seg.correction.confident ? 'corrected' : 'corrected needs-review'}
                title={`heard "${seg.correction.original}" → ${seg.correction.corrected} (${seg.correction.score})`}
              >
                {seg.text}
              </mark>
            ) : (
              <span key={i}>{seg.text}</span>
            ),
          )}
        </p>
      )}

      {edited && (
        <p className="panel-note">
          Edited — correction highlights cleared, since they no longer line up with your text.
        </p>
      )}

      {!edited && needsReview.length > 0 && (
        <div className="review-strip warn">
          <strong>{needsReview.length} correction{needsReview.length > 1 ? 's' : ''} to confirm</strong>
          <ul>
            {needsReview.map((c, i) => (
              <li key={i}>
                <span className="was">{c.original}</span>
                <span aria-hidden="true"> → </span>
                <span className="now">{c.corrected}</span>
                <span className="score">{c.score}</span>
                <button
                  type="button"
                  className="ghost small"
                  onClick={() => commit(text.slice(0, c.start) + c.original + text.slice(c.end))}
                >
                  Revert
                </button>
              </li>
            ))}
          </ul>
        </div>
      )}

      {!edited && uncertainWords.length > 0 && (
        <div className="review-strip">
          <strong>Heard with low confidence</strong>
          <p className="word-chips">
            {uncertainWords.map((w, i) => (
              <span key={i} className="chip subtle" title={`probability ${w.probability}`}>
                {w.word.trim()}
              </span>
            ))}
          </p>
        </div>
      )}

      {/* This text is the record. The SOAP note is an optional second view of
          the same words, which is why exporting is the primary action and
          generating the note is not. */}
      <footer className="panel-actions">
        <button type="button" className="primary" onClick={() => onExport(text)} disabled={!text.trim()}>
          Export transcript
        </button>
        <button type="button" className="ghost" onClick={() => onBuildNote(text)} disabled={noteBusy || !text.trim()}>
          {noteBusy ? 'Sorting into sections…' : 'Also sort into SOAP sections'}
        </button>
        <span className="panel-note">
          The note only sorts these sentences into sections — it never rewords them.
        </span>
      </footer>
    </section>
  );
}
