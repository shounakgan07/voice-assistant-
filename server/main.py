"""API for medical dictation.

Endpoint shape follows the two-tier design in stt.py:

  WS   /ws/dictate     live draft text while the doctor speaks (provisional)
  POST /api/transcribe authoritative transcript for a complete recording
  POST /api/note       structured SOAP note from a confirmed transcript

/api/note is deliberately a separate call rather than a step inside
/api/transcribe. The doctor reviews and edits the transcript first, and the
note is built from what they approved -- not from what the model heard. Fusing
them would make the note a side effect of transcription and remove the only
point at which a mis-transcribed dose can be caught.

No audio is written to disk at any stage.
"""

import asyncio
import io
import logging
import wave

import numpy as np
from fastapi import FastAPI, File, Form, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

import config
import corrector
import note_builder
import stt
import streaming
from vocab import get_vocabulary

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)-8s %(name)s: %(message)s",
)
log = logging.getLogger("main")

app = FastAPI(title="Medical Dictation Backend")

# An explicit allowlist rather than "*". Dictated clinical content should not
# be readable by any origin that asks. The regex is empty unless private-network
# access is deliberately enabled.
app.add_middleware(
    CORSMiddleware,
    allow_origins=config.CORS_ORIGINS,
    allow_origin_regex=config.CORS_ORIGIN_REGEX or None,
    allow_methods=["GET", "POST"],
    allow_headers=["*"],
)


@app.on_event("startup")
async def _startup() -> None:
    log.info("configuration: %s", config.summary())
    log.info("vocabulary: %s", get_vocabulary().stats())
    # Load the draft model now so the first dictation does not pay for it. The
    # final model stays lazy: it is larger, and nothing needs it until the
    # doctor stops speaking.
    await asyncio.to_thread(stt.warmup, True)


@app.get("/health")
def health() -> dict:
    return {
        "status": "ok",
        "config": config.summary(),
        "stt": stt.info(),
        "corrector": corrector.backend_info(),
        "note_builder": note_builder.health(),
    }


# --------------------------------------------------------------------------
# Authoritative transcription
# --------------------------------------------------------------------------

def _decode_wav(data: bytes) -> np.ndarray | None:
    """Decode 16-bit PCM WAV to mono float32 at the model's sample rate.

    Returns None for anything else -- webm, mp3, or a WAV in another format --
    so the caller can hand the bytes to faster-whisper, which decodes via
    PyAV. This path exists only to skip that round-trip for the format the
    frontend actually sends.
    """
    try:
        with wave.open(io.BytesIO(data)) as wav:
            if wav.getsampwidth() != 2 or wav.getframerate() != config.SAMPLE_RATE:
                return None
            frames = wav.readframes(wav.getnframes())
            samples = np.frombuffer(frames, dtype="<i2").astype(np.float32) / 32768.0
            if wav.getnchannels() > 1:
                samples = samples.reshape(-1, wav.getnchannels()).mean(axis=1)
            return samples.copy()
    except (wave.Error, EOFError, ValueError):
        return None


@app.post("/api/transcribe")
async def transcribe(
    audio: UploadFile = File(...),
    language: str = Form(default=""),
) -> JSONResponse:
    """Transcribe a complete recording, then correct it.

    This is the authoritative pass. Whatever the live WebSocket showed is
    discarded in favour of this result.
    """
    data = await audio.read()
    if not data:
        return JSONResponse({"error": "empty audio upload"}, status_code=400)

    decoded = _decode_wav(data)
    source: np.ndarray | io.BytesIO = decoded if decoded is not None else io.BytesIO(data)

    try:
        result = await asyncio.to_thread(stt.transcribe_final, source, language or None)
    except Exception as exc:
        log.exception("transcription failed")
        return JSONResponse({"error": f"transcription failed: {exc}"}, status_code=500)

    corrected = await asyncio.to_thread(corrector.correct, result["text"], result["language"])

    return JSONResponse({
        "raw_transcript": result["text"],
        "transcript": corrected.text,
        "language": result["language"],
        "language_probability": result["language_probability"],
        "duration": result["duration"],
        "corrections": [c.to_dict() for c in corrected.corrections],
        "needs_review_count": len(corrected.needs_review),
        "words": result["words"],
    })


# --------------------------------------------------------------------------
# SOAP note
# --------------------------------------------------------------------------

@app.post("/api/note")
async def note(
    transcript: str = Form(...),
    language: str = Form(default="en"),
) -> JSONResponse:
    """Structure a doctor-approved transcript into a SOAP note."""
    if not transcript.strip():
        return JSONResponse({"error": "empty transcript"}, status_code=400)

    try:
        result = await asyncio.to_thread(note_builder.build_note, transcript, language)
    except note_builder.NoteBuilderUnavailable as exc:
        # 503 rather than a blank note: an empty note reads as "the
        # consultation had no content", which is a clinically different claim
        # from "the note could not be generated".
        log.warning("note builder unavailable: %s", exc)
        return JSONResponse(
            {"error": str(exc), "hint": f"ollama pull {config.LLM_MODEL}"},
            status_code=503,
        )
    except Exception as exc:
        log.exception("note generation failed")
        return JSONResponse({"error": f"note generation failed: {exc}"}, status_code=500)

    return JSONResponse(result)


# --------------------------------------------------------------------------
# Live dictation
# --------------------------------------------------------------------------

@app.websocket("/ws/dictate")
async def dictate(websocket: WebSocket) -> None:
    """Stream draft transcription while the doctor speaks.

    Protocol
        client -> server   binary frames of little-endian int16 PCM, mono,
                           config.SAMPLE_RATE
                           text frame {"type": "stop"} to finish
        server -> client   {"type": "ready", ...}
                           {"type": "draft", "committed": ..., "tentative": ...}
                           {"type": "final", "transcript": ..., ...}

    `committed` has stopped changing and renders solid; `tentative` is still
    moving and renders greyed. Neither is authoritative -- the final message
    carries the transcript produced by the full-accuracy pass, and it replaces
    everything sent before it.
    """
    await websocket.accept()
    session = streaming.DictationSession()
    log.info("dictation session %s opened", session.id)

    await websocket.send_json({
        "type": "ready",
        "session_id": session.id,
        "sample_rate": config.SAMPLE_RATE,
        "draft_enabled": config.DRAFT_ENABLED,
    })

    # Serialises sends: draft passes complete on background tasks and would
    # otherwise interleave frames with the receive loop's own sends.
    send_lock = asyncio.Lock()
    draft_tasks: set[asyncio.Task] = set()

    async def run_draft_and_send() -> None:
        snapshot = await asyncio.to_thread(session.run_draft)
        if snapshot and not session.closed:
            async with send_lock:
                await websocket.send_json(snapshot)

    try:
        while True:
            message = await websocket.receive()

            if message.get("type") == "websocket.disconnect":
                break

            if (payload := message.get("bytes")) is not None:
                session.add_audio(streaming.pcm16_to_float32(payload))
                if session.should_run_draft():
                    # Detached deliberately. `await`ing here would keep the
                    # draft off the event loop but still suspend this receive
                    # loop for its duration, so no audio is read while it runs.
                    # The session's window then stops growing, every subsequent
                    # pass re-transcribes the same stale audio and returns the
                    # same text, and the tail of the dictation never reaches
                    # the draft at all. Observed directly: drafts 9-14 of a 20 s
                    # recording were byte-identical and the last four seconds
                    # were missing. session.should_run_draft() already refuses
                    # to overlap passes, so nothing here can pile up.
                    task = asyncio.create_task(run_draft_and_send())
                    draft_tasks.add(task)
                    task.add_done_callback(draft_tasks.discard)
                continue

            if (text := message.get("text")) is not None:
                if '"stop"' not in text and "'stop'" not in text:
                    continue

                # Closing first stops any in-flight draft from emitting after
                # the final transcript and appearing to overwrite it.
                session.close()

                audio = session.full_audio()
                if audio.size == 0:
                    async with send_lock:
                        await websocket.send_json({"type": "final", "transcript": "", "empty": True})
                    break

                async with send_lock:
                    await websocket.send_json({
                        "type": "transcribing",
                        "duration_s": round(session.duration_s, 1),
                    })
                try:
                    result = await asyncio.to_thread(stt.transcribe_final, audio, session.language)
                    corrected = await asyncio.to_thread(
                        corrector.correct, result["text"], result["language"]
                    )
                    async with send_lock:
                        await websocket.send_json({
                            "type": "final",
                            "raw_transcript": result["text"],
                            "transcript": corrected.text,
                            "language": result["language"],
                            "duration": result["duration"],
                            "corrections": [c.to_dict() for c in corrected.corrections],
                            "needs_review_count": len(corrected.needs_review),
                            "words": result["words"],
                        })
                except Exception as exc:
                    log.exception("final pass failed for session %s", session.id)
                    async with send_lock:
                        await websocket.send_json({"type": "error", "message": str(exc)})
                break

    except WebSocketDisconnect:
        log.info("dictation session %s disconnected", session.id)
    except Exception:
        log.exception("dictation session %s failed", session.id)
    finally:
        session.close()
        for task in list(draft_tasks):
            task.cancel()
        # Audio is held only as long as the pipeline needs it.
        session.release()
        log.info("dictation session %s closed", session.id)
