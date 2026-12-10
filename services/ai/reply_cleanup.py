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


# A UUID inside a policy-document link (/leaves/policy-documents/nucleus-<uuid>/file) is part of
# the link, not an internal ID shown to the user: removing it broke "View/Download original policy".
_UUID = re.compile(
    r"(?<!/policy-documents/nucleus-)\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b",
    re.IGNORECASE,
)
_ID_HEADER = re.compile(r"\b(code|id|uuid)s?\b", re.IGNORECASE)
_TABLE_ROW = re.compile(r"^\s*\|.*\|\s*$")


def _cells(line: str) -> list[str]:
    return [cell.strip() for cell in line.strip().strip("|").split("|")]


def _drop_id_columns(lines: list[str]) -> list[str]:
    """In each Markdown table, remove columns whose header names a code or ID."""
    out: list[str] = []
    i = 0
    while i < len(lines):
        if _TABLE_ROW.match(lines[i]) and i + 1 < len(lines) and re.match(r"^\s*\|[\s:|-]+\|\s*$", lines[i + 1]):
            block = [lines[i]]
            j = i + 1
            while j < len(lines) and _TABLE_ROW.match(lines[j]):
                block.append(lines[j])
                j += 1
            header = _cells(block[0])
            drop = {k for k, name in enumerate(header) if _ID_HEADER.search(name)}
            if drop and len(drop) < len(header):
                for row in block:
                    cells = _cells(row)
                    out.append("| " + " | ".join(c for k, c in enumerate(cells) if k not in drop) + " |")
            else:
                out.extend(block)
            i = j
            continue
        out.append(lines[i])
        i += 1
    return out


def strip_internal_ids(text: str) -> str:
    """Users never see request codes or other internal IDs (QA: a reply showed a column of them)."""
    if not _UUID.search(text):
        return text
    lines = _drop_id_columns(text.split("\n"))
    kept = []
    for line in lines:
        if _UUID.search(line) and _ID_HEADER.search(_UUID.sub("", line)) and not _TABLE_ROW.match(line):
            continue  # e.g. "- **Leave Request Code:** 7592f9ab-…"
        kept.append(_UUID.sub("", line).rstrip())
    return "\n".join(kept)


_POLICY_PATH = r"/api/1\.0/leaves/policy-documents/[^\s\"'<>()\[\]]+"
_POLICY_LINK = re.compile(rf"\[[^\]\n]*\]\(\s*<?({_POLICY_PATH})>?\s*\)|<({_POLICY_PATH})>|({_POLICY_PATH})", re.IGNORECASE)
# What is left on a line that only carried a link: bullets, a label such as "View:", punctuation.
_LINK_LABEL_ONLY = re.compile(r"^[\s>*•|:\-]*(?:(?:view|open|download)\b[A-Za-z ]{0,30})?[\s:.\-]*$", re.IGNORECASE)
POLICY_CARD_SENTENCE = (
    "Here is the company HR policy document. You can view the original policy or download a copy."
)


def normalize_policy_links(text: str) -> str:
    """Write policy-document links as plain paths, each on its own line, after the prose.

    The chat turns those paths into the View and Download buttons of the policy card and
    hides them from the text. A Markdown link around a path ("[View policy](/api/...)") showed up
    as broken text, so it is reduced to the path; a line that held only a link and its label is
    dropped. A reply that is only links gets one plain sentence.
    """
    if not isinstance(text, str) or "/policy-documents/" not in text:
        return text
    paths: list[str] = []
    prose: list[str] = []
    for line in text.split("\n"):
        found = [next(g for g in m.groups() if g) for m in _POLICY_LINK.finditer(line)]
        if not found:
            prose.append(line)
            continue
        paths.extend(found)
        rest = re.sub(r"[ \t]{2,}", " ", _POLICY_LINK.sub("", line))
        if not _LINK_LABEL_ONLY.match(rest):
            prose.append(rest.rstrip())
    body = re.sub(r"\n{3,}", "\n\n", "\n".join(prose)).strip() or POLICY_CARD_SENTENCE
    return body + "\n\n" + "\n".join(dict.fromkeys(paths))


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
    text = strip_internal_ids(text) or text
    text = normalize_policy_links(text) or text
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
