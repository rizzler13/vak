"""
vāk — Weekly Report & Micro-Experiment Engine (§8)

The core engagement loop of Vāk:
1. Say-Do Rate (done / confirmed) against user's own baseline, never moralizing or absolute.
2. Receipts: Replays the user's own words ("On Tuesday you said: 'Finish draft'. Done.").
3. Surprising Pattern: One concrete behavioral pattern derived from real numbers.
4. Micro-Experiment: One testable change for the upcoming week (e.g. "Move study blocks to 7 AM").
5. Honest Empty State: Shows calibration progress for new users (no fake numbers!).
"""

from collections import defaultdict
from datetime import datetime, timedelta
from typing import Optional, Any
from pydantic import BaseModel, Field

from app.models.commitment import Commitment, UserModel
from app.storage.commitment_store import CommitmentStore


class WeeklyReceipt(BaseModel):
    date_spoken: str
    quote_original: str
    text_en: str
    status: str = "Done"


class WeeklyReport(BaseModel):
    user_id: str
    week_start: str
    week_end: str
    is_calibrated: bool
    calibrating_notice: Optional[str] = None
    say_do_rate_pct: float
    baseline_say_do_rate_pct: Optional[float] = None
    confirmed_count: int
    done_count: int
    missed_count: int
    receipts: list[WeeklyReceipt]
    surprising_pattern: Optional[str] = None
    micro_experiment: Optional[str] = None
    never_miss_twice_saves: int = 0


def generate_weekly_report(
    user_id: str,
    commitments: list[Commitment],
    user_model: UserModel,
    reference_now: Optional[datetime] = None,
    min_sessions_for_calibration: int = 5
) -> WeeklyReport:
    """
    Generates weekly pattern report backed strictly by real numbers (§8).
    Returns honest calibrating state if fewer than min_sessions_for_calibration tasks exist.
    """
    if reference_now is None:
        reference_now = datetime.now()

    week_start_dt = reference_now - timedelta(days=7)
    week_start_iso = week_start_dt.date().isoformat()
    week_end_iso = reference_now.date().isoformat()

    # Filter commitments for this past week
    week_comms = [
        c for c in commitments
        if c.created_at >= week_start_iso or (c.updated_at and c.updated_at >= week_start_iso)
    ]

    confirmed = [c for c in week_comms if c.state in ("CONFIRMED", "SHARPENED", "SCHEDULED", "IN_WINDOW", "DONE", "MISSED", "DIAGNOSED")]
    done = [c for c in week_comms if c.state == "DONE"]
    missed = [c for c in week_comms if c.state in ("MISSED", "DIAGNOSED")]

    total_evaluated = len(done) + len(missed)
    say_do_rate = (len(done) / max(len(confirmed), 1)) * 100.0 if confirmed else 0.0

    # 1. Honest Empty State Check (§8, §13)
    if total_evaluated < min_sessions_for_calibration:
        return WeeklyReport(
            user_id=user_id,
            week_start=week_start_iso,
            week_end=week_end_iso,
            is_calibrated=False,
            calibrating_notice=(
                f"Calibrating your baseline: {total_evaluated} of {min_sessions_for_calibration} "
                f"sessions closed this week. Weekly patterns unlock once 5 tasks are completed."
            ),
            say_do_rate_pct=round(say_do_rate, 1),
            confirmed_count=len(confirmed),
            done_count=len(done),
            missed_count=len(missed),
            receipts=[],
            surprising_pattern=None,
            micro_experiment=None
        )

    # 2. Receipts: Replay user's own words (§8)
    receipts = []
    for c in done[:5]:
        dt_str = c.created_at[:10] if c.created_at else "Earlier this week"
        receipts.append(WeeklyReceipt(
            date_spoken=dt_str,
            quote_original=c.quote_original,
            text_en=c.text_en,
            status="Done"
        ))

    # 3. Detect Surprising Pattern from real numbers (§8)
    # Compare Morning vs Evening completion
    morning_done = 0
    morning_total = 0
    evening_done = 0
    evening_total = 0

    for c in (done + missed):
        if c.updated_at:
            try:
                hr = datetime.fromisoformat(c.updated_at).hour
                if 6 <= hr < 13:
                    morning_total += 1
                    if c.state == "DONE":
                        morning_done += 1
                elif 17 <= hr < 24:
                    evening_total += 1
                    if c.state == "DONE":
                        evening_done += 1
            except Exception:
                pass

    surprising_pattern = None
    micro_experiment = None

    if morning_total >= 2 and evening_total >= 2:
        m_rate = int((morning_done / morning_total) * 100)
        e_rate = int((evening_done / evening_total) * 100)
        if abs(m_rate - e_rate) >= 20:
            if m_rate > e_rate:
                surprising_pattern = (
                    f"You finish {m_rate}% of morning tasks ({morning_done}/{morning_total}), "
                    f"but only {e_rate}% of evening tasks ({evening_done}/{evening_total})."
                )
                micro_experiment = (
                    "Micro-Experiment for next week: Shift your highest-priority focus block "
                    "to 8:30 AM before classes/meetings start."
                )
            else:
                surprising_pattern = (
                    f"You finish {e_rate}% of evening tasks ({evening_done}/{evening_total}), "
                    f"compared to {m_rate}% in the morning ({morning_done}/{morning_total})."
                )
                micro_experiment = (
                    "Micro-Experiment for next week: Protect an uninterrupted 7:00 PM evening slot "
                    "for your core cognitive work."
                )

    # Fallback to category estimation pattern if time disparity is small
    if not surprising_pattern:
        for cat, mult in user_model.planning_multipliers.items():
            if mult >= 1.6:
                surprising_pattern = (
                    f"Tasks in '{cat}' take about {mult:.1f}× your original estimate. "
                    f"You're planning against ambition rather than capacity in this area."
                )
                micro_experiment = (
                    f"Micro-Experiment for next week: Cut '{cat}' planned blocks to 25 minutes, "
                    f"and stop at the timer to calibrate your pacing."
                )
                break

    if not surprising_pattern:
        surprising_pattern = (
            f"You maintained a solid {say_do_rate:.0f}% Say-Do rate across {len(confirmed)} commitments this week."
        )
        micro_experiment = "Micro-Experiment for next week: Protect one full rest day with zero scheduled tasks."

    # Baseline comparison (previous rate)
    baseline_rate = sum(user_model.completion_rates.values()) / max(len(user_model.completion_rates), 1) * 100.0 if user_model.completion_rates else None

    return WeeklyReport(
        user_id=user_id,
        week_start=week_start_iso,
        week_end=week_end_iso,
        is_calibrated=True,
        say_do_rate_pct=round(say_do_rate, 1),
        baseline_say_do_rate_pct=round(baseline_rate, 1) if baseline_rate else None,
        confirmed_count=len(confirmed),
        done_count=len(done),
        missed_count=len(missed),
        receipts=receipts,
        surprising_pattern=surprising_pattern,
        micro_experiment=micro_experiment
    )
