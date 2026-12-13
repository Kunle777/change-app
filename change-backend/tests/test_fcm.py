import unittest

from celery_app import celery_app
from app import tasks_celery


class LocalReminderDeliveryTests(unittest.TestCase):
    def test_beat_does_not_schedule_backend_reminder_delivery(self):
        self.assertNotIn(
            "check-reminders-every-minute",
            celery_app.conf.beat_schedule,
        )

    def test_legacy_reminder_task_does_not_send_remote_notifications(self):
        with self.assertLogs("app.tasks_celery", level="INFO") as captured:
            tasks_celery.check_reminders()

        self.assertIn("device-local", "\n".join(captured.output))
        self.assertFalse(hasattr(tasks_celery, "send_push_notification"))
