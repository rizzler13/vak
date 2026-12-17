"""
Property Tests for Deterministic Scheduler & Capacity Engine (§6.4, §6.5, §12)

Acceptance Criteria:
- 100% property test pass rate:
  1. No overlaps between any scheduled blocks.
  2. Never overlaps fixed constraints or external calendar events.
  3. Enforces 10-minute buffers between blocks.
  4. Never exceeds available capacity.
  5. Tasks over 50 min are split into blocks <= 50 min.
  6. Minimum win is always identified and marked.
  7. Choice prompt generated when tasks are cut from bottom.
"""

import sys
import unittest
from datetime import datetime, date, time, timedelta
from zoneinfo import ZoneInfo
from pathlib import Path

# Add backend to path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "backend"))

from app.models.commitment import Commitment, UserModel
from app.planner.capacity import (
    evaluate_plan_feasibility,
    calculate_task_est_actual,
    split_task_into_blocks,
    calculate_capacity,
)
from app.planner.scheduler import (
    schedule_day_plan,
    compute_free_slots,
    TimeInterval,
)


class TestSchedulerProperties(unittest.TestCase):

    def setUp(self):
        self.tz = ZoneInfo("Asia/Kolkata")
        self.target_date = date(2026, 10, 1)
        self.ref_now = datetime(2026, 10, 1, 8, 0, 0, tzinfo=self.tz)
        self.user_model = UserModel(
            user_id="user_test",
            capacity_min_p50=120,
            active_hours=(8, 20),  # 8am to 8pm = 12 hours (720 min)
            planning_multipliers={"study": 1.5, "work": 1.2, "health": 1.0, "other": 1.5},
            completion_rates={"study": 0.8, "work": 0.9, "other": 0.7}
        )

    def test_property_cold_start_capacity(self):
        """Property: Cold start users with no history use default capacity cap."""
        cold_user = UserModel(user_id="cold", capacity_min_p50=75)
        feasibility = evaluate_plan_feasibility(
            commitments=[Commitment(user_id="cold", text_en="Task 1", quote_original="Task 1", effort_est_min=30)],
            user_model=cold_user,
            available_minutes=480,
            reference_now=self.ref_now
        )
        self.assertEqual(feasibility.capacity_minutes, 75)

    def test_property_no_overlaps_between_blocks(self):
        """Property 1: No scheduled blocks ever overlap each other."""
        commitments = [
            Commitment(user_id="u", text_en=f"Task {i}", quote_original=f"Task {i}", effort_est_min=30, category="work")
            for i in range(4)
        ]
        feasibility = evaluate_plan_feasibility(
            commitments=commitments,
            user_model=self.user_model,
            available_minutes=480,
            reference_now=self.ref_now
        )
        plan = schedule_day_plan(
            capacity_result=feasibility,
            target_date=self.target_date,
            active_hours=self.user_model.active_hours,
            tz_info=self.tz,
            buffer_min=10
        )

        blocks = plan.blocks
        self.assertGreater(len(blocks), 1)

        # Check all pairs
        for i in range(len(blocks) - 1):
            curr_end = datetime.fromisoformat(blocks[i].end_time)
            next_start = datetime.fromisoformat(blocks[i + 1].start_time)
            # Property: next block starts AFTER current block end
            self.assertGreaterEqual(next_start, curr_end, f"Overlap detected between {blocks[i].text_en} and {blocks[i+1].text_en}")

    def test_property_respects_calendar_constraints(self):
        """Property 2: Scheduled blocks never overlap external busy calendar events."""
        # Fixed constraint: Team meeting 10:00 to 11:30 (90 min)
        busy_meet = TimeInterval(
            start_time=datetime.combine(self.target_date, time(10, 0), tzinfo=self.tz),
            end_time=datetime.combine(self.target_date, time(11, 30), tzinfo=self.tz)
        )
        # Fixed constraint: Dentist 14:00 to 15:00
        busy_dentist = TimeInterval(
            start_time=datetime.combine(self.target_date, time(14, 0), tzinfo=self.tz),
            end_time=datetime.combine(self.target_date, time(15, 0), tzinfo=self.tz)
        )
        busy_list = [busy_meet, busy_dentist]

        commitments = [
            Commitment(user_id="u", text_en="Code review", quote_original="Code review", effort_est_min=40, category="work"),
            Commitment(user_id="u", text_en="Write tests", quote_original="Write tests", effort_est_min=30, category="work"),
            Commitment(user_id="u", text_en="Docs update", quote_original="Docs update", effort_est_min=20, category="work"),
        ]

        feasibility = evaluate_plan_feasibility(
            commitments=commitments,
            user_model=self.user_model,
            available_minutes=360,
            reference_now=self.ref_now
        )
        plan = schedule_day_plan(
            capacity_result=feasibility,
            target_date=self.target_date,
            active_hours=self.user_model.active_hours,
            busy_intervals=busy_list,
            tz_info=self.tz,
            buffer_min=10
        )

        for b in plan.blocks:
            b_start = datetime.fromisoformat(b.start_time)
            b_end = datetime.fromisoformat(b.end_time)
            for busy in busy_list:
                # Disjoint: b_end <= busy.start or b_start >= busy.end
                is_disjoint = (b_end <= busy.start_time) or (b_start >= busy.end_time)
                self.assertTrue(is_disjoint, f"Block {b.text_en} ({b_start} - {b_end}) overlaps busy constraint ({busy.start_time} - {busy.end_time})")

    def test_property_10min_buffers_enforced(self):
        """Property 3: At least 10 minutes buffer exists between adjacent scheduled blocks."""
        commitments = [
            Commitment(user_id="u", text_en="Task A", quote_original="Task A", effort_est_min=30, category="health"),
            Commitment(user_id="u", text_en="Task B", quote_original="Task B", effort_est_min=30, category="health"),
        ]
        feasibility = evaluate_plan_feasibility(
            commitments=commitments,
            user_model=self.user_model,
            available_minutes=400,
            reference_now=self.ref_now
        )
        plan = schedule_day_plan(
            capacity_result=feasibility,
            target_date=self.target_date,
            active_hours=(9, 17),
            tz_info=self.tz,
            buffer_min=10
        )

        blocks = plan.blocks
        self.assertEqual(len(blocks), 2)
        end_0 = datetime.fromisoformat(blocks[0].end_time)
        start_1 = datetime.fromisoformat(blocks[1].start_time)
        buffer_seconds = (start_1 - end_0).total_seconds()
        self.assertGreaterEqual(buffer_seconds, 600, f"Buffer is {buffer_seconds/60} min, expected >= 10 min")

    def test_property_tasks_over_50min_are_split(self):
        """Property 4: Tasks exceeding 50 minutes are split into blocks <= 50 minutes."""
        # 80 min effort task
        comm = Commitment(
            user_id="u",
            text_en="Deep ML Paper Study",
            quote_original="Deep study",
            effort_est_min=80,
            category="study"
        )
        # 80 min * 1.5 study multiplier = 120 min actual
        est_actual = calculate_task_est_actual(comm.effort_est_min, "study", self.user_model.planning_multipliers)
        self.assertEqual(est_actual, 120)

        blocks = split_task_into_blocks(comm, est_actual, max_block_min=50)
        # 120 min split into <= 50 min blocks -> should produce 3 chunks of 40 min
        self.assertEqual(len(blocks), 3)
        for b in blocks:
            self.assertLessEqual(b.est_actual_minutes, 50)
            self.assertIn("Part", b.text_en)

    def test_property_never_exceeds_capacity(self):
        """Property 5: Total planned minutes never exceeds computed capacity."""
        # Create 10 tasks totaling way over capacity
        commitments = [
            Commitment(user_id="u", text_en=f"Overload {i}", quote_original=f"Task {i}", effort_est_min=45, category="work")
            for i in range(10)
        ]
        feasibility = evaluate_plan_feasibility(
            commitments=commitments,
            user_model=self.user_model,
            available_minutes=300,  # 300 min available
            reference_now=self.ref_now
        )
        # Cap is min(300 * 0.6 = 180, 120 * 1.2 = 144) = 144 min
        self.assertEqual(feasibility.capacity_minutes, 144)
        self.assertLessEqual(feasibility.planned_minutes, feasibility.capacity_minutes)
        self.assertTrue(feasibility.is_over_capacity)
        self.assertGreater(len(feasibility.cut_tasks), 0)
        self.assertIsNotNone(feasibility.readback_choice_prompt)

    def test_property_minimum_win_always_set(self):
        """Property 6: Minimum win is always identified and marked."""
        commitments = [
            Commitment(user_id="u", text_en="Send client proposal", quote_original="proposal", effort_est_min=30, category="work", due_at="2026-10-01T12:00:00+05:30"),
            Commitment(user_id="u", text_en="Organize desk", quote_original="desk", effort_est_min=15, category="other"),
        ]
        feasibility = evaluate_plan_feasibility(
            commitments=commitments,
            user_model=self.user_model,
            available_minutes=300,
            reference_now=self.ref_now
        )
        self.assertIsNotNone(feasibility.minimum_win_block)
        # Urgent client proposal due today should be chosen as minimum win
        self.assertEqual(feasibility.minimum_win_block.text_en, "Send client proposal")
        self.assertTrue(feasibility.minimum_win_block.is_minimum_win)

        plan = schedule_day_plan(
            capacity_result=feasibility,
            target_date=self.target_date,
            active_hours=(9, 18),
            tz_info=self.tz
        )
        self.assertIn("Minimum Win ⭐", plan.readback_message)


if __name__ == "__main__":
    unittest.main()
