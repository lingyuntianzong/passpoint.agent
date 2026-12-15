"""Replay one synthetic event sequence against three planning policies."""

from collections import Counter
from dataclasses import replace
from datetime import timedelta
import json

from astrometric.adaptive_planning import describe_plan_changes, plan_study
from astrometric.contracts import LearnerState, StudyTask
from astrometric.phase2_contracts import Assessment, PlanningRequest, StudyConstraints
from examples.phase2.samples import ECOLOGY, REVIEW, START, ecology_pack


def replay_requests():
    pack = ecology_pack().ref
    initial_scores = (
        Assessment(ECOLOGY.id, pack, "roles", START, ("initial-roles",), 1, 1),
        Assessment(ECOLOGY.id, pack, "sampling", START, ("initial-sampling",), 0, 1),
    )
    initial = PlanningRequest(ECOLOGY, pack, StudyConstraints("pass", 30), LearnerState(), START,
                              1, "initial", initial_scores)
    review = replace(initial, on=REVIEW, version=2, trigger="review")
    confirmed = replace(review, version=3, trigger="feedback", confirmed_missed=(START,))
    retest_scores = (
        Assessment(ECOLOGY.id, pack, "roles", REVIEW, ("held-out-roles",), 0, 1),
        Assessment(ECOLOGY.id, pack, "sampling", REVIEW, ("held-out-sampling",), 1, 1),
    )
    retest = replace(confirmed, version=4, trigger="assessment", assessments=(*initial_scores, *retest_scores))
    reduced = replace(retest, version=5, trigger="constraints_changed",
                      constraints=StudyConstraints("pass", 30, ((REVIEW, 7), (REVIEW + timedelta(days=1), 0))))
    return initial, review, confirmed, retest, reduced


def remaining_budgets(request):
    overrides = dict(request.constraints.day_budgets)
    budgets = {}
    for offset in range((request.profile.exam_date - request.on).days):
        day = request.on + timedelta(days=offset)
        spent = request.state.minutes_by_day.get(day.isoformat(), 0)
        budgets[day.isoformat()] = max(0, overrides.get(day, request.constraints.daily_minutes) - spent)
    return budgets


def fixed_priority_tasks(request, budgets):
    """Rotate through a fixed coverage order and honor the same available calendar."""
    order = sorted(request.profile.focuses, key=lambda focus: (-len(focus.unit_ids), focus.id))
    tasks = []
    for offset in range((request.profile.exam_date - request.on).days):
        day = request.on + timedelta(days=offset)
        minutes = budgets[day.isoformat()]
        if minutes:
            focus = order[(day - request.profile.start_date).days % len(order)]
            tasks.append(StudyTask(day, focus.id, focus.label, minutes, "unknown"))
    return tuple(tasks)


def metrics(tasks, budgets, priority_focus):
    used = Counter()
    priority_minutes = 0
    for task in tasks:
        day = task.on.isoformat()
        usable = min(task.minutes, max(0, budgets.get(day, 0) - used[day]))
        used[day] += task.minutes
        if task.focus_id == priority_focus:
            priority_minutes += usable
    excess = [minutes - budgets.get(day, 0) for day, minutes in used.items() if minutes > budgets.get(day, 0)]
    return {
        "budget_exceeded_days": len(excess),
        "budget_exceeded_minutes": sum(excess),
        "planned_minutes": sum(used.values()),
        "usable_priority_minutes": priority_minutes,
    }


def compare():
    initial, review, confirmed, retest, reduced = replay_requests()
    original, reopened, adjusted, reassessed, constrained = map(plan_study, (initial, review, confirmed, retest, reduced))
    budgets = remaining_budgets(reduced)
    frozen = tuple(task for task in original.plan.tasks if task.on >= reduced.on)
    priority_focus = next(item.focus_id for item in retest.assessments if item.on == retest.on and item.points == 0)
    differences = describe_plan_changes(original.plan, adjusted.plan, confirmed_missed=confirmed.confirmed_missed)
    return {
        "synthetic_pack": initial.pack.id,
        "initial_days": original.plan.remaining_days,
        "remaining_days": constrained.plan.remaining_days,
        "shared_remaining_budget_minutes": sum(budgets.values()),
        "held_out_attempt_ids": [item.attempt_ids[0] for item in retest.assessments if item.on == retest.on],
        "priority_focus_after_retest": priority_focus,
        "dynamic_checks": {
            "asked_before_classifying_missed": reopened.confirm_dates == (START,),
            "confirmed_missed_clears_question": adjusted.confirm_dates == (),
            "retest_changed_first_focus": adjusted.plan.tasks[0].focus_id != reassessed.plan.tasks[0].focus_id,
            "uses_reduced_budget": constrained.plan.remaining_minutes == sum(budgets.values()),
        },
        "confirmed_missed_task_changes": differences,
        "adaptive": metrics(constrained.plan.tasks, budgets, priority_focus),
        "fixed_priority": metrics(fixed_priority_tasks(reduced, budgets), budgets, priority_focus),
        "no_dynamic_replanning": metrics(frozen, budgets, priority_focus),
    }


if __name__ == "__main__":
    print(json.dumps(compare(), ensure_ascii=False, indent=2))
