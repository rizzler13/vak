"""
vāk — Deterministic Slot Scheduler (§6.5 step 2)

Build Note Rules:
1. Code does time math and scheduling.
2. Places blocks into free slots: hard tasks in peak window, small tasks in gaps.
3. 10-minute buffers included between blocks.
4. Tentative until user confirms.
5. Never overlaps fixed constraints or existing events.
6. Never exceeds available capacity.
"""

from datetime import datetime, date, time, timedelta
from typing import Optional, Any
from pydantic import BaseModel, Field

from app.planner.capacity import TaskBlock, CapacityResult
from app.planner.llm_sharpen import SharpenedTaskHook


class TimeInterval(BaseModel):
    """A start and end time interval."""
    start_time: datetime
    end_time: datetime

    @property
    def duration_minutes(self) -> int:
        return int((self.end_time - self.start_time).total_seconds() / 60.0)


class ScheduledBlock(BaseModel):
    """A scheduled block with attached behavioral hooks."""
    commitment_id: str
    text_en: str
    part_index: int = 1
    total_parts: int = 1
    start_time: str  # ISO 8601
    end_time: str    # ISO 8601
    duration_minutes: int
    is_minimum_win: bool = False
    is_tentative: bool = True
    first_step_2min: Optional[str] = None
    if_then: Optional[str] = None
    fallback_min_version: Optional[str] = None


class DayPlan(BaseModel):
    """Complete day plan ready for readback and calendar synchronization."""
    date_iso: str
    total_planned_minutes: int
    capacity_minutes: int
    available_minutes: int
    blocks: list[ScheduledBlock]
    minimum_win_task: Optional[str] = None
    choice_prompt: Optional[str] = None
    readback_message: str


def compute_free_slots(
    day_start: datetime,
    day_end: datetime,
    busy_intervals: list[TimeInterval],
    buffer_min: int = 10,
) -> list[TimeInterval]:
    """
    Computes available free time slots between day_start and day_end,
    excluding busy intervals and enforcing buffer_min around them.
    """
    if day_end <= day_start:
        return []

    # Filter and clip busy intervals to [day_start, day_end]
    clipped_busy = []
    for b in busy_intervals:
        s = max(day_start, b.start_time)
        e = min(day_end, b.end_time)
        if e > s:
            clipped_busy.append(TimeInterval(start_time=s, end_time=e))

    # Sort busy intervals chronologically
    clipped_busy.sort(key=lambda x: x.start_time)

    # Merge overlapping or touching busy intervals
    merged_busy: list[TimeInterval] = []
    for b in clipped_busy:
        if not merged_busy:
            merged_busy.append(b)
        else:
            prev = merged_busy[-1]
            if b.start_time <= prev.end_time:
                merged_busy[-1] = TimeInterval(
                    start_time=prev.start_time,
                    end_time=max(prev.end_time, b.end_time)
                )
            else:
                merged_busy.append(b)

    # Derive free slots between busy intervals
    free_slots: list[TimeInterval] = []
    curr = day_start

    for b in merged_busy:
        if b.start_time > curr:
            slot_duration = int((b.start_time - curr).total_seconds() / 60.0)
            if slot_duration >= 15:  # Minimum usable slot
                free_slots.append(TimeInterval(start_time=curr, end_time=b.start_time))
        # Advance current pointer past busy block + buffer
        curr = max(curr, b.end_time + timedelta(minutes=buffer_min))

    # Final slot until day_end
    if curr < day_end:
        slot_duration = int((day_end - curr).total_seconds() / 60.0)
        if slot_duration >= 15:
            free_slots.append(TimeInterval(start_time=curr, end_time=day_end))

    return free_slots


def schedule_day_plan(
    capacity_result: CapacityResult,
    target_date: date,
    active_hours: tuple[int, int] = (8, 22),
    peak_window: tuple[int, int] = (9, 12),
    busy_intervals: Optional[list[TimeInterval]] = None,
    sharpened_hooks: Optional[dict[str, SharpenedTaskHook]] = None,
    tz_info = None,
    buffer_min: int = 10,
) -> DayPlan:
    """
    Deterministic placement of task blocks into free slots:
    - Hard tasks placed in peak window
    - Small tasks in remaining gaps
    - 10-minute buffers between blocks
    - Property guarantees: no overlaps, respects capacity
    """
    if busy_intervals is None:
        busy_intervals = []
    if sharpened_hooks is None:
        sharpened_hooks = {}

    day_start = datetime.combine(target_date, time(hour=active_hours[0], minute=0), tzinfo=tz_info)
    day_end = datetime.combine(target_date, time(hour=active_hours[1], minute=0), tzinfo=tz_info)

    free_slots = compute_free_slots(day_start, day_end, busy_intervals, buffer_min=buffer_min)

    # Sort blocks: Minimum win / hardest first, then others
    blocks_to_schedule = list(capacity_result.accepted_blocks)
    blocks_to_schedule.sort(key=lambda b: (not b.is_minimum_win, -b.est_actual_minutes))

    scheduled: list[ScheduledBlock] = []
    total_planned = 0

    peak_start = datetime.combine(target_date, time(hour=peak_window[0], minute=0), tzinfo=tz_info)
    peak_end = datetime.combine(target_date, time(hour=peak_window[1], minute=0), tzinfo=tz_info)

    for block in blocks_to_schedule:
        duration = block.est_actual_minutes
        placed = False

        # If it's a minimum win or hard task (>30m), try placing in peak window first
        if block.is_minimum_win or duration >= 30:
            for i, slot in enumerate(free_slots):
                # Check overlap with peak window
                slot_peak_start = max(slot.start_time, peak_start)
                slot_peak_end = min(slot.end_time, peak_end)
                if (slot_peak_end - slot_peak_start).total_seconds() >= duration * 60:
                    b_start = slot_peak_start
                    b_end = b_start + timedelta(minutes=duration)
                    scheduled.append(
                        _create_scheduled_block(block, b_start, b_end, sharpened_hooks.get(block.commitment_id))
                    )
                    total_planned += duration
                    placed = True
                    # Update free slots
                    free_slots = _consume_slot(free_slots, b_start, b_end, buffer_min)
                    break

        # Standard placement in earliest available slot
        if not placed:
            for i, slot in enumerate(free_slots):
                if slot.duration_minutes >= duration:
                    b_start = slot.start_time
                    b_end = b_start + timedelta(minutes=duration)
                    scheduled.append(
                        _create_scheduled_block(block, b_start, b_end, sharpened_hooks.get(block.commitment_id))
                    )
                    total_planned += duration
                    placed = True
                    free_slots = _consume_slot(free_slots, b_start, b_end, buffer_min)
                    break

    # Sort scheduled blocks chronologically by start time
    scheduled.sort(key=lambda b: b.start_time)

    # Build readback message
    min_win_title = capacity_result.minimum_win_block.text_en if capacity_result.minimum_win_block else None
    readback_msg = format_day_plan_readback(scheduled, capacity_result.readback_choice_prompt)

    return DayPlan(
        date_iso=target_date.isoformat(),
        total_planned_minutes=total_planned,
        capacity_minutes=capacity_result.capacity_minutes,
        available_minutes=capacity_result.available_minutes,
        blocks=scheduled,
        minimum_win_task=min_win_title,
        choice_prompt=capacity_result.readback_choice_prompt,
        readback_message=readback_msg
    )


def _consume_slot(
    slots: list[TimeInterval],
    block_start: datetime,
    block_end: datetime,
    buffer_min: int
) -> list[TimeInterval]:
    """Updates free slots after placing a block + buffer."""
    new_slots = []
    block_end_with_buf = block_end + timedelta(minutes=buffer_min)

    for slot in slots:
        if slot.end_time <= block_start or slot.start_time >= block_end_with_buf:
            new_slots.append(slot)
        else:
            # Slot is split
            if slot.start_time < block_start:
                if int((block_start - slot.start_time).total_seconds() / 60.0) >= 15:
                    new_slots.append(TimeInterval(start_time=slot.start_time, end_time=block_start))
            if slot.end_time > block_end_with_buf:
                if int((slot.end_time - block_end_with_buf).total_seconds() / 60.0) >= 15:
                    new_slots.append(TimeInterval(start_time=block_end_with_buf, end_time=slot.end_time))

    new_slots.sort(key=lambda s: s.start_time)
    return new_slots


def _create_scheduled_block(
    block: TaskBlock,
    start: datetime,
    end: datetime,
    hook: Optional[SharpenedTaskHook]
) -> ScheduledBlock:
    return ScheduledBlock(
        commitment_id=block.commitment_id,
        text_en=block.text_en,
        part_index=block.part_index,
        total_parts=block.total_parts,
        start_time=start.isoformat(),
        end_time=end.isoformat(),
        duration_minutes=block.est_actual_minutes,
        is_minimum_win=block.is_minimum_win,
        is_tentative=True,
        first_step_2min=hook.first_step_2min if hook else None,
        if_then=hook.if_then if hook else None,
        fallback_min_version=hook.fallback_min_version if hook else None
    )


def format_day_plan_readback(
    blocks: list[ScheduledBlock],
    choice_prompt: Optional[str] = None
) -> str:
    """
    Formats day plan for voice/text readback (§6.5):
    "Today's plan: 1. [A at 9:00 AM, Minimum Win ⭐], 2. [B at 2:00 PM]... Right?"
    """
    if not blocks:
        return "No tasks could be scheduled today. Your calendar is full or no commitments fit."

    lines = []
    for i, b in enumerate(blocks, 1):
        dt = datetime.fromisoformat(b.start_time)
        time_str = dt.strftime("%I:%M %p").lstrip("0")
        min_win_tag = " (Minimum Win ⭐)" if b.is_minimum_win else ""
        lines.append(f"{i}. {b.text_en} at {time_str}{min_win_tag}")

    summary = "; ".join(lines)
    msg = f"Here is your plan for today: {summary}."
    if choice_prompt:
        msg += f" Note: {choice_prompt}"
    msg += " Ready to lock these blocks in?"
    return msg
