"""
vāk — Deterministic Capacity & Feasibility Engine (§6.4)

Build Note Rules:
1. Code does time math, scheduling, counting and capacity sizing formulas.
2. available_min = free minutes inside active hours minus 10-min buffers.
3. est_actual per task = user estimate * planning_multiplier[category].
4. capacity = min(available_min * 0.6, capacity_min_p50 * 1.2). On cold start: default capacity.
5. Tasks over 50 min are split into blocks <= 50 min.
6. If sum(est_actual) > capacity: rank tasks and cut from bottom.
7. Always name a minimum win (highest-ranked task if none specified).
"""

import math
from datetime import datetime, time, timedelta
from typing import Optional, Any
from pydantic import BaseModel, Field

from app.models.commitment import Commitment, UserModel


class TaskBlock(BaseModel):
    """An individual actionable task block sized to capacity."""
    commitment_id: str
    text_en: str
    quote_original: str
    category: str
    part_index: int = 1
    total_parts: int = 1
    est_minutes: int
    est_actual_minutes: int
    is_minimum_win: bool = False
    priority_score: float = 0.0
    due_at: Optional[str] = None
    defer_count: int = 0
    goal_id: Optional[str] = None


class CapacityResult(BaseModel):
    """Feasibility check and task sizing result."""
    available_minutes: int
    capacity_minutes: int
    planned_minutes: int
    is_over_capacity: bool
    accepted_blocks: list[TaskBlock]
    cut_tasks: list[dict[str, Any]]
    minimum_win_block: Optional[TaskBlock] = None
    readback_choice_prompt: Optional[str] = None
    burnout_guard_active: bool = False
    burnout_guard_message: Optional[str] = None


def calculate_task_est_actual(
    effort_est_min: Optional[int],
    category: str,
    multipliers: dict[str, float]
) -> int:
    """Calculates realistic duration using personal category multiplier (§6.4)."""
    base_min = effort_est_min if (effort_est_min and effort_est_min > 0) else 30
    mult = multipliers.get(category, multipliers.get("other", 1.5))
    return int(math.ceil(base_min * mult))


def calculate_capacity(
    available_minutes: int,
    capacity_p50: int = 75,  # Default cold-start capacity: ~2 blocks (TUNABLE §6.3)
    cold_start: bool = False
) -> int:
    """
    Computes capacity cap: min(available_min * 0.6, capacity_min_p50 * 1.2)
    Prevents planning against ambition instead of capacity.
    """
    if available_minutes <= 0:
        return 0

    if cold_start:
        # Cold start default
        return min(int(available_minutes * 0.6), capacity_p50)

    cap_from_avail = int(available_minutes * 0.6)
    cap_from_hist = int(capacity_p50 * 1.2)
    return max(15, min(cap_from_avail, cap_from_hist))


def split_task_into_blocks(
    commitment: Commitment,
    est_actual_min: int,
    max_block_min: int = 50
) -> list[TaskBlock]:
    """
    Rule 4: Tasks over 50 min are split into blocks <= 50 min.
    """
    if est_actual_min <= max_block_min:
        return [
            TaskBlock(
                commitment_id=commitment.id,
                text_en=commitment.text_en,
                quote_original=commitment.quote_original,
                category=commitment.category or "other",
                part_index=1,
                total_parts=1,
                est_minutes=commitment.effort_est_min or 30,
                est_actual_minutes=est_actual_min,
                due_at=commitment.due_at,
                defer_count=commitment.defer_count,
                goal_id=commitment.goal_id
            )
        ]

    # Calculate number of chunks
    num_parts = int(math.ceil(est_actual_min / max_block_min))
    chunk_est = int(math.ceil(est_actual_min / num_parts))
    base_chunk_user = int(math.ceil((commitment.effort_est_min or 30) / num_parts))

    blocks = []
    for p in range(1, num_parts + 1):
        blocks.append(
            TaskBlock(
                commitment_id=commitment.id,
                text_en=f"{commitment.text_en} (Part {p}/{num_parts})",
                quote_original=commitment.quote_original,
                category=commitment.category or "other",
                part_index=p,
                total_parts=num_parts,
                est_minutes=base_chunk_user,
                est_actual_minutes=chunk_est,
                due_at=commitment.due_at,
                defer_count=commitment.defer_count,
                goal_id=commitment.goal_id
            )
        )
    return blocks


def rank_commitments(
    commitments: list[Commitment],
    user_model: UserModel,
    reference_now: datetime
) -> list[tuple[Commitment, float]]:
    """
    Ranks tasks by:
    1. Deadline urgency (closer due date gets highest score)
    2. Stated importance / goal centrality (linked goal gets bonus)
    3. Defer count (higher defer count prioritized to avoid zombie tasks)
    """
    scored = []
    for c in commitments:
        score = 0.0

        # Deadline urgency
        if c.due_at:
            try:
                due_dt = datetime.fromisoformat(c.due_at)
                hours_until = (due_dt - reference_now).total_seconds() / 3600.0
                if hours_until <= 0:
                    score += 50.0  # Overdue / due now
                elif hours_until <= 6:
                    score += 40.0  # Imminent
                elif hours_until <= 24:
                    score += 25.0  # Due today
                else:
                    score += 10.0
            except Exception:
                score += 10.0
        else:
            score += 10.0

        # Goal centrality
        if c.goal_id:
            score += 20.0

        # Anti-zombie defer priority (§4: deferred tasks must be resolved)
        score += min(c.defer_count * 10.0, 30.0)

        scored.append((c, score))

    # Sort descending by score
    scored.sort(key=lambda x: x[1], reverse=True)
    return scored


def evaluate_plan_feasibility(
    commitments: list[Commitment],
    user_model: UserModel,
    available_minutes: int,
    reference_now: Optional[datetime] = None,
    preferred_minimum_win_id: Optional[str] = None
) -> CapacityResult:
    """
    Full deterministic feasibility check:
    - Calculates available capacity
    - Applies personal multipliers
    - Splits long tasks (>50 min)
    - Trims over-capacity tasks from bottom
    - Names minimum win
    """
    if reference_now is None:
        reference_now = datetime.now()

    # 1. Capacity Cap
    cold_start = len(user_model.completion_rates) < 3
    cap_min = calculate_capacity(
        available_minutes=available_minutes,
        capacity_p50=user_model.capacity_min_p50,
        cold_start=cold_start
    )

    # 1b. Burnout Guard (§11): Protect user when consecutive misses or capacity drop occurs
    from app.safety.crisis import check_burnout_guard
    is_burnout, burnout_msg = check_burnout_guard(commitments, user_model, reference_now)
    if is_burnout:
        cap_min = max(30, int(cap_min * 0.5))

    # 2. Rank commitments
    ranked_tuples = rank_commitments(commitments, user_model, reference_now)

    # 3. Size and split into blocks
    all_blocks: list[TaskBlock] = []
    for comm, score in ranked_tuples:
        cat = comm.category or "other"
        est_actual = calculate_task_est_actual(comm.effort_est_min, cat, user_model.planning_multipliers)
        task_blocks = split_task_into_blocks(comm, est_actual)
        for b in task_blocks:
            b.priority_score = score
        all_blocks.extend(task_blocks)

    # 4. Fit into capacity (rule 5: if sum > capacity, cut from bottom)
    accepted_blocks: list[TaskBlock] = []
    cut_tasks: list[dict[str, Any]] = []
    current_planned_min = 0

    for b in all_blocks:
        if current_planned_min + b.est_actual_minutes <= cap_min:
            accepted_blocks.append(b)
            current_planned_min += b.est_actual_minutes
        else:
            # Over capacity: record as cut task
            cut_tasks.append({
                "commitment_id": b.commitment_id,
                "text_en": b.text_en,
                "est_actual_minutes": b.est_actual_minutes,
                "choices": [
                    f"Move to tomorrow",
                    f"Shrink to 15-minute version"
                ]
            })

    # If even the first block exceeds cap, allow at least the top block or minimum win
    if not accepted_blocks and all_blocks:
        top_block = all_blocks[0]
        accepted_blocks.append(top_block)
        current_planned_min = top_block.est_actual_minutes
        if cut_tasks and cut_tasks[0]["commitment_id"] == top_block.commitment_id:
            cut_tasks.pop(0)

    # 5. Rule 6: Always name a minimum win
    min_win_block = None
    if preferred_minimum_win_id:
        for b in accepted_blocks:
            if b.commitment_id == preferred_minimum_win_id:
                b.is_minimum_win = True
                min_win_block = b
                break

    if min_win_block is None and accepted_blocks:
        # Highest-ranked accepted block becomes minimum win
        accepted_blocks[0].is_minimum_win = True
        min_win_block = accepted_blocks[0]

    # 6. Readback choice prompt if tasks were cut
    choice_prompt = None
    if cut_tasks:
        hours_cap = cap_min / 60.0
        kept_names = ", ".join([b.text_en for b in accepted_blocks[:2]])
        cut_names = ", ".join([c["text_en"] for c in cut_tasks[:2]])
        choice_prompt = (
            f"Today fits about {hours_cap:.1f} hours of focused work. "
            f"I'd keep: {kept_names}. Should we move {cut_names} to tomorrow, or shrink to 15 min?"
        )

    return CapacityResult(
        available_minutes=available_minutes,
        capacity_minutes=cap_min,
        planned_minutes=current_planned_min,
        is_over_capacity=len(cut_tasks) > 0,
        accepted_blocks=accepted_blocks,
        cut_tasks=cut_tasks,
        minimum_win_block=min_win_block,
        readback_choice_prompt=choice_prompt,
        burnout_guard_active=is_burnout,
        burnout_guard_message=burnout_msg,
    )
