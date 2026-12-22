"""P0.4: deterministic task-reference resolution ("it", "the first one").

Pronouns and ordinals carry no title words, so fuzzy matching cannot
resolve them. The server resolves pronouns against the conversation's
linked tasks and ordinals against the open list in app order, asking
for an explicit numbered choice whenever several tasks could match.
"""
import os
import unittest
import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

os.environ.setdefault(
    "DATABASE_URL",
    "postgresql+asyncpg://test:test@127.0.0.1:5432/change_app_test",
)

from app.ai import tool_executor  # noqa: E402
from app.tasks.models import PriorityEnum, StatusEnum  # noqa: E402


class FakeResult:
    def __init__(self, value):
        self.value = value

    def scalar_one_or_none(self):
        return self.value[0] if self.value else None

    def scalars(self):
        return self

    def all(self):
        return self.value


class FakeSession:
    def __init__(self, results=None):
        self.execute = AsyncMock(side_effect=list(results or []))
        self.add = Mock()
        self.flush = AsyncMock()
        self.refresh = AsyncMock()
        self.commit = AsyncMock()
        self.rollback = AsyncMock()


def _user():
    return SimpleNamespace(
        id=uuid.uuid4(), last_active_timezone="Africa/Lagos"
    )


def _task(title="Call mum", status=StatusEnum.pending, **overrides):
    values = dict(
        id=uuid.uuid4(),
        title=title,
        status=status,
        priority=PriorityEnum.medium,
        due_date=None,
        due_date_is_all_day=False,
        reminder_time=None,
        is_deleted=False,
        created_at=datetime.now(timezone.utc),
    )
    values.update(overrides)
    return SimpleNamespace(**values)


def _turn(resolved_action_id=None, pending_action_id=None):
    return SimpleNamespace(
        resolved_action_id=resolved_action_id,
        pending_action_id=pending_action_id,
    )


def _pending(action_id, task_id=None, outcome_task_id=None):
    return SimpleNamespace(
        id=action_id,
        arguments={"task_id": task_id} if task_id else {},
        outcome={"task_id": outcome_task_id} if outcome_task_id else {},
    )


class ReferencePhraseTests(unittest.TestCase):
    def test_pronouns_and_ordinals_detected(self):
        for phrase in (
            "it",
            "It.",
            "that task",
            "this task",
            "the task",
            "the previous task",
            "the first one",
            "second one",
            "the third one",
            "last one",
            "number 2",
        ):
            with self.subTest(phrase=phrase):
                self.assertIsNotNone(
                    tool_executor._normalized_reference(phrase), phrase
                )

    def test_titles_are_not_references(self):
        for title in ("call mum", "First Bank statement", "itinerary", "item 7"):
            with self.subTest(title=title):
                self.assertIsNone(tool_executor._normalized_reference(title), title)


class PronounResolutionTests(unittest.IsolatedAsyncioTestCase):
    async def test_it_resolves_to_newest_conversation_task(self):
        user = _user()
        conversation_id = uuid.uuid4()
        task = _task()
        action_id = uuid.uuid4()
        db = FakeSession([
            FakeResult([_turn(resolved_action_id=action_id)]),
            FakeResult([_pending(action_id, outcome_task_id=str(task.id))]),
        ])
        with patch.object(
            tool_executor.task_service,
            "get_task_by_id",
            new=AsyncMock(return_value=task),
        ) as getter:
            resolved, outcome = await tool_executor._resolve_task(
                db,
                user,
                {"task_name": "it"},
                open_only=True,
                conversation_id=conversation_id,
            )
        self.assertIs(resolved, task)
        self.assertIsNone(outcome)
        getter.assert_awaited_once_with(db, task.id, user.id, for_update=False)

    async def test_that_task_prefers_newest_link(self):
        user = _user()
        conversation_id = uuid.uuid4()
        newer, older = _task("Newer"), _task("Older")
        new_id, old_id = uuid.uuid4(), uuid.uuid4()
        db = FakeSession([
            FakeResult([
                _turn(resolved_action_id=new_id),
                _turn(resolved_action_id=old_id),
            ]),
            FakeResult([
                _pending(new_id, outcome_task_id=str(newer.id)),
                _pending(old_id, outcome_task_id=str(older.id)),
            ]),
        ])

        async def fake_getter(db_arg, task_id, user_id, for_update=False):
            return {newer.id: newer, older.id: older}[task_id]

        with patch.object(
            tool_executor.task_service, "get_task_by_id", new=fake_getter
        ):
            resolved, outcome = await tool_executor._resolve_task(
                db,
                user,
                {"task_name": "that task"},
                open_only=True,
                conversation_id=conversation_id,
            )
        self.assertIs(resolved, newer)
        self.assertIsNone(outcome)

    async def test_deleted_referent_does_not_fall_back_to_older_task(self):
        user = _user()
        conversation_id = uuid.uuid4()
        gone = _task("Gone", is_deleted=True)
        older = _task("Older")
        gone_id, old_id = uuid.uuid4(), uuid.uuid4()
        db = FakeSession([
            FakeResult([
                _turn(resolved_action_id=gone_id),
                _turn(resolved_action_id=old_id),
            ]),
            FakeResult([
                _pending(gone_id, outcome_task_id=str(gone.id)),
                _pending(old_id, outcome_task_id=str(older.id)),
            ]),
        ])

        async def fake_getter(db_arg, task_id, user_id, for_update=False):
            return {gone.id: gone, older.id: older}[task_id]

        with patch.object(
            tool_executor.task_service, "get_task_by_id", new=fake_getter
        ):
            resolved, outcome = await tool_executor._resolve_task(
                db,
                user,
                {"task_name": "it"},
                open_only=True,
                conversation_id=conversation_id,
            )
        self.assertIsNone(resolved)
        self.assertEqual(outcome, {"status": "not_found"})

    async def test_unowned_referent_is_not_returned(self):
        user = _user()
        conversation_id = uuid.uuid4()
        action_id = uuid.uuid4()
        db = FakeSession([
            FakeResult([_turn(resolved_action_id=action_id)]),
            FakeResult([_pending(action_id, outcome_task_id=str(uuid.uuid4()))]),
        ])
        with patch.object(
            tool_executor.task_service,
            "get_task_by_id",
            new=AsyncMock(return_value=None),
        ):
            resolved, outcome = await tool_executor._resolve_task(
                db,
                user,
                {"task_name": "it"},
                open_only=True,
                conversation_id=conversation_id,
            )
        self.assertIsNone(resolved)
        self.assertEqual(outcome, {"status": "not_found"})

    async def test_pronoun_with_single_open_task_resolves(self):
        user = _user()
        only = _task("Only")
        db = FakeSession([FakeResult([]), FakeResult([only])])
        resolved, outcome = await tool_executor._resolve_task(
            db,
            user,
            {"task_name": "it"},
            open_only=True,
            conversation_id=uuid.uuid4(),
        )
        self.assertIs(resolved, only)
        self.assertIsNone(outcome)

    async def test_pronoun_with_several_open_tasks_asks_for_a_number(self):
        user = _user()
        tasks = [_task(f"Task {index}") for index in range(3)]
        db = FakeSession([FakeResult([]), FakeResult(tasks)])
        with patch.object(
            tool_executor, "find_tasks_by_name", new=AsyncMock()
        ) as fuzzy:
            resolved, outcome = await tool_executor._resolve_task(
                db,
                user,
                {"task_name": "it"},
                open_only=True,
                conversation_id=uuid.uuid4(),
            )
        self.assertIsNone(resolved)
        self.assertEqual(outcome["status"], "ambiguous")
        self.assertEqual(len(outcome["candidates"]), 3)
        self.assertEqual(outcome["_candidate_tasks"], tasks)
        fuzzy.assert_not_awaited()

    async def test_pronoun_with_no_tasks_reports_not_found(self):
        user = _user()
        db = FakeSession([FakeResult([]), FakeResult([])])
        resolved, outcome = await tool_executor._resolve_task(
            db,
            user,
            {"task_name": "it"},
            open_only=True,
            conversation_id=uuid.uuid4(),
        )
        self.assertIsNone(resolved)
        self.assertEqual(outcome, {"status": "not_found"})


class OrdinalResolutionTests(unittest.IsolatedAsyncioTestCase):
    def _db(self, tasks):
        return FakeSession([FakeResult(list(tasks))])

    async def test_first_one_picks_list_head(self):
        user = _user()
        tasks = [_task(f"Task {index}") for index in range(3)]
        resolved, outcome = await tool_executor._resolve_task(
            self._db(tasks),
            user,
            {"task_name": "the first one"},
            open_only=True,
            conversation_id=uuid.uuid4(),
        )
        self.assertIs(resolved, tasks[0])
        self.assertIsNone(outcome)

    async def test_second_and_number_forms_index_from_one(self):
        user = _user()
        tasks = [_task(f"Task {index}") for index in range(3)]
        for phrase in ("second one", "the second one", "number 2"):
            with self.subTest(phrase=phrase):
                resolved, outcome = await tool_executor._resolve_task(
                    self._db(tasks),
                    user,
                    {"task_name": phrase},
                    open_only=True,
                    conversation_id=uuid.uuid4(),
                )
                self.assertIs(resolved, tasks[1])
                self.assertIsNone(outcome)

    async def test_last_one_picks_list_tail(self):
        user = _user()
        tasks = [_task(f"Task {index}") for index in range(3)]
        resolved, outcome = await tool_executor._resolve_task(
            self._db(tasks),
            user,
            {"task_name": "the last one"},
            open_only=True,
            conversation_id=uuid.uuid4(),
        )
        self.assertIs(resolved, tasks[2])
        self.assertIsNone(outcome)

    async def test_out_of_range_ordinal_lists_candidates(self):
        user = _user()
        tasks = [_task(f"Task {index}") for index in range(2)]
        resolved, outcome = await tool_executor._resolve_task(
            self._db(tasks),
            user,
            {"task_name": "number 9"},
            open_only=True,
            conversation_id=uuid.uuid4(),
        )
        self.assertIsNone(resolved)
        self.assertEqual(outcome["status"], "ambiguous")
        self.assertEqual(len(outcome["candidates"]), 2)
        self.assertEqual(outcome["_candidate_tasks"], tasks)


class ReferenceValidationTests(unittest.IsolatedAsyncioTestCase):
    async def test_update_with_it_stages_tracked_task(self):
        user = _user()
        conversation_id = uuid.uuid4()
        task = _task("Call mum")
        action_id = uuid.uuid4()
        db = FakeSession([
            FakeResult([_turn(resolved_action_id=action_id)]),
            FakeResult([_pending(action_id, outcome_task_id=str(task.id))]),
        ])
        with patch.object(
            tool_executor.task_service,
            "get_task_by_id",
            new=AsyncMock(return_value=task),
        ):
            validated = await tool_executor.validate_confirmation_tool(
                db,
                user,
                "update_task",
                {"task_name": "it", "priority": "high"},
                conversation_id=conversation_id,
            )
        self.assertIsInstance(validated, tuple)
        safe_arguments, summary = validated
        self.assertEqual(safe_arguments["task_id"], str(task.id))
        self.assertEqual(safe_arguments["priority"], "high")
        self.assertIn("Call mum", summary)

    async def test_fuzzy_titles_still_use_name_matching(self):
        user = _user()
        task = _task("Call mum")
        db = FakeSession()
        with patch.object(
            tool_executor, "find_tasks_by_name", new=AsyncMock(return_value=[task])
        ) as fuzzy:
            resolved, outcome = await tool_executor._resolve_task(
                db,
                user,
                {"task_name": "call mum"},
                open_only=True,
                conversation_id=uuid.uuid4(),
            )
        fuzzy.assert_awaited_once()
        self.assertIs(resolved, task)
        self.assertIsNone(outcome)

    async def test_pronoun_ambiguity_stages_numbered_selection(self):
        from app.ai import action_service

        user = _user()
        conversation_id = uuid.uuid4()
        tasks = [_task("Alpha"), _task("Beta")]
        db = FakeSession([
            FakeResult([]),
            FakeResult(tasks),
            FakeResult(None),
        ])
        outcome = await action_service.handle_tool_call(
            db,
            user,
            conversation_id,
            "update_task",
            {"task_name": "it", "priority": "high"},
            eligible=True,
            request_message="Make it high priority.",
        )
        self.assertEqual(outcome["status"], "awaiting_selection")
        self.assertEqual(len(outcome["candidates"]), 2)
        titles = [candidate["title"] for candidate in outcome["candidates"]]
        self.assertEqual(titles, ["Alpha", "Beta"])
