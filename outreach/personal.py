"""Phone numbers, emails and home addresses inside a text. Code takes them out before an AI sees
the user's words, and refuses them in a pitch (the signature is the only place for a phone)."""

import re

EMAIL = re.compile(
    r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+|"
    r"[\w.+-]+\s*(?:\(at\)|\[at\]|\bat\b)\s*[\w-]+\s*(?:\(dot\)|\[dot\]|\bdot\b)\s*[a-z]{2,}", re.I)
_LONG = re.compile(r"(?:\+|\(\+?)?\d[\d\s().\-\u2010-\u2015]{8,}\d")
# Fewer than 10 digits (Singapore, Iceland, a landline): only with a + or a label before it.
_SHORT = re.compile(r"\+\d[\d\s().\-\u2010-\u2015]{6,}\d|"
                    r"(?i:\b(?:phone|mobile|mob|tel|telephone|cell|call|whatsapp|ph)\b(?: me)?"
                    r"(?: (?:no|number|on|at))?\.?\s*[:\-]?\s*)(\(?\d[\d\s().\-\u2010-\u2015]{4,}\d)")
_YEARS = re.compile(r"(?:(?:19|20)\d\d|\W|\b\d\d\b)+")          # 2022 - 2023 (2024), 2024-01-15
_CHAT_LINK = re.compile(r"https?://(?:wa\.me|api\.whatsapp\.com|t\.me)/\S*", re.I)
# ponytail: address check is a word list; add words if one gets through.
_STREET = (r"(?:Road|Street|Nagar|Colony|Avenue|Lane|Cross|Grove|(?<!Google )Drive|Close|Court|"
           r"Crescent|Terrace|Gardens|Way|Place|Square|Rd|St|Ave|Blvd)")
# A postcode, a house number with its street, a flat number, a label.
ADDRESS = re.compile(
    r"\b\d{6}\b(?! [a-z])|"                                                # 600042
    r"(^|,)\s*\d{5} [^\W\d_a-z]|\b[A-Z]{2} \d{5}\b|"                      # 10115 Berlin, NY 10001
    r"\b[A-Z]{1,2}\d[A-Z\d]? \d[A-Z]{2}\b|"                               # NW1 6XE
    rf"\b(?!\d+(?:st|nd|rd|th) Place)\d[\w/-]*,? (?:[^\W\d_][\w.'-]* ){{0,3}}{_STREET}\b\.?\s*(?:[,;|\d-]|$)|"     # 14 Elm Grove
    r"(?i:\b(?:flat|door|apartment|apt)\b\.?\s*(?:no\b\.?)?\s*[#:]?\s*\d|"
    r"stra(?:ss|ß)e \d|\b(?:rue|calle)\b.*\d|\d.*\brue\b|"
    r"^\s*address\b(?! (?:the|a|an|this|these|all|how)\b))")
_SENTENCE = re.compile(r"((?<=[.!?;])(?<!\bno\.)(?<!\bNo\.)\s+|\n+)")


def phones(line: str) -> list[str]:
    out = [m.group(0) for m in _LONG.finditer(line)
           if sum(c.isdigit() for c in m.group(0)) >= 10 and not _YEARS.fullmatch(m.group(0))
           and not re.fullmatch(r"\d{1,3}\.\d+", m.group(0))]                  # 0.9123456789
    return out + [s for m in _SHORT.finditer(line) if not _YEARS.fullmatch(s := m.group(1) or m.group(0))
                  and not any(s in p for p in out)]


def found(text: str) -> str | None:
    """What kind of private detail is in this text, or None."""
    if EMAIL.search(text):
        return "an email address"
    if phones(text) or _CHAT_LINK.search(text):
        return "a phone number"
    if any(ADDRESS.search(s) for s in _SENTENCE.split(text)):
        return "a home address"
    return None


def take_out(line: str) -> str:
    """The line without emails and phone numbers."""
    if not (EMAIL.search(line) or _CHAT_LINK.search(line) or phones(line)):
        return line
    line = _CHAT_LINK.sub(" ", EMAIL.sub(" ", line))
    for p in phones(line):
        line = line.replace(p, " ")
    return line


def strip(v):
    """A copy of any profile value: no email or phone, and no sentence that holds an address.
    A web link stays as it is (its digits are an id). Text without such details is unchanged."""
    if isinstance(v, dict):
        return {k: strip(x) for k, x in v.items()}
    if isinstance(v, list):
        return [strip(x) for x in v]
    if isinstance(v, int) and not isinstance(v, bool) and phones(str(v)):
        return ""
    if not isinstance(v, str) or found(v) is None:
        return v
    if re.fullmatch(r"https://\S+", v.strip()) and not _CHAT_LINK.search(v) and not EMAIL.search(v):
        return v
    out = "".join(s for s in _SENTENCE.split(take_out(v)) if not ADDRESS.search(s))
    return re.sub(r"[ \t]{2,}", " ", out).strip()
