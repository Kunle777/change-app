"""Celery cost-optimisation config pins (Upstash audit Stage 2).

Brokerless: importing the app and reading config/registry opens no Redis
connections. See change-backend/docs/upstash-redis-audit.md.
"""

import os
import unittest

os.environ.setdefault(
    "DATABASE_URL",
    "postgresql+asyncpg://test:test@127.0.0.1:5432/change_app_test",
)

import app.memory.tasks  # noqa: E402,F401  (include modules must import to register)
import app.tasks_celery  # noqa: E402,F401
from celery_app import celery_app  # noqa: E402


EXPECTED_TASKS = {
    "app.tasks_celery.check_reminders",
    "app.tasks_celery.record_overdue_task_events_job",
    "app.tasks_celery.deliver_task_event_outbox_job",
    "app.tasks_celery.spawn_recurring_task_job",
    "app.memory.tasks.index_memory_source_job",
    "app.memory.tasks.sweep_memory_index_job",
}

EXPECTED_SCHEDULE = {
    "spawn-recurring-tasks-hourly": (
        "app.tasks_celery.spawn_recurring_task_job",
        {0},
        set(range(24)),
    ),
    "record-overdue-task-events": (
        "app.tasks_celery.record_overdue_task_events_job",
        set(range(60)),
        set(range(24)),
    ),
    "deliver-task-event-outbox": (
        "app.tasks_celery.deliver_task_event_outbox_job",
        set(range(60)),
        set(range(24)),
    ),
    "sweep-memory-index": (
        "app.memory.tasks.sweep_memory_index_job",
        {0, 15, 30, 45},
        set(range(24)),
    ),
}


class CeleryCostConfigTests(unittest.TestCase):
    def test_results_ignored_but_broker_unchanged(self):
        # Nothing reads task results (verified: no AsyncResult/.get()
        # anywhere), so backend writes are skipped; broker untouched.
        self.assertTrue(celery_app.conf.task_ignore_result)
        self.assertTrue(celery_app.conf.broker_url.startswith("redis"))
        self.assertTrue(celery_app.conf.result_backend.startswith("redis"))

    def test_remote_control_disabled(self):
        # No Flower/inspect/control/revoke usage exists; the pidbox
        # subscription is pure overhead.
        self.assertFalse(celery_app.conf.worker_enable_remote_control)

    def test_serializer_and_timezone_settings_untouched(self):
        self.assertEqual(celery_app.conf.task_serializer, "json")
        self.assertEqual(celery_app.conf.accept_content, ["json"])
        self.assertEqual(celery_app.conf.result_serializer, "json")
        self.assertEqual(celery_app.conf.result_expires, 3600)
        self.assertEqual(celery_app.conf.timezone, "Africa/Lagos")
        self.assertTrue(celery_app.conf.enable_utc)

    def test_beat_schedule_intact(self):
        schedule = celery_app.conf.beat_schedule
        self.assertEqual(set(schedule), set(EXPECTED_SCHEDULE))
        for name, (task, minute, hour) in EXPECTED_SCHEDULE.items():
            with self.subTest(entry=name):
                entry = schedule[name]
                self.assertEqual(entry["task"], task)
                self.assertEqual(set(entry["schedule"].minute), minute)
                self.assertEqual(set(entry["schedule"].hour), hour)

    def test_all_app_tasks_registered(self):
        registered = {t for t in celery_app.tasks if t.startswith("app.")}
        self.assertEqual(registered, EXPECTED_TASKS)
