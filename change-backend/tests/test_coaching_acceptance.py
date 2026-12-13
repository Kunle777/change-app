"""Acceptance tests for ELVYN's coaching intelligence.

Realistic scenarios across the three pillars (conversational memory,
behavioural intelligence, reflective memory): routing, grounding,
provenance, consent boundaries, and graceful degradation. External model
calls are never made; database access uses scripted fakes.
"""

import os
import unittest
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from zoneinfo import ZoneInfo

from starlette.requests import Request

os.environ.setdefault(
    "DATABASE_URL",
    "postgresql+asyncpg://test:test@127.0.0.1:5432/change_app_test",
)

from app.ai import context_service  # noqa: E402
from app.ai import routers as ai_routers  # noqa: E402
from app.ai import service as ai_service  # noqa: E402
from app.ai.behavior import BehaviorFacts, load_behavior_observations  # noqa: E402
from app.ai.checkin_context import CheckInFacts  # noqa: E402
from app.ai.context_service import _retrieval_status_line  # noqa: E402
from app.ai.intent_router import plan_sources  # noqa: E402
from app.ai.progress_context import ProgressFacts, load_progress_facts  # noqa: E402
from app.ai.errors import AIRequestError  # noqa: E402
from app.ai.schemas import ChatRequest  # noqa: E402
from app.ai.task_context import TaskFacts  # noqa: E402
from app.memory import retrieval  # noqa: E402
from app.memory.policy import MemoryAccess  # noqa: E402
from app.memory.retrieval import (  # noqa: E402
    RetrievedMemory,
    RetrievalResult,
    memory_prompt_section,
    to_sources,
)
from app.tasks.models import StatusEnum  # noqa: E402
from fastapi import HTTPException  # noqa: E402

USER = uuid.uuid4()
NOW = datetime(2026, 10, 15, 12, 0, tzinfo=timezone.utc)


class PlanAcceptanceTests(unittest.TestCase):
    def test_goal_recall_needs_memory(self):
        plan = plan_sources("What was the goal I mentioned for my mornings?")
        self.assertEqual(plan.intent, "recall")
        self.assertTrue(plan.need_memory)

    def test_repeated_postponement_needs_behavior_and_events(self):
        plan = plan_sources(
            "Why do I keep postponing my portfolio review?",
            task_titles=["portfolio review"],
        )
        self.assertTrue(plan.need_behavior)
        self.assertTrue(plan.need_events)

    def test_struggle_with_mood_combines_tasks_and_memory(self):
        plan = plan_sources(
            "I'm struggling with my portfolio and feeling low",
            task_titles=["portfolio website"],
        )
        self.assertTrue(plan.need_tasks)
        self.assertTrue(plan.need_memory)

    def test_progress_question_needs_progress(self):
        plan = plan_sources("How is my progress lately?")
        self.assertTrue(plan.need_progress)

    def test_daily_review_needs_progress(self):
        plan = plan_sources("How was my day?")
        self.assertEqual(plan.intent, "daily_review")
        self.assertTrue(plan.need_progress)

    def test_follow_up_inherits_progress_sources(self):
        plan = plan_sources(
            "and last month?", previous_question="How is my progress lately?"
        )
        self.assertTrue(plan.need_progress)
        self.assertFalse(plan.action_intent)


class BehaviorAcceptanceTests(unittest.IsolatedAsyncioTestCase):
    class BehaviorDB:
        def __init__(self, events, tasks, checkins, titles):
            self.events = events
            self.tasks = tasks
            self.checkins = checkins
            self.titles = titles

        async def execute(self, statement, params=None):
            sql = str(statement)
            if "UNION" in sql:
                return SimpleNamespace(all=lambda: self.events)
            if "checkins" in sql.lower():
                checkins = self.checkins
                return SimpleNamespace(
                    scalars=lambda: SimpleNamespace(all=lambda: checkins)
                )
            if " IN " in sql:
                titles = self.titles
                return SimpleNamespace(all=lambda: titles)
            tasks = self.tasks
            return SimpleNamespace(
                scalars=lambda: SimpleNamespace(all=lambda: tasks)
            )

    def _task(self, task_id, title="Write report"):
        return SimpleNamespace(
            id=task_id,
            title=title,
            status=StatusEnum.pending,
            created_at=NOW - timedelta(days=10),
            completed_at=None,
            due_date=None,
            due_date_is_all_day=None,
        )

    async def test_repeated_postponement_is_observed_with_evidence(self):
        task_id = uuid.uuid4()
        events = [
            SimpleNamespace(
                task_id=task_id,
                event_type="not_now",
                occurred_at=NOW - timedelta(days=days),
            )
            for days in (2, 5, 9)
        ]
        db = self.BehaviorDB(
            events,
            [self._task(task_id)],
            [],
            [SimpleNamespace(id=task_id, title="Write report")],
        )
        facts = await load_behavior_observations(
            db, USER, needed=True, timezone_name="Africa/Lagos", now=NOW
        )
        self.assertEqual(facts.state, "found")
        self.assertIn("Write report", facts.prompt)
        self.assertIn("3 recorded postponements", facts.prompt)
        self.assertIn("30 days", facts.prompt)

    async def test_single_event_invents_no_pattern(self):
        task_id = uuid.uuid4()
        events = [
            SimpleNamespace(
                task_id=task_id, event_type="not_now", occurred_at=NOW - timedelta(days=2)
            )
        ]
        db = self.BehaviorDB(
            events,
            [self._task(task_id)],
            [],
            [SimpleNamespace(id=task_id, title="Write report")],
        )
        facts = await load_behavior_observations(
            db, USER, needed=True, timezone_name="Africa/Lagos", now=NOW
        )
        self.assertEqual(facts.state, "none_found")
        self.assertIn("Do not invent", facts.prompt)
        self.assertNotIn("postponements", facts.prompt)

    async def test_low_mood_plus_postponement_coincidence(self):
        task_id = uuid.uuid4()
        day_one = datetime(2026, 10, 10, 12, 0, tzinfo=timezone.utc)
        day_two = datetime(2026, 10, 11, 12, 0, tzinfo=timezone.utc)
        events = [
            SimpleNamespace(task_id=task_id, event_type="not_now", occurred_at=day_one),
            SimpleNamespace(task_id=task_id, event_type="not_now", occurred_at=day_two),
        ]
        checkins = [
            SimpleNamespace(
                created_at=day_one,
                mood=2,
                goal_today="",
                goal_status=None,
                reflection="",
                type=SimpleNamespace(value="evening"),
            ),
            SimpleNamespace(
                created_at=day_two,
                mood=1,
                goal_today="",
                goal_status=None,
                reflection="",
                type=SimpleNamespace(value="morning"),
            ),
        ]
        db = self.BehaviorDB(
            events,
            [self._task(task_id)],
            checkins,
            [SimpleNamespace(id=task_id, title="Write report")],
        )
        facts = await load_behavior_observations(
            db, USER, needed=True, timezone_name="Africa/Lagos", now=NOW
        )
        self.assertEqual(facts.state, "found")
        self.assertIn("timing overlap only", facts.prompt)
        self.assertIn("does not show", facts.prompt)


class RetrievalAcceptanceTests(unittest.IsolatedAsyncioTestCase):
    async def test_embedding_failure_degrades_to_unavailable(self):
        with patch.object(
            retrieval, "lock_memory_access",
            new=AsyncMock(return_value=MemoryAccess(True, "ok")),
        ), patch.object(
            retrieval, "embed_texts", new=AsyncMock(side_effect=RuntimeError("down"))
        ):
            result = await retrieval.retrieve_memories(
                SimpleNamespace(), user_id=USER,
                question="do robots dream of checklists", intent="recall", needed=True,
            )
        self.assertEqual(result.state, "unavailable")
        self.assertIn("could not be searched", memory_prompt_section(result))

    async def test_empty_result_is_honest_and_asks_a_question(self):
        section = memory_prompt_section(RetrievalResult("none_found", mode="vector"))
        self.assertIn("found nothing relevant", section)
        self.assertIn("could not find anything", section)
        self.assertIn("follow-up question", section)

    async def test_blocked_result_names_consent(self):
        section = memory_prompt_section(RetrievalResult("blocked", reason="consent_off"))
        self.assertIn("AI processing", section)

    async def test_sources_carry_provenance(self):
        memories = [
            RetrievedMemory("brain_dump", "dump-1", "Morning pages about focus",
                            NOW - timedelta(days=2), 0.91),
            RetrievedMemory("check_in", "check-9", "Felt drained after meetings",
                            NOW - timedelta(days=1), 0.84),
        ]
        sources = to_sources(memories, "Africa/Lagos")
        self.assertEqual(len(sources), 2)
        for source, memory in zip(sources, memories):
            for key in ("id", "kind", "date", "snippet"):
                self.assertIn(key, source)
            self.assertIn(memory.text[:20], source["snippet"])


class ProgressAcceptanceTests(unittest.IsolatedAsyncioTestCase):
    class ProgressDB:
        def __init__(self, user, wins_total, wins):
            self.user = user
            self.wins_total = wins_total
            self.wins = wins

        async def execute(self, statement, params=None):
            sql = str(statement).lower()
            if "count(" in sql:
                return SimpleNamespace(scalar_one=lambda: self.wins_total)
            if "from wins" in sql:
                wins = self.wins
                return SimpleNamespace(
                    scalars=lambda: SimpleNamespace(all=lambda: wins)
                )
            return SimpleNamespace(scalar_one_or_none=lambda: self.user)

    async def test_streak_and_wins_are_reported(self):
        user = SimpleNamespace(current_streak=4, longest_streak=9)
        wins = [
            SimpleNamespace(
                description="Shipped the proposal",
                created_at=NOW - timedelta(days=1),
            )
        ]
        facts = await load_progress_facts(
            self.ProgressDB(user, 2, wins), USER, needed=True, now=NOW
        )
        self.assertEqual(facts.state, "found")
        self.assertIn("4", facts.prompt)
        self.assertIn("Shipped the proposal", facts.prompt)
        self.assertIn("2 win(s)", facts.prompt)
        self.assertEqual(facts.streak_current, 4)
        self.assertEqual(facts.wins_count, 2)

    async def test_no_activity_invents_nothing(self):
        user = SimpleNamespace(current_streak=0, longest_streak=0)
        facts = await load_progress_facts(
            self.ProgressDB(user, 0, []), USER, needed=True, now=NOW
        )
        self.assertEqual(facts.state, "none_found")
        self.assertIn("Do not invent achievements", facts.prompt)

    async def test_progress_failure_is_unavailable(self):
        class BrokenDB:
            async def execute(self, *args, **kwargs):
                raise RuntimeError("down")

        facts = await load_progress_facts(BrokenDB(), USER, needed=True, now=NOW)
        self.assertEqual(facts.state, "unavailable")


class AssemblyAcceptanceTests(unittest.IsolatedAsyncioTestCase):
    def _patch_loaders(self, memory_result):
        @asynccontextmanager
        async def _fake_branch_session(user_id):
            yield SimpleNamespace()

        patches = [
            patch.object(
                context_service, "_branch_session", new=_fake_branch_session
            ),
            patch.object(
                context_service, "load_open_tasks", new=AsyncMock(return_value=[])
            ),
            patch.object(
                context_service, "resolve_user_timezone",
                new=AsyncMock(return_value=ZoneInfo("Africa/Lagos")),
            ),
            patch.object(
                context_service, "compute_data_freshness",
                new=AsyncMock(
                    return_value=SimpleNamespace(to_prompt_line=lambda: "")
                ),
            ),
            patch.object(
                context_service, "load_recent_turns", new=AsyncMock(return_value=[])
            ),
            patch.object(
                context_service, "load_task_facts",
                new=AsyncMock(return_value=TaskFacts("not_needed", "")),
            ),
            patch.object(
                context_service, "load_behavior_observations",
                new=AsyncMock(return_value=BehaviorFacts("not_needed", "")),
            ),
            patch.object(
                context_service, "retrieve_memories",
                new=AsyncMock(return_value=memory_result),
            ),
            patch.object(
                context_service, "load_progress_facts",
                new=AsyncMock(return_value=ProgressFacts("not_needed")),
            ),
        ]
        for entered in patches:
            entered.start()
        self.addCleanup(lambda: [entered.stop() for entered in patches])

    async def test_goal_recall_assembles_memory_with_sources(self):
        memories = [
            RetrievedMemory("brain_dump", "dump-7", "Goal: run a 10k in spring",
                            NOW - timedelta(days=3), 0.93),
            RetrievedMemory("check_in", "check-3", "Morning run felt strong",
                            NOW - timedelta(days=1), 0.88),
        ]
        self._patch_loaders(RetrievalResult("found", memories, mode="vector"))
        coaching = await context_service.assemble_coaching_context(
            SimpleNamespace(),
            user_id=USER,
            message="What was the goal I mentioned for my mornings?",
            conversation_id=uuid.uuid4(),
        )
        self.assertEqual(coaching.intent, "recall")
        self.assertIn("run a 10k", coaching.context_payload)
        self.assertEqual(len(coaching.memory_sources), 2)
        self.assertEqual(
            {source["id"] for source in coaching.memory_sources},
            {"source-1", "source-2"},
        )
        self.assertIn("saved_entries=found", coaching.system_prompt)

    async def test_empty_memory_stays_honest_with_sources_empty(self):
        self._patch_loaders(RetrievalResult("none_found", mode="vector"))
        coaching = await context_service.assemble_coaching_context(
            SimpleNamespace(),
            user_id=USER,
            message="What did I write about parrots last year?",
            conversation_id=uuid.uuid4(),
        )
        self.assertIn("could not find anything", coaching.context_payload)
        self.assertIn("follow-up question", coaching.context_payload)
        self.assertEqual(coaching.memory_sources, [])
        self.assertIn("saved_entries=none_found", coaching.system_prompt)

    async def test_status_line_reports_every_source(self):
        line = _retrieval_status_line(
            RetrievalResult("found"),
            TaskFacts("not_needed", ""),
            BehaviorFacts("none_found", ""),
            CheckInFacts("not_needed", ""),
            "not_needed",
            ProgressFacts("found", "x"),
        )
        for part in (
            "saved_entries=found",
            "tasks=not_needed",
            "behavior=none_found",
            "checkins=not_needed",
            "historical_tasks=not_needed",
            "progress=found",
        ):
            self.assertIn(part, line)


class AIDisabledAcceptanceTests(unittest.IsolatedAsyncioTestCase):
    async def test_chat_is_blocked_before_any_model_work(self):
        db = SimpleNamespace(
            execute=AsyncMock(
                return_value=SimpleNamespace(first=lambda: (False, True))
            )
        )
        request = Request(
            {
                "type": "http",
                "method": "POST",
                "path": "/api/ai/chat",
                "headers": [],
                "client": ("testclient", 5000),
            }
        )
        request.state.request_id = "req-1"
        user = SimpleNamespace(id=USER, last_active_timezone="Africa/Lagos")
        with patch.object(
            ai_service, "handle_chat", new=AsyncMock(side_effect=AssertionError("reached"))
        ) as handle:
            with self.assertRaises(HTTPException) as raised:
                await ai_routers.chat_with_ai_route(
                    ChatRequest(message="hello there"),
                    request,
                    db,
                    user,
                )
        self.assertEqual(raised.exception.status_code, 403)
        handle.assert_not_awaited()


class AIFailureAccountingTests(unittest.IsolatedAsyncioTestCase):
    async def test_chat_refund_survives_expired_user_attributes(self):
        """The route refunds with the id captured before handle_chat runs.

        Regression: handle_chat rolls back on failure, which expires ORM
        attributes; re-reading current_user.id afterwards raised
        MissingGreenlet live, so the refund never ran and users paid
        quota for failed chats.
        """
        db = SimpleNamespace(rollback=AsyncMock())
        request = Request(
            {
                "type": "http",
                "method": "POST",
                "path": "/api/ai/chat",
                "headers": [],
                "client": ("testclient", 5000),
            }
        )
        request.state.request_id = "req-9"

        class ExpiringUser:
            def __init__(self):
                self._expired = False

            @property
            def id(self):
                if self._expired:
                    raise AttributeError("expired ORM attribute")
                return USER

            @property
            def last_active_timezone(self):
                return "Africa/Lagos"

        user = ExpiringUser()

        async def failing_chat(*args, **kwargs):
            user._expired = True
            raise RuntimeError("provider blew up")

        with (
            patch.object(
                ai_routers,
                "ai_processing_allowed",
                new=AsyncMock(return_value=SimpleNamespace(allowed=True)),
            ),
            patch.object(
                ai_service,
                "get_idempotent_chat_response",
                new=AsyncMock(return_value=None),
            ),
            patch.object(
                ai_service, "consume_usage", new=AsyncMock(return_value=True)
            ),
            patch.object(ai_service, "handle_chat", new=failing_chat),
            patch.object(ai_service, "refund_usage", new=AsyncMock()) as refund,
        ):
            with self.assertRaises(AIRequestError):
                await ai_routers.chat_with_ai_route(
                    ChatRequest(message="hello there"),
                    request,
                    db,
                    user,
                )
        refund.assert_awaited_once_with(db, USER)


if __name__ == "__main__":
    unittest.main()
