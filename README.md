
# Voice Assistant

A fully local, multilingual voice assistant built with a React frontend and FastAPI backend. Accepts voice or text input, transcribes speech, generates a response via a local LLM, and speaks the response back — all running on-device, with no external APIs or cloud dependency.

## Overview

The system supports English, Hindi, and Marathi. Speech is transcribed locally, a local LLM generates a response, and the response is spoken back using a local text-to-speech engine. The architecture is modular, so components (speech recognition, response generation, speech output) can each be upgraded or replaced independently — for example, swapping the current LLM-based response layer for an HRMS-integrated intent router or a RAG pipeline later.

## Architecture

```

React Frontend (voice or text input)
↓
FastAPI Backend
↓
faster-whisper — local speech-to-text (multilingual)
↓
Ollama — local LLM response generation (modular provider interface)
↓
Piper — local text-to-speech (per-language voice selection)
↓
Audio response streamed back (base64, not stored on disk)
↓
React Interface (chat + audio playback)

```

## Current Features

- Multilingual voice interaction — English, Hindi, Marathi
- Local speech-to-text (faster-whisper)
- Local LLM response generation (Ollama), via a modular, swappable response provider interface
- Local text-to-speech (Piper), with per-language voice selection
- Voice input with automatic silence detection (auto-stops recording)
- Text input as an alternative to voice
- React chat interface with conversation history, analytics, and settings tabs
- No audio files persisted to disk — responses are generated and streamed in memory

## Project Structure

```

voice-assistant/
│
├── server/
│   ├── main.py                 API endpoints
│   ├── stt.py                  faster-whisper wrapper
│   ├── tts.py                  Piper TTS wrapper (per-language voice selection)
│   ├── response_provider.py    LLM response interface (Ollama implementation)
│   ├── requirements.txt
│   └── test scripts
│
├── src/
│   ├── components/              UI components (chat, mic button, text input, etc.)
│   ├── hooks/                   React hooks wrapping backend calls
│   ├── services/                STT/TTS client services
│   ├── nlu/                     (legacy — earlier rule-based intent logic, not currently used)
│   └── utils/                   Session export utilities
│
├── package.json
├── vite.config.js
└── README.md

````

## Setup Instructions

### Prerequisites

- Python 3.10+
- Node.js
- [Ollama](https://ollama.com) installed, with a model pulled:
  ```bash
  ollama pull qwen2.5:3b-instruct
````

* Piper voice models downloaded into `server/`:

  ```bash
  python -m piper.download_voices en_US-lessac-medium
  python -m piper.download_voices hi_IN-pratham-medium
  ```

  Marathi currently uses the Hindi voice as a fallback (no dedicated Marathi Piper voice available at time of writing).

### Frontend Setup

```bash
npm install
npm run dev
```

### Backend Setup

```bash
cd server
python -m venv venv
venv\Scripts\activate      # Windows
pip install -r requirements.txt
uvicorn main:app --reload --port 8000
```

## API Endpoints

### Transcribe audio

```
POST /api/transcribe
```

Accepts an audio file, returns the transcript and detected language. Kept separate from response generation so the UI can display what the user said before the (slower) response is ready.

### Generate response

```
POST /api/respond
```

Accepts `transcript` and `language`, returns the generated response text and base64-encoded audio.

Flow:

```
User Voice or Text
    ↓
Transcription (voice only) → shown immediately
    ↓
LLM Response Generation
    ↓
Text-to-Speech
    ↓
Response text + audio returned to frontend
```

## Development Progress

Completed:

* Full local pipeline: STT → LLM → TTS, working end-to-end
* Frontend fully integrated with the local backend (no browser speech APIs)
* Multilingual speech input and output (English, Hindi, Marathi)
* Auto-stop-on-silence for voice recording
* Text input as a voice alternative
* Latency tuning across STT, LLM, and TTS stages
* In-memory audio handling — no persistent audio storage

In progress:

* Dedicated Marathi voice (currently uses Hindi voice as fallback)
* Further latency optimization

## Known Limitations (Prototype Stage)

* Marathi voice output uses the Hindi Piper voice, not a native Marathi voice
* Response generation is a direct LLM call — no HRMS-specific intent routing yet, though `response_provider.py` is built to support adding this without touching STT/TTS
* No authentication, encryption, or audit logging — required before any real patient-data use
* CPU-only inference — end-to-end latency is roughly 10-20 seconds; GPU deployment would reduce this significantly
* No persistence across sessions — conversation history is lost on refresh unless exported (History tab → Export as JSON/Text)

## Future Enhancements

* Dedicated Marathi TTS voice (or evaluate alternatives like MMS-TTS for broader Indic-language coverage)
* HRMS-specific intent routing as a fast-path layer in `response_provider.py`, falling back to the LLM for open-ended queries
* Voice Activity Detection upgrade (current implementation uses volume-threshold silence detection; could evaluate Silero VAD for improved accuracy)
* Authentication, encryption, and audit logging for compliance
* GPU deployment for reduced latency
* Real-time streaming responses

## Notes

Large model files, generated audio files, and local development environments are excluded from version control via `.gitignore`.

```

