# VG Vox — Pipeline

**21 August 2026**

How a spoken sentence becomes either inserted text or a filed radiology report.

Everything runs on this machine and nothing leaves it. The only thing written to
disk is a report the doctor has finalised, which goes to `Documents\VGVox reports`
as text beside its JSON -- a signed report that exists nowhere is not a feature.

---

## The whole path

```
                        +---------------------------+
                        |  Doctor presses Ctrl+Win  |
                        +-------------+-------------+
                                      |
                    +-----------------v-----------------+
                    |  keys.py    low-level hook        |
                    |  fires on clean release, so       |
                    |  Ctrl+Win+Left still switches     |
                    |  virtual desktop                  |
                    +-----------------+-----------------+
                                      |
              target window captured NOW, not at the end
                                      |
                    +-----------------v-----------------+
                    |  audio.py   16 kHz mono float32   |
                    |  overlay.py recording pill + mic  |
                    |             meter, click-through  |
                    +-----------------+-----------------+
                                      |
                          press again to stop
                                      |
                    +-----------------v-----------------+
                    |  GUARD  silence / RMS             |--> nothing heard, stop
                    +-----------------+-----------------+
                                      |
                    +-----------------v-----------------+
                    |  stt.py   Whisper large-v3        |
                    |  cuda, int8_float16, beam 5       |
                    |  vocabulary-primed via hotwords   |
                    |  language pinned to en            |
                    +-----------------+-----------------+
                                      |
                    +-----------------v-----------------+
                    |  GUARDS                           |
                    |   mean word confidence  < 0.45    |--> held for review
                    |   no_speech_prob        > 0.60    |--> discarded
                    |   known hallucinations            |--> discarded
                    +-----------------+-----------------+
                                      |
                    +-----------------v-----------------+
                    |  corrector.py                     |
                    |  495 drugs, 106 abbreviations     |
                    |  phonetic + spelling match        |
                    |  uncertain matches are FLAGGED,   |
                    |  never silently applied           |
                    +-----------------+-----------------+
                                      |
                    +-----------------v-----------------+
                    |  refine.py   Llama-3.2-1B, CPU    |
                    |  repairs context errors only      |
                    |  3 guards: numbers, drug names,   |
                    |  length -- any failure discards   |
                    |  the refinement entirely          |
                    +-----------------+-----------------+
                                      |
                        corrected transcript
                                      |
            +-------------------------v-------------------------+
            |  Did the doctor ask for a report format?          |
            |  trigger.py looks for "refer the CT format"       |
            +-------+-------------------------------+-----------+
                    | no                            | yes
                    |                               |
        +-----------v----------+      +-------------v-------------+
        |  DICTATION           |      |  RADIOLOGY REPORT         |
        |  review window only  |      |  the instruction is CUT   |
        |  if something was    |      |  from the transcript, so  |
        |  flagged             |      |  it is never read back    |
        |          |           |      |  as a finding             |
        +----------+-----------+      +-------------+-------------+
                   |                                |
                   |                                v
                   |                   +------------------------+
                   |                   |  see "Report path"     |
                   |                   |  below                 |
                   |                   +------------+-----------+
                   |                                |
                   +--------------+-----------------+
                                  |
                    +-------------v-------------+
                    |  inject.py                |
                    |  paste into the window    |
                    |  captured at the START;   |
                    |  clipboard restored       |
                    |  window gone -> refuse    |
                    +---------------------------+
```

---

## Report path

Reached only when the dictation named a format.

```
   transcript (instruction removed)  +  requested modality
                     |
   +-----------------v--------------------------------------+
   |  context.py    which examination is this?              |
   |                                                        |
   |    1. the spoken request      "refer the CT format"    |  <- outranks all
   |    2. DICOM header            Modality, BodyPart       |
   |    3. the dictation           "HRCT of the chest..."   |
   |    4. the archive             resembles koch.doc       |
   |                                                        |
   |  body part always from the words: "L4-L5" -> lumbar    |
   |  two formats fit equally  ->  ASK, never pick          |
   +-----------------+--------------------------------------+
                     |
   +-----------------v--------------------------------------+
   |  registry.py    76 templates, 605 exemplars            |
   |                 mined from 644 filed PACS reports      |
   |                                                        |
   |  template  = section skeleton for this examination     |
   |  exemplar  = the closest filed report, for wording     |
   |              (TB dictation -> CT__koch.doc)            |
   +-----------------+--------------------------------------+
                     |
   +-----------------v--------------------------------------+
   |  report_builder.py    Qwen2.5-3B on CPU, ~8-30 s       |
   |                                                        |
   |  output shape locked by a GBNF grammar built from      |
   |  the template: a section the department does not use   |
   |  is unreachable, not merely discouraged                |
   |                                                        |
   |  then, deterministically:                              |
   |    drop commentary about a section being empty         |
   |    drop sentences copied from the exemplar             |
   |    blank an impression that repeats the findings       |
   |    move "suggestive of ..." findings -> impression     |
   +-----------------+--------------------------------------+
                     |
   +-----------------v--------------------------------------+
   |  validate.py     the draft vs what was actually said   |
   |                                                        |
   |    numbers          a measurement never taken          |
   |    measurements     3.5 x 3.5 cm  ->  3.5 x 5 cm       |
   |    laterality       right -> left, or a side unsaid    |
   |    vertebral levels T3 -> T4,  L4 -> L5                |
   |    anatomy          upper lobe -> lower lobe           |
   |    negation         "no effusion" -> "effusion seen"   |
   |    provenance       any sentence not traceable         |
   |    borrowed term    a clinical word from the exemplar  |
   |                                                        |
   |  NOTHING is auto-corrected. A failure flags the        |
   |  section and hands it to the doctor.                   |
   +-----------------+--------------------------------------+
                     |
   +-----------------v--------------------------------------+
   |  scaffold.py    the department's standard lines        |
   |                                                        |
   |  added AFTER validation, because they are the          |
   |  department's wording rather than the model's          |
   |                                                        |
   |  suppressed for any structure the doctor mentioned:    |
   |    said "bronchial wall thickening"                    |
   |       -> "Tracheo bronchial tree appears normal"       |
   |          is NOT added                                  |
   +-----------------+--------------------------------------+
                     |
   +-----------------v--------------------------------------+
   |  report_review.py    always shown, never skipped       |
   |                                                        |
   |   Report format  [ CT Chest        v ]  confidence     |
   |   Based on       [ CT__koch.doc    v ]                 |
   |  ----------------------------------------------------  |
   |   FINDINGS                              [flagged]      |
   |   Tree in bud nodules in the right upper   <- you said |
   |   lobe.                                                |
   |   Bilateral pleural spaces are clear.      <- amber,   |
   |   Visualized part of the spine appears        from the |
   |   normal.                                     template |
   |  ----------------------------------------------------  |
   |   Dictated source: "...tree in bud nodules..."         |
   |  ----------------------------------------------------  |
   |            [ Discard ]      [ Insert report ]          |
   +-----------------+--------------------------------------+
                     |
              approved text  -->  inject.py
```

---

## Where the templates come from

A build step, run once. The machine running VG Vox needs neither Word nor this script.

```
  file/PACS Scan Reports/          644 .doc files, filed by PATHOLOGY
    CR/ CT/ DX/ MG/ MR/ US/ XA       koch.doc, ARDS.doc, budd chiari.doc
              |
              |  scripts/mine_reports.py   (Word COM, read-only)
              v
  +--------------------------------------------------------+
  |  classify each report from its TEXT, not its folder    |
  |  -- 29 of 644 sit in a folder that disagrees with      |
  |     their contents                                     |
  +--------------------------------------------------------+
  |  section skeleton   Clinical Profile / Technique /     |
  |                     Findings / Impression              |
  |                     (NOT "Clinical History", and       |
  |                      there is no Recommendation)       |
  +--------------------------------------------------------+
  |  standard lines     a line in >=30% of that            |
  |                     examination's reports is the       |
  |                     department's wording;              |
  |                     a line in ONE report is that       |
  |                     patient's finding and is never     |
  |                     copied                             |
  +-----------------------+--------------------------------+
                          v
        server/radiology/templates/*.json      76 formats
        server/radiology/data/exemplars.json   605 reports
```

---

## Modes

`DESKTOP_MODE` in `server/.env`.

```
  dictation   speak -> corrected text into the field.
              What the tool has always done. Untouched.

  trigger     speak -> plain text, UNLESS the dictation names a
              format ("refer the CT format"), in which case a
              report is built.                     <- current setting

  radiology   speak -> always a report.

  auto        speak -> a report when a DICOM viewer says a study
              is open, plain text when it does not.
```

Recognised format words: `CR` `CT` `DX` `MG` `MR` `US` `XA`, and the spoken
forms — x-ray, radiograph, HRCT, CECT, MRI, ultrasound, sonography, doppler,
mammography, angiography. `DX` resolves to the `CR` templates, which is how the
corpus files plain radiography.

A format word only counts when the words *format*, *template* or *proforma* sit
beside it, so "the previous CT showed a nodule" does not file a report. `MG` and
`US` are matched case-sensitively on top of that: `mg` is a dose and `us` is a
pronoun.

---

## Where you see it

```
   +--------------------------------------------------------------------+
   |  VG Vox - Radiology Reporting                       [_] [#] [X]    |   <- own window,
   +----------------+---------------------------------------------------+      own icon,
   |  CASES     20  |  Anil Verma   60y M   TEST-003   CT CHEST         |      own taskbar
   |                |  HRCT Chest              [CT Format v] [Confirm]  |      button
   |  Rahul S.  MR  +---------------------------------------------------+
   |  Priya D.  MR  |  ( ) Start dictation  ~~~~~~~~~~~~~~~~~   00:00   |
   | >Anil V.   CT< |  Idle - press Ctrl+Win anywhere           ready   |
   |  Sunita P. CT  +---------------------------------------------------+
   |  Vikram R. CR  |  Draft report        [VG Vox]  [Undo]  [Redo]     |
   |  Kavita N. DX  |                                                   |
   |  Meena K.  MG  |   CLINICAL HISTORY   ......................  [VG] |
   |  Suresh Y. US  |   TECHNIQUE          ......................  [VG] |
   |  Deepak C. XA  |   FINDINGS           ......................  [VG] |
   |  Anjali P. MR  |   IMPRESSION         ......................  [VG] |
   |                |                                                   |
   |                |  [Insert into application] [Save draft] [Finalise]|
   +----------------+---------------------------------------------------+
```

One window. The report is generated into it, edited in it, and finalised from
it -- there is no second window and no external document in the path.

  appwindow.py     the frame: WebView2, fitted to the screen's work area
  webui.py         serves the page and its API to 127.0.0.1 only
  webui/index.html the page: polls /api/state ten times a second
  dashboard.py     the tkinter fallback, for a machine with no WebView2

Closing the window hides it. The hook, the tray icon and the loaded models stay
where they are, because the hotkey has to keep working while the doctor is
looking at the scan rather than at this.

---

## Current configuration

```
  Whisper        large-v3, cuda, int8_float16     ~1.9 GB VRAM
  Refiner        Llama-3.2-1B Q4_K_M, CPU         770 MB
  Report model   Qwen2.5-3B Q4_K_M, CPU           2.0 GB
  Model cache    D:\vgvox-models\huggingface
  Language       en, pinned -- no detection, no translation
  Mode           auto        report when a study is open, text when not
  Context        worklist    file\format\patient_data.docx, 20 patients
  Dashboard      app         its own window; web and window are the fallbacks
```

---

## Tests

```
  server/test_radiology.py      119   detection, guards, templates, scaffolding
  server/test_corrector.py       57   drug and dose correction
  desktop/test_appwindow.py      48   the window fits the screen it opens on
  server/test_trigger.py         33   the spoken format request
  desktop/test_layout.py         29   bullets and numbering, without losing a word
  server/test_dicom.py           23   study headers, names, ages
  server/test_note_builder.py    20   SOAP note guards
  server/test_streaming.py       17   transcription streaming
  desktop/test_translate.py      17   translate path (off by default)
  desktop/test_report_mode.py    15   mode switching, assembled report
  desktop/test_refine_guards.py  13   the four guards on the refiner
  desktop/test_keys.py                the hotkey chord
  desktop/test_guards.py              pipeline guards
                                ----
                                 391
```
