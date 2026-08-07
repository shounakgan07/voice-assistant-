"""Loads the medical vocabulary and builds the indexes the corrector needs.

Three products come out of here:

  1. A phonetic index (consonant skeleton -> canonical terms) used to find
     candidate corrections for a misheard word.
  2. An alias map for rewrites that phonetics cannot derive, chiefly
     Devanagari drug names.
  3. Whisper priming strings: `initial_prompt` (capped at 224 tokens by the
     model, so only the highest-value terms fit) and `hotwords` (uncapped on
     faster-whisper >= 1.0.1).

Rewritable vs recognition-only is the load-bearing distinction. Drug names are
rewritable: turning "पैंटोप्राजोल" into "Pantoprazole" is unambiguously right,
because a prescription is written in Latin script. Symptom words are
recognition-only: they prime the model but are never substituted, because
rewriting a doctor's Hindi description inside the transcript would change the
record of what was said.
"""

import json
import logging
from dataclasses import dataclass, field
from pathlib import Path

import config
from .phonetics import normalize_for_match, phonetic_key

log = logging.getLogger(__name__)

DATA_DIR = config.VOCAB_DATA_DIR


def _read_lines(path: Path) -> list[str]:
    if not path.exists():
        log.warning("vocabulary file missing: %s", path)
        return []
    out = []
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if line and not line.startswith("#"):
            out.append(line)
    return out


@dataclass
class Vocabulary:
    # Terms the corrector may substitute into the transcript.
    drugs: list[str] = field(default_factory=list)
    # variant (normalised) -> canonical
    aliases: dict[str, str] = field(default_factory=dict)
    # Terms that prime recognition but are never substituted.
    recognition_only: list[str] = field(default_factory=list)
    # Flattened shorthand: "tds" -> {"canonical": "TDS", "expansion": ...}
    abbreviations: dict[str, dict] = field(default_factory=dict)

    # phonetic key -> canonical terms sharing it
    phonetic_index: dict[str, list[str]] = field(default_factory=dict)
    # normalised exact form -> canonical
    exact_index: dict[str, str] = field(default_factory=dict)

    def build_indexes(self) -> None:
        self.phonetic_index = {}
        self.exact_index = {}

        for term in self.drugs:
            norm = normalize_for_match(term)
            if norm:
                self.exact_index.setdefault(norm, term)
            # Index the whole term, and each word of a multi-word term, so
            # "Ferrous sulphate" is reachable from a spoken "ferrous" alone.
            for piece in {term, *term.split()}:
                key = phonetic_key(piece)
                if len(key) < 3:
                    continue
                bucket = self.phonetic_index.setdefault(key, [])
                if term not in bucket:
                    bucket.append(term)

        for variant, canonical in self.aliases.items():
            self.exact_index.setdefault(variant, canonical)
            key = phonetic_key(variant)
            if len(key) >= 3:
                bucket = self.phonetic_index.setdefault(key, [])
                if canonical not in bucket:
                    bucket.append(canonical)

    def candidates_for(self, token: str) -> list[str]:
        """Canonical terms whose phonetic skeleton matches this token."""
        return self.phonetic_index.get(phonetic_key(token), [])

    def lookup_exact(self, token: str) -> str | None:
        return self.exact_index.get(normalize_for_match(token))

    def initial_prompt(self, language: str = "en") -> str:
        """A priming sentence for Whisper's decoder.

        Whisper truncates initial_prompt to 224 tokens, so this is the
        highest-value slice rather than the whole dictionary: shorthand that is
        otherwise transcribed as ordinary words ("TDS" -> "tedious"), plus the
        most frequently prescribed drugs.
        """
        terms = self.drugs[: config.MAX_PROMPT_TERMS]
        shorthand = "OD, BD, TDS, QID, HS, SOS, PRN, STAT, PO, IV, IM, SC, mg, mcg, mL, Tab, Cap, Inj, Syp"
        lead = "Medical dictation. Prescription and clinical note."
        return f"{lead} Abbreviations: {shorthand}. Drugs: {', '.join(terms)}."

    def hotwords(self) -> str:
        """Uncapped priming list for faster-whisper >= 1.0.1.

        Recognition-only terms are included here — priming the model to hear a
        word is exactly what this is for, and carries no rewrite risk.
        """
        return ", ".join(self.drugs + self.recognition_only)

    def stats(self) -> dict:
        return {
            "drugs": len(self.drugs),
            "aliases": len(self.aliases),
            "recognition_only": len(self.recognition_only),
            "abbreviations": len(self.abbreviations),
            "phonetic_keys": len(self.phonetic_index),
        }


def _load_abbreviations(path: Path) -> dict[str, dict]:
    if not path.exists():
        log.warning("abbreviations file missing: %s", path)
        return {}
    raw = json.loads(path.read_text(encoding="utf-8"))
    flat: dict[str, dict] = {}
    for category, entries in raw.items():
        if category.startswith("_") or not isinstance(entries, dict):
            continue
        for key, meta in entries.items():
            if isinstance(meta, dict):
                flat[key.lower()] = {**meta, "category": category}
    return flat


def load_vocabulary() -> Vocabulary:
    vocab = Vocabulary()

    vocab.drugs = _read_lines(DATA_DIR / "drugs.txt")
    vocab.recognition_only = _read_lines(DATA_DIR / "clinical_terms.txt")
    vocab.abbreviations = _load_abbreviations(DATA_DIR / "abbreviations.json")

    for line in _read_lines(DATA_DIR / "drug_aliases.tsv"):
        if "\t" not in line:
            log.warning("skipping malformed alias line (expected a tab): %r", line)
            continue
        variant, canonical = line.split("\t", 1)
        variant, canonical = variant.strip(), canonical.strip()
        if variant and canonical:
            vocab.aliases[normalize_for_match(variant)] = canonical

    vocab.build_indexes()
    log.info("vocabulary loaded: %s", vocab.stats())
    return vocab


_vocabulary: Vocabulary | None = None


def get_vocabulary() -> Vocabulary:
    """Process-wide singleton; built once on first use."""
    global _vocabulary
    if _vocabulary is None:
        _vocabulary = load_vocabulary()
    return _vocabulary
