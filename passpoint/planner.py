"""Deterministic multi-subject adaptive study planner built on astrometric D'Hondt core."""

from __future__ import annotations

from datetime import date, timedelta
from fractions import Fraction
from typing import Any

from astrometric.a_lite_core import divisor_minutes

from .db import Database


WEIGHT_PRIORITY = {
    "core": Fraction(16, 10),
    "high": Fraction(13, 10),
    "medium": Fraction(9, 10),
    "optional": Fraction(5, 10),
}


def _parse_iso(val: str) -> date | None:
    try:
        return date.fromisoformat(val)
    except Exception:
        return None


def _topological_rank(nodes: list[dict[str, Any]]) -> dict[str, int]:
    """Compute prerequisite depth so foundational modules are scheduled earlier."""
    by_code = {n["code"]: n for n in nodes}
    memo: dict[str, int] = {}

    def depth(code: str, visiting: set[str]) -> int:
        if code in memo:
            return memo[code]
        if code in visiting or code not in by_code:
            return 0
        visiting.add(code)
        prereqs = by_code[code].get("prerequisites") or []
        d = 0
        for p in prereqs:
            if p in by_code:
                d = max(d, 1 + depth(p, visiting))
        visiting.discard(code)
        memo[code] = d
        return d

    for n in nodes:
        depth(n["code"], set())
    return {n["id"]: memo.get(n["code"], 0) for n in nodes}


def _node_gap_and_basis(node: dict[str, Any], goal: str) -> tuple[Fraction, str]:
    """Compute mastery gap following INV-03 and INV-04 (no sample-size inversion, unknown != 0)."""
    threshold = Fraction(3, 4) if goal == "pass" else Fraction(19, 20)
    status = node.get("mastery_status", "unknown")
    score = node.get("mastery_score")
    self_report = node.get("self_report")
    indep_total = int(node.get("independent_total") or 0)

    if indep_total > 0 and score is not None:
        rate = Fraction(int(node.get("independent_correct") or 0), indep_total)
        gap = max(Fraction(0), threshold - rate)
        if gap == 0:
            return Fraction(0), "ready"
        return gap, "needs_work"

    if status == "mastered":
        return Fraction(0), "ready"
    if status == "weak" or self_report == "needs_work":
        return threshold, "needs_work"
    if status == "learning" or self_report == "ready":
        return Fraction(1, 3) if goal == "pass" else Fraction(1, 2), "learning"
    # Unknown state: keep distinct from 0, grant probing/learning priority (INV-04)
    return Fraction(2, 3) if goal == "pass" else Fraction(4, 5), "unknown"


def build_multi_subject_plan(
    db: Database,
    *,
    trigger_reason: str = "智能体自主规划",
    custom_note: str = "",
    as_of: date | None = None,
    horizon_days: int = 35,
) -> dict[str, Any]:
    """Generate a deterministic, hard-budget-conserving multi-subject study plan."""
    today = as_of or date.today()
    learner = db.get_learner_profile()
    default_daily = max(15, int(learner["default_daily_minutes"]))
    overrides: dict[str, int] = learner.get("day_budget_overrides") or {}
    logged_by_day = db.logged_minutes_by_day()

    subjects = [s for s in db.list_subjects(active_only=True) if _parse_iso(s["exam_date"]) is not None]
    active_subjects: list[tuple[dict[str, Any], date, list[dict[str, Any]]]] = []
    for s in subjects:
        ed = _parse_iso(s["exam_date"])
        if ed is None or ed <= today:
            continue
        snodes = db.list_nodes(s["id"])
        active_subjects.append((s, ed, snodes))

    if not active_subjects:
        return db.save_study_plan(
            as_of=today.isoformat(),
            trigger_reason=trigger_reason,
            explanation="当前没有未到期的活跃考试科目，请先添加考试科目与日期。",
            daily_budget={},
            tasks=[],
        )

    furthest_exam = max(ed for _, ed, _ in active_subjects)
    plan_days = min(horizon_days, max(1, (furthest_exam - today).days))

    # Track remaining target minutes per knowledge node across the horizon
    node_remaining: dict[str, int] = {}
    node_meta: dict[str, tuple[dict[str, Any], str, Fraction]] = {}
    node_topo: dict[str, int] = {}
    subject_nodes_ordered: dict[str, list[dict[str, Any]]] = {}

    for subj, _ed, snodes in active_subjects:
        topo = _topological_rank(snodes)
        node_topo.update(topo)
        goal = subj.get("target_goal", "pass")
        # For 'pass' goal, prioritize pass_critical nodes strongly; still keep others for final review
        ordered = sorted(
            snodes,
            key=lambda n: (
                0 if (goal == "pass" and n["pass_critical"]) else (1 if n["pass_critical"] else 2),
                0 if n["mastery_status"] == "weak" else (1 if n["mastery_status"] == "unknown" else (2 if n["mastery_status"] == "learning" else 3)),
                topo.get(n["id"], 0),
                n["order_index"],
            ),
        )
        subject_nodes_ordered[subj["id"]] = ordered
        for n in ordered:
            gap, basis = _node_gap_and_basis(n, goal)
            base_est = max(25, int(n.get("estimated_minutes") or 60))
            logged = int(n.get("study_minutes_logged") or 0)
            if gap == 0:
                rem = 0
            elif goal == "pass" and not n["pass_critical"] and n["exam_weight"] == "optional":
                rem = max(0, min(30, base_est - logged))
            else:
                scaled = int(base_est * (1.25 if basis == "needs_work" else 1.0))
                rem = max(20, scaled - logged) if logged < scaled else 20
            node_remaining[n["id"]] = rem
            node_meta[n["id"]] = (n, basis, gap)

    daily_budget_map: dict[str, int] = {}
    tasks: list[dict[str, Any]] = []

    for offset in range(plan_days):
        day = today + timedelta(days=offset)
        day_str = day.isoformat()
        raw_budget = int(overrides[day_str]) if day_str in overrides else default_daily
        already_used = int(logged_by_day.get(day_str, 0)) if day == today else 0
        avail = max(0, raw_budget - already_used)
        daily_budget_map[day_str] = raw_budget
        if avail == 0:
            continue

        # Active subjects whose exam is still strictly after `day`
        eligible_subjects = [(s, ed) for s, ed, _ in active_subjects if ed > day]
        if not eligible_subjects:
            continue

        # Compute exact rational urgency weights for D'Hondt subject budget allocation (INV-02)
        subj_weights: dict[str, Fraction] = {}
        for s, ed in eligible_subjects:
            days_left = max(1, (ed - day).days)
            snodes = subject_nodes_ordered.get(s["id"], [])
            # Workload remaining on pass-critical / incomplete nodes
            rem_work = sum(node_remaining.get(n["id"], 0) for n in snodes) if snodes else 120
            if rem_work <= 0:
                rem_work = 30  # keep light consolidation/review capacity before exam
            # Urgency = remaining workload / days_left, boosted near exam (< 4 days)
            urgency = Fraction(rem_work, days_left)
            if days_left <= 3:
                urgency *= Fraction(3, 2)
            elif days_left <= 7:
                urgency *= Fraction(5, 4)
            # User priority weight
            prio = Fraction(max(1, int(round(float(s.get("priority_weight", 1.0)) * 10))), 10)
            subj_weights[s["id"]] = urgency * prio

        # Avoid splitting tiny daily budgets (< 40 min) into too many subjects
        if avail < 40 and len(subj_weights) > 1:
            top_sid = max(sorted(subj_weights.keys()), key=lambda k: subj_weights[k])
            subj_alloc = {top_sid: avail}
        else:
            subj_alloc = divisor_minutes(subj_weights, avail)

        # Allocate each subject's minutes into 1–2 focused chapter blocks (INV-05: no micro-tasks)
        for s, ed in eligible_subjects:
            s_mins = subj_alloc.get(s["id"], 0)
            if s_mins <= 0:
                continue
            days_left = (ed - day).days
            snodes = subject_nodes_ordered.get(s["id"], [])
            if not snodes:
                tasks.append({
                    "subject_id": s["id"],
                    "node_id": None,
                    "scheduled_date": day_str,
                    "title": f"{s['name']} · 知识框架梳理与核心考点预习",
                    "task_type": "learn",
                    "minutes": s_mins,
                    "basis": "unknown",
                    "notes": "待构建知识地图后自动细化到章节",
                })
                continue

            # Final day before exam: dedicated mock/review block
            if days_left == 1:
                weak_or_core = [
                    n for n in snodes
                    if n["mastery_status"] == "weak" or (n["pass_critical"] and n["mastery_status"] != "mastered")
                ] or snodes[:2]
                focus_node = weak_or_core[0]
                tasks.append({
                    "subject_id": s["id"],
                    "node_id": focus_node["id"],
                    "scheduled_date": day_str,
                    "title": f"{s['name']} · 考前冲刺复盘与高频题查漏（{focus_node['title']}等）",
                    "task_type": "review",
                    "minutes": s_mins,
                    "basis": "needs_work" if focus_node["mastery_status"] == "weak" else "learning",
                    "notes": "考前最后一天：优先过必考公式、错题与薄弱环节",
                })
                continue

            # Pick 1 or 2 nodes with remaining work (prefer <= 2 blocks per subject per day)
            candidates = [n for n in snodes if node_remaining.get(n["id"], 0) > 0]
            if not candidates:
                # All nodes covered -> schedule consolidation / retest on lowest-score or core node
                candidates = sorted(
                    snodes,
                    key=lambda n: (
                        n["mastery_score"] if n["mastery_score"] is not None else 0.5,
                        0 if n["pass_critical"] else 1,
                        n["order_index"],
                    ),
                )
                pick = candidates[0]
                tasks.append({
                    "subject_id": s["id"],
                    "node_id": pick["id"],
                    "scheduled_date": day_str,
                    "title": f"{s['name']} · 巩固测评：{pick['title']}",
                    "task_type": "review",
                    "minutes": s_mins,
                    "basis": "ready",
                    "notes": "独立巩固练习与薄弱点复核",
                })
                continue

            # Sort candidates by urgency: weak first, then pass_critical, then topological order
            goal = s.get("target_goal", "pass")
            candidates.sort(
                key=lambda n: (
                    0 if n["mastery_status"] == "weak" else 1,
                    0 if (goal == "pass" and n["pass_critical"]) else 1,
                    node_topo.get(n["id"], 0),
                    n["order_index"],
                )
            )
            max_blocks = 2 if s_mins >= 70 and len(candidates) >= 2 else 1
            chosen = candidates[:max_blocks]
            if len(chosen) == 1:
                block_alloc = {chosen[0]["id"]: s_mins}
            else:
                c_weights = {}
                for n in chosen:
                    _, basis, gap = node_meta[n["id"]]
                    w_exam = WEIGHT_PRIORITY.get(n["exam_weight"], Fraction(1, 1))
                    w_node = max(Fraction(1, 10), gap) * w_exam
                    c_weights[n["id"]] = w_node
                block_alloc = divisor_minutes(c_weights, s_mins)

            for n in chosen:
                m = block_alloc.get(n["id"], 0)
                if m <= 0:
                    continue
                _, basis, _ = node_meta[n["id"]]
                node_remaining[n["id"]] = max(0, node_remaining.get(n["id"], 0) - m)
                if basis == "needs_work":
                    t_type = "practice"
                    prefix = "薄弱突破"
                elif basis == "unknown":
                    t_type = "learn"
                    prefix = "零基础精学" if s.get("foundation_level") == "zero" else "核心攻克"
                else:
                    t_type = "practice"
                    prefix = "刷题巩固"
                tasks.append({
                    "subject_id": s["id"],
                    "node_id": n["id"],
                    "scheduled_date": day_str,
                    "title": f"{s['name']} · {prefix}：{n['title']}",
                    "task_type": t_type,
                    "minutes": m,
                    "basis": basis,
                    "notes": "及格必考核心模块" if n["pass_critical"] else "拓展提分模块",
                })

    # Verify INV-01 daily budget conservation strictly
    day_totals: dict[str, int] = {}
    for t in tasks:
        day_totals[t["scheduled_date"]] = day_totals.get(t["scheduled_date"], 0) + t["minutes"]
    for d_str, total_m in day_totals.items():
        cap = daily_budget_map.get(d_str, default_daily)
        used = logged_by_day.get(d_str, 0) if d_str == today.isoformat() else 0
        assert total_m <= max(0, cap - used), f"INV-01 violated on {d_str}"

    subj_summary = "、".join(
        f"{s['name']}（{s['exam_date']}，剩 {(ed - today).days} 天，目标：{'稳过及格线' if s['target_goal'] == 'pass' else '高分冲刺'}）"
        for s, ed, _ in active_subjects
    )
    explanation = (
        f"基于 {today.isoformat()} 协调 {len(active_subjects)} 门考试：{subj_summary}。"
        f"每日基准预算 {default_daily} 分钟，采用精确除数法动态分配各科与章节专注时长，优先保障临近考试与及格核心模块。"
    )
    if custom_note:
        explanation += f" {custom_note}"

    return db.save_study_plan(
        as_of=today.isoformat(),
        trigger_reason=trigger_reason,
        explanation=explanation,
        daily_budget=daily_budget_map,
        tasks=tasks,
    )
