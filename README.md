# Clinical Dictation

A local medical dictation prototype. A doctor speaks a prescription or consultation
note; the system transcribes it, corrects medical terminology, and structures it into
a SOAP note. Speech recognition, correction and note generation all run on the machine
— no audio or clinical text leaves it, and nothing is written to disk.

Supports English, Hindi and Marathi input. The note comes out in whatever language was
dictated: the builder sorts the doctor's own sentences into sections and copies them
across unchanged, and a translated sentence is not the one that was said.

It ships two ways. The **web app** is the full pipeline — large-v3, a live draft pass and
LLM note generation — and needs the Python backend running. The **browser extension**
runs Whisper and the whole correction layer inside the browser with no server at all, and
types the result straight into the field the doctor is already in. See
[Browser extension](#browser-extension).

> **Prototype.** No authentication, encryption, audit logging or persistence, and no
> clinical validation of any kind. Not for use with real patient data. See
> [Status](#status) for what has and has not been tested.

## Why the correction layer exists

Whisper hears general English. Given clinical speech it produces things like:

| Spoken | Whisper | After correction |
|---|---|---|
| Tab Metformin 500 mg BD | `met foreman 500mg b.d` | `Tab Metformin 500 mg BD` |
| Pantoprazole 40 mg OD | `Hanto-Prazol 40mg` | `Pantoprazole 40 mg OD` |
| Tab Atorvastatin 20 mg | `Tabatorvestat in 20mg` | `Tab Atorvastatin 20 mg` |
| अमॉक्सिसिलिन 500 mg | `अमॉक्सिसिलिन 500 mg` | `Amoxicillin 500 mg` |

Two things do the work. Whisper is primed with the drug vocabulary via `hotwords`, which
biases decoding toward pharmaceutical spellings. Then `corrector.py` matches what came
out against a 495-drug dictionary on a blend of spelling and *phonetic* similarity —
weighted toward phonetics, because ASR does not misspell, it substitutes homophones.

The design rule throughout is that **a wrong correction is worse than no correction**.
Silently swapping one real drug for another is the most dangerous thing this codebase
could do, so corrections clear a high similarity bar, ordinary English words are never
candidates, and anything below the confidence bar is applied but flagged for the doctor.

## Architecture

```
Browser (AudioWorklet, 16 kHz PCM)
   │
   ├── WS  /ws/dictate ──► draft pass    small model, greedy, rolling window
   │                       └─ LocalAgreement-2 → live committed/tentative text
   │                          (provisional — thrown away on stop)
   │
   └── on stop ──────────► final pass    beam 5, vocabulary-primed, full audio
                           └─ corrector.py  numbers, shorthand, drug names, doses
                              └─ editable transcript, doctor confirms
                                 └─ POST /api/note → SOAP note
```

Two tiers because live and accurate want opposite things from a model. Streaming sees
less context than a full utterance, and context is what disambiguates a drug name.
Rather than degrade accuracy for a live display, the draft exists only to show the
microphone is working, and the final pass — the only transcript that reaches the note
builder — re-transcribes the complete recording.

`POST /api/note` is a separate call on purpose: the note is built from the transcript
the doctor **approved**, not from what the model heard. Fusing them would remove the
only point at which a mis-transcribed dose can be caught.

## Components

| File | Role |
|---|---|
| `server/config.py` | All model/device choices, env-driven |
| `server/stt.py` | Two-tier Whisper (faster-whisper) |
| `server/streaming.py` | Rolling buffer + LocalAgreement-2 commit policy |
| `server/corrector.py` | Number, shorthand, drug-name and dose correction |
| `server/vocab/` | Drug list, Devanagari aliases, abbreviations, clinical terms |
| `server/vocab/phonetics.py` | Devanagari romanisation + drug-tuned phonetic key |
| `server/note_builder.py` | Transcript → SOAP JSON, with a hallucination check |
| `server/llm_provider.py` | Swappable LLM backends (llama.cpp, Ollama) |
| `server/main.py` | REST + WebSocket API |
| `extension/src/lib/` | The same correction layer, ported to JS, plus in-browser Whisper |
| `extension/src/lib/segmenter.js` | Where live audio is cut, so transcription overlaps speech |
| `extension/src/sidepanel/` | The panel the doctor dictates into |
| `extension/src/content/` | Inserts the transcript into the page's focused field |

## Setup

### Backend

```bash
cd server
python -m venv venv
venv\Scripts\activate          # Windows
pip install -r requirements.txt

# llama-cpp-python has no PyPI wheel on Windows/Python 3.12 and will try to
# compile. Install from the prebuilt CPU index instead:
pip install llama-cpp-python --extra-index-url https://abetlen.github.io/llama-cpp-python/whl/cpu

uvicorn main:app --port 8000
```

Whisper downloads its model on first use. The GGUF for note generation downloads on the
first note request (~4.7 GB for the 7B) and is cached under `~/.cache/huggingface`.

Copy `.env.example` to `.env` to change models, device or note language.

### Frontend

```bash
npm install
npm run dev            # http://localhost:5173
```

### Global hotkey

`Ctrl+Shift+V` opens the app from anywhere in Windows, starting the servers first if they
are not already listening:

```powershell
powershell -ExecutionPolicy Bypass -File scripts\install-shortcut.ps1
```

Windows only honours `.lnk` hotkeys for shortcuts in the Start Menu or on the Desktop, so
the script writes there; no elevation is needed. The launcher checks each port rather than
spawning duplicates, so pressing the key repeatedly is harmless, and it picks up the TLS
certificate automatically when one exists.

`Ctrl+Shift+V` is "paste as plain text" in many applications and the global binding wins
while installed. `-Hotkey "Ctrl+Alt+D"` changes it and `-Remove` uninstalls it.

### Access from another device

Reaching the app from a phone, tablet or second machine is not just a bind-address
change. **Browsers expose `getUserMedia` only in a secure context**, and localhost is the
one plain-HTTP origin that qualifies — served at any other address over HTTP the page
loads normally and the microphone silently refuses, with no useful error. TLS is a
prerequisite, not a hardening step.

```bash
# 1. Certificate covering every private address on this machine
python server/make_cert.py

# 2. Open the network path (elevated PowerShell — starts ZeroTier if present,
#    sets the interface to Private, adds firewall rules scoped to Private)
powershell -ExecutionPolicy Bypass -File scripts\enable-network-access.ps1

# 3. Serve on all interfaces
cd server && uvicorn main:app --host 0.0.0.0 --port 8000 \
    --ssl-keyfile certs/dev-key.pem --ssl-certfile certs/dev-cert.pem
npm run dev -- --host 0.0.0.0
```

Set `ALLOW_PRIVATE_NETWORK_ORIGINS=1` so the backend accepts requests from the private
origin. Then open `https://<address>:5173` on the other device and accept the certificate
warning once — after that the origin is a secure context and the microphone works.

Vite picks up the certificate automatically when it exists, and the frontend derives both
scheme and host from the page, so no per-device configuration is needed.

> **No authentication.** Any device that can route to this machine can open the app and
> dictate. That is defensible on a private overlay you control membership of; it is not on
> a shared network. `scripts\enable-network-access.ps1 -Revert` closes the ports again.

Common causes when it still does not connect:

| Symptom | Cause |
|---|---|
| Connection refused on an overlay address | ZeroTier/Tailscale service stopped — the adapter shows `Disconnected` and the address `Tentative` |
| Connection times out from another device | Firewall. The interface is on the Public profile, which blocks inbound by default |
| Page loads, microphone does nothing | Served over HTTP, or the certificate warning was never accepted |
| Page loads, backend calls fail | `ALLOW_PRIVATE_NETWORK_ORIGINS` not set, so CORS rejects the origin |

### Choosing models

`WHISPER_DEVICE` defaults to `auto`, which uses the GPU when CUDA reports one and the CPU
otherwise, so the same checkout works on a machine with a card and on one without. Pin it
to `cpu` or `cuda` only to override that. The pairing is then self-correcting in both
directions: a compute type the device cannot run is downgraded to one it can
(`config.py:_resolve_compute_type`), and a GPU load that fails anyway — missing CUDA
libraries, a card too small — falls back to CPU at model construction rather than taking
the server down (`stt.py`).

`WHISPER_MODEL` is the accuracy lever, and it matters more than anything else in the
pipeline. `tiny` is for development only — it produced every mishearing in the table
above, including misspelling Atorvastatin as `atorvestat`. Larger models fix the error at
source, leaving the corrector to do only cosmetic work.

Measured on an RTX 3050 Laptop (4 GB), transcribing a 20-second clinical note:

| Model | Device | VRAM | Inference | Drug name |
|---|---|---|---|---|
| `tiny` | CPU | — | 1.3 s | `Tabatorvestat in` — misspelled |
| `small` | cuda / int8_float16 | 351 MB | 1.0 s | `Tab atorvastatin` — correct |
| `large-v3` | cuda / int8_float16 | **1888 MB** | 2.0 s | `tabatorvastatin` — correct |

`large-v3` at `int8_float16` fits a 4 GB card with room to spare; `float16` would need
~4.7 GB and will not. Note that `small` on GPU beats `tiny` on CPU on both speed and
accuracy, so there is no reason to run `tiny` outside development.

GPU inference needs the CUDA runtime libraries, which the driver does not supply:

```bash
pip install nvidia-cublas-cu12 nvidia-cudnn-cu12
```

Without them the GPU path fails with `Library cublas64_12.dll is not found`, which reads
like a broken CUDA install rather than a missing package. On Windows `cuda_paths.py`
registers their DLL directories automatically, since the loader does not search
site-packages.

On a 4 GB card, Whisper and a 7B LLM do not co-fit in VRAM. They run at different times,
so the split is Whisper on GPU (continuous during dictation, latency-critical) and the
LLM on CPU (once, afterwards, where slow is acceptable but out-of-memory is not):

```
WHISPER_MODEL=large-v3
WHISPER_DEVICE=cuda
WHISPER_COMPUTE_TYPE=int8_float16
WHISPER_DRAFT_MODEL=small
WHISPER_DRAFT_DEVICE=cuda
LLAMACPP_N_GPU_LAYERS=0
```

Device and compute type are validated against each other at startup: a GPU-only compute
type on a CPU device falls back to a supported one rather than failing at model load, so
a `.env` written for this machine still works on a CPU-only one.

## Browser extension

`extension/` builds a Chrome/Edge extension that runs the whole pipeline **in the
browser** — no Python, no server, no CUDA. Install it on a machine and it works there;
there is nothing to reach over the network and no certificate to accept.

### Install

Build it:

```bash
npm install
npm run build:ext          # -> extension/dist, ~23 MB
```

Then in Chrome or Edge:

1. Open `chrome://extensions` (Edge: `edge://extensions`).
2. Turn on **Developer mode** — top-right toggle.
3. Click **Load unpacked** and select the **`extension/dist`** folder. Select the folder
   itself; do not open it and select the files inside.
4. Pin it: click the puzzle-piece icon in the toolbar, then the pin next to
   Clinical Dictation.

To install on a machine without Node, zip `extension/dist` and carry it across —
`Compress-Archive -Path extension\dist\* -DestinationPath clinical-dictation.zip`. Extract
it on the other machine and Load unpacked from the extracted folder. The zip is ~5.7 MB;
Chrome cannot install a `.zip` or an unsigned `.crx` directly, so the folder is the unit
of installation either way.

### Keys

| Key | Does |
|---|---|
| `Alt+S` | open the panel **and start recording** |
| `Ctrl+Shift+D` | open the panel without recording |
| `Space` | pause / resume |
| `Enter` | stop |

Rebind the first two at `chrome://extensions/shortcuts`.

`Alt+S` rather than something with Ctrl+Shift because Chrome keeps most of that space for
itself — `Ctrl+Shift+T` was tried and Chrome reopened a closed tab instead, which it will
always do; the browser wins that one and an extension cannot take it.

**Space and Enter are scoped, not global.** They act only while a dictation is running
*and* focus is not in a text box, a button or a link. They have to be: the flow asks the
doctor to click into the field they want the note in, and space and Enter are the two most
overloaded keys on the keyboard — taking them outright would break typing and form
submission on every page in the browser. Inside a text field, space is a space and Enter
is a newline. The rule lives in one file, `extension/src/lib/keys.js`, shared by the panel
and the content script so the two cannot drift, and it is tested — a mistake there does
not break dictation, it breaks typing everywhere, which nobody would trace back here.

### Using it

1. **Click into the text field you want the note to land in** — the extension remembers
   the last field you focused, because focus leaves the page the moment you click Stop.
2. Press **Start dictation** and allow the microphone when Chrome asks. The prompt appears
   once, for the extension itself.
3. Speak. Text appears as you go, a sentence or two behind. **Space** or the **Pause**
   button stops the microphone without ending the note; either continues it again.
4. Press **Enter** or the **Stop** button, check the transcript and the correction list,
   edit anything wrong, then press **Insert into page**.

Editing the transcript box takes ownership of it: later text stops overwriting what you
typed. A review step that silently reverted a doctor's own correction would be worse than
no review step.

### Why the wait is short

Transcription runs **while you speak**, not after. The recorder cuts the audio at pauses
and each piece goes to Whisper as it completes, so by the time Stop is pressed only the
last fragment is left.

| A two-minute dictation | Transcribed live | Left to do at Stop |
|---|---|---|
| natural pauses every ~12 s | 10 segments | 1.4 s of audio |
| long sentences, pause every 20 s | 6 segments | 1.4 s of audio |
| read aloud with no pauses at all | 5 segments | 5.4 s of audio |

Cutting at pauses rather than on a timer is what makes this safe: a fixed-interval chunker
slices through the middle of "Atorvastatin" and hands Whisper two fragments neither of
which recovers it. When someone genuinely does not pause for 24 seconds the cut is forced,
but it lands on the quietest moment nearby rather than on the boundary.

The panel shows a realtime factor — `2.4× realtime` means Whisper decodes 2.4 seconds of
audio per second, so it keeps up with speech. Below `1×` the queue falls behind and the
wait at the end grows; the panel says how many chunks are outstanding, and the fix is a
smaller model in Settings.

Windows with no speech in them are dropped rather than sent. Whisper answers silence with
stock subtitle phrases like "Thank you.", so an open microphone in an empty room would
otherwise put words in the transcript that nobody said.

**First run downloads the model** — around 250 MB on a GPU machine, 85 MB on a CPU one.
That needs internet once; the browser caches it and every run after is offline. Pick the
model before the first dictation if you want a different size.

**Restricted pages.** `chrome://` pages, the Chrome Web Store and other extensions' pages
do not allow content scripts, so Insert cannot reach them. The panel says so and the Copy
button is the way out.

### CPU and GPU

Whisper runs through transformers.js on **WebGPU where the device has it and the WASM CPU
backend where it does not**. The panel probes for a real GPU adapter rather than trusting
`navigator.gpu` to exist, and a WebGPU initialisation failure demotes the session to CPU
permanently rather than retrying — a card that fails once will fail again, and retrying
would stall every later dictation behind the same timeout.

| Backend | Default model | First-run download |
|---|---|---|
| WebGPU | `small` | ~250 MB |
| CPU (WASM) | `base` | ~85 MB |

Models are pulled from Hugging Face on first use and cached by the browser; every run
after that is offline. `turbo` (large-v3-turbo, ~800 MB) is selectable and is the closest
the browser gets to the server's accuracy.

### What it does *not* carry

Be clear with anyone you hand this to — it is not the web app in a smaller box:

- **No SOAP note generation.** That needs a 7B model, which will not run in a browser tab.
  The extension produces the corrected transcript; the web app produces the note.
- **No second-pass re-transcription.** The web app throws its live text away and re-decodes
  the whole recording with beam search once the doctor stops, because context is what
  disambiguates a drug name. A browser cannot afford to decode everything twice, so here
  the streamed segments *are* the transcript.
- **Lower recognition accuracy than the server.** The server runs large-v3 *and* primes the
  decoder with all 495 drug names via `hotwords`; transformers.js exposes no hotword
  biasing and cannot hold large-v3 comfortably. More of the work therefore falls on the
  correction layer, and the doctor's review of the transcript matters more, not less.
- **Chrome and Edge only**, version 116+. Extensions do not exist on iOS, and on Android
  only Firefox and Kiwi support them.

### The correction layer is the same code

`extension/src/lib/` is a port of `server/corrector.py` and `server/vocab/`, not a
simplification of it — same thresholds, same guards, same 495-drug dictionary compiled
from the same source files by `scripts/build-vocab.mjs`. Adding a drug to
`server/vocab/data/drugs.txt` and rebuilding reaches both.

That equivalence is enforced rather than asserted. `extension/test/corrector.test.mjs` is
`server/test_corrector.py` line for line, and the two implementations were diffed across
2,981 probes — every drug name, mangled variants, Devanagari, whole sentences — producing
byte-identical text, corrections, offsets, scores and confidence flags. A wrong correction
silently swaps one real drug for another, so "close enough" is not a standard worth
having here.

## Guards

Everything below was added in response to a failing test or an observed failure, not
anticipated in design:

- **Spans containing digits are never corrected.** A span match on `"Amoxicillin 500"`
  scored high against `"Amoxicillin"` and the substitution *deleted the dose*.
- **Spans may not start on a dosage form.** `"Cap Gabapentin"` scored high against
  `"Gabapentin"` alone and dropped the capsule.
- **Drug-class morphemes are stoplisted.** A bare `"statin"` scores 85 against Nystatin,
  a real antifungal.
- **Devanagari is corrected only via the curated alias map.** Fuzzy-matching romanised
  Hindi against an English drug list has no safe threshold — `"में तीन"` ("in three")
  scores 88 against Memantine.
- **Committed live text must extend the previous prefix verbatim.** Two passes can agree
  on a *longer* prefix that contradicts settled words, rewriting text already read.
- **A span may not cross clause punctuation.** `"clopidogrel, and"` scored 87.7 against
  Clopidogrel and the substitution deleted the comma and the conjunction with it. The
  match was right about the drug and wrong about the text — the same failure as the digit
  guard above.
- **Lab markers are recognition-only.** `"troponin"` is not in the drug list, so the fuzzy
  matcher reached for the nearest thing that was and rewrote it to *Atropine* at 83.3.
  Terms a doctor says constantly that are not drugs have to be listed explicitly, or the
  matcher treats their absence as an invitation.
- **Every medication in a note is checked back against the transcript.** The prompt tells
  the model not to invent drugs; this is what notices when it did anyway, since a
  fabricated entry is indistinguishable from a real one.
- **Narrative sections are checked too, and dosing frequencies are cross-checked.** Given
  only a prescription and no history, Qwen2.5-3B wrote `"cough, fever"` into Subjective,
  left `not_captured` empty, and rendered a `TDS` order as `"twice daily"` in the Plan.
  Prose fabrication is the likelier failure of the two — a blank section invites the model
  to write something plausible, whereas a drug name is a specific token it has less reason
  to invent.

### On model size

The prompt constrains but does not prevent fabrication, which is why the verification
layer exists. **Qwen2.5-3B fabricates reproducibly** — it invented the same two symptoms
on independent runs. Use a 7B-class model (the default) and treat the guards as the
backstop rather than the primary defence.

## Tests

```bash
cd server
venv\Scripts\python.exe test_corrector.py     # correction, incl. must-not-corrupt cases
venv\Scripts\python.exe test_streaming.py     # LocalAgreement-2 commit policy
venv\Scripts\python.exe test_note_builder.py  # fabrication detection
venv\Scripts\python.exe test_app.py           # startup, HTTP surface, device resolution

npm run test:ext                              # the JS port + the live-audio cut policy
```

The negative cases matter more than the positive ones. A missed correction leaves the
doctor's own words on screen; a wrong one silently substitutes a drug with no signal.

## Status

Verified end to end: capture, streaming, transcription, correction, note generation, the
API, and the WebSocket protocol — against synthesised speech and a real local LLM.
The browser UI has been run against a live backend. GPU inference works: `large-v3` at
`int8_float16` and the `small` draft model both load and run on an RTX 3050 Laptop (4 GB).

Note generation on CPU with the 3B model measures ~6 s to load and 16–27 s per note; the
7B is slower and is still the recommendation.

Not yet verified:

- **Real human speech.** Testing used Windows SAPI audio, which is unnaturally clean.
- **Hindi and Marathi audio.** The Devanagari correction path is unit-tested; Whisper
  actually transcribing Hindi or Marathi speech is not.
- **The extension in a browser.** It builds clean and its correction layer is proven
  identical to the server's, but the panel has not been loaded into Chrome — WebGPU model
  load, microphone capture and insert-into-page are untested against a real page.

## Not present

Authentication, encryption, audit logging, persistence, patient identity binding, and any
form of clinical validation. All are prerequisites for real use.
