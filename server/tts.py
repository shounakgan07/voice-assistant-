import subprocess
import sys
import uuid
import os
from pathlib import Path

VOICE_MODELS = {
    "en": "../en_US-lessac-medium.onnx",
    "hi": "../hi_IN-pratham-medium.onnx",
    "mr": "../hi_IN-pratham-medium.onnx",
}

DEFAULT_VOICE = VOICE_MODELS["en"]


def generate_audio_bytes(text: str, language: str = "en") -> bytes:

    model_path = VOICE_MODELS.get(language, DEFAULT_VOICE)

    temp_file = Path(f"_tmp_tts_{uuid.uuid4().hex}.wav")

    command = [
        sys.executable,
        "-m",
        "piper",
        "-m",
        model_path,
        "-f",
        str(temp_file),
    ]

    process = subprocess.Popen(
        command,
        stdin=subprocess.PIPE,
        text=True,
        encoding="utf-8",
    )

    process.communicate(input=text)

    if not temp_file.exists():
        raise Exception("TTS generation failed")

    audio_bytes = temp_file.read_bytes()
    os.remove(temp_file)

    return audio_bytes