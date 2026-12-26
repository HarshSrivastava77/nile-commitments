"""Find promises and corrections in a note. A pure function: text in, spans out.

The rules are strict on purpose. A sentence is accepted only if the whole of it fits a known
shape, so missing a promise is possible but inventing one is very unlikely. Only character
positions are returned: values are always cut from the note itself.
"""

import re
from dataclasses import dataclass, field

from app.extraction.dates import DATE_PATTERN, MONTH_NUMBERS


@dataclass(frozen=True)
class Span:
    """Positions in the note: start included, end excluded, counted in code points."""

    start: int
    end: int


@dataclass(frozen=True)
class Sentence:
    """One sentence of a note and what the rules made of it."""

    kind: str  # "commitment", "correction" or "not_commitment"
    span: Span
    fields: dict[str, Span] = field(default_factory=dict)
    reason: str = ""  # why it is not a commitment


# The lookbehind makes a long run of "!!!" scanned once, not once from every position in it.
_SENTENCE_END = re.compile(r"""(?<![.!?])[.!?]+["'”’)\]]*(?=\s|$)|[\r\n]+|$""")

# Checked in this order, before any promise shape is tried.
_NOT_A_PROMISE = [
    ("question", re.compile(r"""\?["'”’)\]]*$""")),
    (
        "conditional",
        re.compile(
            r"\b(?:if|unless|when|once|after|provided|assuming|as soon as|as long as|in case)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "negated",
        re.compile(
            r"\b(?:not|never|no longer|nobody|no one|cancell?ed|declined|refused)\b|n['’]t\b",
            re.IGNORECASE,
        ),
    ),
    (
        "hedged",
        re.compile(
            r"(?i:\b(?:might|maybe|perhaps|possibly|probably|could|should|would|hope|hoping|try"
            r"|think|consider|hopefully|tentatively|not sure|plan to|planning to)\b)"
            # "may" is a hedge, but "3 May" and "3 may" are dates.
            r"|(?<!\d )(?<!\d(?:st|nd|rd|th) )\bmay\b|\bMay be\b"
        ),
    ),
]

_NAME_WORD = r"[A-ZÀ-ÖØ-Þ][\w'’-]*"
_NAME = rf"{_NAME_WORD}(?: {_NAME_WORD})?"
_PERSON = rf"(?:me|{_NAME})"
# Capitalised words that are not a person we can name.
NOT_NAMES = frozenset(
    """We They He She It You This That These Those There Everyone Everybody Someone Somebody
    Who What Let The Also And But So Then Today Yesterday Tomorrow Monday Tuesday Wednesday
    Thursday Friday Saturday Sunday""".split()
)

_VERB = r"(?:send|share|give|deliver|email|show)"
# Words that may come before "I". They are not part of the name.
_OPENER = r"(?:Yesterday|Today|Also|And|But|So|Then)"
_PROMISE = (
    rf"(?:{_OPENER},? (?=I\b))?(?P<promisor>{_NAME})"
    rf"(?:(?:['’]ll| will) {_VERB}|(?: have|['’]ve)? promised(?: to {_VERB})?) "
)
_DETERMINER = r"(?:the|a|an|my|our|his|her|their) "
_ITEM = r"(?P<item>\w[\w'’&-]*(?: [\w'’&-]+){0,7}?)"
_WEEKDAY = r"(?:Mon|Tues|Wednes|Thurs|Fri|Satur|Sun)day"
# A time we recognise but will not turn into a date. It keeps such words out of the item.
_MONTH_NAME = "|".join(MONTH_NUMBERS)
_VAGUE_TIME = (
    r"(?:(?:by|before) [\w /:.,-]+"
    rf"|on (?:\d|{_WEEKDAY})[\w /:.,-]*"
    r"|in (?:a|an|one|two|three|\d+) \w+"
    rf"|in (?:{_MONTH_NAME}|the (?:morning|afternoon|evening))"
    rf"|for (?:{_WEEKDAY}|{_MONTH_NAME}|{DATE_PATTERN})"
    r"|(?:for |in )?(?:next|this|last) \w+"
    rf"|{DATE_PATTERN}"
    r"|tomorrow|tonight|today|yesterday|soon|later|earlier|again|asap|ASAP|EOD|eod"
    rf"|{_WEEKDAY})"
)
_WHEN = rf"(?: (?:by|before) (?P<due_date>{DATE_PATTERN})| {_VAGUE_TIME})?"

_COMMITMENT_SHAPES = [
    # "I promised Priya the roadmap by 24 December"
    re.compile(rf"{_PROMISE}(?P<recipient>{_PERSON}) {_DETERMINER}{_ITEM}{_WHEN}"),
    # "I will send the contract to Zoë by 2026-12-30"
    re.compile(rf"{_PROMISE}(?:{_DETERMINER})?{_ITEM} to (?P<recipient>{_PERSON}){_WHEN}"),
]
# Words that show the "item" swallowed a second clause.
_SECOND_CLAUSE = re.compile(
    r"\b(?:but|because|so|then|which|who|will|promised|is|are|was|were|has|have|had)\b|\band [A-Z]"
)

_CORRECTION_PREFIX = r"(?:Correction|Update) ?[:,-] ?"
_CORRECTION_SHAPES = [
    re.compile(
        rf"{_CORRECTION_PREFIX}[^:]*?\b(?:due|due date is|due date is now|moved to)"
        rf"(?: on| by)? (?P<due_date>{DATE_PATTERN})"
    ),
    re.compile(rf"{_CORRECTION_PREFIX}[^:]*?\brecipient is now (?P<recipient>{_PERSON})"),
    re.compile(rf"{_CORRECTION_PREFIX}[^:]*?\bpromisor is now (?P<promisor>I|{_NAME})"),
    re.compile(rf"{_CORRECTION_PREFIX}[^:]*?\bitem is now (?:{_DETERMINER})?{_ITEM}"),
]


def split_sentences(text: str) -> list[Span]:
    """Sentence positions, without the surrounding whitespace."""
    spans, start = [], 0
    for end_mark in _SENTENCE_END.finditer(text):
        piece = text[start : end_mark.end()]
        left = start + len(piece) - len(piece.lstrip())
        right = start + len(piece.rstrip())
        if left < right:
            spans.append(Span(left, right))
        start = end_mark.end()
    return spans


def find_sentences(text: str) -> list[Sentence]:
    """Classify every sentence of a note."""
    return [_classify(text, span) for span in split_sentences(text)]


def _classify(text: str, span: Span) -> Sentence:
    sentence = text[span.start : span.end]
    for reason, pattern in _NOT_A_PROMISE:
        if pattern.search(sentence):
            return Sentence("not_commitment", span, reason=reason)
    # Leave out leading bullets or emoji and the closing punctuation.
    lead = re.match(r"\W*", sentence).end()
    body = sentence[lead:].rstrip(".!\"'”’)] ")
    offset = span.start + lead
    for kind, shapes in (("correction", _CORRECTION_SHAPES), ("commitment", _COMMITMENT_SHAPES)):
        for shape in shapes:
            match = shape.fullmatch(body)
            if match and _is_believable(match):
                fields = {
                    name: Span(offset + match.start(name), offset + match.end(name))
                    for name, value in match.groupdict().items()
                    if value is not None
                }
                return Sentence(kind, span, fields)
    return Sentence("not_commitment", span, reason="no_clear_promise")


def _is_believable(match: re.Match) -> bool:
    """Reject pronouns posing as names and items that run on into another clause."""
    groups = match.groupdict()
    for role in ("promisor", "recipient"):
        words = (groups.get(role) or "").split()
        if len(words) > 1 and "I" in words:
            return False
        if any(word in NOT_NAMES or word.endswith(("'s", "’s")) for word in words):
            return False
    return not _SECOND_CLAUSE.search(groups.get("item") or "")
