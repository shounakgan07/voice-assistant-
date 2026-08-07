import shutil
import os
import uuid
import time
from pathlib import Path
from fastapi import FastAPI, UploadFile, File, Form
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from stt import transcribe_audio
from response_provider import response_provider
from fastapi.responses import Response
from tts import generate_audio_bytes
app = FastAPI(title="Voice Assistant Backend")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

app.mount("/audio", StaticFiles(directory="."), name="audio")

@app.get("/health")
def health_check():
    return {"status": "ok"}


import time

@app.post("/api/transcribe")
async def transcribe(audio: UploadFile = File(...)):
    temp_path = f"temp_{uuid.uuid4().hex}.webm"
    with open(temp_path, "wb") as f:
        shutil.copyfileobj(audio.file, f)

    try:
        start = time.time()
        transcript, detected_language = transcribe_audio(temp_path)
        print(f"[TIMING] STT took {time.time() - start:.2f}s", flush=True)
    finally:
        os.remove(temp_path)

    return {"transcript": transcript, "detected_language": detected_language}


@app.post("/api/respond")
async def respond(transcript: str = Form(...), language: str = Form(...)):
    start = time.time()
    reply_text = response_provider.generate_response(transcript, language)
    print(f"[TIMING] LLM took {time.time() - start:.2f}s", flush=True)

    start = time.time()
    audio_bytes = generate_audio_bytes(reply_text, language)    
    print(f"[TIMING] TTS took {time.time() - start:.2f}s", flush=True)

    import base64
    audio_base64 = base64.b64encode(audio_bytes).decode("utf-8")

    return {
        "response": reply_text,
        "audio_base64": audio_base64,
    }