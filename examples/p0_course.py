"""Run and recover a local real-course scenario using the frozen business ports."""

import argparse
from collections import Counter
from dataclasses import asdict
from datetime import date, timedelta
from hashlib import sha256
import json
from pathlib import Path

from astrometric.a_lite import ALite
from astrometric.contracts import Focus, InputError
from astrometric.exam_pack import ExamPackCatalog, QuestionReview, RuleDraft
from astrometric.learner_memory import LearnerMemory
from astrometric.local_orchestration import LocalAgent
from astrometric.phase2_contracts import MissedDay, PackRef, ProfileAccess, RuleRef, StudyConstraints


START = date(2026, 11, 29)
EXAM = START + timedelta(days=6)


def _snapshot(value):
    return json.loads(json.dumps(asdict(value), ensure_ascii=False, default=date.isoformat))


def _dump(path, value):
    with path.open("x", encoding="utf-8", newline="\n") as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2)
        stream.write("\n")


def load_course(materials, manifest_path, approval_path=None):
    manifest_bytes = manifest_path.read_bytes()
    manifest = json.loads(manifest_bytes)
    manifest_hash = sha256(manifest_bytes).hexdigest()
    approval = json.loads(approval_path.read_bytes()) if approval_path else None
    if approval is not None:
        if (approval.get("manifest_sha256") != manifest_hash
                or approval.get("scope") != "authorized_local"
                or not all(isinstance(approval.get(key), str) and approval[key].strip()
                           for key in ("reviewer", "review_ref", "reviewed_on"))
                or date.fromisoformat(approval["reviewed_on"]).isoformat() != approval["reviewed_on"]):
            raise InputError("人审记录须绑定题包摘要、审核者、记录、日期与本机授权范围")

    source = manifest["source"]
    source_path = (materials / source["relative_path"]).resolve()
    if not source_path.is_relative_to(materials.resolve()):
        raise InputError("课程源文件须位于受限资料目录内")
    permission = (source["authorization_ref"], source["sha256"])
    catalog = ExamPackCatalog(authorize=lambda ref, digest: (ref, digest) == permission)
    extraction = catalog.extract(source_path, use="authorized_local", authorization_ref=permission[0])
    unit_refs = {unit.source.unit_id.rsplit(":", 1)[1]: unit.source for unit in extraction.units}
    chapters = manifest["chapters"]
    questions = [question for chapter in chapters for question in chapter["questions"]]
    if (not 25 <= len(questions) <= 30 or len(chapters) != 5
            or len({item["family_id"] for item in questions}) != len(questions)):
        raise InputError("P0 课程须含五章、25～30 题，独立题池使用不同题族")

    focuses, reviews, rules = [], [], []
    for chapter in chapters:
        entries = chapter["questions"]
        purposes = Counter(item["purpose"] for item in entries)
        if not (purposes["practice"] >= 1 and purposes["diagnostic"] >= 2 and purposes["retest"] >= 2):
            raise InputError("每章须含练习与各两道独立检测题")
        for item in entries:
            anchor = unit_refs.get(item["source_unit"])
            choices = tuple(item["choices"])
            index = item["answer_index"]
            if (anchor is None or anchor.page != item["page"] or type(index) is not int
                    or not 0 <= index < len(choices) or not item["scoring_basis"].strip()):
                raise InputError(f"题源锚点、客观选项或评分依据无效：{item['id']}")
            review_ref = approval["review_ref"] if approval is not None else f"pending-human-review:{manifest_hash}"
            review = QuestionReview(item["id"], anchor, chapter["id"], review_ref,
                                    item["prompt"], choices, item["family_id"], item["purpose"])
            reviews.append(review)
            rules.append(RuleDraft(
                review.question_id, anchor, review_ref, RuleRef(review.question_id, manifest["rule_version"]),
                choices[index], 1, evidence=anchor,
            ))
        focuses.append(Focus(
            chapter["id"], chapter["label"], "human_review" if approval is not None else "structural_group",
            tuple(unit_refs[item["source_unit"]].unit_id for item in entries),
        ))
    ref = PackRef(manifest["pack"]["id"], "1" if approval is not None else manifest["pack"]["version"])
    edition = catalog.publish(ref, (extraction,), focuses=tuple(focuses), reviews=tuple(reviews),
                              rule_drafts=tuple(rules))
    assert len(edition.question_policy) == len(edition.pack.rules) == len(questions)
    summary = {
        "course": manifest["course"], "review_status": "human_approved" if approval else "pending_human_review",
        "pack": asdict(ref), "fingerprint": edition.fingerprint, "manifest_sha256": manifest_hash,
        "source_sha256": extraction.sha256, "questions": len(questions), "chapters": len(chapters),
        "pools": dict(Counter(item["purpose"] for item in questions)),
        "source_unit_states": dict(Counter(item.status for item in edition.candidates)),
    }
    return catalog, ref, manifest, summary


def _refuse(trace, operation, call):
    try:
        call()
    except InputError as error:
        trace[operation] = {"exception": type(error).__name__, "message": str(error)}
    else:
        raise AssertionError(f"Expected InputError for {operation}")


def _account(snapshot):
    plan = snapshot.decision.plan
    planned = Counter()
    for task in plan.tasks:
        assert plan.as_of <= task.on < snapshot.profile.exam_date
        planned[task.on] += task.minutes
    assert sum(planned.values()) == plan.remaining_minutes
    overrides = dict(snapshot.constraints.day_budgets)
    rows = {}
    for offset in range((snapshot.profile.exam_date - plan.as_of).days):
        day = plan.as_of + timedelta(days=offset)
        used = snapshot.state.minutes_by_day.get(day.isoformat(), 0)
        budget = overrides.get(day, snapshot.constraints.daily_minutes)
        remaining = max(0, budget - used)
        assert planned[day] <= remaining
        rows[day.isoformat()] = {"budget": budget, "used": used, "planned": planned[day], "remaining": remaining}
    return rows


def _agent(catalog, store, learner_id, clock, planner):
    options = {"planner": ALite()} if planner == "a-lite" else {}
    return LocalAgent.from_modules(learner_id=learner_id, catalog=catalog, store=store, clock=clock, **options)


def _walk(catalog, ref, manifest, store, planner, scenario):
    day = START
    learner = f"p0-b-{scenario}"
    profile = f"{scenario}-course"
    access = ProfileAccess(learner, profile)
    agent = _agent(catalog, store, learner, lambda: day, planner)
    focus = manifest["chapters"][0]["id"]
    policy = catalog.edition(ref).question_policy
    pack = catalog(ref)
    rules = {rule.ref: rule for rule in pack.rules}
    answers = {question.id: rules[question.rule].answer for question in pack.questions}
    trace = {}

    initial = agent.enroll(profile, ref, title=manifest["course"], exam_date=EXAM,
                           constraints=StudyConstraints("pass", 30))
    assert initial.assessments == () and initial.state.abilities == {}
    trace["enroll"] = _snapshot(initial)
    trace["budget_initial"] = _account(initial)

    def offer(purpose):
        result = agent.issue_assessment(profile, focus, purpose=purpose, count=2, min_independent=2, closes_on=day)
        assert result.shortfall == 0 and len(result.items) == 2 and result.batch_id
        assert all(policy[item.question.id][1] == purpose and set(asdict(item.question)) == {"id", "prompt", "choices"}
                   for item in result.items)
        trace[f"{purpose}_offer"] = _snapshot(result)
        return result.items

    def submit(item, *, correct):
        key = answers[item.question.id]
        answer = key if correct else next(choice for choice in item.question.choices if choice != key)
        result = agent.submit_answer(profile, item.attempt_id, answer=answer)
        assert result.score.points == int(correct) and result.score.max_points == 1
        return result, answer

    first, second = offer("diagnostic")
    assert _snapshot(agent.question(profile, first.attempt_id)) == _snapshot(first.question)
    _refuse(trace, "invalid_option", lambda: agent.submit_answer(profile, first.attempt_id, answer="⸻ INVALID ⸻"))
    part, _ = submit(first, correct=False)
    assert part.score.independent and part.diagnosis_pending and part.snapshot.assessments == ()
    trace["diagnostic_pending"] = _snapshot(part)
    measured, _ = submit(second, correct=False)
    measured_rows = measured.snapshot.assessments
    assert len(measured_rows) == 1 and (measured_rows[0].points, measured_rows[0].max_points) == (0, 2)
    assert len(initial.profile.focuses) - len(measured_rows) == 4
    trace["diagnostic_complete"] = _snapshot(measured)
    _refuse(trace, "diagnostic_solution_blocked", lambda: agent.practice_feedback(profile, first.attempt_id))
    trace["budget_diagnosed"] = _account(measured.snapshot)
    today_plan = sum(task.minutes for task in measured.snapshot.decision.plan.tasks
                     if task.on == day and task.focus_id == focus)
    assert today_plan > 0
    focus_report = {"event_id": "focus-confirmed", "on": day, "focus_id": focus, "minutes": min(12, today_plan)}
    pending = agent.submit_focus_report(profile, **focus_report)
    assert pending.status == "pending_confirmation" and pending.progress is None
    assert store.read_progress(access) == measured.snapshot
    trace["focus_pending"] = _snapshot(pending)
    report = agent.submit_focus_report(profile, **focus_report, self_report="needs_work")
    booked = report.progress
    assert report.status == "recorded" and booked.score is None
    assert booked.snapshot.assessments == measured_rows
    assert booked.snapshot.state.minutes_by_day == {day.isoformat(): focus_report["minutes"]}
    trace["focus_booked"] = _snapshot(report)
    trace["budget_booked"] = _account(booked.snapshot)
    duplicate = agent.submit_focus_report(profile, **focus_report, self_report="needs_work").progress
    assert duplicate.receipt.duplicate and duplicate.receipt.applied_plan_version == booked.receipt.applied_plan_version
    assert duplicate.snapshot == booked.snapshot
    trace["focus_duplicate"] = _snapshot(duplicate)
    changed = {**focus_report, "minutes": focus_report["minutes"] + 1}
    _refuse(trace, "focus_event_conflict", lambda: agent.submit_focus_report(profile, **changed, self_report="needs_work"))
    invalid = {**focus_report, "event_id": "focus-invalid", "minutes": -1}
    _refuse(trace, "focus_negative_minutes", lambda: agent.submit_focus_report(profile, **invalid,
                                                                              self_report="needs_work"))

    practice = agent.issue_practice(profile, focus)
    practice_item, = practice.items
    practice_score, _ = submit(practice_item, correct=True)
    assert not practice_score.score.independent and practice_score.snapshot.assessments == measured_rows
    agent.practice_feedback(profile, practice_item.attempt_id)
    practice_family, purpose = policy[practice_item.question.id]
    assert purpose == "practice" and store.read_exposed_families(access) == {practice_family}
    trace["practice_exposure"] = {"family_id": practice_family, "independent": practice_score.score.independent}

    day += timedelta(days=2 if scenario == "deviation" else 1)
    visit = agent.show(profile)
    missed = START + timedelta(days=1)
    assert visit.snapshot.decision.confirm_dates == ((missed,) if scenario == "deviation" else ())
    assert visit.snapshot.assessments == measured_rows
    trace["visit"] = _snapshot(visit)
    test_one, test_two = offer("retest")
    families = {policy[item.question.id][0] for item in (first, second, practice_item, test_one, test_two)}
    assert len(families) == 5 and practice_family not in {policy[item.question.id][0] for item in (test_one, test_two)}
    retest_part, _ = submit(test_one, correct=True)
    assert retest_part.diagnosis_pending and retest_part.snapshot.assessments == measured_rows
    trace["retest_pending"] = _snapshot(retest_part)
    retested, answer = submit(test_two, correct=True)
    assert retested.score.independent and not retested.diagnosis_pending
    updated, = retested.snapshot.assessments
    assert (updated.points, updated.max_points) == (2, 2) and updated.attempt_ids != measured_rows[0].attempt_ids
    assert retested.snapshot.state.minutes_by_day == booked.snapshot.state.minutes_by_day
    trace["retest_complete"] = _snapshot(retested)
    trace["budget_retested"] = _account(retested.snapshot)
    history = store.read_scoring_history(access, ref, focus)
    score_dup = agent.submit_answer(profile, test_two.attempt_id, answer=answer)
    assert score_dup.receipt.duplicate and score_dup.receipt.applied_plan_version == retested.receipt.applied_plan_version
    assert store.read_scoring_history(access, ref, focus) == history and score_dup.snapshot == retested.snapshot
    trace["score_duplicate"] = _snapshot(score_dup)
    _refuse(trace, "score_event_conflict", lambda: agent.submit_answer(profile, test_two.attempt_id, answer=None))
    shortage = agent.issue_assessment(profile, focus, purpose="retest", count=1, min_independent=1, closes_on=day)
    assert (shortage.items, shortage.available, shortage.shortfall, shortage.reason) == (
        (), 0, 1, "insufficient_eligible_questions",
    )
    trace["spent_retest_pool"] = _snapshot(shortage)
    assert store.read_progress(access).assessments == (updated,)

    if scenario == "deviation":
        confirmed = agent.confirm_missed(profile, MissedDay("confirm-no-study", missed, day))
        assert confirmed.snapshot.decision.confirm_dates == ()
        assert confirmed.snapshot.state.minutes_by_day == booked.snapshot.state.minutes_by_day
        trace["confirm_missed"] = _snapshot(confirmed)
        squeezed = StudyConstraints("pass", 30, ((day, 1), (day + timedelta(days=1), 0)))
        replanned = agent.change_constraints(profile, day, squeezed)
        assert replanned.snapshot.assessments == (updated,)
        final = replanned.snapshot
        before = retested.snapshot.decision.plan.version
        trace["constraints_changed"] = _snapshot(replanned)
        trace["plan_difference"] = _snapshot(agent.compare_plans(profile, before, final.decision.plan.version))
        assert trace["plan_difference"]["basis_changed"]
        assert agent.plan_at(profile, before).plan.tasks != final.decision.plan.tasks
        daily = _account(final)
        assert daily[day.isoformat()]["planned"] <= 1 and daily[(day + timedelta(days=1)).isoformat()]["planned"] == 0
        _refuse(trace, "invalid_plan_comparison", lambda: agent.compare_plans(profile, before, before))
        _refuse(trace, "bad_budget", lambda: StudyConstraints("pass", 0))
    else:
        final = retested.snapshot
        before = measured.snapshot.decision.plan.version
        trace["plan_difference"] = _snapshot(agent.compare_plans(profile, before, final.decision.plan.version))
    trace["budget_final"] = _account(final)
    trace["saved"] = _snapshot(final)
    trace["history"] = [_snapshot(agent.plan_at(profile, version))
                        for version in range(1, final.decision.plan.version + 1)]
    trace["restart_inputs"] = {
        "day": day.isoformat(), "learner": learner, "profile": profile, "focus": focus,
        "timer": {**focus_report, "on": focus_report["on"].isoformat(), "self_report": "needs_work"},
        "last_answer": {"id": test_two.attempt_id, "answer": answer},
        "scored_records": len(history),
    }
    return trace


def recover(catalog, ref, db_path, evidence, planner):
    result = {}
    with LearnerMemory(db_path) as store:
        for scenario, trace in evidence["scenarios"].items():
            args = trace["restart_inputs"]
            day = date.fromisoformat(args["day"])
            agent = _agent(catalog, store, args["learner"], lambda: day, planner)
            profile = args["profile"]
            access = ProfileAccess(args["learner"], profile)
            assert _snapshot(store.read_progress(access)) == trace["saved"]
            historic = [_snapshot(agent.plan_at(profile, version)) for version in range(1, len(trace["history"]) + 1)]
            assert historic == trace["history"]
            revisit = agent.show(profile)
            assert revisit.receipt is None and _snapshot(revisit.snapshot) == trace["saved"]
            payload = {**args["timer"], "on": date.fromisoformat(args["timer"]["on"])}
            timer = agent.submit_focus_report(profile, **payload).progress
            item = args["last_answer"]
            scored = agent.submit_answer(profile, item["id"], answer=item["answer"])
            assert _snapshot(timer.receipt) == trace["focus_duplicate"]["receipt"]
            assert _snapshot(scored.receipt) == trace["score_duplicate"]["receipt"]
            assert _snapshot(store.read_progress(access)) == trace["saved"]
            assert len(store.read_scoring_history(access, ref, args["focus"])) == args["scored_records"]
            assert store.read_exposed_families(access) == {trace["practice_exposure"]["family_id"]}
            result[scenario] = {"snapshot_equal": True, "history_equal": True, "versions": len(historic),
                                "timer_receipt": _snapshot(timer.receipt), "score_receipt": _snapshot(scored.receipt),
                                "exposure_recovered": True}
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("inspect", "run", "recover"))
    parser.add_argument("--materials", type=Path, required=True)
    parser.add_argument("--pack", type=Path, required=True)
    review = parser.add_mutually_exclusive_group(required=True)
    review.add_argument("--candidate", action="store_true", help="Isolated engineering rehearsal pending human review")
    review.add_argument("--approval", type=Path, help="Trusted local human review record for this pack digest")
    parser.add_argument("--planner", choices=("wp3", "a-lite"), default="wp3")
    parser.add_argument("--outdir", type=Path)
    args = parser.parse_args()
    if args.mode != "inspect" and args.outdir is None:
        parser.error("--outdir is required for a run or recovery")
    catalog, ref, manifest, summary = load_course(args.materials, args.pack, args.approval)
    if args.mode != "inspect":
        args.outdir.mkdir(parents=True, exist_ok=True)
        db_path = args.outdir / f"{args.planner}.sqlite3"
        trace = args.outdir / f"{args.planner}-run.json"
        if args.mode == "run":
            if db_path.exists() or trace.exists():
                parser.error("run requires an unused database and trace path")
            with LearnerMemory(db_path) as store:
                scenarios = {name: _walk(catalog, ref, manifest, store, args.planner, name)
                             for name in ("normal", "deviation")}
            _dump(trace, {"pack": summary, "planner": args.planner, "learner_events": "scripted",
                          "external_model_calls": 0, "scenarios": scenarios})
        else:
            if not db_path.is_file():
                parser.error("recover requires the matching existing database")
            evidence = json.loads(trace.read_bytes())
            assert evidence["pack"] == summary and evidence["planner"] == args.planner
            recovered = recover(catalog, ref, db_path, evidence, args.planner)
            _dump(args.outdir / f"{args.planner}-recover.json", recovered)
    print(json.dumps({"mode": args.mode, "planner": args.planner, **summary}, ensure_ascii=False))


if __name__ == "__main__":
    main()
