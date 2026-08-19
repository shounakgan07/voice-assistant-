# VG Vox

A local medical dictation prototype for Windows. A doctor presses a global hotkey
anywhere, speaks a prescription or consultation note, presses it again, and the corrected
transcript is inserted into whatever field has focus — an EMR, Word, a chat box.
Transcription and correction both run on the machine — no audio or clinical text leaves
it, and nothing is written to disk.

**English by default**, by configuration rather than by limitation — `DESKTOP_LANGUAGE=en`
pins the language so Whisper never runs detection, and [Settings](#settings) argues for why
that is the recommendation when only one language is spoken. A doctor who dictates in
Hindi, Marathi or Gujarati and needs an English report turns on `DESKTOP_TRANSLATE`; see
[Dictating in one language, reporting in another](#dictating-in-one-language-reporting-in-another),
which is honest about what it costs.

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
candidates, and anything below the confidence bar is held for the doctor to confirm
rather than inserted quietly.

## Architecture

```
Ctrl+Win  (low-level keyboard hook, fires on clean release)
   │
   ├── press ──► microphone opens, 16 kHz mono float32
   │             ├─ the foreground window is captured *now*, not at the end
   │             └─ the recording pill appears, click-through and never focused
   │
   └── press ──► stt.transcribe_final   beam 5, vocabulary-primed, full audio
                 └─ guards   silence, mean word confidence, filler phrases
                    └─ corrector.py   numbers, shorthand, drug names, doses
                       └─ refine.py   local 1B model, context errors only
                          └─ 3 guards, any failure keeps the corrector's text
                             └─ review window, but only if something was flagged
                                └─ paste into the captured window, clipboard restored
```

There is no server and no browser. `stt.py` and `corrector.py` are imported in-process
from `server/`, so a dictation never crosses a socket; everything else is `ctypes`
against Win32, which is already in the standard library.

Transcription is a single pass over the complete recording rather than a streaming one.
Context is what disambiguates a drug name, and a hotkey tool has no live display to feed,
so there is nothing to trade accuracy away for.

Windows only — the hotkey, the tray icon and the insertion are all Win32.

## Components

| File | Role |
|---|---|
| `desktop/__main__.py` | Entry point, `--check`, logging, the single-instance guard |
| `desktop/app.py` | Wires hotkey, capture, pipeline, review and tray together |
| `desktop/keys.py` | The global chord, and why it fires on release |
| `desktop/audio.py` | Microphone capture and the RMS silence check |
| `desktop/pipeline.py` | Imports `stt`/`corrector` from `server/`, plus the guards |
| `desktop/inject.py` | Paste into the captured window, clipboard restored after |
| `desktop/refine.py` | Local 1B repair pass, and the three guards that police it |
| `desktop/overlay.py` | The recording pill and its microphone meter |
| `desktop/review.py` | The confirmation window for flagged corrections |
| `desktop/tray.py` | Tray icon and the state it carries |
| `desktop/_icon_data.py` | Tray artwork as embedded BGRA — generated, not edited |
| `desktop/win32.py` | The ctypes bindings everything else uses |
| `server/config.py` | All model/device choices, env-driven |
| `server/stt.py` | Whisper wrapper (faster-whisper) |
| `server/cuda_paths.py` | Registers the CUDA DLL directories `stt.py` needs on Windows |
| `server/corrector.py` | Number, shorthand, drug-name and dose correction |
| `server/vocab/` | Drug list, Devanagari aliases, abbreviations, clinical terms |
| `server/vocab/phonetics.py` | Devanagari romanisation + drug-tuned phonetic key |

For the optional [radiology path](#radiology-reports):

| File | Role |
|---|---|
| `server/radiology/engine.py` | Transcript in, draft report out — the only entry point |
| `server/radiology/taxonomy.py` | Modality, contrast phase and body part, as patterns |
| `server/radiology/context.py` | Which examination this is, and whether to ask |
| `server/radiology/registry.py` | Loads templates and retrieves house-style exemplars |
| `server/radiology/report_builder.py` | The mapping LLM, schema built from the template |
| `server/radiology/validate.py` | The guards that check the draft against the dictation |
| `server/radiology/parse.py` | Splits a report into sections, in both directions |
| `server/radiology/dicom_context.py` | Where patient/study context comes from, honestly |
| `server/radiology/templates/` | The department's formats, as data |
| `desktop/report_review.py` | The sectioned, editable draft the doctor approves |
| `scripts/mine_reports.py` | Build step: existing reports → templates + exemplars |
| `scripts/report_from_text.py` | Drive the pipeline from a typed transcript |

## Setup

```powershell
cd server
python -m venv venv
venv\Scripts\activate
pip install -r ..\desktop\requirements.txt --extra-index-url https://abetlen.github.io/llama-cpp-python/whl/cpu
```

**The extra index is not optional on Windows.** `llama-cpp-python` — which
[`desktop/refine.py`](desktop/refine.py) uses — has no PyPI wheel on Windows/Python 3.12,
so a plain `pip install` tries to compile it and fails without a C++ toolchain. That index
serves a prebuilt CPU wheel. If you would rather skip the refinement pass entirely, drop
the `llama-cpp-python` line from `desktop/requirements.txt` and install without the index:
`refine.apply` logs once and returns the corrector's text unchanged, so everything else
still works.

`desktop/requirements.txt` is the subset the tray app actually needs.
`server/requirements.txt` installs the web backend as well — FastAPI, Ollama, the TTS
stack — none of which `desktop/` imports. See
[What is still in server/](#what-is-still-in-server).

Whisper downloads its model on first use and caches it under `~/.cache/huggingface`.
Copy `server/.env.example` to `server/.env` to change the model, device or language.

Then check the machine before trusting it with anything:

```powershell
server\venv\Scripts\python.exe -m desktop --check
```

`--check` reports the hotkey, the microphone it will open and the model it will load, then
exits without installing the hook. It is safe to run while an instance is already live.

## Running it

Install the shortcuts and let it start with Windows:

```powershell
powershell -ExecutionPolicy Bypass -File scripts\install-dictation.ps1
powershell -ExecutionPolicy Bypass -File scripts\install-dictation.ps1 -NoStartup  # Start Menu only
powershell -ExecutionPolicy Bypass -File scripts\install-dictation.ps1 -Remove
```

That launches it with `pythonw.exe`, so there is no console window. Output goes to
`%LOCALAPPDATA%\VGVox\desktop.log` — the first thing to read when the hotkey
does nothing. To run it in a terminal instead, where the log goes to the console:

```powershell
server\venv\Scripts\python.exe -m desktop
```

A second copy refuses to start and says so. Two instances would mean two keyboard hooks,
and the hotkey would start a recording and immediately stop it again — easy to trigger
once both a Start Menu entry and an autostart shortcut exist.

The model loads at startup, which takes a few seconds; the tray icon is grey when it is
ready. The first dictation after that is not slower than the rest.

### Keys

| Key | Does |
|---|---|
| `Ctrl+Win` | start dictating; press again to stop and insert |

Left-clicking the tray icon does the same thing, and right-clicking it offers Quit. The
icon is the VG Vox monogram with a dot in the corner carrying the state: grey idle, red
recording, amber working. Both, rather than one or the other — the mark says which app
this is, the dot says what it is doing, and a tool that is silently not recording is worse
than one that is visibly broken.

**The chord fires on release, and only if nothing else was pressed while it was held.**
`Ctrl+Win` is the prefix of Windows' own virtual-desktop shortcuts, so firing the moment
both keys go down would start a dictation every time the doctor pressed `Ctrl+Win+Left`.
Waiting for a clean release costs nothing and removes the collision. This is also why the
hotkey is a keyboard hook rather than `RegisterHotKey`, which cannot express a chord made
only of modifiers.

### The recording pill

While a dictation is live, a small pill appears at the bottom of the screen: the VG Vox
mark, and a bar meter driven by the actual microphone level. Red bars while recording,
an amber travelling wave while transcribing, gone once there is a transcript.

It exists because a global hotkey has no window. The only other feedback that the
microphone is open is a 16-pixel tray icon, and during a consultation the doctor is
looking at the EMR, not at the system tray. The meter answers a second question the tray
cannot: not just *am I recording* but *is it hearing me*.

Three properties are load-bearing rather than cosmetic, all in `desktop/overlay.py`:

- **It never takes focus** (`WS_EX_NOACTIVATE`, and `SW_SHOWNOACTIVATE` rather than a
  plain show). `inject.py` captures the target window when recording *starts*; a banner
  that activated itself would become the foreground window and break insertion on every
  dictation.
- **Clicks pass through it** (`WS_EX_TRANSPARENT`), so it cannot come between the doctor
  and a button underneath.
- **It hides before the review window opens.** It is topmost and click-through, so left up
  it would float over the dialog asking about a dose while being unclickable.

The frame is composed in numpy against a prebuilt background, so a redraw at 20 fps is a
buffer copy and a few slice assignments rather than 12,000 Python-level pixel writes. If
the window cannot be created for any reason the app logs it and runs without it — a
missing progress pill is cosmetic; refusing to start over it would cost the whole tool.

### Insertion

Text is inserted by **pasting**, and the clipboard is put back afterwards. The obvious
alternative — typing it as synthetic keystrokes, which leaves the clipboard alone — was
measured against Notepad and mangles: characters drop, others repeat, and in one run
`Metformin 500 mg` arrived as **`Metformin 000 mg`**. A tool that silently changes a dose
is the failure this codebase exists to prevent. Typing is still available as
`DESKTOP_INSERT=type` for a target that refuses paste, with that caveat attached.

The target window is captured when recording *starts*, not when it ends — by the time
there is a transcript, focus may be somewhere else, and if the review window appeared it
certainly is. If that window is gone by the end, nothing is inserted: pasting into
whatever happens to be in front instead is how a prescription ends up in a chat window.

### Review

A dictation the corrector is confident about goes straight into the field — a tool that
interrupts every time is not worth having. One with a correction below the confidence bar
opens a small confirmation window first, showing what was changed and to what. That is
the reason `corrector.py` marks uncertain matches instead of hiding them.

### Settings

All optional, read from `server/.env` alongside the model settings:

| Key | Default | Does |
|---|---|---|
| `DESKTOP_HOTKEY` | `ctrl+win` | e.g. `ctrl+alt+d`; a chord with a real key fires on press |
| `DESKTOP_REVIEW` | `flagged` | `always`, `flagged` or `never` |
| `DESKTOP_INSERT` | `paste` | `paste` or `type` — see above |
| `DESKTOP_LANGUAGE` | *(blank)* | `en`, `hi`, `mr`, or blank to auto-detect — pin it, see below |
| `DESKTOP_MIN_CONFIDENCE` | `0.45` | mean word probability below which a transcript is not inserted unchecked |
| `DESKTOP_MAX_NO_SPEECH` | `0.6` | Whisper's own not-speech estimate above which the recording is discarded |
| `DESKTOP_MAX_SECONDS` | `600` | recording cap |
| `DESKTOP_REFINE` | `on` | `on` or `off` — the LLM repair pass below |
| `DESKTOP_REFINE_MAX_CHARS` | `700` | transcripts longer than this skip refinement |
| `DESKTOP_REFINE_REPO` | `bartowski/Llama-3.2-1B-Instruct-GGUF` | HF repo the GGUF is fetched from |
| `DESKTOP_REFINE_FILE` | `Llama-3.2-1B-Instruct-Q4_K_M.gguf` | quantisation to pull from that repo |
| `DESKTOP_REFINE_THREADS` | `0` | llama.cpp threads; `0` lets it choose |

Note that `DESKTOP_LANGUAGE` above is blank *in code* — `server/.env.example` sets it to
`en`, so you get pinning by copying that file and auto-detection by not copying it. This
is also the trap in a packaged build, where `.env` has to be placed beside the `.exe` by
hand: ship one, or the app runs on the auto-detect path the next section exists to argue
against.

### Why the language is pinned

Whisper detects the language of every recording before it decodes one, and on accented
speech that detection is the weakest link in the pipeline. Measured on this machine:

| Audio | Detected | Confidence | Result |
|---|---|---|---|
| "Gujarat Government" | `hi` | **0.43** | transcribed against the wrong language |
| a 6.6 s clip | `hi` | 0.73 | decoder ran 44 s without returning |
| a clean English note | `en` | 0.41 | right answer, barely |

A wrong language is not a small error — it changes the tokenizer, the priming and the
spelling of every word that follows. `DESKTOP_LANGUAGE=en` skips detection entirely, so
none of the above is reachable. Set it to whichever single language is actually spoken;
leave it blank only if dictation genuinely switches language between recordings.

### Refining what the corrector cannot

`corrector.py` knows 495 drug names, 106 abbreviations and dose formats. It has no
idea what a sentence is *about*, so it cannot know that "women welfare department of
Ujjaj government" was Gujarat, or that "gujrat goverment" was a misspelling of the
same thing. Those are context errors, not vocabulary errors.

[desktop/refine.py](desktop/refine.py) adds a small local model — Llama-3.2-1B-Instruct
at Q4_K_M, 770 MB, roughly 0.6–2 s per transcript on a Core Ultra 5 — that reads the
whole paragraph and repairs them:

| Whisper produced | After refinement |
|---|---|
| `so um i i wanted to to say that the the report is is ready for gujrat goverment` | `So the report is ready for Gujarat Government.` |
| `tab amoxicillin 500 mg TDS for five days and paracetamol 650 mg SOS` | `Tab Amoxicillin 500 mg TDS for five days and Paracetamol 650 mg SOS.` |

**Its output is never trusted.** This is the one capability the rest of the codebase
was designed to keep away from clinical text — a model that can turn "Ujjaj" into
"Gujarat" is the same model that will turn `Metformin 500` into `Metformin 1000`,
because that is the commoner dose, and it will do it fluently. So three checks run
against the text that went in, and any failure throws the refinement away and keeps
the corrector's version:

1. Every number must survive as a multiset.
2. Every vocabulary drug name present must still be present, and none may appear that
   were not there before.
3. The length must stay within 0.45–1.6× the original, which catches the model
   truncating halfway or answering the transcript instead of repairing it.

All three fire in practice. On the first clinical test the model invented "five days a
week" out of nothing and guard 1 killed it.

Two things were measured rather than assumed. The prompt contains no medical
vocabulary at all, because words like *dose* and *medicine* made Llama-3.2-1B refuse
the task outright — "I'm not a medical professional" — and framing it as proofreading
someone else's text removed the refusal. And it is given two worked examples, because
a 1B model follows a demonstration far more reliably than a rule.

### What it does not do

No SOAP note *on the dictation path*. Structuring a transcript into a note needs a
7B-class model and a review-and-approve step of its own, and there is no useful way to
fold either into "press a key and keep working". `server/note_builder.py` does build one
for the HTTP backend, where both costs are acceptable.

## Radiology reports

A second, optional path for a radiologist reading a scan: the same hotkey and the same
transcript, but instead of pasting the text, it is sorted into the department's own report
format — Clinical Profile, Technique, Findings, Impression — and shown as a draft to
approve.

It is a layer on top, not a change to what is underneath. The hotkey, capture, Whisper,
the corrector and every guard in [Guards](#guards) run exactly as before; the radiology
engine starts from the corrected transcript and ends before insertion.

```
corrected transcript + DICOM context
   └── context.py     which examination is this, and how sure are we
       └── registry   the department's template for that examination
          └── report_builder.py   sort the dictation into its sections
             └── validate.py   numbers, sides, levels, negation, provenance
                └── draft, with every doubt attached to the section it came from
```

### The templates are the department's, not ours

`scripts/mine_reports.py` reads a folder of existing reports and derives the templates
from them. On the sample library of 644 reports that produced 74 templates and 603
retrievable exemplars, and it is a build step: the output is JSON, and a machine running
VG Vox needs neither Word nor the script.

Three things the corpus settled that guessing would have got wrong. The section is
**Clinical Profile**, not Clinical History. There is **no Recommendation section** —
advice is the last line of the impression, "Suggest sputum AFB evaluation." And **40% of
the reports have no headings at all**: a plain chest radiograph is seven sentences and
then IMPRESSION, so [`parse.py`](server/radiology/parse.py) falls back to reading position
when there is no heading to read.

The reports are filed by *pathology* — `koch.doc`, `ARDS.doc`, `budd chiari.doc` — which
is why they are kept as exemplars as well as flattened into skeletons. The mapper
retrieves the closest one and follows its phrasing, so a tuberculosis dictation is written
the way this department writes tuberculosis. Nothing is copied from it: it is shown as
style, and `validate.py` checks every sentence back against the dictation regardless.

Add a format by dropping a JSON file into `server/radiology/templates/`. Nothing in the
pipeline changes, which is the point — the people who know what a report should contain
are radiologists, and asking them to edit Python to add a section is asking them not to.

### Working out which report this is

Four sources, strongest first: DICOM metadata, the viewer's current study, what the doctor
said ("HRCT of the chest shows..."), and a configured default. The closer to the scanner,
the less room for interpretation.

It returns ranked candidates with the evidence for each, not an answer. **A margin that is
too narrow is a question, not a decision** — mistaking CT chest for HRCT chest produces a
report that is wrong in a way that reads perfectly. A DICOM header that says CT against a
doctor saying "ultrasound" is reported as the conflict it is rather than resolved by
precedence.

### Why the guards are the design

The mapper is the capability the rest of this codebase spends its budget keeping away from
clinical text, doing a job with more room to go wrong than `refine.py` has. Sorting
sentences is one step from tidying them, tidying is one step from completing them, and a
fluent completion in a radiology report is a finding nobody dictated, in the department's
own house style, under a heading a doctor skims.

`note_builder.py` solves this by forbidding rewording outright — every sentence must be
findable verbatim. That guarantee is not available here, because a radiologist dictates in
fragments and the whole request is to turn them into sentences. So the guarantee moves
into [`validate.py`](server/radiology/validate.py), which checks the output against the
input:

| Check | Catches |
|---|---|
| numbers | a measurement that was never taken |
| measurements | `3.5 x 3.5 cm` becoming `3.5 x 5 cm` |
| laterality | right becoming left, or a side nobody mentioned |
| vertebral_levels | T3 becoming T4, L4 becoming L5 |
| anatomy | right upper lobe becoming right lower lobe |
| negation | "no pleural effusion" becoming "a pleural effusion is seen" |
| provenance | any sentence that does not trace back to the dictation |

Provenance is the strongest and the reason the rest stay simple — it catches inventions
built from vocabulary the other checks know nothing about. Negation gets its own check
because it is the one mutation that defeats every other: three words change, none of them
a number, a side or a level, and every word in the new sentence *was* in the dictation, so
provenance sees nothing wrong. It compares what the doctor ruled out against what the
report asserts.

Nothing here edits the report. A failure flags the section and drives review; silently
repairing a model's mistake would hide the fact that it made one.

### Two modes, one hotkey

`DESKTOP_MODE` decides what happens after the transcript exists. Everything
before it — hotkey, capture, Whisper, corrector, guards — is identical either way.

| Mode | After the transcript |
|---|---|
| `dictation` | corrected text into the field. The default, and unchanged |
| `radiology` | sort into the department's template, show the draft, insert what is approved |
| `auto` | radiology when a viewer says a study is open, dictation when it does not |

`auto` is the setting for real use, and the reason the mode is not a separate hotkey: a
radiologist reading a scan gets a structured report, and the same person dictating a
letter five minutes later gets their text, because no study is open. Nothing has to be
switched by hand between the two.

The fallbacks all point the same way. A missing report model, a failed generation, an
unreadable study context — every one of them inserts the corrected transcript and says why
in the tray. A doctor who has just spoken for ninety seconds is owed their words, and
losing a dictation to a broken feature they did not ask for is worse than not having the
feature.

### The review window

The report opens in [`desktop/report_review.py`](desktop/report_review.py) — always, even
when every check passed. A structured report is a document the doctor signs, and inserting
one they have not read is not something this tool does.

Each section is separately editable, so a wrong impression is fixed without retyping the
findings. Three things in it are load-bearing:

- **The detected format sits at the top and can be changed**, before any section is read.
  If the template is wrong then every section below is filed under the wrong heading and
  there is no point reading them. Changing it regenerates the draft.
- **Every flagged section says what was flagged**, in the words `validate.py` produced.
  "Review required" with no reason trains a doctor to click past it, and a warning that is
  always ignored is worse than no warning at all.
- **Selecting a section shows the dictation it came from.** The question a doctor actually
  asks is "did I say that?", and it is answered here rather than by replaying audio.

Deleting the contents of a section removes it from the report rather than leaving a bare
heading — `IMPRESSION:` with nothing under it says something different, and worse, than no
impression line.

### Dictating in one language, reporting in another

`DESKTOP_TRANSLATE=on` lets a doctor dictate in Hindi, Marathi, Gujarati &mdash; or any of the
languages Whisper decodes &mdash; and get an English report. It is Whisper's own second task
rather than a separate translation model, so it costs no extra download and no extra
memory.

The recording is decoded **twice**: once as spoken, once into English. Both are kept. That
second pass is not redundancy &mdash; the translate task emits English only, so a single pass
would leave nothing to check the English against. The spoken transcript is carried all the
way to the review window and shown beneath the English, under *"As spoken"*.

**`DESKTOP_LANGUAGE` must be blank for this to work.** Pinning it tells the decoder what it
is listening to, so `en` against Hindi speech does not translate &mdash; it decodes Hindi as
though it were English, which produces nonsense. Unpinning it costs exactly what
[Why the language is pinned](#why-the-language-is-pinned) argues it costs, and that section
is still right: detection is the weakest link on accented speech. This is a trade, not a
free upgrade.

**The guards get weaker, and it is worth being precise about how.** Every check in
`validate.py` compares the report against the transcript. When the transcript is itself a
translation, "what the doctor said" is a model output rather than a record of speech. A
mistranslation is then *uncatchable*: the English report traces perfectly back to an English
transcript, and the transcript is the thing in question.

Numbers, measurements and vertebral levels survive translation unchanged, so those checks
keep their force. Laterality and negation are the exposed ones &mdash; "no effusion on the
left" is exactly the shape of phrase a translation flips. The spoken transcript in the
review window is the only defence, which is why it is shown rather than merely stored.

### Trying it without a microphone

The dictation half is already proven, so the new half is driven from typed text — which
also makes a failure reproducible, as a spoken one is not.

```powershell
server\venv\Scripts\python.exe scripts\report_from_text.py --demo tb
server\venv\Scripts\python.exe scripts\report_from_text.py --demo spine --detect-only
server\venv\Scripts\python.exe scripts\report_from_text.py -t "HRCT chest shows..." --study sample
server\venv\Scripts\python.exe scripts\report_from_text.py --list-templates
```

`--detect-only` stops after choosing a template. It needs no LLM and returns instantly,
which is the cheap way to check the detector against a new examination before spending CPU
on a report.

### Settings

| Key | Default | Does |
|---|---|---|
| `DESKTOP_MODE` | `dictation` | `dictation`, `radiology`, or `auto` — see above |
| `DESKTOP_TRANSLATE` | `off` | `on` dictates in any language and reports in English; needs `DESKTOP_LANGUAGE` blank |
| `RADIOLOGY_CONTEXT` | `none` | `none`, `file:C:\path\study.json`, or `mock:{...}` |
| `LLAMACPP_REPO` | `Qwen/Qwen2.5-7B-Instruct-GGUF` | the model that does the mapping |
| `LLAMACPP_N_GPU_LAYERS` | `0` | 0 keeps the LLM off a card that Whisper is using |

There is no DICOM parsing here and no invented patient context. `dicom_context.py` is an
interface with three honest implementations — none, a mock that logs loudly every time it
is used, and a file a viewer writes. A file rather than a socket because every PACS viewer
can be made to write one and few can be made to call an API, and the fields are DICOM's
own so a real integration fills them from the header with no translation.

## Icons

Both icons are generated from `logo.png` in the repo root. Re-run this whenever it
changes:

```powershell
server\venv\Scripts\pip install pillow
server\venv\Scripts\python.exe packaging\make_icon.py
```

It writes two things, because one image cannot do both jobs:

| Output | Used by |
|---|---|
| `packaging/vgvox.ico` | the executable — Explorer, taskbar, Alt-Tab |
| `desktop/_icon_data.py` | the tray, as premultiplied BGRA embedded in a module |

The `.ico` carries the full lockup only at 128 and 256 px, and the monogram alone at 64
and below. That threshold was set by rendering it, not by guessing: at 48 and 64 px the
two tagline lines are grey noise, and a smudge reads worse than an honest crop.

The tray base is embedded as bytes rather than shipped as a file so `tray.py` still needs
no image library at runtime, and so there is no asset to go missing inside a one-file exe.
Pillow is a build-time dependency only and is deliberately absent from
`desktop/requirements.txt`.

## Packaging

The target machine needs no Python, no venv, no pip and no CUDA install:

```powershell
server\venv\Scripts\pip install pyinstaller
server\venv\Scripts\python.exe -m PyInstaller packaging\vg-vox.spec --noconfirm
```

That produces `dist\VGVox.exe`, ~96 MB. Nothing about the pipeline changes —
same faster-whisper, same `corrector.py` — so `hotwords` priming and every guard below
survive. Install it on the target with the same script:

```powershell
powershell -ExecutionPolicy Bypass -File scripts\install-dictation.ps1 -Exe dist\VGVox.exe
```

Three things about the packaged build differ from running it out of the checkout, and all
three have bitten already:

- **`.env` lives beside the .exe, not in `server/`.** A one-file build unpacks itself to a
  temporary directory that is deleted on exit, so a bundled `.env` would be both
  unreachable and unable to persist an edit. `config.py` reads it from
  `Path(sys.executable).parent` when frozen. Ship a `.env` next to the exe or the app runs
  on defaults — which, if `HF_HOME` is what you lost, means silently re-downloading the
  model into a second cache.
- **Roughly 8 s of the startup is extraction**, every launch, because a one-file exe
  unpacks ~96 MB to `%TEMP%` before Python starts. Acceptable for something that launches
  once at login and then sits in the tray; if it is not, build `--onedir` instead and ship
  the folder — same code, ~1 s start, but no longer a single file.
- **CPU-only.** cuBLAS and cuDNN come from the `nvidia-*-cu12` wheels and run to ~1.5 GB,
  which would dwarf the rest, so `nvidia` is in the spec's `excludes`.
  `cuda_paths.register_cuda_libraries` catches the resulting `ImportError` and returns
  `[]`, so a GPU machine degrades to CPU rather than failing to start. Remove the exclude
  to build a GPU bundle.

**The model is not bundled.** faster-whisper fetches it on first run and caches it under
`HF_HOME`, exactly as the unfrozen app does. That keeps the exe at 96 MB rather than
several hundred, but the first launch on a new machine needs internet.

## Choosing models

`WHISPER_DEVICE` defaults to `auto`, which uses the GPU when CUDA reports one and the CPU
otherwise, so the same checkout works on a machine with a card and on one without. Pin it
to `cpu` or `cuda` only to override that. The pairing is then self-correcting in both
directions: a compute type the device cannot run is downgraded to one it can
(`config.py:_resolve_compute_type`), and a GPU load that fails anyway — missing CUDA
libraries, a card too small — falls back to CPU at model construction rather than taking
the tool down (`stt.py`).

`WHISPER_MODEL` is the accuracy lever, and it matters more than anything else here. `tiny`
is for development only — it produced every mishearing in the table above, including
misspelling Atorvastatin as `atorvestat`. Larger models fix the error at source, leaving
the corrector to do only cosmetic work.

Measured on an RTX 3050 Laptop (4 GB), transcribing a 20-second clinical note:

| Model | Device | VRAM | Inference | Drug name |
|---|---|---|---|---|
| `tiny` | CPU | — | 1.3 s | `Tabatorvestat in` — misspelled |
| `small` | cuda / int8_float16 | 351 MB | 1.0 s | `Tab atorvastatin` — correct |
| `large-v3` | cuda / int8_float16 | **1888 MB** | 2.0 s | `tabatorvastatin` — correct |

`large-v3` at `int8_float16` fits a 4 GB card with room to spare; `float16` would need
~4.7 GB and will not. Note that `small` on GPU beats `tiny` on CPU on both speed and
accuracy, so there is no reason to run `tiny` outside development. Nothing else competes
for VRAM here, so the largest model the card holds is the right one:

```
WHISPER_MODEL=large-v3
WHISPER_DEVICE=cuda
WHISPER_COMPUTE_TYPE=int8_float16
```

GPU inference needs the CUDA runtime libraries, which the driver does not supply.
`desktop/requirements.txt` installs them; omit both lines on a CPU-only machine. Without
them the GPU path fails with `Library cublas64_12.dll is not found`, which reads like a
broken CUDA install rather than a missing package. On Windows `cuda_paths.py` registers
their DLL directories automatically, since the loader does not search site-packages.

Device and compute type are validated against each other at startup: a GPU-only compute
type on a CPU device falls back to a supported one rather than failing at model load, so
a `.env` written for this machine still works on a CPU-only one.

## Guards

Everything below was added in response to a failing test or an observed failure, not
anticipated in design:

- **Loudness cannot tell a good transcription from a bad one; word confidence can.** The
  first guard was an RMS silence check, and it is not enough. A clean dictation and a
  badly degraded one measured 0.106 and 0.074 RMS — no threshold separates those. The
  same recordings scored 0.850 and 0.38 mean per-word probability, which does. Whisper
  knows when it is guessing and says so per word.
- **The dangerous failure is a misheard drug, not an invented one.** Dictating over a
  second voice produced `"Cephalon Automorphine, Metamorphine 500 mg"` — words that were
  never said, shaped exactly like drug names, aimed straight at a corrector built to snap
  them onto real ones. It scored 0.38 and was held for confirmation rather than inserted.
  This is the case the confidence gate exists for.
- **`vad_filter` is what stops the model talking into an empty room.** Generated silence,
  white noise and pink noise at room level all transcribe to the empty string, so the
  classic hallucination-from-silence problem is already handled upstream. The filler-phrase
  list below is insurance for when VAD lets something through, not a measured failure here.
- **Known filler phrases are rejected outright.** `"Thank you."`, `"Thanks for watching"`
  and subtitle credits are Whisper's documented output when handed something that is not
  speech, and they arrive *confidently* — a confidence gate alone would pass them. The
  rejection is narrow: only when one of them is the *entire* transcript, so a note that
  happens to end politely survives.

- **Spans containing digits are never corrected.** A span match on `"Amoxicillin 500"`
  scored high against `"Amoxicillin"` and the substitution *deleted the dose*.
- **Spans may not start on a dosage form.** `"Cap Gabapentin"` scored high against
  `"Gabapentin"` alone and dropped the capsule.
- **Drug-class morphemes are stoplisted.** A bare `"statin"` scores 85 against Nystatin,
  a real antifungal.
- **Devanagari is corrected only via the curated alias map.** Fuzzy-matching romanised
  Hindi against an English drug list has no safe threshold — `"में तीन"` ("in three")
  scores 88 against Memantine.
- **A span may not cross clause punctuation.** `"clopidogrel, and"` scored 87.7 against
  Clopidogrel and the substitution deleted the comma and the conjunction with it. The
  match was right about the drug and wrong about the text — the same failure as the digit
  guard above.
- **Lab markers are recognition-only.** `"troponin"` is not in the drug list, so the fuzzy
  matcher reached for the nearest thing that was and rewrote it to *Atropine* at 83.3.
  Terms a doctor says constantly that are not drugs have to be listed explicitly, or the
  matcher treats their absence as an invitation.

## Tests

```powershell
cd server
venv\Scripts\python.exe test_corrector.py     # correction, incl. must-not-corrupt cases

cd ..
server\venv\Scripts\python.exe -m desktop.test_keys     # the global chord, incl. Ctrl+Win+Left
server\venv\Scripts\python.exe -m desktop.test_guards   # hallucination and confidence guards
```

The negative cases matter more than the positive ones. A missed correction leaves the
doctor's own words on screen; a wrong one silently substitutes a drug with no signal.

## What is still in server/

`desktop/pipeline.py` imports exactly four things from `server/`: `config.py`,
`corrector.py`, `stt.py` and `vocab/` (plus `cuda_paths.py`, which `stt.py` imports for
its side effect). Those are the backend, and they stay.

The rest of `server/` belonged to the web app and is now unused by anything here:

| File | Was for |
|---|---|
| `main.py` | The REST + WebSocket API |
| `streaming.py`, `test_streaming.py` | Rolling buffer and the LocalAgreement-2 commit policy for live draft text |
| `note_builder.py`, `test_note_builder.py` | Transcript → SOAP JSON, with a fabrication check |
| `llm_provider.py`, `response_provider.py` | Swappable LLM backends (llama.cpp, Ollama) |
| `tts.py` | Speech synthesis for the browser client |
| `make_cert.py` | Self-signed certificates, so `getUserMedia` had a secure context |
| `test_app.py` | Startup, HTTP surface and device resolution |

They are kept rather than deleted because the note builder and its guards are the part
hardest to rebuild, and nothing is paid for leaving them on disk — `desktop/` never
imports them and `desktop/requirements.txt` never installs their dependencies. Delete the
table above if the SOAP note is not coming back.

## Status

Verified end to end for the desktop path: capture, transcription, correction, the
confidence and hallucination guards, the global chord and insertion — against synthesised
speech. GPU inference works: `large-v3` at `int8_float16` loads and runs on an RTX 3050
Laptop (4 GB).

Not yet verified:

- **Real human speech.** Testing used Windows SAPI audio, which is unnaturally clean.
- **Hindi and Marathi audio.** The Devanagari correction path is unit-tested; Whisper
  actually transcribing Hindi or Marathi speech is not.

## Not present

Authentication, encryption, audit logging, persistence, patient identity binding, and any
form of clinical validation. All are prerequisites for real use.
