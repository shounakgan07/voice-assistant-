"""Two-tier speech-to-text.

Live dictation and accurate dictation want opposite things from a model, so
there are two:

  draft  — small model, greedy decoding, run repeatedly over a rolling window
           while the doctor speaks. Its output is provisional and exists to
           show that the microphone is live. It is discarded wholesale when
           the final pass returns.

  final  — larger model, beam search, vocabulary priming, run once over the
           complete recording. This is the only transcript permitted to reach
           the corrector and the note builder.

Streaming inherently sees less context than a full utterance, and context is
exactly what disambiguates a drug name. Rather than accept degraded accuracy
for the sake of a live display, the two are separated and each is allowed to
be good at one thing. Handy (github.com/cjpais/Handy), a mature offline
dictation tool, reaches the same conclusion by going batch-only.

Both tiers accept float32 PCM at config.SAMPLE_RATE, mono, in [-1, 1].
"""

import inspect
import logging
import threading

import numpy as np

# Must precede the faster_whisper import: CTranslate2 resolves cuBLAS and cuDNN
# when the extension module loads, and on Windows those live in site-packages
# where the DLL loader does not look. Registering afterwards is too late.
import cuda_paths  # noqa: F401  (import for side effect)
from faster_whisper import WhisperModel

import config
from vocab import get_vocabulary

log = logging.getLogger(__name__)


# faster-whisper gained `hotwords` in 1.0.1. It is the better priming channel
# because, unlike initial_prompt, it is not capped at 224 tokens — so the whole
# drug list fits. Probe once rather than pinning an exact version, and fall
# back to initial_prompt alone where it is missing.
_TRANSCRIBE_PARAMS = inspect.signature(WhisperModel.transcribe).parameters
SUPPORTS_HOTWORDS = "hotwords" in _TRANSCRIBE_PARAMS
SUPPORTS_VAD = "vad_filter" in _TRANSCRIBE_PARAMS

if not SUPPORTS_HOTWORDS:
    log.warning(
        "installed faster-whisper has no `hotwords` parameter; falling back to "
        "initial_prompt only, which the model truncates at 224 tokens"
    )


class _ModelHandle:
    """Lazily loaded Whisper model, safe to call from multiple requests.

    faster-whisper's transcribe is not reentrant on a single model instance, so
    calls are serialised. The draft and final tiers hold separate handles and
    therefore separate locks, letting a live draft pass run while nothing else
    is in flight without blocking on the final model's larger weights.
    """

    def __init__(self, name: str, model_size: str, device: str, compute_type: str):
        self.name = name
        self.model_size = model_size
        self.device = device
        self.compute_type = compute_type
        self._model: WhisperModel | None = None
        self._load_lock = threading.Lock()
        self._call_lock = threading.Lock()

    def get(self) -> WhisperModel:
        if self._model is None:
            with self._load_lock:
                if self._model is None:
                    log.info(
                        "loading %s model: %s (%s, %s)",
                        self.name, self.model_size, self.device, self.compute_type,
                    )
                    try:
                        self._model = WhisperModel(
                            self.model_size,
                            device=self.device,
                            compute_type=self.compute_type,
                        )
                    except Exception:
                        # Most often CUDA unavailable, or a compute_type the
                        # installed CTranslate2 build does not support. CPU/int8
                        # is available everywhere, so degrade rather than fail
                        # the request outright.
                        if self.device != "cpu":
                            log.exception(
                                "failed to load %s on %s; falling back to cpu/int8",
                                self.model_size, self.device,
                            )
                            self.device, self.compute_type = "cpu", "int8"
                            self._model = WhisperModel(
                                self.model_size, device="cpu", compute_type="int8"
                            )
                        else:
                            raise
                    log.info("%s model ready", self.name)
        return self._model

    @property
    def lock(self) -> threading.Lock:
        return self._call_lock

    def info(self) -> dict:
        return {
            "model": self.model_size,
            "device": self.device,
            "compute_type": self.compute_type,
            "loaded": self._model is not None,
        }


_final = _ModelHandle("final", config.WHISPER_MODEL, config.WHISPER_DEVICE, config.WHISPER_COMPUTE_TYPE)
_draft = _ModelHandle("draft", config.DRAFT_MODEL, config.DRAFT_DEVICE, config.DRAFT_COMPUTE_TYPE)


def _priming() -> dict:
    """Vocabulary-priming kwargs for the final pass.

    Exactly one channel, never both. Whisper's text decoder has 448 positional
    encodings, and `initial_prompt` plus `hotwords` together overflow it:

        RuntimeError: No position encodings are defined for positions >= 448

    That is a hard crash on every dictation, not a degradation. hotwords is the
    one to keep where available -- faster-whisper bounds it internally, so the
    full 806-term vocabulary passes without error, whereas initial_prompt is
    truncated at 224 tokens and fits only a fraction of the list.

    Priming biases the decoder; it does not guarantee anything. Measured on
    `tiny`, "Tab Amoxicillin" goes from "Tap a moxicillin" unprimed to
    "Tabamoxicillin" primed. The corrector still runs afterwards.
    """
    vocab = get_vocabulary()
    if SUPPORTS_HOTWORDS:
        return {"hotwords": vocab.hotwords()}
    return {"initial_prompt": vocab.initial_prompt()}


def _normalise_language(language: str | None) -> str | None:
    """Accept 'en-IN' or 'en'; return what Whisper expects, or None to detect."""
    if not language:
        return None
    code = language.split("-")[0].lower()
    return code if code in config.SUPPORTED_LANGUAGES else None


def transcribe_final(
    audio: np.ndarray | str,
    language: str | None = None,
    task: str = "transcribe",
) -> dict:
    """Authoritative transcription of a complete recording.

    Returns the transcript, the language used, and per-word probabilities so
    the UI can highlight what the model was unsure of. Word confidence is the
    honest signal here: a drug name the model half-guessed should be visibly
    marked, not blended into ordinary text.

    `task="translate"` asks Whisper for English regardless of what was spoken.
    It is the model's own second task rather than a separate translation step,
    so it costs no extra model and no extra download -- but it returns English
    only, which is why the caller that wants both runs this twice. Note that
    `language` then names the *source*: it tells the decoder what it is
    listening to, not what to produce.
    """
    model = _final.get()
    kwargs = {
        "beam_size": config.FINAL_BEAM_SIZE,
        "language": _normalise_language(language),
        "task": task,
        "word_timestamps": True,
        # Each dictation is independent; carrying text across would let one
        # note's phrasing bias the next.
        "condition_on_previous_text": False,
        **_priming(),
    }
    if SUPPORTS_VAD:
        kwargs["vad_filter"] = True

    with _final.lock:
        segments, info = model.transcribe(audio, **kwargs)
        segments = list(segments)   # generator: work happens on iteration

    words: list[dict] = []
    parts: list[str] = []
    no_speech: list[tuple[float, float]] = []
    for seg in segments:
        parts.append(seg.text)
        # The model's own estimate that this segment is not speech at all.
        # Word confidence does not capture it: Whisper emits "Thank you." for
        # an empty room with high per-word confidence, because it is a phrase
        # it knows well -- it is sure of the words and wrong about there being
        # any. Length-weighted so a long segment is not outvoted by a scrap.
        span = max(0.0, float(seg.end) - float(seg.start))
        no_speech.append((float(getattr(seg, "no_speech_prob", 0.0) or 0.0), span))
        for w in (seg.words or []):
            # Cast through Python scalars. CTranslate2 hands back numpy types,
            # and json.dumps rejects numpy.bool_ / numpy.float32 outright --
            # the whole response 500s rather than degrading.
            probability = float(w.probability)
            words.append({
                "word": w.word,
                "start": round(float(w.start), 2),
                "end": round(float(w.end), 2),
                "probability": round(probability, 3),
                "low_confidence": bool(probability < config.LOW_CONFIDENCE_THRESHOLD),
            })

    weight = sum(span for _, span in no_speech)
    no_speech_prob = (
        sum(prob * span for prob, span in no_speech) / weight if weight
        else (max((prob for prob, _ in no_speech), default=0.0))
    )

    return {
        "text": "".join(parts).strip(),
        "language": str(info.language),
        "language_probability": round(float(getattr(info, "language_probability", 0.0) or 0.0), 3),
        "duration": round(float(getattr(info, "duration", 0.0) or 0.0), 2),
        "no_speech_prob": round(no_speech_prob, 3),
        "words": words,
    }


def transcribe_draft(audio: np.ndarray, language: str | None = None) -> str:
    """Fast, provisional transcription of the rolling window.

    No priming, no beam search, no word timestamps — every one of those costs
    latency, and this output is never trusted. It is replaced by the final pass
    the moment the doctor stops speaking.
    """
    model = _draft.get()
    with _draft.lock:
        segments, _ = model.transcribe(
            audio,
            beam_size=config.DRAFT_BEAM_SIZE,
            language=_normalise_language(language),
            condition_on_previous_text=False,
            word_timestamps=False,
        )
        return "".join(seg.text for seg in segments).strip()


def detect_language(audio: np.ndarray) -> tuple[str, float]:
    """Identify the dictation language from the opening seconds.

    Called once per session. Whisper re-detects per window otherwise, which
    makes it flap mid-note on code-switched speech — "bukhar hai, Tab
    Amoxicillin de do" can flip between hi and en between windows and change
    how the same words are spelled. Detect once, then pin.
    """
    model = _draft.get()
    clip = audio[: int(config.LANGUAGE_DETECT_WINDOW_S * config.SAMPLE_RATE)]
    with _draft.lock:
        _, info = model.transcribe(clip, beam_size=1, word_timestamps=False)
    language = info.language if info.language in config.SUPPORTED_LANGUAGES else config.DEFAULT_LANGUAGE
    return language, round(getattr(info, "language_probability", 0.0) or 0.0, 3)


def warmup(draft_only: bool = False) -> None:
    """Force model load ahead of the first request.

    A cold load of `small` on CPU takes several seconds. Paying that at startup
    keeps it out of the doctor's first dictation.
    """
    _draft.get()
    if not draft_only:
        _final.get()


def info() -> dict:
    return {
        "final": _final.info(),
        "draft": _draft.info(),
        "supports_hotwords": SUPPORTS_HOTWORDS,
        "supports_vad_filter": SUPPORTS_VAD,
    }
