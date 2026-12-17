"""
vāk — Passive Profiler & Statistics Engine (§6.3, §6.8)

Build Note Rules:
1. No questionnaires. Infer from conversation and behavior.
2. Version 1 is plain statistics, no ML: rolling medians, per-bucket completion rates, planning multipliers.
3. Realistic capacity: median completed minutes/day, last 14 days (P50).
4. Peak window (chronotype): timestamps of completed tasks.
5. Goal clustering: >=3 commitments sharing a goal_hint becomes a goal hypothesis.
6. WIP limit: max 3 active goals (TUNABLE §6.3). Extras go to parked.
"""

import math
from collections import defaultdict
from datetime import datetime, date, timedelta
from typing import Optional, Any
from pydantic import BaseModel, Field

from app.models.commitment import Commitment, UserModel, Goal


class PassiveProfileStats(BaseModel):
    is_calibrated: bool
    data_points_count: int
    required_data_points: int = 7
    capacity_p50_minutes: int
    peak_window_hours: tuple[int, int]
    peak_window_label: str
    estimation_multipliers: dict[str, float]
    completion_rates: dict[str, float]
    top_blockers: list[tuple[str, int]]
    goal_hypotheses: list[dict[str, Any]]


def compute_capacity_p50(
    commitments: list[Commitment],
    reference_now: datetime,
    days: int = 14,
    default_p50: int = 75,
) -> tuple[int, bool]:
    """
    Computes rolling median completed minutes per day over past 14 days (§6.3).
    Returns (p50_minutes, is_calibrated).
    """
    cutoff = (reference_now - timedelta(days=days)).isoformat()
    daily_minutes: dict[str, int] = defaultdict(int)
    completed_count = 0

    for c in commitments:
        if c.state == "DONE" and c.updated_at >= cutoff:
            day_str = c.updated_at[:10]
            # Use actual minutes if logged, else user estimated minutes
            mins = c.effort_actual_min or c.effort_est_min or 30
            daily_minutes[day_str] += mins
            completed_count += 1

    if len(daily_minutes) < 3:
        # Fewer than 3 days of data: uncalibrated cold start
        return default_p50, False

    values = sorted(daily_minutes.values())
    mid = len(values) // 2
    if len(values) % 2 == 1:
        median_val = values[mid]
    else:
        median_val = int((values[mid - 1] + values[mid]) / 2)

    return max(30, median_val), True


def compute_chronotype_peak(
    commitments: list[Commitment]
) -> tuple[tuple[int, int], str]:
    """
    Infers peak energy window from timestamps of completed tasks (§6.3).
    Morning: 08:00 - 12:00
    Afternoon: 13:00 - 17:00
    Evening: 18:00 - 22:00
    """
    buckets = {"morning": 0, "afternoon": 0, "evening": 0}

    for c in commitments:
        if c.state == "DONE" and c.updated_at:
            try:
                dt = datetime.fromisoformat(c.updated_at)
                hr = dt.hour
                if 6 <= hr < 12:
                    buckets["morning"] += 1
                elif 12 <= hr < 17:
                    buckets["afternoon"] += 1
                elif 17 <= hr < 23:
                    buckets["evening"] += 1
            except Exception:
                pass

    total = sum(buckets.values())
    if total < 3:
        # Default cold start peak window: morning (9am - 12pm)
        return (9, 12), "morning"

    best_bucket = max(buckets, key=buckets.get)
    if best_bucket == "morning":
        return (9, 12), "morning"
    elif best_bucket == "afternoon":
        return (13, 16), "afternoon"
    else:
        return (18, 21), "evening"


def compute_estimation_multipliers(
    commitments: list[Commitment],
    default_multipliers: Optional[dict[str, float]] = None
) -> dict[str, float]:
    """
    Calculates personal time multiplier per category based on estimated vs actual minutes (§6.3).
    """
    if default_multipliers is None:
        default_multipliers = {
            "study": 1.5,
            "work": 1.5,
            "health": 1.2,
            "social": 1.2,
            "admin": 1.3,
            "creative": 1.6,
            "other": 1.5
        }

    category_ratios: dict[str, list[float]] = defaultdict(list)

    for c in commitments:
        if c.state == "DONE" and c.effort_est_min and c.effort_actual_min:
            cat = c.category or "other"
            if c.effort_est_min > 0:
                ratio = c.effort_actual_min / float(c.effort_est_min)
                category_ratios[cat].append(ratio)

    updated = dict(default_multipliers)
    for cat, ratios in category_ratios.items():
        if len(ratios) >= 2:
            # Average ratio bounded between 1.0 and 2.5
            avg_ratio = sum(ratios) / len(ratios)
            updated[cat] = round(max(1.0, min(avg_ratio, 2.5)), 2)

    return updated


def detect_top_blockers(commitments: list[Commitment]) -> list[tuple[str, int]]:
    """
    Extracts top diagnosed root-cause blockers from missed tasks (§7.2, §8).
    """
    counts: dict[str, int] = defaultdict(int)
    for c in commitments:
        if c.miss_reason:
            counts[c.miss_reason] += 1
    return sorted(counts.items(), key=lambda x: x[1], reverse=True)[:5]


def detect_goal_hypotheses(
    commitments: list[Commitment],
    existing_goals: list[Goal],
    wip_limit: int = 3,
) -> list[dict[str, Any]]:
    """
    Passive goal detection (§6.3):
    - Commitment cluster: >= 3 commitments sharing a goal_hint or common topic
    - WIP limit: max 3 active goals. Extras flagged for parking.
    """
    existing_titles = {g.title.lower() for g in existing_goals}
    active_count = sum(1 for g in existing_goals if g.status == "active")

    hint_counts: dict[str, list[Commitment]] = defaultdict(list)
    for c in commitments:
        hint = c.goal_id or c.category
        # Extract hint from text if no explicit hint
        if not hint or hint == "other":
            words = [w.lower() for w in c.text_en.split() if len(w) > 4]
            if words:
                hint = words[0]
            else:
                hint = "general"
        hint_counts[hint].append(c)

    hypotheses = []
    for hint, comms in hint_counts.items():
        if len(comms) >= 3 and hint.lower() not in existing_titles:
            is_over_wip = active_count >= wip_limit
            prompt = (
                f"You have completed {len(comms)} commitments related to '{hint.title()}'. "
                f"Turn this into an active goal, or park it for someday?"
                if not is_over_wip else
                f"You have completed {len(comms)} commitments on '{hint.title()}'. "
                f"You have {active_count} active goals (max {wip_limit}). Park this under Someday?"
            )
            hypotheses.append({
                "suggested_title": hint.title(),
                "commitment_count": len(comms),
                "is_over_wip_limit": is_over_wip,
                "evidence_quotes": [c.quote_original for c in comms[:3]],
                "surface_prompt": prompt
            })

    return hypotheses


def update_user_model_stats(
    user_model: UserModel,
    commitments: list[Commitment],
    reference_now: datetime,
) -> UserModel:
    """
    Recalculates passive user profile statistics after close-out sessions (§6.8).
    Updates capacity P50, multipliers, and chronotype peak.
    """
    p50, is_calibrated = compute_capacity_p50(commitments, reference_now)
    if is_calibrated:
        user_model.capacity_min_p50 = p50

    multipliers = compute_estimation_multipliers(commitments, user_model.planning_multipliers)
    user_model.planning_multipliers = multipliers

    # Category completion rates
    cat_done = defaultdict(int)
    cat_total = defaultdict(int)
    for c in commitments:
        if c.state in ("DONE", "MISSED", "DIAGNOSED"):
            cat = c.category or "other"
            cat_total[cat] += 1
            if c.state == "DONE":
                cat_done[cat] += 1

    rates = {}
    for cat, total in cat_total.items():
        if total > 0:
            rates[cat] = round(cat_done[cat] / total, 2)
    user_model.completion_rates = rates

    return user_model


def get_passive_profile_stats(
    commitments: list[Commitment],
    user_model: UserModel,
    reference_now: Optional[datetime] = None,
) -> PassiveProfileStats:
    """
    Assembles comprehensive passive profile statistics and goal hypotheses (§6.3, §6.8).
    """
    if reference_now is None:
        reference_now = datetime.now()

    p50, is_calibrated = compute_capacity_p50(commitments, reference_now)
    peak_hours, peak_label = compute_chronotype_peak(commitments)
    multipliers = compute_estimation_multipliers(commitments, user_model.planning_multipliers)
    blockers = detect_top_blockers(commitments)
    goals = detect_goal_hypotheses(commitments, user_model.goals)

    cat_done = defaultdict(int)
    cat_total = defaultdict(int)
    for c in commitments:
        if c.state in ("DONE", "MISSED", "DIAGNOSED"):
            cat = c.category or "other"
            cat_total[cat] += 1
            if c.state == "DONE":
                cat_done[cat] += 1

    rates = {}
    for cat, total in cat_total.items():
        if total > 0:
            rates[cat] = round(cat_done[cat] / total, 2)

    return PassiveProfileStats(
        is_calibrated=is_calibrated,
        data_points_count=len(commitments),
        capacity_p50_minutes=p50,
        peak_window_hours=peak_hours,
        peak_window_label=peak_label,
        estimation_multipliers=multipliers,
        completion_rates=rates,
        top_blockers=blockers,
        goal_hypotheses=goals,
    )

