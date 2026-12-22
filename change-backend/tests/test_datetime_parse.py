"""Deterministic natural-language date/time parsing for chat.

Gemini identifies intent; these timestamps resolve in code, in the
user's timezone, so reminder and due times never rest on model
interpretation alone.
"""
import unittest
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from app.ai.datetime_parse import parse_natural_datetime

LAGOS = "Africa/Lagos"
# Fixed reference: Tuesday 22 December 2026, 07:56 WAT (morning session).
NOW = datetime(2026, 12, 22, 6, 56, tzinfo=timezone.utc)


def lagos_wall(value):
    return value.astimezone(ZoneInfo(LAGOS))


class ReminderExpressionTests(unittest.TestCase):
    def test_all_six_audit_expressions(self):
        cases = {
            "tomorrow at 2pm": (23, 14, 0),
            "at 2 pm tomorrow": (23, 14, 0),
            "2 pm tomorrow": (23, 14, 0),
            "tomorrow 14:00": (23, 14, 0),
            "remind me tomorrow at 2pm": (23, 14, 0),
            "remind me to call mum tomorrow at 2pm": (23, 14, 0),
        }
        for text, (day, hour, minute) in cases.items():
            with self.subTest(text=text):
                parsed = parse_natural_datetime(text, LAGOS, NOW)
                self.assertTrue(parsed.has_date, text)
                self.assertTrue(parsed.has_time, text)
                wall = lagos_wall(parsed.value)
                self.assertEqual(
                    (wall.year, wall.month, wall.day, wall.hour, wall.minute),
                    (2026, 12, day, hour, minute),
                    text,
                )
                self.assertEqual(wall.tzinfo.key, LAGOS)

    def test_time_only_anchors_to_today_when_future(self):
        parsed = parse_natural_datetime("2 pm", LAGOS, NOW)
        self.assertFalse(parsed.has_date)
        self.assertTrue(parsed.has_time)
        wall = lagos_wall(parsed.value)
        self.assertEqual((wall.day, wall.hour), (22, 14))

    def test_time_only_rolls_to_tomorrow_when_past(self):
        parsed = parse_natural_datetime("6 am", LAGOS, NOW)
        wall = lagos_wall(parsed.value)
        self.assertEqual((wall.day, wall.hour), (23, 6))

    def test_explicit_today_past_time_rolls_forward(self):
        parsed = parse_natural_datetime("today at 6am", LAGOS, NOW)
        wall = lagos_wall(parsed.value)
        self.assertEqual((wall.day, wall.hour), (23, 6))

    def test_base_date_anchors_time_only_corrections(self):
        from datetime import date

        parsed = parse_natural_datetime(
            "Set the time to 2 pm", LAGOS, NOW, base_date=date(2026, 12, 23)
        )
        wall = lagos_wall(parsed.value)
        self.assertEqual((wall.day, wall.hour), (23, 14))

    def test_weekday_resolves_to_its_next_occurrence(self):
        parsed = parse_natural_datetime("remind me Friday at 5pm", LAGOS, NOW)
        wall = lagos_wall(parsed.value)
        self.assertEqual(wall.weekday(), 4)
        self.assertLessEqual((wall.date() - lagos_wall(NOW).date()).days, 6)
        self.assertEqual(wall.hour, 17)

    def test_date_only_marks_midnight_without_time(self):
        parsed = parse_natural_datetime("remind me tomorrow", LAGOS, NOW)
        self.assertTrue(parsed.has_date)
        self.assertFalse(parsed.has_time)
        wall = lagos_wall(parsed.value)
        self.assertEqual((wall.day, wall.hour, wall.minute), (23, 0, 0))

    def test_bare_hour_without_meridiem_is_not_resolved(self):
        self.assertIsNone(parse_natural_datetime("at 8", LAGOS, NOW).value)

    def test_invalid_dates_are_not_resolved(self):
        self.assertIsNone(parse_natural_datetime("32/13/2026", LAGOS, NOW).value)
        self.assertIsNone(parse_natural_datetime("25:99", LAGOS, NOW).value)

    def test_no_datetime_returns_nothing(self):
        parsed = parse_natural_datetime("call mum", LAGOS, NOW)
        self.assertIsNone(parsed.value)
        self.assertFalse(parsed.has_date)
        self.assertFalse(parsed.has_time)

    def test_noon_midnight_and_24h(self):
        noon = parse_natural_datetime("remind me tomorrow at noon", LAGOS, NOW)
        self.assertEqual(lagos_wall(noon.value).hour, 12)
        midnight = parse_natural_datetime(
            "midnight on December 25", LAGOS, NOW
        )
        wall = lagos_wall(midnight.value)
        self.assertEqual((wall.day, wall.hour), (25, 0))

    def test_numeric_dates_prefer_day_first(self):
        parsed = parse_natural_datetime("remind me 25/12 at 9am", LAGOS, NOW)
        wall = lagos_wall(parsed.value)
        self.assertEqual((wall.month, wall.day), (12, 25))
        us_only = parse_natural_datetime("remind me 12/25 at 9am", LAGOS, NOW)
        wall = lagos_wall(us_only.value)
        self.assertEqual((wall.month, wall.day), (12, 25))
