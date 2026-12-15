"""Synthetic WP1–WP4 port doubles for the WP5 example and tests."""

from contextlib import closing
from dataclasses import asdict
from datetime import date, timedelta
import json
from pathlib import Path
import sqlite3

from astrometric.contracts import Ability, ExamProfile, InputError, LearnerState, StudyPlan, StudyTask
from astrometric.local_orchestration import LocalAgent
from astrometric.model import ModelGateway
from astrometric.phase2_contracts import (
    Assessment, Attempt, CommitProgressRequest, CommitProgressResult, DiagnosisRequest, MissedDay,
    PackRef, PlanDecision, PlanningRequest, ProfileAccess, ProgressSnapshot, ReusableEvidence,
    ReuseRequest, ScoreRequest, ScoreResult, StudyConstraints,
)
from examples.phase2.samples import DATA_LITERACY, ECOLOGY, LEARNER, data_literacy_pack, ecology_pack


def synthetic_score(request: ScoreRequest) -> ScoreResult:
    attempt = request.attempt
    question = next(question for question in request.pack.questions if question.id == attempt.question_id)
    reference = (attempt, question.focus_id, question.source)
    if attempt.answer is None:
        return ScoreResult(*reference, "unanswered")
    rule = next((rule for rule in request.pack.rules if rule.ref == question.rule), None)
    if rule is None:
        return ScoreResult(*reference, "unscorable")
    return ScoreResult(*reference, "scored", rule.ref,
                       rule.max_points if attempt.answer == rule.answer else 0, rule.max_points)


def synthetic_diagnosis(request: DiagnosisRequest) -> Assessment:
    result, = request.scores
    return Assessment(request.profile_id, request.pack, request.focus_id, request.on,
                      (result.attempt.id,), result.points, result.max_points)


def synthetic_plan(request: PlanningRequest) -> PlanDecision:
    """Vary one representative task and use exact available time for test assertions."""
    profile, state = request.profile, request.state
    overrides = dict(request.constraints.day_budgets)
    setup = sorted(profile.focuses, key=lambda focus: focus.id)
    target = setup[0]
    if len(setup) > 1 and any(
        assessment.focus_id == target.id and assessment.points == assessment.max_points
        and assessment.attempt_ids for assessment in request.assessments
    ):
        target = setup[1]
    confirmations = []
    tasks = []
    for offset in range((profile.exam_date - profile.start_date).days):
        day = profile.start_date + timedelta(days=offset)
        budget = overrides.get(day, request.constraints.daily_minutes)
        if day < request.on:
            if budget and not state.minutes_by_day.get(day.isoformat(), 0) and day not in request.confirmed_missed:
                confirmations.append(day)
            continue
        remaining = max(0, budget - state.minutes_by_day.get(day.isoformat(), 0))
        if remaining:
            report = state.abilities.get(target.id)
            tasks.append(StudyTask(day, target.id, target.label, remaining,
                                   report.latest_self_report if report else "unknown"))
    plan = StudyPlan(request.version, request.on, request.trigger, max(0, (profile.exam_date - request.on).days),
                     sum(task.minutes for task in tasks), tuple(tasks))
    return PlanDecision(plan, ("合成规划替身",), tuple(confirmations))


def _dump(value) -> str:
    return json.dumps(asdict(value), ensure_ascii=False, default=date.isoformat, sort_keys=True)


def _load(raw: str, profile: ExamProfile) -> ProgressSnapshot:
    data = json.loads(raw)
    parse_date = date.fromisoformat
    plan = data["decision"]["plan"]
    decision = PlanDecision(
        StudyPlan(plan["version"], parse_date(plan["as_of"]), plan["reason"], plan["remaining_days"],
                  plan["remaining_minutes"], tuple(StudyTask(
                      parse_date(task["on"]), task["focus_id"], task["label"], task["minutes"], task["basis"],
                  ) for task in plan["tasks"])),
        tuple(data["decision"]["reasons"]), tuple(map(parse_date, data["decision"]["confirm_dates"])),
    )
    constraints = data["constraints"]
    state = data["state"]
    return ProgressSnapshot(
        profile, PackRef(**data["pack"]), StudyConstraints(
            constraints["goal"], constraints["daily_minutes"],
            tuple((parse_date(day), minutes) for day, minutes in constraints["day_budgets"]),
        ),
        LearnerState({focus: Ability(info["latest_self_report"], info["reports"], parse_date(info["last_on"]))
                      for focus, info in state["abilities"].items()}, state["minutes_by_day"]),
        decision, tuple(Assessment(
            item["profile_id"], PackRef(**item["pack"]), item["focus_id"], parse_date(item["on"]),
            tuple(item["attempt_ids"]), item["points"], item["max_points"],
        ) for item in data["assessments"]), tuple(map(parse_date, data["confirmed_missed"])),
    )


class SyntheticProgress:
    """Disposable SQLite test double. It shares neither schema nor DB with the app."""

    def __init__(self, path: Path):
        self.path = path
        self.fail_after_event = False
        self.grant = False
        self.issued = {}
        samples = ((ECOLOGY, ecology_pack()), (DATA_LITERACY, data_literacy_pack()))
        self.profiles = {profile.id: profile for profile, _ in samples}
        self.packs = {pack.ref: pack for _, pack in samples}
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS samples (owner, profile, snapshot, PRIMARY KEY(owner, profile))")
            db.execute("CREATE TABLE IF NOT EXISTS events (owner, profile, id, kind, data, version, "
                       "PRIMARY KEY(owner, profile, id))")
            for profile, pack in samples:
                constraints = StudyConstraints(profile.goal, profile.daily_minutes)
                state = LearnerState()
                decision = synthetic_plan(PlanningRequest(profile, pack.ref, constraints, state,
                                                          profile.start_date, 1, "initial"))
                snapshot = ProgressSnapshot(profile, pack.ref, constraints, state, decision)
                db.execute("INSERT OR IGNORE INTO samples VALUES (?, ?, ?)", (LEARNER, profile.id, _dump(snapshot)))

    def load_pack(self, reference):
        pack = self.packs.get(reference)
        if pack is None:
            raise InputError("测试题包不可用")
        return pack

    def _read(self, db, access: ProfileAccess) -> ProgressSnapshot:
        row = db.execute("SELECT snapshot FROM samples WHERE owner = ? AND profile = ?", (
            access.learner_id, access.profile_id,
        )).fetchone()
        if row is None:
            raise InputError("测试档案不可访问")
        return _load(row[0], self.profiles[access.profile_id])

    def read(self, access: ProfileAccess) -> ProgressSnapshot:
        with closing(sqlite3.connect(self.path)) as db:
            return self._read(db, access)

    def issue(self, access: ProfileAccess, attempt: Attempt) -> str:
        self.read(access)
        self.issued[access, attempt.id] = attempt
        return attempt.id

    def read_issued(self, access: ProfileAccess, attempt_id: str) -> Attempt:
        try:
            return self.issued[access, attempt_id]
        except KeyError:
            raise InputError("测试发题记录不可访问") from None

    def commit(self, request: CommitProgressRequest) -> CommitProgressResult:
        owner, profile = request.access.learner_id, request.access.profile_id
        event = request.event
        version = request.decision.plan.version
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            current = self._read(db, request.access)
            if event is not None:
                event_id = event.attempt.id if isinstance(event, ScoreResult) else event.id
                kind = type(event).__name__
                previous = db.execute("SELECT kind, data, version FROM events WHERE owner = ? AND profile = ? AND id = ?",
                                      (owner, profile, event_id)).fetchone()
                event_data = _dump(event)
                if previous is not None:
                    if (kind, event_data) != previous[:2]:
                        raise InputError("测试事件 ID 已使用")
                    return CommitProgressResult(previous[2], True)
                db.execute("INSERT INTO events VALUES (?, ?, ?, ?, ?, ?)",
                           (owner, profile, event_id, kind, event_data, version))
            if current.decision.plan.version != request.expected_plan_version:
                raise InputError("测试计划版本冲突")
            if self.fail_after_event:
                raise sqlite3.OperationalError("synthetic error after event write")
            missed = set(current.confirmed_missed)
            if isinstance(event, MissedDay):
                if request.state.minutes_by_day.get(event.day.isoformat(), 0):
                    raise InputError("测试日期已有学习记录")
                missed.add(event.day)
            missed = tuple(sorted(day for day in missed if not request.state.minutes_by_day.get(day.isoformat(), 0)))
            snapshot = ProgressSnapshot(current.profile, current.pack, request.constraints, request.state,
                                        request.decision, request.assessments, missed)
            db.execute("UPDATE samples SET snapshot = ? WHERE owner = ? AND profile = ?", (_dump(snapshot), owner, profile))
        return CommitProgressResult(version, False)

    def reuse(self, request: ReuseRequest) -> tuple[ReusableEvidence, ...]:
        self.read(request.target)
        self.read(ProfileAccess(request.target.learner_id, request.source_profile_id))
        if not (self.grant and request.source_profile_id == ECOLOGY.id and request.target.profile_id == DATA_LITERACY.id
                and request.target_focus_id == "sample-comparison"):
            return ()
        return (ReusableEvidence(ECOLOGY.id, "sampling", request.target_focus_id, "synthetic-evidence",
                                 ECOLOGY.start_date, 1, 1, "synthetic-grant"),)

    def agent(self, *, learner_id: str = LEARNER, model: ModelGateway | None = None, **overrides) -> LocalAgent:
        ports = {"load_pack": self.load_pack, "score": synthetic_score, "diagnose": synthetic_diagnosis,
                 "plan": synthetic_plan, "read_progress": self.read, "commit": self.commit, "reuse": self.reuse,
                 "read_issued": self.read_issued}
        return LocalAgent(learner_id=learner_id, model=model, **(ports | overrides))
