"""Lays a plain dictation out as text a person would have typed.

Whisper returns one unbroken run of prose. A doctor dictating three medicines
gets three medicines in a single paragraph, and has to break them up by hand --
which is the typing this tool exists to remove.

The rule throughout is that **layout may move text, never change it**. Every
word the doctor said survives, in the order they said it, spelled as the
corrector left it. What this module adds is line breaks, bullet markers and a
capital letter at the start of a sentence. What it removes is only the spoken
instructions that asked for those breaks -- "next line", "bullet point" -- which
are directions to the tool rather than something said about the patient, and
would read as nonsense if typed out.

That constraint is what makes it safe to run on clinical text without a review
step. A layout pass that could rewrite a dose would need the same guards the
report path has; one that can only insert newlines does not.

Three things produce a list, in this order:

  1. The doctor asked for one     "next point", "bullet point", "new line"
  2. They enumerated it           "firstly ... secondly ... finally"
  3. They dictated a prescription two or more medicines, split on the
                                  dosage form that starts each one

Nothing else becomes a list. Prose stays prose, because a paragraph broken into
bullets it did not ask for is harder to read, not easier.
"""

from __future__ import annotations

import logging
import re

log = logging.getLogger("desktop.layout")

BULLET = "• "

# Spoken directions to this tool. Removed once acted on -- "next line" typed
# into a prescription is a transcription fault, not a finding.
_NEW_PARAGRAPH = re.compile(
    r"\s*[.,]?\s*\b(?:new|next)\s+para(?:graph)?\b\s*[.,:]?\s*", re.I)
_NEW_LINE = re.compile(
    r"\s*[.,]?\s*\b(?:new|next)\s+line\b\s*[.,:]?\s*", re.I)
_BULLET_CUE = re.compile(
    r"\s*[.,]?\s*\b(?:bullet(?:\s+point)?|next\s+point|next\s+item|point\s+number)\b\s*[.,:]?\s*",
    re.I)

# Spoken enumeration, in two strengths.
#
# The adverb forms are unambiguous -- nobody says "secondly" about a dose -- so
# they are matched anywhere in the sentence. That matters because Whisper
# routinely returns an enumeration with no punctuation at all: "firstly the
# patient has fever secondly there is a cough finally advised rest".
_ORDINAL_STRONG = re.compile(
    r"\b(firstly|secondly|thirdly|fourthly|fifthly|lastly|finally)\b\s*[,:]?\s+", re.I)

# The bare forms are ordinary adjectives -- "second dose", "next visit" -- so
# they count only at the start of a clause, and only with punctuation after.
_ORDINAL_WEAK = re.compile(
    r"(?:^|(?<=[.;])\s*)\s*\b(first|second|third|fourth|fifth|next|then)\b\s*[,:]\s+", re.I)

# The forms an Indian prescription line starts with. A new one of these is a
# new medicine, which is what makes a prescription splittable without guessing.
_FORM = re.compile(
    r"\b(?:tab(?:let)?|cap(?:sule)?|syp|syrup|inj(?:ection)?|oint(?:ment)?|"
    r"cream|drops?|susp(?:ension)?|sachet|lotion|gel|spray|inhaler|neb)\b\.?",
    re.I)

_SENTENCE_END = re.compile(r"(?<=[.!?])\s+")


def _strip_leading_punctuation(text: str) -> str:
    return re.sub(r"^[\s.,;:•-]+", "", text).strip()


def _tidy(text: str) -> str:
    """Whitespace and sentence capitals, with the words left alone."""
    text = re.sub(r"[ \t]{2,}", " ", text)
    text = re.sub(r"\s+([.,;:!?])", r"\1", text)
    text = re.sub(r"\n{3,}", "\n\n", text)

    # A capital after a full stop, and at the start. Only the first letter is
    # touched, so a drug name that is already cased keeps its casing.
    def upper_first(match):
        return match.group(1) + match.group(2).upper()

    text = re.sub(r"(^|[.!?]\s+|\n)([a-z])", upper_first, text)
    return text.strip()


def _explicit_items(text: str) -> tuple[str, list[str]] | None:
    """Items the doctor asked for out loud, or None if they did not.

    Whatever was said before the first cue is the lead-in -- "advice as
    follows" introduces the list rather than being the first thing in it.
    """
    if not (_BULLET_CUE.search(text) or _NEW_LINE.search(text)):
        return None
    marked = _BULLET_CUE.sub("\n", text)
    marked = _NEW_LINE.sub("\n", marked)
    parts = [_strip_leading_punctuation(p) for p in marked.split("\n")]
    parts = [p for p in parts if p]
    if len(parts) < 2:
        return None
    return parts[0], parts[1:]


def _enumerated_items(text: str) -> tuple[str, list[str]] | None:
    """Items the doctor numbered aloud: "firstly ... secondly ... finally"."""
    markers = sorted(
        list(_ORDINAL_STRONG.finditer(text)) + list(_ORDINAL_WEAK.finditer(text)),
        key=lambda m: m.start(),
    )
    # At least one unambiguous adverb, so ordinary narrative connectives
    # ("then he was given...") do not turn a paragraph into a list.
    if len(markers) < 2 or not _ORDINAL_STRONG.search(text):
        return None

    lead = _strip_leading_punctuation(text[:markers[0].start()])
    items, last = [], None
    for match in markers:
        if last is not None:
            items.append(text[last:match.start()])
        last = match.end()
    if last is not None:
        items.append(text[last:])

    items = [_strip_leading_punctuation(i) for i in items]
    items = [i for i in items if i]
    if len(items) < 2:
        return None
    return lead, items


def _prescription_items(text: str) -> tuple[str, list[str]] | None:
    """One line per medicine, split where the next dosage form begins.

    Two or more, because a single medicine is a sentence and bulleting it puts
    a marker in front of nothing. Anything said before the first form is the
    lead-in -- "patient advised the following" is not a medicine.
    """
    starts = [m.start() for m in _FORM.finditer(text)]
    if len(starts) < 2:
        return None

    lead = _strip_leading_punctuation(text[:starts[0]])
    items = []
    for index, begin in enumerate(starts):
        stop = starts[index + 1] if index + 1 < len(starts) else len(text)
        item = _strip_leading_punctuation(text[begin:stop])
        item = re.sub(r"[\s.,;]+$", "", item)
        if item:
            items.append(item)
    if len(items) < 2:
        return None
    return lead, items


def format_dictation(text: str) -> str:
    """Lay out a dictation. Returns the same words, arranged."""
    if not text or not text.strip():
        return text

    original_words = re.findall(r"[\wऀ-ॿ]+", text.lower())

    # Paragraphs first: they survive whatever list handling follows, because a
    # doctor asking for a new paragraph is asking for a structural break rather
    # than an item.
    paragraphs = [p for p in _NEW_PARAGRAPH.split(text) if p and p.strip()]

    out: list[str] = []
    for paragraph in paragraphs:
        found = _explicit_items(paragraph)
        numbered = False

        if found is None:
            found = _enumerated_items(paragraph)
            numbered = found is not None

        if found is None:
            found = _prescription_items(paragraph)

        if found is None:
            out.append(_tidy(paragraph))
            continue

        lead, items = found
        lines = []
        if lead:
            # The lead-in is a sentence, not an item, so it carries no marker.
            lines.append(_tidy(lead))
        for index, item in enumerate(items, start=1):
            body = _tidy(item)
            if not body:
                continue
            lines.append(f"{index}. {body}" if numbered else f"{BULLET}{body}")
        out.append("\n".join(lines))

    result = "\n\n".join(p for p in out if p.strip())

    # The guarantee, checked rather than asserted: layout moved the text, it
    # did not change it. Anything else and the original is returned untouched,
    # because a formatting pass is never worth a lost word.
    kept = re.findall(r"[\wऀ-ॿ]+", result.lower())
    removed = _spoken_instructions(original_words, kept)
    if removed:
        log.error("layout dropped %s; keeping the dictation unformatted",
                  ", ".join(sorted(removed)[:6]))
        return _tidy(text)

    return result


# The only words layout is allowed to remove: the spoken directions it acted on.
_INSTRUCTION_WORDS = {
    "new", "next", "line", "paragraph", "para", "bullet", "point", "item",
    "number", "firstly", "secondly", "thirdly", "fourthly", "fifthly",
    "first", "second", "third", "fourth", "fifth", "lastly", "finally", "then",
}


def _spoken_instructions(before: list[str], after: list[str]) -> set[str]:
    """Words that vanished and were not instructions -- i.e. real losses."""
    from collections import Counter

    lost = Counter(before) - Counter(after)
    return {word for word in lost if word not in _INSTRUCTION_WORDS}
