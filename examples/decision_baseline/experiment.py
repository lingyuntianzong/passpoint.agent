"""Compare existing policies using a fixed synthetic exam and controlled interventions."""

from collections import Counter
from dataclasses import asdict, dataclass, replace
from datetime import date, timedelta
from fractions import Fraction
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from astrometric.adaptive_planning import plan_study
from astrometric.assessment import diagnose, score_attempt
from astrometric.contracts import ExamProfile, FeedbackRequest, LearnerState, StudyEvent
from astrometric.phase2_contracts import (
    Assessment, Attempt, DiagnosisRequest, ExamPack, PlanningRequest, ScoreRequest, StudyConstraints,
)
from astrometric.study import record_feedback
from examples.phase2.samples import START
from examples.wp3.compare_plans import fixed_priority_tasks, metrics, remaining_budgets

from .fixtures import WEATHER_SCOPES, build_catalog


REVIEW = START + timedelta(days=2)
EXAM = START + timedelta(days=10)


@dataclass(frozen=True)
class Case:
    key: str
    description: str
    request: PlanningRequest
    assessment_activity_days: tuple[date, ...]


def _measure(pack: ExamPack, profile: ExamProfile, focus_id: str, correct: int, count: int, on: date, *,
             retest: bool = False) -> Assessment:
    questions = [item for item in pack.questions if item.focus_id == focus_id]
    questions = questions[-count:] if retest else questions[:count]
    assert len(questions) == count and 0 <= correct <= count
    purpose = "retest" if retest else "diagnostic"
    results = tuple(
        score_attempt(ScoreRequest(pack, Attempt(
            f"{purpose}-{question.id}", profile.id, pack.ref, question.id, on, purpose, False,
            question.choices[1 if index < correct else 0],
        )), profile=profile)
        for index, question in enumerate(questions)
    )
    return diagnose(DiagnosisRequest(profile.id, pack.ref, focus_id, on, results))


def _initial_scores(pack, profile, *, swapped=False):
    return tuple(_measure(pack, profile, focus_id, correct, count, START) for focus_id, correct, count in (
        ("temperature", 3 if swapped else 1, 5),
        ("pressure", 1 if swapped else 3, 5),
        ("wind", 4, 4),
        ("rain", 2, 3),
    ))


def build_cases(folder: Path):
    catalog, ref = build_catalog(folder, WEATHER_SCOPES, "scenarios")
    pack = catalog(ref)
    profile = ExamProfile("synthetic-learner-a", "synthetic-weather", "合成气象观测", "pass", START, EXAM, 30,
                          catalog.edition(ref).focuses)
    initial = PlanningRequest(profile, ref, StudyConstraints("pass", 30), LearnerState(), START, 1, "initial",
                              _initial_scores(pack, profile))
    base = replace(initial, on=REVIEW, version=2, trigger="review")
    other = replace(profile, id="synthetic-learner-b")
    late = START + timedelta(days=6)
    same_temperature = _measure(pack, profile, "temperature", 1, 5, REVIEW, retest=True)
    same_wind = _measure(pack, profile, "wind", 4, 4, REVIEW, retest=True)
    within = _measure(pack, profile, "temperature", 2, 5, REVIEW, retest=True)
    improved = _measure(pack, profile, "temperature", 5, 5, REVIEW, retest=True)
    regressed = _measure(pack, profile, "wind", 1, 4, REVIEW, retest=True)
    combined_state = record_feedback(FeedbackRequest(
        LearnerState(minutes_by_day={REVIEW.isoformat(): 8}),
        StudyEvent("synthetic-combined-feedback", late, "cloud", "needs_work", 5),
    ))
    cases = (
        Case("reference", "同考同预算的基准学习者", base, (START,)),
        Case("other_learner", "交换气温和气压的已评掌握证据", replace(
            base, profile=other, assessments=_initial_scores(pack, other, swapped=True),
        ), (START,)),
        Case("short_horizon", "仅将回访时间推进四天", replace(base, on=late), (START,)),
        Case("exam_day", "考试日截止边界", replace(base, on=EXAM), (START,)),
        Case("smaller_budget", "基础日预算从 30 降到 12 分钟", replace(
            base, constraints=StudyConstraints("pass", 12),
        ), (START,)),
        Case("retest_control", "同日同一组留出题的复测对照，两个范围的得分比维持原值", replace(
            base, assessments=(*base.assessments, same_temperature, same_wind),
        ), (START, REVIEW)),
        Case("partial_improvement", "气温独立复测从 1/5 改善到 2/5", replace(
            base, assessments=(*base.assessments, within, same_wind),
        ), (START, REVIEW)),
        Case("full_improvement", "气温独立复测从 1/5 改善到 5/5", replace(
            base, assessments=(*base.assessments, improved, same_wind),
        ), (START, REVIEW)),
        Case("regression", "风向独立复测从 4/4 退步为 1/4", replace(
            base, assessments=(*base.assessments, same_temperature, regressed),
        ), (START, REVIEW)),
        Case("confirmed_missed", "确认首日漏学，剩余预算和证据保持相同", replace(
            base, confirmed_missed=(START,),
        ), (START,)),
        Case("spent_minutes", "当日已消耗 9 分钟，保持能力证据不变", replace(
            base, state=LearnerState(minutes_by_day={REVIEW.isoformat(): 9}),
        ), (START,)),
        Case("temporary_budget", "当日仅 7 分钟，次日不可用", replace(
            base, constraints=StudyConstraints("pass", 30, ((REVIEW, 7), (REVIEW + timedelta(days=1), 0))),
        ), (START,)),
        Case("higher_goal", "同总预算从 pass 切换到 high", replace(
            base, constraints=StudyConstraints("high", 30),
        ), (START,)),
        Case("unknown", "所有范围缺有效独立证据", replace(base, assessments=()), ()),
        Case("unknown_record", "显式未获得有效结论的记录", replace(base, assessments=(
            Assessment(profile.id, pack.ref, "temperature", REVIEW),
        )), ()),
        Case("repeat", "基准输入逐字段相同", base, (START,)),
        Case("combined", "剩余天数、预算、目标、反馈和独立测评同时变化", replace(
            base, on=late, constraints=StudyConstraints("high", 18, ((late, 10), (late + timedelta(days=1), 0))),
            assessments=(*base.assessments, improved, regressed), state=combined_state,
            confirmed_missed=(START,), trigger="constraints_changed",
        ), (START, REVIEW)),
    )
    return initial, cases, catalog.edition(ref).sources[0].sha256


def _measure_tasks(tasks, budgets, weakest):
    """Keep raw schedule and credit only chronological minutes within each day's actual cap."""
    raw_by_focus = Counter()
    effective_by_focus = Counter()
    available = dict(budgets)
    for task in tasks:
        day = task.on.isoformat()
        raw_by_focus[task.focus_id] += task.minutes
        usable = min(task.minutes, available[day])
        available[day] -= usable
        effective_by_focus[task.focus_id] += usable
    return {
        **metrics(tasks, budgets, weakest),
        "first_focus": tasks[0].focus_id if tasks else None,
        "minutes_by_focus": dict(raw_by_focus), "usable_minutes_by_focus": dict(effective_by_focus),
        "unused_minutes": sum(available.values()), "task_count": len(tasks),
        "usable_priority_minutes": effective_by_focus[weakest] if weakest is not None else None,
        "tasks": [(task.on.isoformat(), task.focus_id, task.minutes, task.basis) for task in tasks],
    }


def _latest_scores(request):
    active = {}
    for item in sorted(request.assessments, key=lambda score: score.on):
        if item.attempt_ids:
            active[item.focus_id] = item
    return active


def _run_case(case, frozen):
    request = case.request
    budgets = remaining_budgets(request)
    active = _latest_scores(request)
    weakest = min(active, key=lambda key: (Fraction(active[key].points, active[key].max_points), key),
                  default=None)
    adaptive = plan_study(request, assessment_activity_days=case.assessment_activity_days)
    tasks = {
        "adaptive": adaptive.plan.tasks,
        "fixed_priority": fixed_priority_tasks(request, budgets),
        "no_dynamic_replanning": tuple(task for task in frozen if task.on.isoformat() in budgets),
    }
    return {
        "description": case.description,
        "learner": request.profile.id,
        "remaining_days": adaptive.plan.remaining_days, "goal": request.constraints.goal,
        "remaining_budget_minutes": sum(budgets.values()),
        "daily_remaining_minutes": budgets,
        "spent_minutes_by_day": request.state.minutes_by_day,
        "self_reports": {key: value.latest_self_report for key, value in request.state.abilities.items()},
        "active_scores": {focus.id: [active[focus.id].points, active[focus.id].max_points] if focus.id in active else None
                          for focus in request.profile.focuses},
        "weakest_observed_focus": weakest,
        "assessed_activity_days": [day.isoformat() for day in case.assessment_activity_days],
        "confirmed_missed": [day.isoformat() for day in request.confirmed_missed],
        "confirm_dates": [day.isoformat() for day in adaptive.confirm_dates],
        "reasons": adaptive.reasons,
        "strategies": {key: _measure_tasks(tasks[key], budgets, weakest) for key in tasks},
    }


def _compare(before, after):
    change = {}
    for key, old in before["strategies"].items():
        new = after["strategies"][key]
        old_items = {(day, focus): minutes for day, focus, minutes, _ in old["tasks"]}
        new_items = {(day, focus): minutes for day, focus, minutes, _ in new["tasks"]}
        change[key] = {
            "same_schedule": old_items == new_items,
            "first_focus": [old["first_focus"], new["first_focus"]],
            "absolute_slot_minutes_delta": sum(
                abs(old_items.get(slot, 0) - new_items.get(slot, 0)) for slot in old_items.keys() | new_items.keys()
            ),
        }
    return {"strategies": change, "same_reasons": before["reasons"] == after["reasons"]}


def compare(folder: Path) -> dict:
    initial, cases, digest = build_cases(folder)
    frozen = plan_study(initial, assessment_activity_days=(START,)).plan.tasks
    outcomes = {case.key: _run_case(case, frozen) for case in cases}
    controls = {
        "partial_improvement": "retest_control", "full_improvement": "retest_control",
        "regression": "retest_control", "unknown_record": "unknown",
    }
    contrasts = {}
    for key, outcome in outcomes.items():
        if key == "reference":
            continue
        control = controls.get(key, "reference")
        contrasts[key] = {"control": control, **_compare(outcomes[control], outcome)}
    return {"synthetic": True, "source_sha256": digest, "focuses": [asdict(scope) for scope in WEATHER_SCOPES],
            "scenarios": outcomes, "contrasts": contrasts}


def main():
    with TemporaryDirectory(prefix="passpoint-t32-scenarios-") as folder:
        print(json.dumps(compare(Path(folder)), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
