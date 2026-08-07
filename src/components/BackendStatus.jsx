import { useEffect, useState } from 'react';
import { fetchHealth, HTTP_URL } from '../services/dictationService';

/**
 * Surfaces backend readiness up front.
 *
 * The two failure modes worth catching before the doctor starts talking are a
 * backend that is not running at all, and a note builder whose model has not
 * been pulled — the latter looks fine until the moment a note is requested,
 * which is the worst time to find out.
 */
export default function BackendStatus() {
  const [health, setHealth] = useState(null);
  const [error, setError] = useState(null);

  useEffect(() => {
    let cancelled = false;
    fetchHealth()
      .then((data) => !cancelled && setHealth(data))
      .catch((err) => !cancelled && setError(err.message));
    return () => {
      cancelled = true;
    };
  }, []);

  if (error) {
    return (
      <div className="status-banner error">
        Backend unreachable at {HTTP_URL} — start it with{' '}
        <code>uvicorn main:app --port 8000</code>
      </div>
    );
  }

  if (!health) return null;

  const stt = health.config?.stt_final;
  const noteBuilder = health.note_builder;

  return (
    <div className="status-banner">
      <span>
        STT <strong>{stt?.model}</strong> on <strong>{stt?.device}</strong>
      </span>
      <span className="dot" aria-hidden="true" />
      <span>{health.corrector?.drugs} drugs indexed</span>
      {!noteBuilder?.available && (
        <>
          <span className="dot" aria-hidden="true" />
          <span className="warn-text">
            SOAP notes unavailable — {noteBuilder?.reason}
          </span>
        </>
      )}
    </div>
  );
}
