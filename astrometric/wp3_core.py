def main(args):
    """AgentArts code node entry. Accept a host-authorized snapshot, never arbitrary evidence."""
    try:
        return {"status": "ok", "decision": plan_wp3(args), "error": ""}
    except (KeyError, TypeError, ValueError, OverflowError, AttributeError):
        return {"status": "invalid_input", "decision": {}, "error": "规划输入无效"}

from datetime import date, timedelta


TRIGGERS = {
    "initial": "建档",
    "review": "回访检查",
    "feedback": "学习反馈",
    "assessment": "独立评估",
    "constraints_changed": "目标或时间更新",
}


def _integer(value, minimum, maximum=None):
    return (isinstance(value, int) and not isinstance(value, bool) and value >= minimum
            and (maximum is None or value <= maximum))


def _day(value):
    parsed = date.fromisoformat(value)
    if parsed.isoformat() != value:
        raise ValueError("日期须采用 YYYY-MM-DD")
    return parsed


def _priorities(focuses, start, exam, on):
    ranked = []
    seen = set()
    seen_attempts = set()
    for focus in sorted(focuses, key=lambda item: (-item["unit_count"], item["id"])):
        key = focus["id"]
        if (not isinstance(key, str) or not key or key in seen or not isinstance(focus["label"], str)
                or not _integer(focus["unit_count"], 0)):
            raise ValueError("学习范围无效")
        seen.add(key)
        report, evidence = focus["self_report"], focus["assessment"]
        basis, weight, points, maximum = "unknown", 2, 0, 1
        reason = "缺少有效能力证据，保持未知"
        if report is not None:
            basis = report["result"]
            day = _day(report["on"])
            if basis not in ("needs_work", "ready") or not start <= day < exam or day > on:
                raise ValueError("自报状态或日期无效")
            weight = 3 if basis == "needs_work" else 1
            status = "需练习" if basis == "needs_work" else "已就绪"
            reason = f"{day} 自报{status}，客观能力未知"
        if evidence is not None:
            points, maximum = evidence["points"], evidence["max_points"]
            day = _day(evidence["on"])
            attempts = evidence["attempt_ids"]
            if (not _integer(maximum, 1) or not _integer(points, 0, maximum)
                    or not start <= day < exam or day > on or not isinstance(attempts, (list, tuple)) or not attempts
                    or any(not isinstance(item, str) or not item.strip() for item in attempts)
                    or len(attempts) != len(set(attempts)) or seen_attempts.intersection(attempts)):
                raise ValueError("独立评分无效")
            seen_attempts.update(attempts)
            weight = 4 if points < maximum else 1
            reason = f"截至 {day} 的独立评分 {points}/{maximum}（作答 {'、'.join(sorted(attempts))}）"
        # Insertion keeps the initial coverage/ID order for exact ties.
        index = len(ranked)
        for position, item in enumerate(ranked):
            if (weight > item["weight"] or weight == item["weight"]
                    and points * item["maximum"] < item["points"] * maximum):
                index = position
                break
        ranked.insert(index, {"id": key, "label": focus["label"], "basis": basis, "weight": weight,
                              "points": points, "maximum": maximum, "reason": reason})
    return ranked


def plan_wp3(args):
    """Compute a JSON-compatible plan from a trusted, policy-filtered state snapshot."""
    start, exam, on = (_day(args[key]) for key in ("start_date", "exam_date", "on"))
    version, trigger, goal, daily = (args[key] for key in ("version", "trigger", "goal", "daily_minutes"))
    if (start >= exam or on < start or not _integer(version, 1) or trigger not in TRIGGERS
            or goal not in ("pass", "high") or not _integer(daily, 1, 1440)):
        raise ValueError("规划日期、版本、触发原因或约束无效")
    overrides = {_day(day): value for day, value in args["day_budgets"].items()}
    spent = {_day(day): value for day, value in args["minutes_by_day"].items()}
    activity = {_day(day) for day in args["assessment_activity_days"]}
    missed = {_day(day) for day in args["confirmed_missed"]}
    if any(not start <= day < exam or not _integer(minutes, 0, 1440) for day, minutes in overrides.items()):
        raise ValueError("单日预算覆盖须在建档日至考试日前")
    if any(not start <= day < exam or day > on or not _integer(minutes, 0) for day, minutes in spent.items()):
        raise ValueError("已登记用时日期或分钟无效")
    if any(not start <= day < exam or day > on for day in activity):
        raise ValueError("测评活动日期超出档案有效期或规划截至日")
    if any(not start <= day < exam or day >= on for day in missed):
        raise ValueError("确认漏学须指向档案内已过去的日期")
    priorities = _priorities(args["focuses"], start, exam, on)
    timed = {day for day, value in spent.items() if value > 0}
    untimed = set(spent) - timed
    untimed.update(_day(focus["self_report"]["on"]) for focus in args["focuses"] if focus["self_report"] is not None)
    missed -= timed
    calendar_budget = 0
    tasks, confirm = [], []
    totals = {item["id"]: 0 for item in priorities}
    calendar_days = (exam - start).days if on < exam else 0
    for offset in range(calendar_days):
        day = start + timedelta(days=offset)
        budget = overrides.get(day, daily)
        if day < on:
            if priorities and budget and day not in missed and day not in timed:
                confirm.append(day)
            continue
        remaining = max(0, budget - spent.get(day, 0))
        calendar_budget += remaining
        slots = min(remaining, len(priorities), 1 if goal == "pass" else 2)
        if not slots:
            continue
        # Every WP3 weight divides 12. Scaling the priority ratio preserves exact ordering.
        chosen = sorted(priorities, key=lambda item: totals[item["id"]] * (12 // item["weight"]))[:slots]
        allocations = (remaining,)
        if slots == 2:
            first, second = chosen
            total_weight = first["weight"] + second["weight"]
            first_minutes = 1 + ((remaining - 2) * first["weight"] + total_weight // 2) // total_weight
            allocations = (first_minutes, remaining - first_minutes)
        for item, minutes in zip(chosen, allocations):
            tasks.append({"on": day.isoformat(), "focus_id": item["id"], "label": item["label"],
                          "minutes": minutes, "basis": item["basis"]})
            totals[item["id"]] += minutes

    planned = sum(totals.values())
    remaining_days = max(0, (exam - on).days)
    reasons = [f"{TRIGGERS[trigger]}。目标模式 {goal}，未来可用 {calendar_budget} 分钟，已分配 {planned} 分钟。"]
    if missed:
        dates = "、".join(day.isoformat() for day in sorted(missed))
        reasons.append(f"已确认漏学 {dates}。过期分钟退出计划，从剩余日预算重新安排学习范围。")
    for day in confirm:
        details = []
        if day in activity:
            details.append("独立测评活动")
        if day in untimed:
            details.append("未登记正用时的记录")
        if details:
            reasons.append(f"{day} 有{'、'.join(details)}，计划学习仍待确认或补录。")
        else:
            reasons.append(f"{day} 暂无可用的当天进度记录，等待确认或补录。")
    for day in sorted(activity - set(confirm)):
        reasons.append(f"{day} 有独立测评活动。该证据仅用于说明发生过测评。")
    if calendar_budget > planned:
        reasons.append(f"当前无可用学习范围，{calendar_budget - planned} 分钟待分配。")
    if not remaining_days:
        reasons.append("已到考试日或之后，当前计划无剩余任务。")
    elif not calendar_budget:
        reasons.append("有效学习日内没有剩余分钟，待学习者调整时间。")
    for item in priorities:
        minutes = totals[item["id"]]
        action = f"分配 {minutes} 分钟" if minutes else "本版待分配"
        reasons.append(f"{item['label']}（{item['id']}）使用{item['reason']}，优先权重 {item['weight']}，{action}。")
    return {"plan": {"version": version, "as_of": on.isoformat(), "reason": trigger,
                     "remaining_days": remaining_days, "remaining_minutes": planned, "tasks": tasks},
            "reasons": reasons, "confirm_dates": [day.isoformat() for day in confirm]}
