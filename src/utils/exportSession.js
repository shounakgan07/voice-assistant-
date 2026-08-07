// Export helpers. Nothing is persisted server-side, so this is the only way a
// dictation survives a page refresh.

function download(filename, content, type) {
  const url = URL.createObjectURL(new Blob([content], { type }));
  const link = document.createElement('a');
  link.href = url;
  link.download = filename;
  link.click();
  URL.revokeObjectURL(url);
}

function stamp() {
  return new Date().toISOString().replace(/[:.]/g, '-').slice(0, 19);
}

const SECTIONS = [
  ['subjective', 'SUBJECTIVE'],
  ['objective', 'OBJECTIVE'],
  ['assessment', 'ASSESSMENT'],
  ['plan', 'PLAN'],
];

function formatMedication(med) {
  return [med.form, med.drug, med.strength, med.route, med.frequency, med.duration, med.instructions]
    .filter(Boolean)
    .join(' ');
}

export function exportNoteAsText(transcript, note) {
  const lines = [`Clinical dictation — ${new Date().toLocaleString()}`, ''];

  if (transcript) {
    lines.push('TRANSCRIPT', transcript, '');
  }

  if (note) {
    for (const [key, label] of SECTIONS) {
      lines.push(`${label}: ${note[key] || '(not dictated)'}`);
    }
    if (note.medications?.length) {
      lines.push('', 'MEDICATIONS');
      note.medications.forEach((med, i) => lines.push(`  ${i + 1}. ${formatMedication(med)}`));
    }
    if (note.not_captured?.length) {
      lines.push('', 'LEFT INCOMPLETE');
      note.not_captured.forEach((item) => lines.push(`  - ${item}`));
    }
    if (note.unsupported_medications?.length) {
      lines.push(
        '',
        'WARNING: the following medications were not found in the transcript and may have been',
        'generated in error:',
      );
      note.unsupported_medications.forEach((med) => lines.push(`  - ${med.drug}`));
    }
  }

  lines.push('', 'Prototype output. Not clinically verified. Not for use with real patient data.');
  download(`dictation-${stamp()}.txt`, lines.join('\n'), 'text/plain;charset=utf-8');
}

export function exportNoteAsJSON(transcript, note, result) {
  const payload = {
    exported_at: new Date().toISOString(),
    transcript,
    raw_transcript: result?.rawTranscript || null,
    language: result?.language || null,
    duration_s: result?.duration || null,
    corrections: result?.corrections || [],
    low_confidence_words: (result?.words || []).filter((w) => w.low_confidence),
    note,
    disclaimer: 'Prototype output. Not clinically verified. Not for use with real patient data.',
  };
  download(`dictation-${stamp()}.json`, JSON.stringify(payload, null, 2), 'application/json');
}
