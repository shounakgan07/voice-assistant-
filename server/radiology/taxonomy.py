"""Modality, contrast phase and body part -- the vocabulary of an examination.

Shared deliberately between the corpus miner and the runtime detector. The
miner labels 644 existing reports with it and the detector labels the doctor's
dictation with it, and if the two used different vocabularies the detector
could name an examination no template was ever filed under. One table, both
directions.

Everything here is pattern matching against text, with no model involved. That
is not a placeholder for a smarter version: modality words are a closed set a
department actually says out loud ("CECT thorax", "HRCT chest"), and a regex
that misses is visibly wrong, while a model that misses is wrong in a way that
looks like an answer. The LLM is asked only for what patterns cannot decide.

Ordering matters in every table below. The first match wins, so the more
specific pattern is listed first -- HRCT before CT, lumbosacral before spine --
because "HRCT thorax" contains "CT" and would otherwise be filed as a plain CT.
"""

from __future__ import annotations

import re

# --- modality ---------------------------------------------------------------
#
# The codes are the DICOM ones (CT, MR, US, CR/DX for radiography, MG, XA) so
# that a DICOM header's Modality field drops in without translation. The PACS
# folder names in the sample corpus use these already, though the *contents*
# do not always agree with the folder -- 15 of the 644 sample reports sit in
# the wrong one -- which is exactly why detection reads the text.

MODALITY_PATTERNS: list[tuple[str, str]] = [
    ("CT", r"\b(?:HRCT|CECT|NECT|NCCT|CT\s*(?:SCAN|ANGIO|STUDY)|COMPUTED\s+TOMOGRAPH)"),
    ("MR", r"\b(?:MRI|MRCP|MRA\b|MAGNETIC\s+RESONANCE|T1\s*W|T2\s*W|FLAIR|STIR\b|DWI\b)"),
    ("US", r"\b(?:ULTRASOUND|ULTRASONOGRAPH|USG|SONOGRAPH|DOPPLER|ECHOTEXTURE)"),
    ("MG", r"\b(?:MAMMOGRAM|MAMMOGRAPH|BI-?RADS)"),
    ("XA", r"\b(?:ANGIOGRAM|ANGIOGRAPHY|CATHETER\s+ANGIO|DSA\b|CORONARY\s+ANGIO)"),
    ("CR", r"\b(?:X\s*-?\s*RAY|XRAY|RADIOGRAPH|SCANOGRAM|BARIUM|SINOGRAM|IVP\b|MCU\b)"),
    # Bare "CT" last: it is a substring of HRCT/CECT/NECT and of ordinary words
    # in a way the others are not, so it only gets to claim a report once every
    # more specific reading has failed.
    ("CT", r"\bCT\b"),
]

MODALITY_NAMES = {
    "CT": "CT",
    "MR": "MRI",
    "US": "Ultrasound",
    "MG": "Mammography",
    "XA": "Angiography",
    "CR": "X-Ray",
}

# --- contrast phase ---------------------------------------------------------
#
# Carried separately from the modality because it changes the report and the
# doctor says it out loud, but it is not a different examination: CECT and NECT
# thorax share a section structure and differ in the technique paragraph. It is
# also the single most common thing to be uncertain about, and being able to
# say "CT thorax, contrast phase unknown" is more useful than guessing.

CONTRAST_PATTERNS: list[tuple[str, str]] = [
    ("contrast", r"\b(?:CECT|CEMR|POST\s*-?\s*CONTRAST|WITH\s+CONTRAST|CONTRAST\s+ENHANCED|IV\s+CONTRAST)"),
    ("plain", r"\b(?:NECT|NCCT|PLAIN|NON\s*-?\s*CONTRAST|WITHOUT\s+CONTRAST|UNENHANCED)"),
]

CONTRAST_PREFIX = {("CT", "contrast"): "CECT", ("CT", "plain"): "NECT"}

# --- body part --------------------------------------------------------------
#
# Canonical name -> the ways it is said. Spelling variants in the patterns are
# not sloppiness: "CEVICAL" and "DORSO LUMBAR" are how they appear in the
# department's own filed reports, and a miner that refuses to read the corpus
# as written would file those reports under nothing.

BODY_PART_PATTERNS: list[tuple[str, str]] = [
    ("Lumbosacral Spine", r"\b(?:LUMBO\s*-?\s*SACRAL|LUMBOSACRAL|LS\s+SPINE|L\s*-?\s*S\s+SPINE)"),
    ("Dorsolumbar Spine", r"\b(?:DORSO\s*-?\s*LUMBAR|DORSOLUMBAR|THORACO\s*-?\s*LUMBAR)"),
    ("Cervical Spine", r"\b(?:CERVICAL|CEVICAL)\s+SPINE"),
    ("Dorsal Spine", r"\b(?:DORSAL|THORACIC)\s+SPINE"),
    ("Lumbar Spine", r"\bLUMBAR\s+SPINE"),
    # Named levels, for a dictation that gives them without naming the region:
    # "disc bulge at L4-L5" is a lumbosacral study, and matching it on the word
    # "spine" alone sent it to whichever spine template scored highest, which
    # was the cervical one. These sit *after* the word patterns on purpose --
    # a dictation that says "lumbosacral spine" and later mentions T3 is still
    # a lumbosacral study.
    ("Lumbosacral Spine", r"\bL\s*-?\s*[1-5]\s*[-/]\s*[LS]?\s*[1-5]\b|\bL\s*-?\s*[1-5]\b"),
    ("Cervical Spine", r"\bC\s*-?\s*[1-7]\s*[-/]\s*C?\s*[1-7]\b|\bC\s*-?\s*[2-7]\b"),
    ("Dorsal Spine", r"\b[TD]\s*-?\s*(?:1[0-2]|[1-9])\s*[-/]\s*[TD]?\s*(?:1[0-2]|[1-9])\b"
                     r"|\b[TD]\s*-?\s*(?:1[0-2]|[1-9])\s+VERTEBRA"),
    ("Whole Spine", r"\bWHOLE\s+SPINE"),
    ("Spine", r"\bSPINE\b"),
    ("Brain", r"\b(?:BRAIN|CEREBR|SKULL|INTRACRANIAL|POSTERIOR\s+FOSSA)"),
    ("Orbit", r"\bORBIT"),
    ("PNS", r"\b(?:PNS|PARANASAL|SINUS(?:ES)?\b)"),
    ("Temporal Bone", r"\b(?:TEMPORAL\s+BONE|MASTOID|INTERNAL\s+AUDITORY)"),
    ("Nasopharynx", r"\b(?:NASOPHAR|POST\s+NASAL\s+SPACE|ADENOID)"),
    ("Nasal Bones", r"\bNASAL\s+BONE"),
    ("TM Joint", r"\b(?:T\.?\s*M\.?\s*JOINT|TEMPORO\s*-?\s*MANDIBULAR)"),
    ("Mandible", r"\bMANDIBLE\b"),
    ("Neck", r"\b(?:NECK|THYROID|PAROTID|SUBMANDIBULAR)"),
    ("Sternoclavicular Joint", r"\bSTERNO\s*-?\s*CLAVICULAR"),
    ("Sternum", r"\bSTERNUM\b"),
    ("Clavicle", r"\bCLAVICLE\b"),
    ("Ribs", r"\bRIBS?\b"),
    ("Chest", r"\b(?:THORAX|CHEST|LUNG|PULMONARY|PLEURA|MEDIASTIN)"),
    ("Breast", r"\b(?:BREAST|MAMMOGRA)"),
    # Contrast studies of a hollow organ. Each is named after the study rather
    # than the anatomy because that is what the department calls it and what
    # the doctor will say -- "barium swallow", not "oesophagus".
    ("Oesophagus", r"\b(?:BARIUM\s+SWALLOW|OESOPHAG|ESOPHAG)"),
    ("Small Bowel", r"\b(?:BMFT|BARIUM\s+MEAL\s+FOLLOW|SMALL\s+BOWEL)"),
    ("Colon", r"\b(?:BA(?:RIUM)?\s+ENEMA|COLOGRAM|COLON\b|RECTO\s*-?\s*SIGMOID)"),
    ("Uterus", r"\b(?:HSG\b|HYSTEROSALPINGO)"),
    ("Urethra", r"\b(?:MCU\b|ASU\b|URETHROGRAM|CYSTO\s*-?\s*URETHRO)"),
    # Ahead of Abdomen and Pelvis, because first match wins and a pregnancy
    # scan is an obstetric study whichever of those regions its words also
    # touch -- "obstetric scan, uterus normal" is not a pelvic study.
    ("Obstetric", r"\b(?:OBSTETRIC|OBS\b|GESTATION|FETAL|FOETAL|LIVE\s+INTRAUTERINE"
                  r"|PREGNAN|ANTENATAL|TRIMESTER|LIQUOR|PLACENT|LMP\b|EDD\b)"),
    ("Abdomen and Pelvis", r"\bABDOMEN\s+AND\s+PELVIS|\bABDO\s*-?\s*PELVI"),
    ("KUB", r"\b(?:KUB\b|UROGRAPH|URINARY\s+TRACT)"),
    ("Abdomen", r"\b(?:ABDOMEN|ABDO\b|LIVER|HEPAT|PANCREA|SPLEEN|GALL\s*BLADDER)"),
    ("Pelvis", r"\b(?:PELVIS|PELVIC|UTERUS|OVAR|PROSTATE)"),
    ("Knee", r"\bKNEE\b"),
    ("Shoulder", r"\bSHOULDER\b"),
    ("Hip", r"\bHIP\s*(?:JOINT|S)?\b"),
    ("Ankle", r"\bANKLE\b"),
    ("Wrist", r"\bWRIST\b"),
    ("Elbow", r"\bELBOW\b"),
    ("Foot", r"\bFOOT\b|\bFEET\b"),
    ("Hand", r"\bHAND\b"),
    ("Scrotum", r"\b(?:SCROTUM|SCROTAL|TESTI)"),
    ("Lower Limb", r"\bLOWER\s+(?:LIMB|EXTREMIT)"),
    ("Upper Limb", r"\bUPPER\s+(?:LIMB|EXTREMIT)"),
    ("Coccyx", r"\b(?:COCCYX|COCCYGEAL)"),
    ("Sacrum", r"\b(?:SACRUM|SACRO\s*-?\s*ILIAC|SACRAL)\b"),
    ("Long Bones", r"\b(?:LONG\s+BONES|FEMUR|TIBIA|FIBULA|HUMERUS|RADIUS\s+AND\s+ULNA)"),
]

# --- examination prefix -----------------------------------------------------

EXAM_PREFIX_PATTERNS: list[tuple[str, str]] = [
    ("HRCT", r"\bHRCT\b"),
    ("CECT", r"\bCECT\b"),
    ("NECT", r"\b(?:NECT|NCCT)\b"),
    ("MRI", r"\bMRI\b"),
    ("USG", r"\b(?:USG|ULTRASOUND|SONOGRAPH)"),
]


def _first_match(text: str, table: list[tuple[str, str]]) -> tuple[str | None, str | None]:
    """Return (label, the pattern that matched), or (None, None).

    The matched pattern is handed back so a caller can report *why* something
    was classified. A detector that says "CT" is a claim; one that says "CT,
    matched HRCT" is a claim the doctor can check, and every stage of this
    pipeline is required to be checkable.
    """
    for label, pattern in table:
        m = re.search(pattern, text, re.I)
        if m:
            return label, m.group(0).strip()
    return None, None


def detect_modality(text: str) -> tuple[str | None, str | None]:
    return _first_match(text, MODALITY_PATTERNS)


def detect_contrast(text: str) -> tuple[str | None, str | None]:
    return _first_match(text, CONTRAST_PATTERNS)


def detect_body_part(text: str) -> tuple[str | None, str | None]:
    return _first_match(text, BODY_PART_PATTERNS)


def detect_exam_prefix(text: str) -> tuple[str | None, str | None]:
    return _first_match(text, EXAM_PREFIX_PATTERNS)


def examination_name(modality: str | None, body_part: str | None, prefix: str | None) -> str:
    """The department's own name for the study, e.g. "CECT Thorax".

    Built from the parts rather than looked up, so a combination nobody has
    filed a report under still gets a name to show the doctor. An examination
    that cannot be named cannot be confirmed, and confirmation is the fallback
    the whole design leans on when confidence is low.
    """
    body = body_part or "Study"
    if prefix:
        return f"{prefix} {body}"
    if modality:
        return f"{MODALITY_NAMES.get(modality, modality)} {body}"
    return body


def template_id(modality: str | None, body_part: str | None) -> str:
    """Stable, filesystem-safe identifier: CT_CHEST, MR_LUMBOSACRAL_SPINE.

    Contrast is deliberately absent. CECT and NECT thorax differ in their
    technique paragraph, not their section structure, and splitting the
    templates on it would halve the exemplars behind each one for no gain.
    """
    parts = [modality or "UNKNOWN", (body_part or "UNKNOWN").upper()]
    return re.sub(r"[^A-Z0-9]+", "_", "_".join(parts).upper()).strip("_")
