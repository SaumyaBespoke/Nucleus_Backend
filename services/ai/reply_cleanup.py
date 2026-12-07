"""Final tidy-up of assistant replies (QA #14).

The answer-style prompt already forbids 'Next steps' lines and closing offers,
but the model still sometimes ends with "If you need anything else, feel free
to ask!". This removes such trailing offers deterministically.

Only the assistant's own offers of more help are removed. Real instructions
("press the Confirm button") and referrals ("contact HR") are kept, and a
reply is never emptied.
"""

from __future__ import annotations

import re

# A sentence that is purely the assistant offering further help.
_OFFER = re.compile(
    r"^\W*("
    r"(please\s+|just\s+)?(do\s+)?let me know\b"
    r"|feel free to\b"
    r"|(please\s+)?(don't|do not) hesitate\b"
    r"|is there anything else\b"
    r"|anything else (i can|you)\b"
    r"|(i'?m|i am) (here|happy) to help\b"
    r"|happy to help\b"
    r"|hope this helps\b"
    r"|next steps?\s*:"
    r"|for (any )?(more|further|additional) (details|questions|queries|information|clarification|assistance)\b"
    r"|if you (have|need) (any )?(further|more|other|additional) (questions|details|information|clarification|help|assistance)\b"
    r"|if (you|there)\b[^.!?]*\b(let me know|feel free|just ask|ask me|i can help|i can assist|i'?m here|happy to help|i'?d be happy|i would be happy)\b"
    r")",
    re.IGNORECASE,
)
# A sentence ends at . ! or ?, optionally followed by a closing quote or bracket.
_SENTENCE_END = re.compile(r"(?:(?<=[.!?])|(?<=[.!?][\"'”’)]))\s+")
_MAX_OFFER_LENGTH = 240


def _is_offer(sentence: str) -> bool:
    text = sentence.strip()
    return bool(text) and len(text) <= _MAX_OFFER_LENGTH and bool(_OFFER.match(text))


# The chat draws the real payslip buttons; a "[Download payslip](#)" the model writes is a dead link.
_FAKE_BUTTON = re.compile(r"\[\s*(download|view|open)\s+(the\s+)?payslip\s*\](\([^)]*\))?", re.IGNORECASE)


def strip_fake_buttons(text: str) -> str:
    """Remove button-like payslip links the model wrote into its text."""
    cleaned = _FAKE_BUTTON.sub("", text)
    cleaned = re.sub(r"[ \t]+\n", "\n", cleaned)
    return re.sub(r"\n{3,}", "\n\n", cleaned).strip()


def strip_closing_offer(text: str) -> str:
    """Remove trailing 'let me know / feel free to ask' sentences and paragraphs."""
    if not isinstance(text, str) or not text.strip():
        return text
    text = strip_fake_buttons(text) or text
    paragraphs = re.split(r"\n\s*\n", text.strip())
    for _ in range(3):
        if len(paragraphs) == 0:
            break
        last = paragraphs[-1]
        # A heading such as "### Next steps" with its bullets is dropped whole.
        if re.match(r"^\s*(#+\s*)?\**next steps?\**\s*:?\s*(\n|$)", last, re.IGNORECASE):
            if len(paragraphs) > 1:
                paragraphs.pop()
                continue
            break
        if "\n" in last.strip():
            # Lists and tables are content; only a plain closing line is trimmed.
            lines = last.rstrip().split("\n")
            if _is_offer(lines[-1]) and len(lines) > 1:
                paragraphs[-1] = "\n".join(lines[:-1]).rstrip()
            break
        sentences = _SENTENCE_END.split(last.strip())
        kept = list(sentences)
        while kept and _is_offer(kept[-1]):
            kept.pop()
        if len(kept) == len(sentences):
            break
        if kept:
            paragraphs[-1] = " ".join(kept)
            break
        if len(paragraphs) > 1:
            paragraphs.pop()
            continue
        break
    cleaned = "\n\n".join(paragraphs).strip()
    return cleaned or text.strip()
