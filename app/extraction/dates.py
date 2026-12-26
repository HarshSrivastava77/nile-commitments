"""Turn a date quote from a note into an ISO date, or give up. It never guesses a date."""

import re
from datetime import date

MONTH_NUMBERS = {
    name: number
    for number, names in enumerate(
        [
            ("January", "Jan"), ("February", "Feb"), ("March", "Mar"), ("April", "Apr"),
            ("May",), ("June", "Jun"), ("July", "Jul"), ("August", "Aug"),
            ("September", "Sept", "Sep"), ("October", "Oct"), ("November", "Nov"),
            ("December", "Dec"),
        ],
        start=1,
    )
    for name in names
}  # fmt: skip

_MONTH = "|".join(sorted(MONTH_NUMBERS, key=len, reverse=True))
_DAY = r"\d{1,2}(?:st|nd|rd|th)?"
_YEAR = r"(?:,? \d{4})?"
ISO_DATE = r"\d{4}-\d{2}-\d{2}"
# Every way of writing a date that the rules accept. "12/01" is absent: it is ambiguous.
DATE_PATTERN = rf"(?:{ISO_DATE}|{_DAY} (?:of )?(?:{_MONTH})\b{_YEAR}|(?:{_MONTH}) {_DAY}\b{_YEAR})"
# A date without a year is moved to next year only if it would be this far in the past.
MAX_DAYS_IN_PAST = 183


def parse_due_date(quote: str, noted_on: date) -> tuple[str, bool] | None:
    """Return (ISO date, year_was_inferred), or None if the quote is not a real date."""
    try:
        if re.fullmatch(ISO_DATE, quote):
            return date.fromisoformat(quote).isoformat(), False
        if not re.fullmatch(DATE_PATTERN, quote):
            return None
        month = MONTH_NUMBERS[re.search(_MONTH, quote).group()]
        day = int(re.search(r"(?<!\d)\d{1,2}(?!\d)", quote).group())
        year = re.search(r"\d{4}", quote)
        if year:
            return date(int(year.group()), month, day).isoformat(), False
        guess = date(noted_on.year, month, day)
        if (noted_on - guess).days > MAX_DAYS_IN_PAST:
            guess = date(noted_on.year + 1, month, day)
        return guess.isoformat(), True
    except ValueError:  # for example 31 February
        return None
