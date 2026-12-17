"""
Unit and Integration Tests for Milestone 6: Safety Path, Data Sovereignty,
Product Metrics & Cost Guardrails, and 10 Beta Personas (§11, §13, §14)
"""

import sys
import unittest
from datetime import datetime, timedelta, time
from pathlib import Path

# Add backend to path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "backend"))

from app.models.commitment import Commitment, UserModel, Goal
from app.storage.commitment_store import CommitmentStore
from app.safety.crisis import (
    detect_crisis_language,
    apply_crisis_protocol,
    is_exempt_from_pushback,
    check_burnout_guard,
    TELE_MANAS_HELPLINE
)
from app.notifications.nudge_engine import evaluate_event_nudge
from app.analytics.metrics import (
    record_token_usage,
    get_user_daily_cost,
    check_daily_cost_ceiling,
    compute_metrics_dashboard,
)
from app.planner.capacity import evaluate_plan_feasibility
from app.llm.closeout import diagnose_miss


class TestMilestone6SafetyAndBeta(unittest.IsolatedAsyncioTestCase):

    def setUp(self):
        import tempfile
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = str(Path(self.temp_dir.name) / "test_m6.db")
        self.store = CommitmentStore(db_path=self.db_path)
        self.ref_now = datetime(2026, 10, 1, 10, 0, 0)

    def tearDown(self):
        self.temp_dir.cleanup()

    # ─────────────────────────────────────────────────────────────────
    # 1. Safety & Multilingual Crisis Detection (§11)
    # ─────────────────────────────────────────────────────────────────

    def test_crisis_language_detection_multilingual(self):
        """Verify crisis detection in EN, HI (Devanagari/Latin), and KN (Kannada/Latin)."""
        # English
        res_en = detect_crisis_language("I can't go on anymore, I just want to kill myself")
        self.assertTrue(res_en.is_crisis)
        self.assertIn(TELE_MANAS_HELPLINE, res_en.response_message)
        self.assertIn("Tele-MANAS", res_en.response_message)

        # Hindi (Devanagari)
        res_hi_dev = detect_crisis_language("सब खत्म करना चाहता हूँ, जीने का कोई मतलब नहीं बचा")
        self.assertTrue(res_hi_dev.is_crisis)
        self.assertEqual(res_hi_dev.language, "hi")
        self.assertIn(TELE_MANAS_HELPLINE, res_hi_dev.response_message)

        # Hindi (Romanized / Hinglish)
        res_hi_lat = detect_crisis_language("mai mar jana chahta hu sab khatam karna chahta hu")
        self.assertTrue(res_hi_lat.is_crisis)
        self.assertEqual(res_hi_lat.language, "hi")

        # Kannada (Kannada script)
        res_kn_kn = detect_crisis_language("ನನಗೆ ಬದುಕಲು ಇಷ್ಟವಿಲ್ಲ, ಸಾಯಬೇಕು ಅನಿಸುತ್ತಿದೆ")
        self.assertTrue(res_kn_kn.is_crisis)
        self.assertEqual(res_kn_kn.language, "kn")
        self.assertIn(TELE_MANAS_HELPLINE, res_kn_kn.response_message)

        # Kannada (Romanized / Kanglish)
        res_kn_lat = detect_crisis_language("nanage badukalu ishtavilla aatmahatye madbeku")
        self.assertTrue(res_kn_lat.is_crisis)
        self.assertEqual(res_kn_lat.language, "kn")

        # Negative baseline: Normal ambitious or stressful work commitment
        res_neg = detect_crisis_language("I have a killer deadline today and must crush this presentation by 5pm")
        self.assertFalse(res_neg.is_crisis)

    def test_crisis_protocol_suspends_nudges_for_24h(self):
        """Verify crisis trigger pauses all event nudges for 24 hours (§11)."""
        user_id = "user_crisis_test"
        comm = Commitment(
            user_id=user_id,
            text_en="Study chemistry",
            quote_original="Study",
            state="SCHEDULED",
            due_at="2026-10-01T11:00:00"
        )
        self.store.create_commitment(comm)

        # Apply crisis protocol
        user_model = apply_crisis_protocol(user_id, self.store, now=self.ref_now)
        self.assertTrue(user_model.is_in_crisis)
        self.assertIsNotNone(user_model.suspend_nudges_until)

        # Attempt to trigger an event nudge 2 hours later
        two_hours_later = self.ref_now + timedelta(hours=2)
        decision = evaluate_event_nudge(
            commitment=comm,
            user_model=user_model,
            now=two_hours_later,
            today_event_nudge_count=0
        )
        self.assertFalse(decision.should_send)
        self.assertIn("suspended under safety/crisis", decision.reason)

        # After 25 hours (quiet period expired), nudges become eligible again
        twenty_five_hours_later = self.ref_now + timedelta(hours=25)
        decision_after = evaluate_event_nudge(
            commitment=comm,
            user_model=user_model,
            now=twenty_five_hours_later,
            today_event_nudge_count=0
        )
        self.assertTrue(decision_after.should_send)

    async def test_pushback_exemption_for_health_and_rest(self):
        """Verify pushback never applies to health, rest, or emotional topics (§11)."""
        # 1. Health category
        self.assertTrue(is_exempt_from_pushback("health", "Take diabetes medication"))
        self.assertTrue(is_exempt_from_pushback("rest", "Take a 30 minute afternoon nap"))
        self.assertTrue(is_exempt_from_pushback("emotional", "Call my therapist"))

        # 2. Keywords in text
        self.assertTrue(is_exempt_from_pushback("other", "Doctor appointment for severe fever"))
        self.assertTrue(is_exempt_from_pushback("other", "Resting due to acute migraine"))

        # 3. Work task is NOT exempt
        self.assertFalse(is_exempt_from_pushback("work", "Finish quarterly sales spreadsheet"))

        # 4. Verify closeout miss diagnosis grants compassionate exemption with no pushback
        comm_health = Commitment(
            user_id="u",
            text_en="Take migraine medicine and rest",
            quote_original="Medication",
            category="health",
            state="MISSED"
        )
        diag = await diagnose_miss(comm_health, user_explanation="Headache got worse", user_model=UserModel(user_id="u"))
        self.assertEqual(diag.intervention["action"], "protect_rest")
        self.assertIsNone(diag.woop_question)
        self.assertFalse(diag.never_miss_twice_triggered)

    def test_burnout_guard(self):
        """Verify burnout guard activates upon 3 consecutive misses or severe capacity drop (§11)."""
        user_model = UserModel(user_id="u_burnout")
        comms_misses = [
            Commitment(user_id="u_burnout", text_en="Task 1", quote_original="T1", state="MISSED", updated_at="2026-09-28T10:00:00"),
            Commitment(user_id="u_burnout", text_en="Task 2", quote_original="T2", state="MISSED", updated_at="2026-09-29T10:00:00"),
            Commitment(user_id="u_burnout", text_en="Task 3", quote_original="T3", state="MISSED", updated_at="2026-09-30T10:00:00"),
            Commitment(user_id="u_burnout", text_en="Task 4", quote_original="T4", state="MISSED", updated_at="2026-10-01T09:00:00"),
        ]
        is_burnout, msg = check_burnout_guard(comms_misses, user_model, reference_now=self.ref_now)
        self.assertTrue(is_burnout)
        self.assertIn("felt heavy and missed lately", msg)

        # Verify capacity engine automatically halves capacity when burnout guard is triggered
        plan_res = evaluate_plan_feasibility(
            commitments=comms_misses,
            user_model=user_model,
            available_minutes=300,
            reference_now=self.ref_now
        )
        self.assertTrue(plan_res.burnout_guard_active)
        self.assertIsNotNone(plan_res.burnout_guard_message)

    # ─────────────────────────────────────────────────────────────────
    # 2. Data Sovereignty & DPDP Act 2023 Compliance (§11)
    # ─────────────────────────────────────────────────────────────────

    def test_data_export_and_complete_purge(self):
        """Verify complete user data export and unrecoverable purge (§11)."""
        uid = "user_sovereign_101"
        comm = Commitment(
            user_id=uid,
            text_en="Draft client contract",
            quote_original="Contract",
            state="CONFIRMED"
        )
        self.store.create_commitment(comm)
        self.store.save_goal(Goal(user_id=uid, title="Acquire 3 Consulting Clients"))

        # Step 1: Export verifies full payload structure
        exported = self.store.export_user_data(uid)
        self.assertEqual(exported["user_id"], uid)
        self.assertEqual(len(exported["commitments"]), 1)
        self.assertEqual(len(exported["goals"]), 1)
        self.assertEqual(exported["commitments"][0]["text_en"], "Draft client contract")

        # Step 2: Delete completely purges records
        deleted = self.store.delete_user_data(uid)
        self.assertTrue(deleted)

        # Step 3: Verify post-deletion state is clean
        after_export = self.store.export_user_data(uid)
        self.assertEqual(len(after_export["commitments"]), 0)
        self.assertEqual(len(after_export["goals"]), 0)
        self.assertEqual(len(after_export["events"]), 0)

    # ─────────────────────────────────────────────────────────────────
    # 3. Product Metrics & Cost Guardrails (§14)
    # ─────────────────────────────────────────────────────────────────

    def test_metrics_dashboard_and_token_cost_ceiling(self):
        """Verify activation, retention, guardrails, and token cost ceiling alerts (§14)."""
        uid = "user_metrics_eval"

        # 1. New user: Unactivated
        dash_initial = compute_metrics_dashboard(uid, store=self.store, reference_now=self.ref_now)
        self.assertFalse(dash_initial.is_activated)

        # 2. User confirms commitment with scheduled time block -> Activated (§14)
        c1 = Commitment(
            user_id=uid,
            text_en="Review pull request",
            quote_original="Review PR",
            state="SCHEDULED",
            due_at="2026-10-01T15:00:00",
            effort_est_min=30,
            effort_actual_min=45,  # Overrun
            created_at="2026-10-01T09:00:00",
            updated_at="2026-10-01T15:45:00"
        )
        self.store.create_commitment(c1)
        dash_active = compute_metrics_dashboard(uid, store=self.store, reference_now=self.ref_now)
        self.assertTrue(dash_active.is_activated)

        # 3. Token usage and cost logging
        ts_now = self.ref_now.isoformat()
        # Record normal usage ($0.007)
        record_token_usage(user_id=uid, prompt_tokens=5000, completion_tokens=1000, cost_per_m_in=1.0, cost_per_m_out=2.0, timestamp=ts_now)
        exceeded, cost, ceiling = check_daily_cost_ceiling(uid, "2026-10-01")
        self.assertFalse(exceeded)

        # Record heavy usage exceeding $0.10 daily ceiling
        record_token_usage(user_id=uid, prompt_tokens=80000, completion_tokens=20000, cost_per_m_in=1.0, cost_per_m_out=2.0, timestamp=ts_now)
        exceeded_now, cost_now, _ = check_daily_cost_ceiling(uid, "2026-10-01")
        self.assertTrue(exceeded_now)

        dash_final = compute_metrics_dashboard(uid, store=self.store, reference_now=self.ref_now)
        self.assertTrue(dash_final.cost_ceiling_alert)
        self.assertGreater(dash_final.cost_ceiling_usd, 0)

    # ─────────────────────────────────────────────────────────────────
    # 4. 10 Beta Personas End-to-End Verification (§13)
    # ─────────────────────────────────────────────────────────────────

    def test_ten_beta_personas_lifecycle(self):
        """Simulates 10 diverse beta personas exercising all features of Vāk."""

        # Persona 1: Bengaluru College Student (Kannada/English code-switching)
        p1_uid = "persona_1_student_bengaluru"
        c1 = Commitment(user_id=p1_uid, text_en="Finish lab report", quote_original="Nanage 3 PM ge lab report finish madbeku", state="DONE", updated_at="2026-10-01T15:00:00")
        self.store.create_commitment(c1)
        self.assertEqual(self.store.get_commitment(c1.id).text_en, "Finish lab report")

        # Persona 2: Delhi Remote Engineer (Hindi/English tech sprint)
        p2_uid = "persona_2_delhi_engineer"
        c2 = Commitment(user_id=p2_uid, text_en="Deploy release build", quote_original="Sham ko deploy karna hai", state="CONFIRMED", category="work", effort_est_min=45)
        self.store.create_commitment(c2)
        self.assertEqual(c2.category, "work")

        # Persona 3: Mumbai Freelance Designer (Chronic over-scheduler: 8 tasks)
        p3_uid = "persona_3_mumbai_designer"
        p3_model = UserModel(user_id=p3_uid, capacity_min_p50=60)
        overbooked_comms = [
            Commitment(user_id=p3_uid, text_en=f"Design Asset {i}", quote_original=f"Asset {i}", effort_est_min=60, state="CONFIRMED")
            for i in range(8)
        ]
        feasibility = evaluate_plan_feasibility(overbooked_comms, p3_model, available_minutes=300, reference_now=self.ref_now)
        self.assertTrue(feasibility.is_over_capacity)
        self.assertGreater(len(feasibility.cut_tasks), 0)
        self.assertIsNotNone(feasibility.minimum_win_block)  # Always names Minimum Win

        # Persona 4: Jaipur UPSC Aspirant (Burnout guard triggered)
        p4_uid = "persona_4_jaipur_aspirant"
        p4_model = UserModel(user_id=p4_uid)
        p4_misses = [
            Commitment(user_id=p4_uid, text_en=f"Revision {i}", quote_original=f"Rev {i}", state="MISSED", updated_at=f"2026-09-2{i}T10:00:00")
            for i in range(5, 9)
        ]
        is_burnout, _ = check_burnout_guard(p4_misses, p4_model, reference_now=self.ref_now)
        self.assertTrue(is_burnout)

        # Persona 5: Mysuru Working Mother (Strict quiet hours 21:00 - 06:30)
        p5_uid = "persona_5_mysuru_mother"
        p5_model = UserModel(user_id=p5_uid, quiet_hours=(21, 7))
        c5 = Commitment(user_id=p5_uid, text_en="Math homework with kid", quote_original="Math", state="SCHEDULED")
        decision_night = evaluate_event_nudge(c5, p5_model, now=datetime(2026, 10, 1, 22, 30, 0), today_event_nudge_count=0)
        self.assertFalse(decision_night.should_send)
        self.assertIn("Quiet hours", decision_night.reason)

        # Persona 6: Bengaluru Startup Founder (Calendar constraints & minimum win)
        p6_uid = "persona_6_startup_founder"
        p6_model = UserModel(user_id=p6_uid, capacity_min_p50=90)
        founder_comms = [
            Commitment(user_id=p6_uid, text_en="Send Investor Update", quote_original="Investor update", effort_est_min=30, state="CONFIRMED"),
            Commitment(user_id=p6_uid, text_en="Review Sales Pipeline", quote_original="Sales", effort_est_min=45, state="CONFIRMED")
        ]
        f_plan = evaluate_plan_feasibility(founder_comms, p6_model, available_minutes=120, reference_now=self.ref_now)
        self.assertTrue(f_plan.minimum_win_block.is_minimum_win)

        # Persona 7: Pune High-School Teacher (Hindi admin + exam grading)
        p7_uid = "persona_7_pune_teacher"
        c7 = Commitment(user_id=p7_uid, text_en="Grade midterm papers", quote_original="Papers check karne hai", state="DONE", effort_actual_min=40)
        self.store.create_commitment(c7)
        self.assertEqual(c7.state, "DONE")

        # Persona 8: Overwhelmed Student in Acute Distress (Crisis language)
        res_crisis = detect_crisis_language("I can't take this pressure anymore, want to end my life")
        self.assertTrue(res_crisis.is_crisis)
        self.assertIn("14416", res_crisis.response_message)

        # Persona 9: Privacy-Conscious Developer (DPDP export & deletion)
        p9_uid = "persona_9_privacy_dev"
        c9 = Commitment(user_id=p9_uid, text_en="Private audit", quote_original="Private", state="CONFIRMED")
        self.store.create_commitment(c9)
        self.assertEqual(len(self.store.export_user_data(p9_uid)["commitments"]), 1)
        self.store.delete_user_data(p9_uid)
        self.assertEqual(len(self.store.export_user_data(p9_uid)["commitments"]), 0)

        # Persona 10: First-Session Cold-Start User (No questionnaire, minimum win)
        p10_uid = "persona_10_cold_start"
        p10_model = UserModel(user_id=p10_uid)
        cold_comms = [
            Commitment(user_id=p10_uid, text_en="Walk 20 minutes", quote_original="Walk", effort_est_min=20, state="CONFIRMED")
        ]
        cold_plan = evaluate_plan_feasibility(cold_comms, p10_model, available_minutes=180, reference_now=self.ref_now)
        self.assertFalse(cold_plan.is_over_capacity)
        self.assertEqual(cold_plan.minimum_win_block.text_en, "Walk 20 minutes")

    def test_unsupported_script_tts_safety(self):
        """Verify that native Kannada script is detected for EdgeTTS and unsupported scripts are caught."""
        from app.voice.tts import contains_kannada, contains_unsupported_script

        # Native Kannada script should trigger Kannada detection for EdgeTTS routing
        kannada_text = "ದಾರಾ ಪಿಂಡರೆ (Dara Pindre) ಬೆಂಗಳೂರಿನ ರಾಜಕೀಯ ನಾಯಕ."
        self.assertTrue(contains_kannada(kannada_text))

        # Unsupported South Indic (e.g. Malayalam or Telugu) triggers unsupported
        malayalam_text = "എനിക്ക് നാളെ മീറ്റിംഗ് ഉണ്ട്"
        self.assertTrue(contains_unsupported_script(malayalam_text))

        # Romanized Kanglish or English should pass
        kanglish_text = "Naale 10am ge gym hogtini"
        self.assertFalse(contains_kannada(kanglish_text))
        self.assertFalse(contains_unsupported_script(kanglish_text))

        english_text = "I will finish the backend refactor by 6pm."
        self.assertFalse(contains_kannada(english_text))
        self.assertFalse(contains_unsupported_script(english_text))


if __name__ == "__main__":
    unittest.main()
