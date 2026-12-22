"""Deterministic natural-language date/time parsing for chat.

Gemini identifies intent, but timestamps must not rest on the model
alone: these expressions are unambiguous in text and resolve here, in
the user's timezone, with documented rules:

- "tomorrow at 2pm", "at 2 pm tomorrow", "2 pm tomorrow",
  "tomorrow 14:00" all resolve to tomorrow at 14:00.
- A weekday names its next occurrence, including today when it matches.
- A time without a date resolves against a supplied base date, or today.
- A past clock time rolls forward one day; the confirmation card always
  shows the resolved value, so a wrong guess is visible before anything
  executes.
- 12-hour times require an unambiguous meridiem; 24-hour times stand
  alone. "noon" is 12:00 and "midnight" is 00:00 at the start of the
  named date.
"""
import re
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

WEEKDAYS = {
    "monday": 0,
    "tuesday": 1,
    "wednesday": 2,
    "thursday": 3,
    "friday": 4,
    "saturday": 5,
    "sunday": 6,
}
_MONTHS = {
    "january": 1,
    "february": 2,
    "march": 3,
    "april": 4,
    "may": 5,
    "june": 6,
    "july": 7,
    "august": 8,
    "september": 9,
    "october": 10,
    "november": 11,
    "december": 12,
}
_TIME_12H = re.compile(
    r"\b(\d{1,2})(?::(\d{2}))?\s*([ap])\.?m\.?\b", re.I
)
_TIME_24H = re.compile(r"\b([01]?\d|2[0-3]):([0-5]\d)\b")
_NAMED_TIME = re.compile(r"\b(noon|midnight|midday)\b", re.I)
_DATE_RELATIVE = re.compile(r"\b(today|tonight|tomorrow)\b", re.I)
_DATE_WEEKDAY = re.compile(
    r"\b(monday|tuesday|wednesday|thursday|friday|saturday|sunday)\b", re.I
)
_DATE_NUMERIC = re.compile(r"\b(\d{1,2})[/-](\d{1,2})(?:[/-](\d{2,4}))?\b")
_DATE_ISO = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b")
_DATE_MONTH = re.compile(
    r"\b(january|february|march|april|may|june|july|august|september|october|"
    r"november|december)\s+(\d{1,2})(?:st|nd|rd|th)?(?:,?\s+(\d{4}))?\b",
    re.I,
)


@dataclass(frozen=True)
class ParsedDateTime:
    """A deterministically resolved timestamp.

    value is None when the text carries nothing usable. has_date is
    False for time-only expressions (anchored to base_date or today);
    has_time is False for date-only expressions (midnight marks
    date-only; callers must not treat it as a real time).
    """

    value: datetime | None
    has_date: bool
    has_time: bool


def _user_now(tz_name: str | None, now: datetime | None) -> datetime:
    tz = ZoneInfo(tz_name or "UTC")
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    return current.astimezone(tz)


def _find_time(text: str) -> time | None:
    match = _TIME_12H.search(text)
    if match:
        hour = int(match.group(1))
        minute = int(match.group(2) or 0)
        meridiem = match.group(3).lower()
        if hour < 1 or hour > 12 or minute > 59:
            return None
        hour = hour % 12 + (12 if meridiem == "p" else 0)
        return time(hour, minute)
    match = _TIME_24H.search(text)
    if match:
        return time(int(match.group(1)), int(match.group(2)))
    named = _NAMED_TIME.search(text)
    if named:
        word = named.group(1).lower()
        if word == "midnight":
            return time(0, 0)
        return time(12, 0)
    return None


def _find_date(text: str, today: date) -> date | None:
    match = _DATE_ISO.search(text)
    if match:
        try:
            return date(int(match.group(1)), int(match.group(2)), int(match.group(3)))
        except ValueError:
            return None
    match = _DATE_NUMERIC.search(text)
    if match:
        first, second, year = int(match.group(1)), int(match.group(2)), match.group(3)
        # Day-first (Nigerian convention); swap when only the US
        # reading is a valid month.
        day, month = first, second
        if month > 12 >= day:
            month, day = day, month
        full_year = today.year if year is None else int(year)
        if year is not None and full_year < 100:
            full_year += 2000
        try:
            resolved = date(full_year, month, day)
        except ValueError:
            return None
        if year is None and resolved < today:
            try:
                resolved = date(full_year + 1, month, day)
            except ValueError:
                return None
        return resolved
    match = _DATE_MONTH.search(text)
    if match:
        month = _MONTHS[match.group(1).lower()]
        day = int(match.group(2))
        full_year = int(match.group(3)) if match.group(3) else today.year
        try:
            resolved = date(full_year, month, day)
        except ValueError:
            return None
        if match.group(3) is None and resolved < today:
            try:
                resolved = date(full_year + 1, month, day)
            except ValueError:
                return None
        return resolved
    match = _DATE_RELATIVE.search(text)
    if match:
        word = match.group(1).lower()
        if word in ("today", "tonight"):
            return today
        return today + timedelta(days=1)
    match = _DATE_WEEKDAY.search(text)
    if match:
        target = WEEKDAYS[match.group(1).lower()]
        return today + timedelta(days=(target - today.weekday()) % 7)
    return None


def parse_natural_datetime(
    text: str,
    tz_name: str | None,
    now: datetime | None = None,
    *,
    base_date: date | None = None,
) -> ParsedDateTime:
    """Resolve the first date/time expression in free text.

    base_date anchors time-only expressions ("2 pm" during a correction
    keeps the proposal's date); without it, time-only expressions anchor
    to today and roll to tomorrow when already past.
    """
    local_now = _user_now(tz_name, now)
    today = local_now.date()
    found_time = _find_time(text or "")
    found_date = _find_date(text or "", today)
    if found_date is None and found_time is None:
        return ParsedDateTime(None, False, False)
    if found_date is None:
        anchor = base_date or today
        resolved = datetime.combine(anchor, found_time)
        if base_date is None and resolved <= local_now.replace(tzinfo=None):
            resolved += timedelta(days=1)
        return ParsedDateTime(
            resolved.replace(tzinfo=local_now.tzinfo), False, True
        )
    if found_time is None:
        return ParsedDateTime(
            datetime.combine(found_date, time(0, 0)).replace(tzinfo=local_now.tzinfo),
            True,
            False,
        )
    resolved = datetime.combine(found_date, found_time)
    if found_date <= today and resolved <= local_now.replace(tzinfo=None):
        # An explicitly dated past time ("today at 8am" said at noon)
        # still rolls forward: the card shows the resolution, and the
        # alternative is scheduling in the past.
        resolved += timedelta(days=1)
    return ParsedDateTime(resolved.replace(tzinfo=local_now.tzinfo), True, True)
