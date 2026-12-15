"""Deterministic Phase 2 planning over supplied evidence and calendar budgets."""

from collections import defaultdict
from datetime import date

from .contracts import RESULTS, InputError, StudyPlan, StudyTask
from .phase2_contracts import Assessment, PlanDecision, PlanningRequest
from .wp3_core import TRIGGERS, plan_wp3


def _validate_calendar(request: PlanningRequest, activity_days: tuple[date, ...]) -> None:
    profile, on = request.profile, request.on
    if type(on) is not date or not profile.start_date <= on or profile.exam_date <= profile.start_date:
        raise InputError("规划日期须在建档日或之后，且考试日晚于建档日")
    if type(request.version) is not int or request.version < 1:
        raise InputError("计划版本须为正整数")
    if request.trigger not in TRIGGERS:
        raise InputError("计划触发原因无效")

    def in_profile(day: date) -> bool:
        return type(day) is date and profile.start_date <= day < profile.exam_date

    if any(not in_profile(day) for day, _ in request.constraints.day_budgets):
        raise InputError("单日预算覆盖须在建档日至考试日前")
    if any(not in_profile(day) or day >= on for day in request.confirmed_missed):
        raise InputError("确认漏学须指向档案内已过去的日期")
    if any(not in_profile(day) or day > on for day in activity_days):
        raise InputError("测评活动日期超出档案有效期或规划截至日")

    for day_key, minutes in request.state.minutes_by_day.items():
        try:
            day = date.fromisoformat(day_key)
        except (TypeError, ValueError):
            raise InputError("已登记用时须使用 ISO 日期") from None
        if day.isoformat() != day_key or not in_profile(day) or day > on:
            raise InputError("已登记用时不在档案有效期或规划截至日内")
        if type(minutes) is not int or minutes < 0:
            raise InputError("已登记用时须为非负整数分钟")

    focus_ids = {focus.id for focus in profile.focuses}
    if len(focus_ids) != len(profile.focuses) or "" in focus_ids:
        raise InputError("学习范围 ID 须非空且唯一")
    for focus_id, ability in request.state.abilities.items():
        if focus_id not in focus_ids or ability.latest_self_report not in RESULTS:
            raise InputError("自报状态或学习范围无效")
        if not in_profile(ability.last_on) or ability.last_on > on:
            raise InputError("自报状态超出档案日期或规划截至日")


def _latest_assessments(request: PlanningRequest) -> dict[str, Assessment]:
    profile = request.profile
    focus_ids = {focus.id for focus in profile.focuses}
    by_focus = defaultdict(list)
    attempt_owners = {}
    for assessment in request.assessments:
        if assessment.profile_id != profile.id or assessment.pack != request.pack or assessment.focus_id not in focus_ids:
            raise InputError("诊断证据与档案、题包版本或学习范围不匹配")
        if (type(assessment.on) is not date or not profile.start_date <= assessment.on < profile.exam_date
                or assessment.on > request.on):
            raise InputError("诊断证据超出档案有效期或规划截至日")
        for attempt_id in assessment.attempt_ids:
            if not attempt_id.strip():
                raise InputError("诊断证据的作答引用不能为空")
            if attempt_owners.setdefault(attempt_id, assessment.focus_id) != assessment.focus_id:
                raise InputError("同一作答引用不能归入多个学习范围")
        if assessment.attempt_ids:
            by_focus[assessment.focus_id].append(assessment)

    latest = {}
    for focus_id, assessments in by_focus.items():
        current = max(assessments, key=lambda item: (item.on, len(item.attempt_ids)))
        current_ids = set(current.attempt_ids)
        for item in assessments:
            if item.on != current.on:
                continue
            item_ids = set(item.attempt_ids)
            if not item_ids <= current_ids or (
                item_ids == current_ids and (item.points, item.max_points) != (current.points, current.max_points)
            ):
                raise InputError("同一学习范围同日的独立诊断存在冲突")
        latest[focus_id] = current
    return latest


def planning_node_input(request: PlanningRequest, *, assessment_activity_days: tuple[date, ...] = ()) -> dict:
    """Project the frozen planning request onto the shared Python 3.9 input shape."""
    _validate_calendar(request, assessment_activity_days)
    assessments = _latest_assessments(request)
    focuses = []
    for focus in request.profile.focuses:
        report = request.state.abilities.get(focus.id)
        evidence = assessments.get(focus.id)
        focuses.append({
            "id": focus.id, "label": focus.label, "unit_count": len(focus.unit_ids),
            "self_report": {"result": report.latest_self_report, "on": report.last_on.isoformat()} if report else None,
            "assessment": {"points": evidence.points, "max_points": evidence.max_points,
                           "on": evidence.on.isoformat(), "attempt_ids": list(evidence.attempt_ids)} if evidence else None,
        })
    return {
        "start_date": request.profile.start_date.isoformat(), "exam_date": request.profile.exam_date.isoformat(),
        "on": request.on.isoformat(), "version": request.version, "trigger": request.trigger,
        "goal": request.constraints.goal, "daily_minutes": request.constraints.daily_minutes,
        "day_budgets": {day.isoformat(): value for day, value in request.constraints.day_budgets},
        "minutes_by_day": request.state.minutes_by_day, "focuses": focuses,
        "confirmed_missed": [day.isoformat() for day in request.confirmed_missed],
        "assessment_activity_days": [day.isoformat() for day in assessment_activity_days],
    }


def plan_study(request: PlanningRequest, *, assessment_activity_days: tuple[date, ...] = ()) -> PlanDecision:
    inputs = planning_node_input(request, assessment_activity_days=assessment_activity_days)
    try:
        result = plan_wp3(inputs)
    except ValueError as failure:
        raise InputError(str(failure)) from failure
    plan = result["plan"]
    tasks = tuple(StudyTask(date.fromisoformat(task["on"]), task["focus_id"], task["label"],
                            task["minutes"], task["basis"]) for task in plan["tasks"])
    study_plan = StudyPlan(plan["version"], date.fromisoformat(plan["as_of"]), plan["reason"],
                           plan["remaining_days"], plan["remaining_minutes"], tasks)
    return PlanDecision(study_plan, tuple(result["reasons"]),
                        tuple(date.fromisoformat(day) for day in result["confirm_dates"]))


def describe_plan_changes(
    previous: StudyPlan, current: StudyPlan, *, confirmed_missed: tuple[date, ...] = (),
) -> tuple[str, ...]:
    """Summarize task transfers against the actual prior plan, when it is available."""
    before = defaultdict(int)
    after = defaultdict(int)
    labels = {}
    missed = set(confirmed_missed)
    for task in previous.tasks:
        if task.on >= current.as_of or task.on in missed:
            before[task.focus_id, task.on] += task.minutes
            labels[task.focus_id] = task.label
    for task in current.tasks:
        after[task.focus_id, task.on] += task.minutes
        labels[task.focus_id] = task.label

    deltas = defaultdict(list)
    for focus, day in sorted(before.keys() | after.keys()):
        old, new = before.get((focus, day), 0), after.get((focus, day), 0)
        deltas[focus].append((old, new))
    reasons = []
    for focus, days in deltas.items():
        kept = sum(min(old, new) for old, new in days)
        displaced = moved = 0
        for old, new in days:
            if old > new:
                displaced += old - new
            else:
                rescheduled = min(displaced, new - old)
                moved += rescheduled
                displaced -= rescheduled
        net = sum(new - old for old, new in days)
        label = f"{labels[focus]}（{focus}）"
        if kept:
            reasons.append(f"保留 {label} {kept} 分钟在原安排日期。")
        if net < 0:
            reasons.append(f"缩减 {label} {abs(net)} 分钟。")
        if moved:
            reasons.append(f"移后 {label} {moved} 分钟。")
        if net > 0:
            reasons.append(f"增加 {label} {net} 分钟。")
        if net == 0 and not moved and any(old != new for old, new in days):
            reasons.append(f"提前 {label} 的学习安排。")
    return tuple(reasons)
