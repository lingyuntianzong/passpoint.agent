"""Measure the current WP3 and the real, offline LocalAgent against synthetic workloads."""

import argparse
from dataclasses import asdict, dataclass, replace
from datetime import timedelta
import json
from math import ceil
import os
from pathlib import Path
import platform
from shutil import copyfile
import sqlite3
from statistics import median
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import perf_counter_ns

from astrometric.a_lite import ALite
from astrometric.a_lite_core import plan as plan_a_lite
from astrometric.adaptive_planning import plan_study
from astrometric.contracts import StudyEvent
from astrometric.learner_memory import LearnerMemory
from astrometric.local_orchestration import LocalAgent
from astrometric.phase2_contracts import PackRef, PlanningRequest, ProfileAccess, StudyConstraints
from examples.phase2.samples import START

from .fixtures import Scope, build_catalog


ACCESS = ProfileAccess("synthetic-t32-benchmark", "synthetic-t32-benchmark-profile")
REPO = Path(__file__).resolve().parents[2]


@dataclass(frozen=True)
class Workload:
    name: str
    scopes: int
    items_per_scope: int
    exam_days: int
    feedback_events: int
    scored_attempts: int


WORKLOADS = (
    Workload("small", 4, 5, 12, 4, 3),
    Workload("medium", 12, 8, 28, 24, 12),
    Workload("large", 32, 12, 60, 80, 48),
)


def summarize(samples):
    ordered = sorted(samples)
    return {
        "samples": len(samples),
        "median_ms": round(median(samples) / 1_000_000, 6),
        "p95_ms": round(ordered[ceil(len(ordered) * 0.95) - 1] / 1_000_000, 6),
        "measurements_ns": samples,
    }


def timed(call):
    start = perf_counter_ns()
    outcome = call()
    return perf_counter_ns() - start, outcome


def core_input(store):
    snapshot = store.read_progress(ACCESS)
    plan = snapshot.decision.plan
    activity = store.read_assessment_activity_days(ACCESS, snapshot.pack, through_version=plan.version)
    request = PlanningRequest(snapshot.profile, snapshot.pack, snapshot.constraints, snapshot.state, plan.as_of,
                              plan.version + 1, "review", snapshot.assessments, snapshot.confirmed_missed)
    return request, activity


def core_once(db, planner="wp3"):
    # In a fresh Python process, there is no earlier planner call.
    if planner == "a-lite":
        inputs = json.loads(db.with_name("a-lite-input.json").read_bytes())
        elapsed, _ = timed(lambda: plan_a_lite(inputs))
        return elapsed
    with LearnerMemory(db) as store:
        request, activity = core_input(store)
    elapsed, _ = timed(lambda: plan_study(request, assessment_activity_days=activity))
    return elapsed


def _agent(catalog, store, on, planner="wp3"):
    return LocalAgent.from_modules(learner_id=ACCESS.learner_id, catalog=catalog, store=store, clock=lambda: on,
                                   planner=ALite() if planner == "a-lite" else plan_study)


def _review_families(catalog, ref, items_per_scope):
    edition = catalog.edition(ref)
    reviewed = PackRef(ref.id, "2")
    roles = ("practice", *("diagnostic",) * (items_per_scope - 2), "retest")
    reviews = tuple(replace(item, family_id=item.question_id,
                            purpose=roles[int(item.question_id.rsplit("-", 1)[1]) - 1])
                    for item in edition.reviews)
    catalog.publish(reviewed, edition.sources, focuses=edition.focuses, reviews=reviews, rule_drafts=edition.rule_drafts)
    return reviewed


def seed_database(directory: Path, workload: Workload, planner="wp3", reviewed_pack=False):
    scopes = tuple(Scope(f"scope-{index:03d}", f"合成观测范围 {index}", workload.items_per_scope)
                   for index in range(workload.scopes))
    catalog, ref = build_catalog(directory, scopes, workload.name)
    if reviewed_pack:
        ref = _review_families(catalog, ref, workload.items_per_scope)
    exam = START + timedelta(days=workload.exam_days)
    on = START + timedelta(days=workload.exam_days // 3)
    db = directory / "seed.sqlite3"
    with LearnerMemory(db) as store:
        _agent(catalog, store, START, planner).enroll(ACCESS.profile_id, ref, title="合成观测性能", exam_date=exam,
                                                    constraints=StudyConstraints("high", 30))
        agent = _agent(catalog, store, on, planner)
        for index in range(workload.feedback_events):
            focus_id = scopes[index % len(scopes)].id
            day = START + timedelta(days=index % ((on - START).days + 1))
            report = "ready" if index % 3 else "needs_work"
            agent.submit_feedback(ACCESS.profile_id, StudyEvent(f"synthetic-feedback-{index}", day, focus_id,
                                                                report, 2 + index % 3))
        for index in range(workload.scored_attempts):
            focus_id = scopes[index % len(scopes)].id
            offer = agent.issue_assessment(ACCESS.profile_id, focus_id, purpose="diagnostic", count=1,
                                           min_independent=1, closes_on=on)
            item, = offer.items
            agent.submit_answer(ACCESS.profile_id, item.attempt_id, answer=item.question.choices[index % 2])
        offer = agent.issue_assessment(ACCESS.profile_id, scopes[0].id, purpose="retest", count=1,
                                       min_independent=1, closes_on=on)
        pending, = offer.items
        request, activity = core_input(store)
        snapshot = store.read_progress(ACCESS)
        if planner == "a-lite":
            evidence = agent._require_runtime().evidence(ACCESS, snapshot, on, None)
            inputs = ALite().node_input(request, activity, evidence.observations)
            db.with_name("a-lite-input.json").write_text(json.dumps(inputs, ensure_ascii=False), encoding="utf-8")
        revisions = snapshot.decision.plan.version
        assert revisions == 1 + workload.feedback_events + workload.scored_attempts
        assert len(store.read_study_history(ACCESS)) == workload.feedback_events
        assert sum(len(store.read_scoring_history(ACCESS, ref, scope.id)) for scope in scopes) == workload.scored_attempts
        assert len(store.read_batches(ACCESS, ref)) == workload.scored_attempts + 1
    return db, catalog, on, pending, request, activity


def _measure_core(db, request, activity, first_samples, repetitions, planner):
    first = [int(subprocess.check_output(
        [sys.executable, "-B", "-X", "utf8", "-m", "examples.decision_baseline.benchmark", "--core-first", str(db),
         "--planner", planner],
        cwd=REPO,
    )) for _ in range(first_samples)]

    if planner == "a-lite":
        inputs = json.loads(db.with_name("a-lite-input.json").read_bytes())

        def call():
            return plan_a_lite(inputs)
    else:
        def call():
            return plan_study(request, assessment_activity_days=activity)

    expected = call()
    for _ in range(10):
        call()
    warm = []
    for _ in range(repetitions):
        duration, result = timed(call)
        assert result == expected
        warm.append(duration)
    return {"first": summarize(first), "steady": summarize(warm)}


def _measure_show(db, catalog, on, version, first_samples, repetitions, planner):
    def visit(agent):
        duration, result = timed(lambda: agent.show(ACCESS.profile_id))
        assert result.receipt is None and result.snapshot.decision.plan.version == version
        return duration

    first = []
    for _ in range(first_samples):
        with LearnerMemory(db) as store:
            first.append(visit(_agent(catalog, store, on, planner)))
    with LearnerMemory(db) as store:
        agent = _agent(catalog, store, on, planner)
        for _ in range(3):
            visit(agent)
        warm = [visit(agent) for _ in range(repetitions)]
    return {"first": summarize(first), "steady": summarize(warm)}


def _measure_submit(db, catalog, on, pending, version, first_samples, repetitions, planner):
    trial_db = db.with_name("trial.sqlite3")

    def visit(*, prime):
        # Copy the same database before each trial. Neither the input size nor the committed event count drifts.
        copyfile(db, trial_db)
        with LearnerMemory(trial_db) as store:
            agent = _agent(catalog, store, on, planner)
            if prime:
                before = agent.show(ACCESS.profile_id)
                assert before.receipt is None and before.snapshot.decision.plan.version == version
                agent.question(ACCESS.profile_id, pending.attempt_id)
            duration, result = timed(lambda: agent.submit_answer(
                ACCESS.profile_id, pending.attempt_id, answer=pending.question.choices[1],
            ))
            assert (result.receipt.applied_plan_version, result.receipt.duplicate) == (version + 1, False)
            assert result.score.status == "scored" and result.score.points == result.score.max_points
            assert any(pending.attempt_id in item.attempt_ids for item in result.snapshot.assessments)
            return duration

    first = [visit(prime=False) for _ in range(first_samples)]
    warm = [visit(prime=True) for _ in range(repetitions)]
    return {"first": summarize(first), "steady": summarize(warm)}


def _processor_name():
    if sys.platform == "win32":
        import winreg

        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\CentralProcessor\0") as cpu:
                return winreg.QueryValueEx(cpu, "ProcessorNameString")[0].strip()
        except OSError:
            pass
    return platform.processor() or platform.machine()


def benchmark(first_samples, core_samples, entry_samples, workloads=WORKLOADS, *, planner="wp3", reviewed_pack=False):
    results = []
    with TemporaryDirectory(prefix="passpoint-t32-performance-") as folder:
        for workload in workloads:
            directory = Path(folder) / workload.name
            directory.mkdir()
            db, catalog, on, pending, request, activity = seed_database(directory, workload, planner, reviewed_pack)
            current = request.version - 1
            results.append({
                "input": {
                    **asdict(workload), "questions": workload.scopes * workload.items_per_scope,
                    "remaining_days": (request.profile.exam_date - on).days,
                    "plan_versions": current, "database_bytes": db.stat().st_size,
                },
                "core": _measure_core(db, request, activity, first_samples, core_samples, planner),
                "show": _measure_show(db, catalog, on, current, first_samples, entry_samples, planner),
                "submit_answer": _measure_submit(db, catalog, on, pending, current, first_samples, entry_samples, planner),
            })
    return {
        "synthetic": True, "model_calls": 0, "platform": platform.platform(),
        "processor": _processor_name(), "logical_cpus": os.cpu_count(),
        "python": platform.python_version(), "sqlite": sqlite3.sqlite_version,
        "timer": "perf_counter_ns", "p95": "nearest rank", "workloads": results,
        "planner": planner, "reviewed_pack": reviewed_pack,
        "core_input": "preprojected_history" if planner == "a-lite" else "typed_planning_request",
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--first-samples", type=int, default=9)
    parser.add_argument("--core-samples", type=int, default=101)
    parser.add_argument("--entry-samples", type=int, default=31)
    parser.add_argument("--workload", choices=[item.name for item in WORKLOADS])
    parser.add_argument("--core-first", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--planner", choices=("wp3", "a-lite"), default="wp3")
    parser.add_argument("--reviewed-pack", action="store_true")
    args = parser.parse_args()
    if args.core_first is not None:
        print(core_once(args.core_first, args.planner))
        return
    if min(args.first_samples, args.core_samples, args.entry_samples) < 1:
        parser.error("sample counts must be positive")
    selection = tuple(item for item in WORKLOADS if args.workload in (None, item.name))
    print(json.dumps(benchmark(args.first_samples, args.core_samples, args.entry_samples, selection,
                               planner=args.planner, reviewed_pack=args.reviewed_pack or args.planner == "a-lite"),
                     indent=2))


if __name__ == "__main__":
    main()
