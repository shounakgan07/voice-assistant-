"""Devanagari romanisation and a phonetic key tuned for drug names.

Both are implemented here rather than pulled from a package. The phonetic key
is deliberately tuned for pharmaceutical orthography (ph/f, -zole/-sole,
c-before-e), which a general-purpose Soundex or Metaphone handles poorly, and
keeping it local means the matching behaviour cannot shift under us when a
dependency changes its algorithm.

The key is a blocking strategy, not a decision: it narrows thousands of terms
down to a handful of candidates, and rapidfuzz then scores them. A collision
costs a few extra comparisons, never a wrong answer.
"""

import re
import unicodedata

# --------------------------------------------------------------------------
# Devanagari romanisation
#
# Devanagari is an abugida: a bare consonant carries an inherent 'a', a matra
# replaces that vowel, and virama (U+094D) suppresses it. Handling those three
# rules covers effectively all drug-name transcription.
# --------------------------------------------------------------------------

_INDEPENDENT_VOWELS = {
    "अ": "a", "आ": "aa", "इ": "i", "ई": "ii", "उ": "u", "ऊ": "uu",
    "ऋ": "ri", "ए": "e", "ऐ": "ai", "ओ": "o", "औ": "au",
    "ऍ": "e", "ऑ": "o", "ऎ": "e", "ऒ": "o",
}

_MATRAS = {
    "ा": "aa", "ि": "i", "ी": "ii", "ु": "u", "ू": "uu", "ृ": "ri",
    "े": "e", "ै": "ai", "ो": "o", "ौ": "au",
    "ॅ": "e", "ॉ": "o", "ॆ": "e", "ॊ": "o",
}

_CONSONANTS = {
    "क": "k", "ख": "kh", "ग": "g", "घ": "gh", "ङ": "ng",
    "च": "ch", "छ": "chh", "ज": "j", "झ": "jh", "ञ": "ny",
    "ट": "t", "ठ": "th", "ड": "d", "ढ": "dh", "ण": "n",
    "त": "t", "थ": "th", "द": "d", "ध": "dh", "न": "n",
    "प": "p", "फ": "ph", "ब": "b", "भ": "bh", "म": "m",
    "य": "y", "र": "r", "ल": "l", "व": "v", "ळ": "l",
    "श": "sh", "ष": "sh", "स": "s", "ह": "h",
    # Nukta forms, common in transliterated pharmaceutical names.
    "क़": "q", "ख़": "kh", "ग़": "gh", "ज़": "z", "ड़": "r", "ढ़": "rh", "फ़": "f",
}

_VIRAMA = "्"
_ANUSVARA = "ं"
_CHANDRABINDU = "ँ"
_VISARGA = "ः"
_NUKTA = "़"

_DEVANAGARI_DIGITS = {
    "०": "0", "१": "1", "२": "2", "३": "3", "४": "4",
    "५": "5", "६": "6", "७": "7", "८": "8", "९": "9",
}

_DEVANAGARI_RE = re.compile(r"[ऀ-ॿ]")


def has_devanagari(text: str) -> bool:
    return bool(_DEVANAGARI_RE.search(text))


def romanize(text: str) -> str:
    """Transliterate Devanagari to Latin. Non-Devanagari passes through."""
    if not has_devanagari(text):
        return text

    # Fold precomposed nukta characters so both encodings hit the same table.
    text = unicodedata.normalize("NFC", text)

    out = []
    i = 0
    n = len(text)

    while i < n:
        ch = text[i]

        # Consonant + optional nukta, then decide the trailing vowel.
        base = ch
        if i + 1 < n and text[i + 1] == _NUKTA:
            combined = unicodedata.normalize("NFC", ch + _NUKTA)
            if combined in _CONSONANTS:
                base = combined
            i += 1

        if base in _CONSONANTS:
            out.append(_CONSONANTS[base])
            nxt = text[i + 1] if i + 1 < n else ""
            if nxt == _VIRAMA:
                i += 2          # dead consonant: no vowel at all
                continue
            if nxt in _MATRAS:
                out.append(_MATRAS[nxt])
                i += 2
                continue
            out.append("a")      # inherent vowel
            i += 1
            continue

        if ch in _INDEPENDENT_VOWELS:
            out.append(_INDEPENDENT_VOWELS[ch])
        elif ch in _MATRAS:
            out.append(_MATRAS[ch])          # stray matra, best effort
        elif ch in (_ANUSVARA, _CHANDRABINDU):
            out.append("n")
        elif ch == _VISARGA:
            out.append("h")
        elif ch in _DEVANAGARI_DIGITS:
            out.append(_DEVANAGARI_DIGITS[ch])
        elif ch == _VIRAMA:
            pass
        else:
            out.append(ch)
        i += 1

    return "".join(out)


# --------------------------------------------------------------------------
# Phonetic key
# --------------------------------------------------------------------------

# Applied in order, before vowel stripping. Order matters: the two-letter rules
# must fire before the single-letter ones that would otherwise consume them.
_DIGRAPHS = [
    ("ph", "f"),
    ("gh", "g"),
    ("ck", "k"),
    ("ch", "k"),      # "cephalexin"/"chloramphenicol" behave as k in this domain
    ("sh", "s"),
    ("th", "t"),
    ("wh", "w"),
    ("qu", "k"),
    ("sch", "sk"),
    ("tion", "sn"),
    ("sion", "sn"),
    ("cy", "si"),
    ("ce", "se"),
    ("ci", "si"),
    ("ge", "je"),
    ("gi", "ji"),
    ("gy", "ji"),
]

# Silent or near-silent onsets.
_ONSETS = [("kn", "n"), ("gn", "n"), ("pn", "n"), ("ps", "s"), ("wr", "r"), ("mn", "n")]

_VOWELS = set("aeiou")


def phonetic_key(text: str) -> str:
    """Collapse a term to a consonant skeleton.

    Designed so that a plausible mishearing lands on the same key as the real
    drug name:

        Metformin      -> mtfrmn
        "met foreman"  -> mtfrmn      (exact)
        Amoxicillin    -> amksln
        "a moxie sillin" -> amksln    (exact)
        Pantoprazole   -> pntprsl
        "panto puzzle" -> pntpsl      (near; rapidfuzz closes the gap)
    """
    s = romanize(text).lower()
    s = re.sub(r"[^a-z0-9]", "", s)
    if not s:
        return ""

    for src, dst in _ONSETS:
        if s.startswith(src):
            s = dst + s[len(src):]
            break

    for src, dst in _DIGRAPHS:
        s = s.replace(src, dst)

    # Remaining single-letter equivalences. j folds to s because Devanagari ज
    # routinely stands in for /z/ in transliterated drug names — it is what
    # every -azole ends in (Pantoprazole, Metronidazole, Fluconazole).
    s = s.translate(str.maketrans({"c": "k", "q": "k", "z": "s", "j": "s", "y": "i"}))
    s = s.replace("x", "ks")

    # Collapse runs of the same letter ("cefotaxime" vs "ceffotaxime").
    s = re.sub(r"(.)\1+", r"\1", s)

    # Drop vowels, but record that the term *started* with one — that
    # distinguishes Amoxicillin from Moxifloxacin. The specific vowel is not
    # kept: transliteration is unreliable about which one it was (Atorvastatin
    # arrives from Devanagari as "etoravaastetina"), so all leading vowels
    # collapse to a single marker.
    head = "a" if s[0] in _VOWELS else ""
    body = "".join(c for c in s if c not in _VOWELS)
    key = head + body

    # Re-collapse across removed vowels ("aa" -> "a" after stripping).
    key = re.sub(r"(.)\1+", r"\1", key)
    return key


def normalize_for_match(text: str) -> str:
    """Lowercased, romanised, alphanumeric-only form used for exact lookups."""
    s = romanize(text).lower()
    return re.sub(r"[^a-z0-9]+", " ", s).strip()
