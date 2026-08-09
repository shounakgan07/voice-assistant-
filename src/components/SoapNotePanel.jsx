const SECTIONS = [
  { key: 'subjective', label: 'S — Subjective', hint: 'What the patient reports' },
  { key: 'objective', label: 'O — Objective', hint: 'Examination findings and measured values' },
  { key: 'assessment', label: 'A — Assessment', hint: 'Diagnosis, as stated' },
  { key: 'plan', label: 'P — Plan', hint: 'Management, advice, follow-up' },
];

const MED_COLUMNS = [
  ['drug', 'Drug'],
  ['strength', 'Strength'],
  ['form', 'Form'],
  ['route', 'Route'],
  ['frequency', 'Frequency'],
  ['duration', 'Duration'],
  ['instructions', 'Instructions'],
];

export default function SoapNotePanel({ note, error, onChange, onDiscard }) {
  if (error) {
    return (
      <section className="soap-note">
        <header className="panel-header">
          <h2>SOAP note</h2>
        </header>
        <div className="review-strip error">
          <strong>Note could not be generated</strong>
          <p>{error}</p>
        </div>
      </section>
    );
  }

  if (!note) return null;

  const unsupported = note.unsupported_medications || [];
  const unsupportedNames = new Set(unsupported.map((m) => m.drug));
  const findings = note.unsupported_findings || [];
  const frequencyConflicts = note.frequency_conflicts || [];
  const rewritten = note.rewritten_sentences || [];
  const flaggedSections = new Set([
    ...findings.map((f) => f.section),
    ...rewritten.map((r) => r.section),
  ]);

  const updateSection = (key, value) => onChange({ ...note, [key]: value });
  const updateMed = (index, field, value) => {
    const medications = note.medications.map((m, i) => (i === index ? { ...m, [field]: value } : m));
    onChange({ ...note, medications });
  };

  return (
    <section className="soap-note">
      <header className="panel-header">
        <h2>SOAP note</h2>
        {note.model && <span className="chip subtle">{note.model}</span>}
        <div className="spacer" />
        <button type="button" className="ghost" onClick={onDiscard}>
          Discard
        </button>
      </header>

      {unsupported.length > 0 && (
        // The deterministic hallucination check from note_builder.py. The model
        // was told not to invent drugs; this is what notices when it did anyway.
        <div className="review-strip error">
          <strong>
            {unsupported.length} medication{unsupported.length > 1 ? 's are' : ' is'} not in the transcript
          </strong>
          <p>
            {unsupported.map((m) => m.drug).join(', ')} — the model added{' '}
            {unsupported.length > 1 ? 'these' : 'this'} without support from what was said. Remove or
            correct before using this note.
          </p>
        </div>
      )}

      {rewritten.length > 0 && (
        // The note is meant to sort sentences, not write them. Anything here
        // is wording the doctor did not use, which for a clinical record is an
        // unreviewed edit regardless of whether it reads correctly.
        <div className="review-strip error">
          <strong>
            {rewritten.length} sentence{rewritten.length > 1 ? 's were' : ' was'} reworded, not copied
          </strong>
          <ul>
            {rewritten.map((r, i) => (
              <li key={i}>
                <span className="section-tag">{r.section}</span> “{r.text}”
              </li>
            ))}
          </ul>
          <p>Not what was dictated. Use the transcript above as the record.</p>
        </div>
      )}

      {findings.length > 0 && (
        // Fabricated narrative is the likelier failure than a fabricated drug:
        // a prose section invites the model to write something plausible
        // rather than leave it blank. Measured on Qwen2.5-3B, which wrote
        // "cough, fever" into Subjective given only a prescription.
        <div className="review-strip error">
          <strong>
            {findings.length} finding{findings.length > 1 ? 's are' : ' is'} not in the transcript
          </strong>
          <p>
            {findings.map((f) => `"${f.term}" (${f.section})`).join(', ')} — not said in the
            dictation. Remove before using this note.
          </p>
        </div>
      )}

      {frequencyConflicts.length > 0 && (
        <div className="review-strip error">
          <strong>Dosing frequency does not match the dictation</strong>
          <ul>
            {frequencyConflicts.map((c, i) => (
              <li key={i}>
                note says <strong>{c.in_note}</strong> — dictation said{' '}
                <strong>{c.in_transcript.join(' / ')}</strong>
              </li>
            ))}
          </ul>
        </div>
      )}

      <div className="soap-sections">
        {SECTIONS.map(({ key, label, hint }) => (
          <label key={key} className="soap-field">
            <span className="soap-label">
              {label}
              {flaggedSections.has(key) && <span className="flag"> unverified content</span>}
            </span>
            <textarea
              className={flaggedSections.has(key) ? 'flagged' : ''}
              value={note[key] || ''}
              placeholder={`${hint} — empty means the transcript did not cover this`}
              rows={3}
              onChange={(e) => updateSection(key, e.target.value)}
            />
          </label>
        ))}
      </div>

      <h3 className="subhead">Medications</h3>
      {note.medications?.length ? (
        <div className="table-scroll">
          <table className="med-table">
            <thead>
              <tr>
                {MED_COLUMNS.map(([, label]) => (
                  <th key={label}>{label}</th>
                ))}
              </tr>
            </thead>
            <tbody>
              {note.medications.map((med, i) => (
                <tr key={i} className={unsupportedNames.has(med.drug) ? 'unsupported' : ''}>
                  {MED_COLUMNS.map(([field]) => (
                    <td key={field}>
                      <input value={med[field] || ''} onChange={(e) => updateMed(i, field, e.target.value)} />
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        <p className="panel-note">No medications were dictated.</p>
      )}

      {note.not_captured?.length > 0 && (
        <div className="review-strip warn">
          <strong>Left incomplete in the dictation</strong>
          <ul>
            {note.not_captured.map((item, i) => (
              <li key={i}>{item}</li>
            ))}
          </ul>
        </div>
      )}

      <p className="panel-note disclaimer">
        Generated from your transcript. Review every field — nothing here has been verified
        clinically, and this note is not saved to any record.
      </p>
    </section>
  );
}
