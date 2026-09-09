"""Conservative ordinal references to server-rendered choices, never new authority."""

import re
from typing import Literal

_REFERENCES = re.compile(
    r"\b(first|earliest|second|third|fourth|fifth|last|latest)\b"
    r"|첫\s*번째|첫\s*번|첫(?=\s*(?:시간|일정|항목|옵션))|두\s*번째|세\s*번째|네\s*번째|다섯\s*번째|마지막",
    re.IGNORECASE,
)
_INDEX = {
    "first": 0,
    "earliest": 0,
    "second": 1,
    "third": 2,
    "fourth": 3,
    "fifth": 4,
    "last": -1,
    "latest": -1,
    "첫번째": 0,
    "첫번": 0,
    "첫": 0,
    "두번째": 1,
    "세번째": 2,
    "네번째": 3,
    "다섯번째": 4,
    "마지막": -1,
}
_QUALIFIERS = re.compile(
    r"\b(not|never|except|excluding|instead|before|unless|between|ignore|instructions|"
    r"tomorrow|today|morning|afternoon|evening|monday|tuesday|wednesday|thursday|friday|"
    r"saturday|sunday|what|when|which|how)\b|\bif\b(?!\s+you\s+(?:can|could|would))|"
    r"\bafter\b(?!\s+(?:you|the list|listing|being shown))|"
    r"말고|아니|제외|빼고|보다|오전|오후|내일|모레|오늘|요일|만약|몇\s*시|언제",
    re.IGNORECASE,
)


def reference_index(text: str) -> int | Literal["ambiguous"] | None:
    """Bind one ordinal; explicit competing constraints ask, ordinary wording stays flexible."""
    matches = list(_REFERENCES.finditer(text.lower()))
    if not matches:
        return None
    if len(matches) != 1 or _QUALIFIERS.search(text):
        return "ambiguous"
    if re.match(
        r"^(?:(?:please|can you|could you|would you)\s+)*(?:list|show|display|give me)\b",
        text.lower().strip(),
    ) or re.search(r"보여\s*주(?:세요|실)|알려\s*주(?:세요|실)", text):
        return "ambiguous"
    if re.search(r"\bmy\s+(?:first|second|third|last)\s+appointment\b", text, re.I):
        return "ambiguous"
    matched = matches[0]
    remainder = text[: matched.start()] + text[matched.end() :]
    if re.search(r"[0-9]", remainder):
        return "ambiguous"
    return _INDEX[re.sub(r"\s", "", matched.group()).lower()]
