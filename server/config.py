"""Central configuration, driven by environment variables.

Every model/device choice lives here so the CPU-now / GPU-later switch is a
matter of setting env vars, not editing code. See .env.example for the
recommended values per deployment target.

Hardware note: on a 4 GB card (e.g. RTX 3050 Laptop) Whisper and a 7B LLM do
not fit in VRAM simultaneously. The intended split is Whisper on GPU (runs
continuously during dictation, latency-critical) and the LLM on CPU (runs once
when dictation stops, latency-tolerant). WHISPER_DEVICE and LLM_* are therefore
configured independently.
"""

import os
import sys
from pathlib import Path

if getattr(sys, "frozen", False):
    # PyInstaller. Bundled data is unpacked to a temporary directory that is
    # deleted when the process exits, which is fine for the vocabulary -- it is
    # read-only and rebuilt every run. It is not fine for .env: settings edited
    # there would vanish on restart, and the file would be unreachable inside a
    # one-file exe anyway. So config is read from beside the executable, which
    # is the only location that survives.
    SERVER_DIR = Path(sys._MEIPASS)
    CONFIG_DIR = Path(sys.executable).parent
else:
    SERVER_DIR = Path(__file__).parent
    CONFIG_DIR = SERVER_DIR

PROJECT_ROOT = SERVER_DIR.parent
VOCAB_DATA_DIR = SERVER_DIR / "vocab" / "data"


def _load_dotenv(path: Path) -> None:
    """Read server/.env into the environment.

    Hand-rolled rather than pulling in python-dotenv: the format needed here is
    KEY=value with comments, and a dependency for that is not worth it.

    Real environment variables always win, so `WHISPER_MODEL=tiny python ...`
    still overrides the file — which is how the benchmarks were run without
    editing config.
    """
    if not path.exists():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key, value = key.strip(), value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


_load_dotenv(CONFIG_DIR / ".env")


def _env(key: str, default: str) -> str:
    value = os.getenv(key)
    return value if value else default


def _env_int(key: str, default: int) -> int:
    try:
        return int(_env(key, str(default)))
    except ValueError:
        return default


def _env_float(key: str, default: float) -> float:
    try:
        return float(_env(key, str(default)))
    except ValueError:
        return default


def _env_bool(key: str, default: bool) -> bool:
    return _env(key, "1" if default else "0").strip().lower() in {"1", "true", "yes", "on"}


# --------------------------------------------------------------------------
# Audio
# --------------------------------------------------------------------------

# Whisper is trained on 16 kHz mono. The browser captures at the device rate
# and downsamples in an AudioWorklet before sending, so this is the contract
# for every PCM frame arriving over the WebSocket.
SAMPLE_RATE = 16_000


# --------------------------------------------------------------------------
# Speech-to-text: the authoritative ("final") pass
#
# Runs once, over the complete recording, when the doctor stops dictating.
# This is the only transcript allowed to reach the note builder.
# --------------------------------------------------------------------------

def _resolve_device(requested: str) -> str:
    """Turn "auto" into the best device this machine actually has.

    Without this the two failure modes are asymmetric but both bad: a .env
    written for a GPU box silently crashes the model load on a CPU-only one
    (stt.py catches it and degrades, but only after the first request pays the
    cost), while a machine with a perfectly good card sits on the CPU default
    forever because nobody edited a file.

    get_cuda_device_count() is the honest test. It reports what the CUDA
    runtime can see, so a driver present but the cuBLAS/cuDNN wheels missing
    still counts as usable here — that case is caught later at model load,
    where stt.py falls back to CPU. Probing cannot rule it out without actually
    constructing a model, which is too expensive to do at import.
    """
    if requested != "auto":
        return requested

    try:
        import ctranslate2

        if ctranslate2.get_cuda_device_count() > 0:
            return "cuda"
    except Exception:
        pass
    return "cpu"


def _resolve_compute_type(device: str, requested: str) -> str:
    """Return a compute type the device can actually run.

    Device and compute type are configured separately, so they can disagree —
    and the pairing is not free-form. Copying a GPU .env onto a CPU machine, or
    overriding just WHISPER_DEVICE for a test run, leaves int8_float16 against
    a CPU backend, which fails at model construction with:

        ValueError: Requested int8_float16 compute type, but the target device
        or backend do not support efficient int8_float16 computation.

    Asking CTranslate2 what the device supports is exact, and beats a hardcoded
    table that would drift as backends change. Falling back is right here
    because the request is a performance preference, not a correctness one:
    the transcript is the same either way.
    """
    fallbacks = ["int8_float16", "int8", "float32"] if device == "cuda" else ["int8", "float32"]

    try:
        import ctranslate2

        supported = ctranslate2.get_supported_compute_types(device)
    except Exception:
        return requested  # cannot verify — let the model loader decide

    if requested in supported:
        return requested

    for candidate in fallbacks:
        if candidate in supported:
            return candidate
    return requested


WHISPER_MODEL = _env("WHISPER_MODEL", "small")
# "auto" picks the GPU when there is one. The old default was a hard "cpu",
# which meant the only way to use a card was to know to ask for it.
WHISPER_DEVICE = _resolve_device(_env("WHISPER_DEVICE", "auto"))

# int8 on CPU; int8_float16 on GPU because large-v3 in full float16 needs
# ~4.7 GB and will not fit on a 4 GB card, whereas int8_float16 measured
# 1888 MB on an RTX 3050.
_DEFAULT_COMPUTE = "int8_float16" if WHISPER_DEVICE == "cuda" else "int8"
WHISPER_COMPUTE_TYPE = _resolve_compute_type(
    WHISPER_DEVICE, _env("WHISPER_COMPUTE_TYPE", _DEFAULT_COMPUTE)
)

# Beam search costs latency and buys accuracy. For dictation that trade is
# worth taking: the doctor is already waiting, and a mis-heard drug name is
# far more expensive than a few extra seconds.
FINAL_BEAM_SIZE = _env_int("FINAL_BEAM_SIZE", 5)


# --------------------------------------------------------------------------
# Speech-to-text: the live ("draft") pass
#
# Runs repeatedly over a rolling window while the doctor speaks. Its only job
# is to prove the microphone is working and give a sense of progress. It is
# rendered as provisional text and is discarded wholesale when the final pass
# returns. Deliberately a smaller model with greedy decoding.
# --------------------------------------------------------------------------

DRAFT_ENABLED = _env_bool("DRAFT_ENABLED", True)
DRAFT_MODEL = _env("WHISPER_DRAFT_MODEL", "base")
DRAFT_DEVICE = _resolve_device(_env("WHISPER_DRAFT_DEVICE", WHISPER_DEVICE))
_DEFAULT_DRAFT_COMPUTE = "int8_float16" if DRAFT_DEVICE == "cuda" else "int8"
DRAFT_COMPUTE_TYPE = _resolve_compute_type(
    DRAFT_DEVICE, _env("WHISPER_DRAFT_COMPUTE_TYPE", _DEFAULT_DRAFT_COMPUTE)
)
DRAFT_BEAM_SIZE = 1

# How often the rolling window is re-transcribed. On CPU a pass over a 15 s
# window with `base` takes roughly 1.5-3 s, so asking for less than that just
# queues work up; the session skips a tick rather than falling behind.
DRAFT_INTERVAL_S = _env_float("DRAFT_INTERVAL_S", 1.0)

# Hard ceiling on the rolling window handed to the draft model. Committed audio
# is trimmed away at silence boundaries; this bounds the worst case where the
# doctor talks continuously with no pause.
DRAFT_WINDOW_S = _env_float("DRAFT_WINDOW_S", 20.0)

# Ceiling on a single dictation. Guards against a stuck-open microphone
# consuming unbounded memory.
MAX_RECORDING_S = _env_float("MAX_RECORDING_S", 900.0)


# --------------------------------------------------------------------------
# Languages
# --------------------------------------------------------------------------

# Whisper decodes all of these. The list bounds what `_normalise_language`
# will accept: a code outside it falls back to detection rather than being
# passed through, so adding a language here is what makes it dictatable.
SUPPORTED_LANGUAGES = ("en", "hi", "mr", "gu", "bn", "ta", "te", "kn", "pa", "ur")
DEFAULT_LANGUAGE = _env("DEFAULT_LANGUAGE", "en")

# Whisper re-detects language per window, which makes it flap mid-note on
# code-switched speech ("bukhar hai, Tab Amoxicillin de do"). We detect once on
# the opening seconds and then pin it for the rest of the session.
PIN_LANGUAGE_AFTER_DETECT = _env_bool("PIN_LANGUAGE_AFTER_DETECT", True)
LANGUAGE_DETECT_WINDOW_S = _env_float("LANGUAGE_DETECT_WINDOW_S", 8.0)

# There is deliberately no NOTE_LANGUAGE setting. The note builder is
# extractive — it sorts the doctor's own sentences into SOAP sections and
# copies them across unchanged — and a translated sentence is not the sentence
# that was said. Verbatim copying and note translation are mutually exclusive,
# so a Hindi dictation yields a Hindi note. The option existed before the
# builder became extractive and was left behind reporting a language nothing
# read; removing it is better than shipping a switch that does nothing.


# --------------------------------------------------------------------------
# Correction layer
# --------------------------------------------------------------------------

# rapidfuzz similarity (0-100) a candidate must clear before a spoken token is
# rewritten to a dictionary term. Set high on purpose: a wrong "correction"
# that silently swaps one real drug for another is worse than leaving the
# doctor's original words alone for them to fix.
# Raised from 82 after a real radiology dictation produced two wrong drug
# substitutions. Measured over the drug list, the two populations separate
# cleanly and 82 sat inside the wrong one:
#
#   genuine mishearings   86.2 - 100.0   ("hanto prazol" -> Pantoprazole 86.2)
#   ordinary words        51.2 -  85.5   ("collection in" -> Colchicine 85.5)
#
# The gap is only 0.7 wide, so this is not the whole defence -- the words
# themselves are also listed in corrector._NEVER_CORRECT. Lower it and the
# first thing back is a real drug name replacing a real anatomical word.
CORRECTION_MIN_SCORE = _env_float("CORRECTION_MIN_SCORE", 86.0)

# A correction at or above this score is applied quietly; below it, the term is
# still corrected but flagged in the UI for the doctor to confirm.
CORRECTION_CONFIDENT_SCORE = _env_float("CORRECTION_CONFIDENT_SCORE", 92.0)

# Whisper word probability below which a word is highlighted as uncertain,
# regardless of whether the corrector touched it.
LOW_CONFIDENCE_THRESHOLD = _env_float("LOW_CONFIDENCE_THRESHOLD", 0.55)

# Whisper's initial_prompt is capped at 224 tokens, so only the highest-value
# terms fit. hotwords (faster-whisper >= 1.0.1) has no such cap but is ignored
# by older builds; stt.py probes for it and degrades gracefully.
MAX_PROMPT_TERMS = _env_int("MAX_PROMPT_TERMS", 60)


# --------------------------------------------------------------------------
# LLM (SOAP structuring)
#
# Qwen2.5 3B is not adequate here: section assignment plus cross-lingual
# normalisation is past what it does reliably, and its failure mode is
# inventing plausible clinical findings rather than refusing. 7B instruct is
# the floor. It runs once per note on CPU, where 20-40 s is acceptable.
# --------------------------------------------------------------------------

LLM_ENABLED = _env_bool("LLM_ENABLED", True)
LLM_TEMPERATURE = _env_float("LLM_TEMPERATURE", 0.0)
LLM_NUM_PREDICT = _env_int("LLM_NUM_PREDICT", 1024)
LLM_TIMEOUT_S = _env_float("LLM_TIMEOUT_S", 180.0)

# auto | llamacpp | ollama
#
# `auto` prefers llama.cpp. It needs no separate daemon, and it supports GBNF
# grammars, which constrain decoding so the model *cannot* emit output that
# violates the note schema. Ollama's format="json" only asks for valid JSON and
# leaves shape to chance. Structural validity is worth having enforced when the
# alternative failure is a half-parsed clinical note.
LLM_BACKEND = _env("LLM_BACKEND", "auto").lower()

# -- Ollama ---------------------------------------------------------------
OLLAMA_MODEL = _env("OLLAMA_MODEL", _env("LLM_MODEL", "qwen2.5:7b-instruct"))
LLM_HOST = _env("LLM_HOST", "http://127.0.0.1:11434")

# -- llama.cpp ------------------------------------------------------------
# Pulled from HuggingFace on first use and cached. Point LLAMACPP_MODEL_PATH at
# a local .gguf to skip the download entirely.
LLAMACPP_REPO = _env("LLAMACPP_REPO", "Qwen/Qwen2.5-7B-Instruct-GGUF")
LLAMACPP_FILE = _env("LLAMACPP_FILE", "qwen2.5-7b-instruct-q4_k_m*.gguf")
LLAMACPP_MODEL_PATH = _env("LLAMACPP_MODEL_PATH", "")
LLAMACPP_N_CTX = _env_int("LLAMACPP_N_CTX", 4096)
LLAMACPP_THREADS = _env_int("LLAMACPP_THREADS", 0)  # 0 => llama.cpp decides

# Layers to offload to GPU. 0 keeps the LLM entirely on CPU, which is the right
# default here: on a 4 GB card Whisper already holds ~2.5 GB during dictation,
# and the LLM only runs afterwards, where slow is acceptable and out-of-memory
# is not. Raise it if Whisper is on CPU or the card is larger.
LLAMACPP_N_GPU_LAYERS = _env_int("LLAMACPP_N_GPU_LAYERS", 0)


def llm_model_name() -> str:
    """Human-readable identifier for whichever backend is in use."""
    if LLM_BACKEND == "ollama":
        return OLLAMA_MODEL
    return LLAMACPP_MODEL_PATH or f"{LLAMACPP_REPO}/{LLAMACPP_FILE}"


# --------------------------------------------------------------------------
# Server
# --------------------------------------------------------------------------

# Wide-open CORS was fine for a localhost prototype. Dictated clinical content
# is not something to leave readable by any origin, so this is now an explicit
# allowlist.
CORS_ORIGINS = [
    o.strip()
    for o in _env(
        "CORS_ORIGINS",
        "http://localhost:5173,http://127.0.0.1:5173,https://localhost:5173,https://127.0.0.1:5173",
    ).split(",")
    if o.strip()
]

# Serving the app to other devices means its origin is a private IP that is not
# known ahead of time and changes with the network. Rather than require the
# address be pinned in config, this admits any RFC1918 or CGNAT origin — which
# covers LAN, ZeroTier and Tailscale alike.
#
# Off by default. Turning it on makes the backend answer any device on the
# network, and the app has no authentication: every peer that can route to this
# machine can open it and dictate. Acceptable on a private overlay you control,
# not on a network you share.
ALLOW_PRIVATE_NETWORK_ORIGINS = _env_bool("ALLOW_PRIVATE_NETWORK_ORIGINS", False)

_PRIVATE_ORIGIN_REGEX = (
    r"https?://("
    r"localhost"
    r"|127\.\d{1,3}\.\d{1,3}\.\d{1,3}"
    r"|10\.\d{1,3}\.\d{1,3}\.\d{1,3}"
    r"|192\.168\.\d{1,3}\.\d{1,3}"
    r"|172\.(1[6-9]|2\d|3[01])\.\d{1,3}\.\d{1,3}"
    r"|100\.(6[4-9]|[7-9]\d|1[01]\d|12[0-7])\.\d{1,3}\.\d{1,3}"
    r")(:\d+)?$"
)

CORS_ORIGIN_REGEX = _env(
    "CORS_ORIGIN_REGEX", _PRIVATE_ORIGIN_REGEX if ALLOW_PRIVATE_NETWORK_ORIGINS else ""
)


def summary() -> dict:
    """Effective configuration, for /health and startup logging."""
    return {
        "stt_final": {
            "model": WHISPER_MODEL,
            "device": WHISPER_DEVICE,
            "compute_type": WHISPER_COMPUTE_TYPE,
            "beam_size": FINAL_BEAM_SIZE,
        },
        "stt_draft": {
            "enabled": DRAFT_ENABLED,
            "model": DRAFT_MODEL,
            "device": DRAFT_DEVICE,
            "compute_type": DRAFT_COMPUTE_TYPE,
            "interval_s": DRAFT_INTERVAL_S,
        },
        "languages": {
            "supported": list(SUPPORTED_LANGUAGES),
            "default": DEFAULT_LANGUAGE,
            # No note_language: the note is extractive, so it is always in
            # whatever language the doctor dictated.
            "pin_after_detect": PIN_LANGUAGE_AFTER_DETECT,
        },
        "llm": {"enabled": LLM_ENABLED, "backend": LLM_BACKEND, "model": llm_model_name()},
        "network": {
            "cors_origins": CORS_ORIGINS,
            "private_network_origins": ALLOW_PRIVATE_NETWORK_ORIGINS,
        },
    }
