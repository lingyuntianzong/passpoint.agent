def main(args):
    """Run the isolated A-Lite candidate on a trusted JSON snapshot."""
    try:
        return {"status": "ok", **plan(args), "error": ""}
    except (AttributeError, KeyError, OverflowError, TypeError, ValueError, ZeroDivisionError):
        return {"status": "invalid_input", "decision": {}, "error": "A-Lite 规划输入无效"}


from datetime import date, timedelta
from fractions import Fraction
from heapq import heapify, heappop, heappush, nsmallest
import math


DEFAULTS = {
    "pass_threshold": "3/4", "high_threshold": "19/20", "decay_days": 14,
    "sufficient_families": 3, "preferred_minutes": 10, "max_probe_minutes": 5, "probe_share": "1/4",
}
TRIGGERS = ("initial", "review", "feedback", "assessment", "constraints_changed")
REPORTS = ("needs_work", "ready")


def _natural(value, minimum=0, maximum=None):
    return (isinstance(value, int) and not isinstance(value, bool) and minimum <= value
            and (maximum is None or value <= maximum))


def _token(value):
    return isinstance(value, str) and bool(value.strip())


def _day(value):
    day = date.fromisoformat(value)
    if day.isoformat() != value:
        raise ValueError("日期须采用 YYYY-MM-DD")
    return day


def config_values(options):
    if not isinstance(options, dict) or not options.keys() <= DEFAULTS.keys():
        raise ValueError("A-Lite 配置无效")
    result = {**DEFAULTS, **options}
    for key in ("pass_threshold", "high_threshold", "probe_share"):
        value = result[key]
        if not isinstance(value, str):
            raise ValueError("阈值和探测比例须为精确分数字符串")
        result[key] = Fraction(value)
    if (not 0 < result["pass_threshold"] <= result["high_threshold"] <= 1
            or not 0 < result["probe_share"] < 1
            or any(not _natural(result[key], 1) for key in (
                "decay_days", "sufficient_families", "preferred_minutes", "max_probe_minutes"))):
        raise ValueError("A-Lite 配置无效")
    return result


def divisor_minutes(weights, budget):
    """D'Hondt with exact weights and stable ID ties."""
    if not _natural(budget) or any(not _token(key) or not isinstance(value, Fraction) or value < 0
                                  for key, value in weights.items()):
        raise ValueError("除数法预算或权重无效")
    return _divisor_minutes(_integer_weights(weights), budget)


def _integer_weights(weights):
    denominator = math.lcm(*(weight.denominator for weight in weights.values()))
    return {key: weights[key].numerator * (denominator // weights[key].denominator) for key in sorted(weights)}


class _Quotient:
    __slots__ = ("key", "weight", "divisor")

    def __init__(self, key, weight, divisor):
        self.key = key
        self.weight = weight
        self.divisor = divisor

    def __lt__(self, other):
        left = self.weight * other.divisor
        right = other.weight * self.divisor
        return left > right if left != right else self.key < other.key


def _divisor_minutes(weights, budget):
    total = sum(weights.values())
    if not total:
        return dict.fromkeys(sorted(weights), 0)
    # D'Hondt satisfies lower quota, so fewer than len(weights) minutes remain after seeding.
    assigned = {key: budget * weights[key] // total for key in sorted(weights)}
    remaining = budget - sum(assigned.values())
    if remaining:
        queue = [_Quotient(key, weight, assigned[key] + 1) for key, weight in weights.items() if weight]
        heapify(queue)
        for _ in range(remaining):
            winner = heappop(queue)
            assigned[winner.key] += 1
            winner.divisor += 1
            heappush(queue, winner)
    return assigned


def _score(points, maximum):
    if not _natural(maximum, 1) or not _natural(points, 0, maximum):
        raise ValueError("独立分值无效")
    return Fraction(points, maximum)


def _history(observations, focuses, start, exam, on, config):
    seen = {}
    exposure = {}
    scopes = {}
    ambiguous = set()
    batches = {}
    for item in observations:
        key, family, attempt = (item[name] for name in ("focus_id", "family_id", "attempt_id"))
        sequence, exposed = item["batch_sequence"], item["answer_seen"]
        day = _day(item["on"])
        if (key not in focuses or not _token(attempt) or not _natural(sequence, 1)
                or not start <= day < exam or day > on or not isinstance(exposed, bool)
                or (family is not None and not _token(family))):
            raise ValueError("独立证据归属、日期或批次无效")
        score = _score(item["points"], item["max_points"])
        if attempt in seen and seen[attempt] != item:
            raise ValueError("同一作答引用的证据冲突")
        seen[attempt] = item
        if family is None:
            continue
        if scopes.setdefault(family, key) != key:
            ambiguous.add(family)
        stamp = (day, sequence)
        if exposed:
            exposure[family] = min(stamp, exposure.get(family, stamp))
        else:
            batches.setdefault((key, family, sequence), {})[attempt] = (day, score, attempt)

    latest = {}
    for (key, family, sequence), records in batches.items():
        if family in ambiguous:
            continue
        limit = exposure.get(family)
        clean = [value for value in records.values() if limit is None or (value[0], sequence) < limit]
        if not clean or len({value[1] for value in clean}) != 1:
            continue
        day, score, reference = max(clean, key=lambda value: (value[0], value[2]))
        current = (day, sequence, reference, score)
        if (key, family) not in latest or current[:3] > latest[key, family][:3]:
            latest[key, family] = current

    groups = {}
    decay = config["decay_days"]
    for (key, _), (day, _, attempt, score) in latest.items():
        groups.setdefault(key, []).append((day, score, attempt))
    evidence = {}
    for key, scores in groups.items():
        if len(scores) == 1:
            # Time decay cancels when the chapter has exactly one independent family.
            measured = scores[0][1]
        else:
            weighted = [(Fraction(decay, decay + (on - day).days), score) for day, score, _ in scores]
            measured = sum(weight * score for weight, score in weighted) / sum(weight for weight, _ in weighted)
        evidence[key] = {"measured": measured, "families": len(scores),
                         "confidence": "sufficient" if len(scores) >= config["sufficient_families"] else "limited",
                         "references": sorted(attempt for _, _, attempt in scores)}
    return evidence


def _focus_data(rows, start, exam, on):
    if not isinstance(rows, (tuple, list)):
        raise ValueError("章节须为列表")
    focuses, reports, historical = {}, {}, {}
    all_refs = set()
    for row in rows:
        key = row["id"]
        if (not _token(key) or key in focuses or not isinstance(row["label"], str)
                or not _natural(row["unit_count"])):
            raise ValueError("章节无效或重复")
        focuses[key] = row["label"]
        report = row["self_report"]
        if report is not None:
            day = _day(report["on"])
            if report["result"] not in REPORTS or not start <= day < exam or day > on:
                raise ValueError("自报状态或日期无效")
            reports[key] = report["result"]
        evidence = row["assessment"]
        if evidence is not None:
            day, refs = _day(evidence["on"]), evidence["attempt_ids"]
            if (not start <= day < exam or day > on or not isinstance(refs, (tuple, list)) or not refs
                    or any(not _token(ref) for ref in refs) or len(refs) != len(set(refs)) or all_refs.intersection(refs)):
                raise ValueError("历史汇总证据无效")
            all_refs.update(refs)
            historical[key] = {"measured": _score(evidence["points"], evidence["max_points"]),
                               "families": 0, "confidence": "limited", "references": sorted(refs)}
    return focuses, reports, historical


def _choose(weights, history, slots, block):
    # Both callers supply weights ordered by focus ID. Strict comparisons preserve tied order.
    first, second = None, None
    first_weight, second_weight = 0, 0
    first_divisor, second_divisor = 1, 1
    for key, weight in weights.items():
        divisor = history[key] + block
        if weight * first_divisor > first_weight * divisor:
            second, second_weight, second_divisor = first, first_weight, first_divisor
            first, first_weight, first_divisor = key, weight, divisor
        elif slots == 2 and weight * second_divisor > second_weight * divisor:
            second, second_weight, second_divisor = key, weight, divisor
    chosen = {first: first_weight}
    if slots == 2 and second is not None:
        chosen[second] = second_weight
    return chosen


def _known_quota(weights, history, slots, available, weakest):
    chosen = _choose(weights, history, slots, available)
    quota = _divisor_minutes(chosen, available)
    protect_weakest = weakest not in chosen and any(history[key] + minutes > history[weakest]
                                                  for key, minutes in quota.items())
    if protect_weakest:
        # A full day block on a stronger chapter can undo the weakest chapter's cumulative priority.
        chosen.pop(next(reversed(chosen)))
        chosen[weakest] = weights[weakest]
        quota = _divisor_minutes(chosen, available)
    return chosen, quota, protect_weakest


def _reserve(remaining, gaps, probes, config):
    if not remaining or not probes:
        return 0
    if not gaps:
        return remaining
    # A one-minute shared budget cannot fund two disjoint pools. Keep the known gap funded.
    share = config["probe_share"]
    return min(remaining - 1, config["max_probe_minutes"], max(1, remaining * share.numerator // share.denominator))


def _probe_quota(weights, history, reserve, gaps, preferred):
    if gaps:
        key = next(iter(_choose(weights, history, 1, 1)))
        return {key: reserve}
    # Rotate at short budgets. With room for several chapters, give each a study block
    # and order the blocks and any remainder by self-report priority, then focus ID.
    order = lambda key: (-weights[key], key)
    slots = min(len(weights), max(1, reserve // preferred))
    selected = nsmallest(slots, weights, key=lambda key: (history[key], *order(key)))
    each, extra = divmod(reserve, slots)
    return {key: each + (index < extra) for index, key in enumerate(sorted(selected, key=order))}


def plan(args):
    config = config_values(args.get("config", {}))
    start, exam, on = (_day(args[key]) for key in ("start_date", "exam_date", "on"))
    version, trigger, goal, daily = (args[key] for key in ("version", "trigger", "goal", "daily_minutes"))
    if (start >= exam or on < start or not _natural(version, 1) or trigger not in TRIGGERS
            or goal not in ("pass", "high") or not _natural(daily, 1, 1440)):
        raise ValueError("日历、版本或约束无效")
    overrides = {_day(day): value for day, value in args["day_budgets"].items()}
    spent = {_day(day): value for day, value in args["minutes_by_day"].items()}
    activity = {_day(day) for day in args["assessment_activity_days"]}
    missed = {_day(day) for day in args["confirmed_missed"]}
    if (any(not start <= day < exam or not _natural(minutes, 0, 1440) for day, minutes in overrides.items())
            or any(not start <= day < exam or day > on or not _natural(minutes) for day, minutes in spent.items())
            or any(not start <= day < exam or day > on for day in activity)
            or any(not start <= day < exam or day >= on for day in missed)):
        raise ValueError("预算、用时或活动日期越界")
    focuses, reports, historical = _focus_data(args["focuses"], start, exam, on)
    observations = args.get("observations")
    if observations is not None and not isinstance(observations, (tuple, list)):
        raise ValueError("独立历史须为列表")
    evidence = historical if observations is None else _history(observations, focuses, start, exam, on, config)
    threshold = config[f"{goal}_threshold"]
    gaps = {key: threshold - item["measured"] for key, item in evidence.items() if item["measured"] < threshold}
    gap_weights = _integer_weights(gaps)
    weakest = min(gap_weights, key=lambda key: (-gap_weights[key], key), default=None)
    unknown = focuses.keys() - evidence.keys()
    probe_candidates = unknown or {key for key, item in evidence.items()
                                   if item["confidence"] == "limited" and key not in gaps}
    probes = {key: 2 if reports.get(key) == "needs_work" else 1 for key in sorted(probe_candidates)}
    preferred = config["preferred_minutes"]
    known_totals = dict.fromkeys(focuses, 0)
    probe_totals = dict.fromkeys(focuses, 0)
    tasks, confirm, day_audit = [], [], {}
    reasons = []
    day = start
    while on < exam and day < exam:
        day_budget = overrides.get(day, daily)
        used = spent.get(day, 0)
        if day < on:
            if focuses and day_budget and not used and day not in missed:
                confirm.append(day.isoformat())
                known_activity = "有独立测评活动，" if day in activity else ""
                reasons.append(f"{day} {known_activity}专注用时仍待确认。")
            day += timedelta(days=1)
            continue
        remaining = max(0, day_budget - used)
        reserve = _reserve(remaining, gap_weights, probes, config)
        available = remaining - reserve
        slots = 2 if goal == "high" and available >= 2 * preferred else 1
        chosen, known, protected = (_known_quota(gap_weights, known_totals, slots, available, weakest)
                                    if available and gap_weights else ({}, {}, False))
        probe = _probe_quota(probes, probe_totals, reserve, gap_weights, preferred) if reserve else {}
        quota = {}
        for key in dict.fromkeys((*known, *probe)):
            amount = known.get(key, 0) + probe.get(key, 0)
            known_totals[key] += known.get(key, 0)
            probe_totals[key] += probe.get(key, 0)
            if amount:
                quota[key] = amount
                tasks.append({"on": day.isoformat(), "focus_id": key, "label": focuses[key],
                              "minutes": amount, "basis": reports.get(key, "unknown")})
        day_audit[day.isoformat()] = {
            "budget": day_budget, "used": used, "remaining": remaining,
            "unallocated": remaining - sum(quota.values()), "probe_minutes": reserve, "quota": quota,
            "weak_candidates": list(chosen), "prefer_minimum_minutes": preferred,
        }
        if reserve and gaps:
            reasons.append(f"{day} 探测预留 {reserve} 分钟，剩余 {available} 分钟优先补漏。")
        elif reserve:
            reasons.append(f"{day} 无待补漏章节，可用 {reserve} 分钟全部用于摸底。")
        elif remaining == 1 and gaps and probes:
            reasons.append(f"{day} 仅余 1 分钟，保留已知薄弱章节配额，独立探测顺延。")
        if slots == 2 and len(gaps) >= 2:
            reasons.append(f"{day} 补漏预算达到 {2 * preferred} 分钟（每章偏好 {preferred} 分钟），"
                           "补漏槽位由 1 个增至 2 个，重新分配后原章节配额可能回撤。")
        elif goal == "high" and remaining and len(gaps) > slots:
            reasons.append(f"{day} 按 {preferred} 分钟专注粒度偏好选择 {slots} 个补漏章节。")
        if protected:
            reasons.append(f"{day} 本日整块补漏预算会让其他候选累计超过最薄弱章节，"
                           f"因此将 {weakest} 纳入当日补漏。")
        day += timedelta(days=1)

    confirmed = sorted(day.isoformat() for day in missed if not spent.get(day, 0))
    if confirmed:
        reasons.append(f"已确认漏学 {'、'.join(confirmed)}，按剩余日预算重排。")
    summaries = {}
    for key in sorted(focuses):
        result = evidence.get(key)
        if result is None:
            summaries[key] = {"measured": None, "families": 0, "confidence": "unknown", "references": [], "gap": None}
            note = "无有效独立评分，客观能力未知"
        else:
            summaries[key] = {**result, "measured": str(result["measured"]), "gap": str(gaps.get(key, 0))}
            confidence = "样本较充分" if result["confidence"] == "sufficient" else "证据有限"
            note = (f"实测得分率 {result['measured']}，已审核独立题族 {result['families']}，{confidence}，"
                    f"目标缺口 {gaps.get(key, 0)}")
        if key in reports:
            note += f"，有自报 {reports[key]}"
        reasons.append(f"{focuses[key]}（{key}）{note}。补漏 {known_totals[key]} 分钟，摸底 {probe_totals[key]} 分钟。")
    budget = sum(item["remaining"] for item in day_audit.values())
    planned = sum(task["minutes"] for task in tasks)
    header = (f"A-Lite {goal} 未来可用 {budget} 分钟，已分配 {planned} 分钟，"
              f"含摸底预留 {sum(probe_totals.values())} 分钟，未分配 {budget - planned} 分钟。")
    return {
        "decision": {"plan": {"version": version, "as_of": on.isoformat(), "reason": trigger,
                              "remaining_days": max(0, (exam - on).days), "remaining_minutes": planned, "tasks": tasks},
                     "reasons": [header, *reasons], "confirm_dates": confirm},
        "audit": {"by_day": day_audit, "evidence": summaries, "known_minutes": known_totals, "probe_minutes": probe_totals},
    }
