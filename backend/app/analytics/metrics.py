"""
vāk — Metrics & Cost Guardrail Engine (§14)

Build Note §14 Requirements:
1. Activation: First session ends with >=1 confirmed commitment and a scheduled block.
2. Retention: D1 / D7 / D14 return.
3. North Star: Commitments completed per active user per week.
4. Guardrails:
   - False-commitment rate (user rejects in confirm step)
   - Nudge mute / 'stop' rate
   - Plan overrun rate
   - Weekly-report open rate
5. Token and cost logging:
   - Log tokens and cost per user per day.
   - Set a daily cost ceiling (TUNABLE, default $0.10/user/day) and alert when exceeded.
"""

from collections import defaultdict
from datetime import datetime, date, timedelta
from typing import Optional, Any
from pydantic import BaseModel, Field

from app.models.commitment import Commitment, CommitmentEvent, UserModel
from app.storage.commitment_store import CommitmentStore, get_commitment_store
from app.config import settings


class TokenUsageLog(BaseModel):
    user_id: str
    timestamp: str = Field(default_factory=lambda: datetime.now().isoformat())
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    provider: str
    model: str
    estimated_cost_usd: float


class MetricsDashboard(BaseModel):
    user_id: Optional[str] = None
    is_activated: bool
    activation_detail: str
    north_star_completed_per_week: float
    retention_days_active: list[str]
    retention_d1_return: bool
    retention_d7_return: bool
    retention_d14_return: bool
    false_commitment_rate_pct: float
    nudge_stop_rate_pct: float
    plan_overrun_rate_pct: float
    daily_token_usage: dict[str, int]
    daily_cost_usd: dict[str, float]
    cost_ceiling_usd: float
    cost_ceiling_alert: bool


# Ephemeral in-memory token ledger (in production can back to SQLite table)
_USAGE_LEDGER: list[TokenUsageLog] = []


def record_token_usage(
    user_id: str,
    prompt_tokens: int,
    completion_tokens: int,
    provider: str = "groq",
    model: str = "qwen/qwen3.8-27b",
    cost_per_m_in: float = 0.0,
    cost_per_m_out: float = 0.0,
    timestamp: Optional[str] = None,
) -> TokenUsageLog:
    """
    Logs LLM token usage and calculates USD cost.
    Groq free tier defaults to $0.00 cost per token.
    """
    total = prompt_tokens + completion_tokens
    cost = (prompt_tokens / 1_000_000.0) * cost_per_m_in + (completion_tokens / 1_000_000.0) * cost_per_m_out

    ts = timestamp or datetime.now().isoformat()
    log_entry = TokenUsageLog(
        user_id=user_id,
        timestamp=ts,
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        total_tokens=total,
        provider=provider,
        model=model,
        estimated_cost_usd=round(cost, 6)
    )
    _USAGE_LEDGER.append(log_entry)
    return log_entry


def get_user_daily_cost(user_id: str, target_date_iso: Optional[str] = None) -> float:
    """Computes total estimated USD cost for a user on a given date."""
    if target_date_iso is None:
        target_date_iso = date.today().isoformat()

    total_cost = 0.0
    for entry in _USAGE_LEDGER:
        if entry.user_id == user_id and entry.timestamp.startswith(target_date_iso):
            total_cost += entry.estimated_cost_usd
    return round(total_cost, 6)


def check_daily_cost_ceiling(user_id: str, target_date_iso: Optional[str] = None) -> tuple[bool, float, float]:
    """
    Checks if a user has exceeded the daily cost ceiling (§14).
    Returns (exceeded, current_cost_usd, ceiling_usd).
    """
    ceiling = settings.daily_cost_ceiling_usd
    current_cost = get_user_daily_cost(user_id, target_date_iso)
    exceeded = current_cost >= ceiling
    return exceeded, current_cost, ceiling


def compute_metrics_dashboard(
    user_id: str,
    store: Optional[CommitmentStore] = None,
    reference_now: Optional[datetime] = None
) -> MetricsDashboard:
    """
    Computes all §14 product metrics, guardrails, and token costs for a user.
    """
    if store is None:
        store = get_commitment_store()
    if reference_now is None:
        reference_now = datetime.now()

    commitments = store.list_commitments(user_id=user_id)
    events = store.get_event_history(user_id=user_id)

    # 1. Activation (§14): First session ends with >=1 confirmed commitment and a scheduled block
    confirmed_or_done = [c for c in commitments if c.state in ("CONFIRMED", "SHARPENED", "SCHEDULED", "IN_WINDOW", "DONE")]
    has_scheduled_block = any(c.due_at is not None for c in confirmed_or_done)
    is_activated = len(confirmed_or_done) >= 1 and has_scheduled_block
    act_detail = (
        f"Activated ({len(confirmed_or_done)} commitments confirmed with scheduled blocks)"
        if is_activated else
        f"Not yet activated ({len(confirmed_or_done)} confirmed, scheduling pending)"
    )

    # 2. Retention (§14): D1 / D7 / D14 return
    active_dates = set()
    for e in events:
        active_dates.add(e.ts[:10])
    for c in commitments:
        active_dates.add(c.created_at[:10])
        active_dates.add(c.updated_at[:10])

    sorted_dates = sorted(list(active_dates))
    first_date_dt = datetime.fromisoformat(sorted_dates[0]).date() if sorted_dates else reference_now.date()

    d1_return = any((datetime.fromisoformat(d).date() - first_date_dt).days == 1 for d in sorted_dates)
    d7_return = any(6 <= (datetime.fromisoformat(d).date() - first_date_dt).days <= 8 for d in sorted_dates)
    d14_return = any(13 <= (datetime.fromisoformat(d).date() - first_date_dt).days <= 15 for d in sorted_dates)

    # 3. North Star (§14): Commitments completed per active user per week
    seven_days_ago = (reference_now - timedelta(days=7)).isoformat()
    completed_past_week = sum(
        1 for c in commitments
        if c.state == "DONE" and c.updated_at >= seven_days_ago
    )

    # 4. Guardrails (§14)
    # 4a. False-commitment rate (user rejects in confirm step)
    confirm_events = [e for e in events if e.type in ("confirm", "reject")]
    reject_events = [e for e in confirm_events if e.type == "reject"]
    false_comm_rate = (len(reject_events) / len(confirm_events) * 100.0) if confirm_events else 0.0

    # 4b. Nudge stop rate
    nudge_events = [e for e in events if "nudge" in str(e.type)]
    stop_events = [e for e in nudge_events if "stop" in str(e.type) or "backoff" in str(e.type)]
    nudge_stop_rate = (len(stop_events) / len(nudge_events) * 100.0) if nudge_events else 0.0

    # 4c. Plan overrun rate (actual minutes > estimated minutes)
    overrun_count = 0
    evaluated_count = 0
    for c in commitments:
        if c.state == "DONE" and c.effort_actual_min and c.effort_est_min:
            evaluated_count += 1
            if c.effort_actual_min > c.effort_est_min:
                overrun_count += 1
    plan_overrun_rate = (overrun_count / evaluated_count * 100.0) if evaluated_count else 0.0

    # 5. Token Usage & Cost
    daily_tokens: dict[str, int] = defaultdict(int)
    daily_costs: dict[str, float] = defaultdict(float)
    for u in _USAGE_LEDGER:
        if u.user_id == user_id:
            day_str = u.timestamp[:10]
            daily_tokens[day_str] += u.total_tokens
            daily_costs[day_str] = round(daily_costs[day_str] + u.estimated_cost_usd, 6)

    today_str = reference_now.date().isoformat()
    ceiling_alert, today_cost, ceiling_val = check_daily_cost_ceiling(user_id, today_str)

    return MetricsDashboard(
        user_id=user_id,
        is_activated=is_activated,
        activation_detail=act_detail,
        north_star_completed_per_week=float(completed_past_week),
        retention_days_active=sorted_dates,
        retention_d1_return=d1_return,
        retention_d7_return=d7_return,
        retention_d14_return=d14_return,
        false_commitment_rate_pct=round(false_comm_rate, 1),
        nudge_stop_rate_pct=round(nudge_stop_rate, 1),
        plan_overrun_rate_pct=round(plan_overrun_rate, 1),
        daily_token_usage=dict(daily_tokens),
        daily_cost_usd=dict(daily_costs),
        cost_ceiling_usd=ceiling_val,
        cost_ceiling_alert=ceiling_alert
    )
