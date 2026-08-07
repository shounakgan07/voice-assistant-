# Modular response provider interface.
#
# Today: only implementation is OllamaResponseProvider — every transcript
# goes straight to the local LLM.
#
# Later: you can add a fast-path intent router (HRMS actions like bed
# lookups, appointment booking, etc.) by creating a new provider that
# checks rules first and falls back to OllamaResponseProvider only when
# no rule matches. main.py would only need to swap which provider it
# calls — no changes needed anywhere else in the pipeline.

import ollama

OLLAMA_MODEL = "qwen2.5:3b-instruct"

SYSTEM_PROMPT = (
    "You are a hospital voice assistant. Answer in 1-2 short sentences, "
    "in the same language the user spoke."
)


class ResponseProvider:
    """Base interface — any future provider (fast-intent router, RAG,
    HRMS-connected agent) should implement generate_response with this
    same signature."""

    def generate_response(self, transcript: str, language: str) -> str:
        raise NotImplementedError


class OllamaResponseProvider(ResponseProvider):
    def __init__(self, model: str = OLLAMA_MODEL):
        self.model = model

    def generate_response(self, transcript: str, language: str) -> str:
        response = ollama.chat(
            model=self.model,
            messages=[
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": transcript},
            ],
            options={
                "num_predict": 25,     # hard cap on response length — biggest latency lever
                "temperature": 0.2,    # lower = faster, more deterministic
            },
        )
        return response["message"]["content"].strip()


# Single instance used by main.py — swap this line later to change
# providers (e.g. response_provider = HRMSRoutedProvider()).
response_provider = OllamaResponseProvider()
