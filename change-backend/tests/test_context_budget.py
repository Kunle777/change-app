import os
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

os.environ.setdefault(
    "DATABASE_URL",
    "postgresql+asyncpg://test:test@127.0.0.1:5432/change_app_test",
)

from app.ai.behavior import BehaviorFacts  # noqa: E402
from app.ai.checkin_context import CheckInFacts  # noqa: E402
from app.ai.context_budget import (  # noqa: E402
    MAX_INPUT_TOKENS,
    MAX_OUTPUT_TOKENS,
    MAX_TOTAL_REQUEST_TOKENS,
    Block,
    estimate_request_tokens,
    fit_blocks,
    omission_note,
)
from app.ai.context_service import _history_lines, apply_context_budget  # noqa: E402
from app.ai.progress_context import ProgressFacts  # noqa: E402
from app.ai.task_context import TaskFacts, TaskGroup, render_groups  # noqa: E402
from app.memory.retrieval import RetrievalResult, RetrievedMemory  # noqa: E402

T0 = datetime(2026, 10, 1, tzinfo=timezone.utc)


def mem(i, similarity, size=300):
    return RetrievedMemory(
        "brain_dump",
        f"s{i}",
        f"memory-{i} " + "x" * size,
        T0 + timedelta(days=i),
        similarity,
    )


def turns(n, size=400):
    return [
        {"question": f"q{i} " + "a" * size, "response": f"r{i} " + "b" * size}
        for i in range(n)
    ]


def budget_context(history, memory, tasks, behavior):
    return apply_context_budget(
        history,
        memory,
        tasks,
        behavior,
        fixed_tokens=estimate_request_tokens(
            "fixed system and current message", message_count=4
        ),
        checkins=CheckInFacts("not_needed", ""),
        progress=ProgressFacts("not_needed"),
        conversation_summary=None,
        older_turns=[],
        history_gap=False,
    )


class FitBlocksTests(unittest.TestCase):
    def test_under_budget_keeps_everything(self):
        result = fit_blocks(
            [Block("a", 0, ["x" * 10]), Block("b", 1, ["y" * 10])],
            budget=1000,
        )
        self.assertEqual(result.kept, {"a": 1, "b": 1})
        self.assertFalse(result.omitted)

    def test_lowest_priority_is_dropped_first_from_the_tail(self):
        a = Block("tasks", 0, ["t1" * 20, "t2" * 20, "t3" * 20])
        b = Block("memory", 4, ["m1" * 20, "m2" * 20, "m3" * 20])
        result = fit_blocks([a, b], budget=120)
        self.assertEqual(result.kept["tasks"], 3)
        self.assertLess(result.kept["memory"], 3)

    def test_min_items_are_never_trimmed(self):
        a = Block("tasks", 0, ["t" * 100] * 3, min_items=3)
        b = Block("memory", 4, ["m" * 100] * 3, min_items=1)
        result = fit_blocks([a, b], budget=50)
        self.assertEqual(result.kept, {"tasks": 3, "memory": 1})
        self.assertTrue(result.over_budget)

    def test_omission_note_names_what_was_left_out(self):
        self.assertIn("2 memory", omission_note({"memory": 2}))
        self.assertEqual(omission_note({}), "")


class AssemblyBudgetTests(unittest.TestCase):
    def test_many_memories_do_not_push_out_task_facts(self):
        groups = [
            TaskGroup(
                "overdue",
                0.0,
                "Overdue open tasks:",
                [f"- task {i} " + "t" * 150 for i in range(6)],
                3,
            ),
            TaskGroup(
                "events",
                3.0,
                "Recorded task events:",
                [f"- event {i} " + "e" * 100 for i in range(6)],
            ),
        ]
        tasks = TaskFacts("found", render_groups(groups), groups=groups)
        memories = [mem(i, 0.9 - i * 0.01, 20_000) for i in range(5)]
        result = budget_context(
            [],
            RetrievalResult("found", memories, mode="vector"),
            tasks,
            BehaviorFacts("not_needed", ""),
        )
        for i in range(6):
            self.assertIn(f"task {i}", result.tasks_prompt)
        self.assertTrue(result.omission)
        self.assertGreaterEqual(len(result.memory.memories), 1)

    def test_lowest_similarity_memories_are_dropped_and_order_is_chronological(self):
        groups = [
            TaskGroup("overdue", 0.0, "Overdue open tasks:", ["- " + "t" * 22_000 for _ in range(3)], 3)
        ]
        tasks = TaskFacts("found", render_groups(groups), groups=groups)
        memories = [mem(1, 0.6), mem(2, 0.9), mem(3, 0.8)]
        result = budget_context(
            [],
            RetrievalResult("found", memories, mode="vector"),
            tasks,
            BehaviorFacts("not_needed", ""),
        )
        kept = [memory.source_id for memory in result.memory.memories]
        self.assertIn("s2", kept)
        self.assertNotIn("s1", kept)
        self.assertEqual(kept, sorted(kept))

    def test_recent_turns_are_kept_before_older_history(self):
        groups = [
            TaskGroup("overdue", 0.0, "Overdue open tasks:", ["- " + "t" * 65_000], 1)
        ]
        tasks = TaskFacts("found", render_groups(groups), groups=groups)
        result = budget_context(
            turns(7),
            RetrievalResult("not_needed"),
            tasks,
            BehaviorFacts("not_needed", ""),
        )
        self.assertGreaterEqual(len(result.history), 2)
        self.assertLess(len(result.history), 7)
        self.assertTrue(result.history[-1]["question"].startswith("q6"))

    def test_header_only_statement_is_kept(self):
        groups = [
            TaskGroup("events_none", 3.0, "No recorded events in the last 30 days.", [])
        ]
        self.assertIn("No recorded events", render_groups(groups, {"events_none": 0}))

    def test_nothing_is_cut_mid_item(self):
        groups = [
            TaskGroup("events", 3.0, "Events:", [f"- event {i} END" for i in range(40)])
        ]
        tasks = TaskFacts("found", render_groups(groups), groups=groups)
        result = budget_context(
            [],
            RetrievalResult("found", [mem(1, 0.9, 6500)], mode="vector"),
            tasks,
            BehaviorFacts("not_needed", ""),
        )
        for line in result.tasks_prompt.splitlines()[1:]:
            self.assertTrue(line.endswith("END"), line)

    def test_complete_budget_fits_24_substantial_exchanges(self):
        fixed = estimate_request_tokens(
            "system prompt and tools " * 300,
            "current question " * 100,
            message_count=4,
        )
        block = Block(
            "history",
            0.75,
            [f"User: {'u' * 1000}\nElvyn: {'a' * 1000}" for _ in range(24)],
            min_items=2,
            header="Recent conversation",
        )
        result = fit_blocks(
            [block], budget=MAX_INPUT_TOKENS, fixed_tokens=fixed
        )
        self.assertEqual(result.kept["history"], 24)
        self.assertLessEqual(result.total_tokens, MAX_INPUT_TOKENS)
        self.assertLessEqual(
            result.total_tokens + MAX_OUTPUT_TOKENS,
            MAX_TOTAL_REQUEST_TOKENS,
        )

    def test_history_turns_are_not_truncated_before_budget_selection(self):
        long_text = "x" * 2500
        history = _history_lines(
            [SimpleNamespace(question=long_text, response=long_text)]
        )
        self.assertEqual(len(history[0]["question"]), len(long_text))
        self.assertEqual(len(history[0]["response"]), len(long_text))


if __name__ == "__main__":
    unittest.main()
