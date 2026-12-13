import unittest

from pydantic import ValidationError

from app.checkins.schemas import EveningCheckInCreate, MorningCheckInCreate
from app.tasks.schemas import TaskCreate, TaskUpdate
from app.wins.schemas import WinCreate


class RequestTextLimitTests(unittest.TestCase):
    def test_task_text_has_explicit_create_and_update_limits(self):
        TaskCreate(title="x" * 300, description="d" * 4000)
        TaskUpdate(title="x" * 300, description="d" * 4000)

        with self.assertRaises(ValidationError):
            TaskCreate(title="x" * 301)
        with self.assertRaises(ValidationError):
            TaskUpdate(description="d" * 4001)

    def test_checkin_text_fields_are_bounded(self):
        MorningCheckInCreate(goal_today="g" * 4000)
        EveningCheckInCreate(reflection="r" * 4000, goal_status="s" * 100)

        with self.assertRaises(ValidationError):
            MorningCheckInCreate(goal_today="g" * 4001)
        with self.assertRaises(ValidationError):
            EveningCheckInCreate(goal_status="s" * 101)

    def test_win_description_is_bounded_and_nonempty(self):
        WinCreate(description="w" * 4000)

        with self.assertRaises(ValidationError):
            WinCreate(description="w" * 4001)
        with self.assertRaises(ValidationError):
            WinCreate(description="")


if __name__ == "__main__":
    unittest.main()
