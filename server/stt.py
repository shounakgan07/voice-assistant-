from xml.parsers.expat import model

from faster_whisper import WhisperModel

MODEL_SIZE = "small"

_model = None


def get_model():
    global _model
    if _model is None:
        print("Loading faster-whisper model...", flush=True)
        _model = WhisperModel(MODEL_SIZE, device="cpu", compute_type="int8")
        print("Model loaded.", flush=True)
    return _model


def transcribe_audio(file_path: str, language: str = None):
    model = get_model()
    print(f"Starting transcription of {file_path}", flush=True)
    segments, info = model.transcribe(file_path, language=language, beam_size=1)    
    text = " ".join(s.text for s in segments)
    print("Transcription done.", flush=True)
    return text.strip(), info.language