"""Swappable LLM backends for note structuring.

Continues the interface the original project set up in response_provider.py:
one small contract, several implementations, chosen at runtime.

    llama.cpp  in-process GGUF. No daemon to install, and it supports GBNF
               grammars — decoding is constrained so the model cannot emit
               anything that violates the note schema.
    Ollama     a local daemon. format="json" asks for valid JSON but does not
               enforce a shape.

llama.cpp is preferred under `auto` for the grammar alone. "Model returned
prose where a medication list was expected" is a failure mode worth removing
by construction rather than handling after the fact.
"""

import glob
import logging
import os
import threading

import config

log = logging.getLogger(__name__)


class LLMUnavailable(RuntimeError):
    """The backend cannot be reached or its model is not present."""


class LLMProvider:
    name = "base"

    def available(self) -> tuple[bool, str | None]:
        """(usable, reason_if_not). Must not load the model."""
        raise NotImplementedError

    def complete(self, system: str, user: str, schema: dict | None = None) -> str:
        raise NotImplementedError

    def info(self) -> dict:
        return {"backend": self.name, "model": config.llm_model_name()}


# --------------------------------------------------------------------------
# llama.cpp
# --------------------------------------------------------------------------

class LlamaCppProvider(LLMProvider):
    name = "llamacpp"

    def __init__(self):
        self._llm = None
        self._lock = threading.Lock()

    def _resolve_model_path(self) -> str | None:
        """Local .gguf path, downloading from HuggingFace if needed."""
        if config.LLAMACPP_MODEL_PATH:
            return config.LLAMACPP_MODEL_PATH if os.path.exists(config.LLAMACPP_MODEL_PATH) else None

        from huggingface_hub import hf_hub_download, list_repo_files

        pattern = config.LLAMACPP_FILE
        candidates = sorted(
            f for f in list_repo_files(config.LLAMACPP_REPO) if glob.fnmatch.fnmatch(f, pattern)
        )
        if not candidates:
            raise LLMUnavailable(f"no file matching {pattern!r} in {config.LLAMACPP_REPO}")

        # Larger GGUFs ship split across shards (Qwen2.5-7B is
        # q4_k_m-00001-of-00002 plus 00002-of-00002). llama.cpp is handed the
        # first and discovers the rest beside it, so every shard must be
        # fetched — downloading only the first yields a model that fails to
        # load with a truncated-file error.
        paths = [hf_hub_download(config.LLAMACPP_REPO, name) for name in candidates]
        if len(paths) > 1:
            log.info("fetched %d GGUF shards for %s", len(paths), config.LLAMACPP_REPO)
        return paths[0]

    def available(self) -> tuple[bool, str | None]:
        try:
            import llama_cpp  # noqa: F401
        except ImportError:
            return False, "the `llama-cpp-python` package is not installed"

        if config.LLAMACPP_MODEL_PATH and not os.path.exists(config.LLAMACPP_MODEL_PATH):
            return False, f"LLAMACPP_MODEL_PATH does not exist: {config.LLAMACPP_MODEL_PATH}"
        return True, None

    def _get(self):
        if self._llm is not None:
            return self._llm
        with self._lock:
            if self._llm is None:
                from llama_cpp import Llama

                path = self._resolve_model_path()
                if not path:
                    raise LLMUnavailable(f"model file not found: {config.LLAMACPP_MODEL_PATH}")
                log.info("loading GGUF: %s (n_gpu_layers=%d)", path, config.LLAMACPP_N_GPU_LAYERS)
                kwargs = {
                    "model_path": path,
                    "n_ctx": config.LLAMACPP_N_CTX,
                    "n_gpu_layers": config.LLAMACPP_N_GPU_LAYERS,
                    "verbose": False,
                }
                if config.LLAMACPP_THREADS:
                    kwargs["n_threads"] = config.LLAMACPP_THREADS
                self._llm = Llama(**kwargs)
                log.info("GGUF ready")
        return self._llm

    def complete(self, system: str, user: str, schema: dict | None = None) -> str:
        llm = self._get()
        kwargs = {
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "temperature": config.LLM_TEMPERATURE,
            "max_tokens": config.LLM_NUM_PREDICT,
        }
        if schema:
            # Compiled to a GBNF grammar internally: tokens that would break the
            # schema are masked out at each step, so malformed output is not
            # merely unlikely, it is unreachable.
            kwargs["response_format"] = {"type": "json_object", "schema": schema}

        with self._lock:
            response = llm.create_chat_completion(**kwargs)
        return response["choices"][0]["message"]["content"]

    def info(self) -> dict:
        return {
            "backend": self.name,
            "model": config.LLAMACPP_MODEL_PATH or f"{config.LLAMACPP_REPO}/{config.LLAMACPP_FILE}",
            "n_ctx": config.LLAMACPP_N_CTX,
            "n_gpu_layers": config.LLAMACPP_N_GPU_LAYERS,
            "grammar_constrained": True,
            "loaded": self._llm is not None,
        }


# --------------------------------------------------------------------------
# Ollama
# --------------------------------------------------------------------------

class OllamaProvider(LLMProvider):
    name = "ollama"

    def available(self) -> tuple[bool, str | None]:
        try:
            import ollama
        except ImportError:
            return False, "the `ollama` package is not installed"
        try:
            client = ollama.Client(host=config.LLM_HOST, timeout=5.0)
            models = [m.get("model") or m.get("name") for m in client.list().get("models", [])]
        except Exception as exc:
            return False, f"cannot reach Ollama at {config.LLM_HOST}: {exc}"

        wanted = config.OLLAMA_MODEL.split(":")[0]
        if not any(m and m.split(":")[0] == wanted for m in models):
            return False, f"model {config.OLLAMA_MODEL} is not pulled (run: ollama pull {config.OLLAMA_MODEL})"
        return True, None

    def complete(self, system: str, user: str, schema: dict | None = None) -> str:
        import ollama

        client = ollama.Client(host=config.LLM_HOST, timeout=config.LLM_TIMEOUT_S)
        try:
            response = client.chat(
                model=config.OLLAMA_MODEL,
                messages=[
                    {"role": "system", "content": system},
                    {"role": "user", "content": user},
                ],
                options={
                    "temperature": config.LLM_TEMPERATURE,
                    "num_predict": config.LLM_NUM_PREDICT,
                },
                # Requests valid JSON. Unlike the llama.cpp path this does not
                # constrain the shape, so note_builder still validates.
                format="json",
            )
        except Exception as exc:
            raise LLMUnavailable(f"Ollama request failed: {exc}") from exc
        return response["message"]["content"]

    def info(self) -> dict:
        return {
            "backend": self.name,
            "model": config.OLLAMA_MODEL,
            "host": config.LLM_HOST,
            "grammar_constrained": False,
        }


# --------------------------------------------------------------------------
# Selection
# --------------------------------------------------------------------------

_PROVIDERS = {"llamacpp": LlamaCppProvider, "ollama": OllamaProvider}
_instances: dict[str, LLMProvider] = {}
_selection_lock = threading.Lock()


def _instance(name: str) -> LLMProvider:
    with _selection_lock:
        if name not in _instances:
            _instances[name] = _PROVIDERS[name]()
        return _instances[name]


def get_provider() -> LLMProvider:
    """The configured backend, or the first usable one under `auto`."""
    if not config.LLM_ENABLED:
        raise LLMUnavailable("LLM_ENABLED is false")

    if config.LLM_BACKEND in _PROVIDERS:
        provider = _instance(config.LLM_BACKEND)
        ok, reason = provider.available()
        if not ok:
            raise LLMUnavailable(f"{provider.name}: {reason}")
        return provider

    reasons = []
    for name in ("llamacpp", "ollama"):
        provider = _instance(name)
        ok, reason = provider.available()
        if ok:
            return provider
        reasons.append(f"{name}: {reason}")
    raise LLMUnavailable("no LLM backend available — " + "; ".join(reasons))


def health() -> dict:
    """Backend status without loading any model."""
    if not config.LLM_ENABLED:
        return {"available": False, "reason": "LLM_ENABLED is false"}

    statuses = {}
    for name in _PROVIDERS:
        ok, reason = _instance(name).available()
        statuses[name] = {"available": ok, "reason": reason}

    try:
        provider = get_provider()
        return {"available": True, "selected": provider.name, **provider.info(), "backends": statuses}
    except LLMUnavailable as exc:
        return {"available": False, "reason": str(exc), "backends": statuses}
