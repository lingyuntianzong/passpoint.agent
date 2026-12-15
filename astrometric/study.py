from datetime import timedelta

from .contracts import (
    Ability, FeedbackRequest, LearnerState, PlanRequest, StudyPlan, StudyTask,
)


def record_feedback(request: FeedbackRequest) -> LearnerState:
    state, event = request.state, request.event
    previous = state.abilities.get(event.focus_id)
    latest_result = event.result
    latest_day = event.on
    if previous and previous.last_on > event.on:
        latest_result, latest_day = previous.latest_self_report, previous.last_on
    abilities = {**state.abilities, event.focus_id: Ability(
        latest_result, previous.reports + 1 if previous else 1, latest_day,
    )}
    day = event.on.isoformat()
    minutes = {**state.minutes_by_day, day: state.minutes_by_day.get(day, 0) + event.minutes}
    return LearnerState(abilities, minutes)


def make_plan(request: PlanRequest) -> StudyPlan:
    profile, state = request.profile, request.state
    statuses = {key: value.latest_self_report for key, value in state.abilities.items()}
    priority = {"needs_work": 0, "unknown": 1, "ready": 2}
    ranked = sorted(
        profile.focuses,
        key=lambda focus: (
            priority[statuses.get(focus.id, "unknown")], -len(focus.unit_ids), focus.id,
        ),
    )
    remaining_days = max(0, (profile.exam_date - request.on).days)
    tasks = []
    cursor = 0
    for offset in range(remaining_days):
        day = request.on + timedelta(days=offset)
        budget = max(0, profile.daily_minutes - state.minutes_by_day.get(day.isoformat(), 0))
        slots = min(budget, len(ranked), 1 if profile.goal == "pass" else 2)
        if slots == 0:
            continue
        minutes, extra = divmod(budget, slots)
        for slot in range(slots):
            focus = ranked[cursor % len(ranked)]
            cursor += 1
            tasks.append(StudyTask(
                day, focus.id, focus.label, minutes + (slot < extra),
                statuses.get(focus.id, "unknown"),
            ))
    return StudyPlan(
        request.version, request.on, request.reason, remaining_days,
        sum(task.minutes for task in tasks), tuple(tasks),
    )
