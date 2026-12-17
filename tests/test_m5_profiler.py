"""
Unit tests for Milestone 5: Passive Profiler, User Model Stats, Weekly Report & Micro-Experiments (§6.3, §6.8, §8)
"""

import sys
import unittest
from datetime import datetime, timedelta
from pathlib import Path

# Add backend to path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "backend"))

from app.models.commitment import Commitment, UserModel, Goal
from app.analytics.profiler import (
    compute_capacity_p50,
    compute_chronotype_peak,
    compute_estimation_multipliers,
    detect_goal_hypotheses,
    update_user_model_stats,
)
from app.analytics.weekly_report import generate_weekly_report


class TestMilestone5Analytics(unittest.TestCase):

    def setUp(self):
        self.ref_now = datetime(2026, 10, 1, 12, 0, 0)
        self.user_model = UserModel(
            user_id="user_m5",
            capacity_min_p50=75,
            planning_multipliers={"study": 1.5, "work": 1.2, "other": 1.5}
        )

    def test_capacity_p50_cold_start_vs_calibrated(self):
        """Verify cold start defaults to 75m, while calibrated history computes median."""
        # 1. Cold start: Only 1 task
        comms_cold = [
            Commitment(user_id="u", text_en="T1", quote_original="T1", state="DONE", effort_actual_min=45, updated_at="2026-09-30T10:00:00")
        ]
        p50, is_calibrated = compute_capacity_p50(comms_cold, self.ref_now)
        self.assertFalse(is_calibrated)
        self.assertEqual(p50, 75)

        # 2. Calibrated: 3 distinct days with 60, 90, 120 min
        comms_active = [
            Commitment(user_id="u", text_en="T1", quote_original="T1", state="DONE", effort_actual_min=60, updated_at="2026-09-28T10:00:00"),
            Commitment(user_id="u", text_en="T2", quote_original="T2", state="DONE", effort_actual_min=90, updated_at="2026-09-29T10:00:00"),
            Commitment(user_id="u", text_en="T3", quote_original="T3", state="DONE", effort_actual_min=120, updated_at="2026-09-30T10:00:00"),
        ]
        p50_act, is_cal = compute_capacity_p50(comms_active, self.ref_now)
        self.assertTrue(is_cal)
        self.assertEqual(p50_act, 90)  # Median of [60, 90, 120] is 90

    def test_chronotype_peak_inference(self):
        """Verify chronotype peak identifies morning vs afternoon vs evening."""
        # Completed tasks mostly in morning (08:00 - 11:00)
        comms = [
            Commitment(user_id="u", text_en="T1", quote_original="T1", state="DONE", updated_at="2026-09-28T09:15:00"),
            Commitment(user_id="u", text_en="T2", quote_original="T2", state="DONE", updated_at="2026-09-29T10:30:00"),
            Commitment(user_id="u", text_en="T3", quote_original="T3", state="DONE", updated_at="2026-09-30T08:45:00"),
        ]
        peak_window, label = compute_chronotype_peak(comms)
        self.assertEqual(label, "morning")
        self.assertEqual(peak_window, (9, 12))

    def test_estimation_multipliers_computation(self):
        """Verify personal estimation multiplier learns actual / estimated ratio."""
        comms = [
            Commitment(user_id="u", text_en="Study 1", quote_original="S1", state="DONE", category="study", effort_est_min=30, effort_actual_min=60),
            Commitment(user_id="u", text_en="Study 2", quote_original="S2", state="DONE", category="study", effort_est_min=40, effort_actual_min=75),
        ]
        multipliers = compute_estimation_multipliers(comms)
        # Actuals were ~1.9x to 2.0x of user estimate
        self.assertGreater(multipliers["study"], 1.8)

    def test_goal_clustering_and_wip_limit(self):
        """Verify 3+ commitments sharing hint triggers hypothesis; respects 3-goal WIP limit."""
        comms = [
            Commitment(user_id="u", text_en="Leetcode trees", quote_original="tree", goal_id="Competitive Programming"),
            Commitment(user_id="u", text_en="Leetcode DP", quote_original="dp", goal_id="Competitive Programming"),
            Commitment(user_id="u", text_en="CF round 900", quote_original="cf", goal_id="Competitive Programming"),
        ]
        existing_goals = [
            Goal(user_id="u", title="Fitness", status="active"),
            Goal(user_id="u", title="Writing", status="active"),
        ]
        hypotheses = detect_goal_hypotheses(comms, existing_goals, wip_limit=3)
        self.assertEqual(len(hypotheses), 1)
        self.assertFalse(hypotheses[0]["is_over_wip_limit"])
        self.assertEqual(hypotheses[0]["suggested_title"], "Competitive Programming")

        # Now test with 3 active goals already (at limit)
        existing_goals.append(Goal(user_id="u", title="Reading", status="active"))
        hypotheses_full = detect_goal_hypotheses(comms, existing_goals, wip_limit=3)
        self.assertEqual(len(hypotheses_full), 1)
        self.assertTrue(hypotheses_full[0]["is_over_wip_limit"])
        self.assertIn("Park", hypotheses_full[0]["surface_prompt"])

    def test_weekly_report_calibrating_empty_state(self):
        """Verify honest calibrating message for new users (<5 closed sessions)."""
        comms = [
            Commitment(user_id="u", text_en="Task 1", quote_original="T1", state="DONE", updated_at="2026-09-30T10:00:00")
        ]
        report = generate_weekly_report("u", comms, self.user_model, reference_now=self.ref_now)
        self.assertFalse(report.is_calibrated)
        self.assertIsNotNone(report.calibrating_notice)
        self.assertIn("Calibrating your baseline", report.calibrating_notice)
        self.assertIsNone(report.surprising_pattern)

    def test_weekly_report_with_surprising_pattern_and_experiment(self):
        """Verify full report with Say-Do rate, receipts, pattern, and experiment."""
        comms = [
            # Morning completions: 3 done
            Commitment(user_id="u", text_en="Math morning", quote_original="Math at 9", state="DONE", created_at="2026-09-28T09:00:00", updated_at="2026-09-28T09:45:00"),
            Commitment(user_id="u", text_en="Code review", quote_original="Review PR", state="DONE", created_at="2026-09-29T10:00:00", updated_at="2026-09-29T10:30:00"),
            Commitment(user_id="u", text_en="Write tests", quote_original="Tests", state="DONE", created_at="2026-09-30T11:00:00", updated_at="2026-09-30T11:30:00"),
            # Evening misses: 2 missed
            Commitment(user_id="u", text_en="Workout", quote_original="Gym evening", state="MISSED", created_at="2026-09-28T19:00:00", updated_at="2026-09-28T20:00:00"),
            Commitment(user_id="u", text_en="Read book", quote_original="Book evening", state="MISSED", created_at="2026-09-29T21:00:00", updated_at="2026-09-29T21:30:00"),
        ]
        report = generate_weekly_report("u", comms, self.user_model, reference_now=self.ref_now)
        self.assertTrue(report.is_calibrated)
        self.assertEqual(report.confirmed_count, 5)
        self.assertEqual(report.done_count, 3)
        self.assertEqual(report.say_do_rate_pct, 60.0)

        # Receipts present
        self.assertGreater(len(report.receipts), 0)
        self.assertEqual(report.receipts[0].quote_original, "Math at 9")

        # Surprising pattern identifies morning vs evening disparity
        self.assertIsNotNone(report.surprising_pattern)
        self.assertIn("morning tasks", report.surprising_pattern)
        self.assertIn("evening tasks", report.surprising_pattern)

        # Micro-experiment suggests actionable adjustment
        self.assertIsNotNone(report.micro_experiment)
        self.assertIn("Micro-Experiment", report.micro_experiment)

    def test_analytics_api_endpoints(self):
        """Verify REST endpoints for /api/v1/analytics/profile and /weekly_report."""
        from fastapi.testclient import TestClient
        from app.main import app

        client = TestClient(app)
        res_prof = client.get("/api/v1/analytics/profile?user_id=test_user_api")
        self.assertEqual(res_prof.status_code, 200)
        data_prof = res_prof.json()
        self.assertIn("capacity_p50_minutes", data_prof)
        self.assertIn("is_calibrated", data_prof)

        res_rep = client.get("/api/v1/analytics/weekly_report?user_id=test_user_api")
        self.assertEqual(res_rep.status_code, 200)
        data_rep = res_rep.json()
        self.assertIn("say_do_rate_pct", data_rep)
        self.assertIn("is_calibrated", data_rep)


if __name__ == "__main__":
    unittest.main()

