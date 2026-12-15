"""Trusted adapters for the real local Agent ports."""

from collections import defaultdict
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import date
from hashlib import sha256
import json
from typing import Literal, Protocol
from uuid import uuid4

from . import assessment, learner_memory as memory, practice
from .a_lite import ALite, IndependentObservation
from .agent import run_skill
from .contracts import ExamProfile, InputError, LearnerState, StartRequest
from .exam_pack import ExamPackCatalog
from .phase2_contracts import (
    Assessment, Attempt, PackRef, PlanDecision, PlanningRequest, ProfileAccess, ProgressSnapshot, ScoreResult,
    StudyConstraints,
)


class LocalPlanner(Protocol):
    def __call__(self, request: PlanningRequest, /, *,
                 assessment_activity_days: tuple[date, ...] = ()) -> PlanDecision: ...


@dataclass(frozen=True)
class QuestionOffer:
    attempt_id: str
    question: practice.VisibleQuestion


@dataclass(frozen=True)
class QuestionOffers:
    items: tuple[QuestionOffer, ...]
    available: int
    shortfall: int
    batch_id: str | None = None
    reason: Literal["insufficient_eligible_questions"] | None = None


@dataclass(frozen=True)
class PlanningEvidence:
    active: tuple[Assessment, ...]
    outcomes: tuple[memory.BatchOutcome, ...]
    activity: tuple[date, ...]
    observations: tuple[IndependentObservation, ...] = ()


def _store_issue(issue: practice.IssuedQuestion) -> memory.IssuedQuestion:
    return memory.IssuedQuestion(
        issue.access, issue.pack, issue.focus_id, issue.question_id, issue.attempt_id, issue.purpose,
        issue.issued_on, issue.expires_on, issue.batch_id,
    )


def _practice_issue(issue: memory.IssuedQuestion) -> practice.IssuedQuestion:
    return practice.IssuedQuestion(
        issue.access, issue.pack, issue.focus_id, issue.question_id, issue.attempt_id, issue.purpose,
        issue.issued_on, issue.expires_on, issue.batch_id,
    )


def _practice_exposure(exposure: memory.AnswerExposure) -> practice.AnswerExposure:
    return practice.AnswerExposure(exposure.access, exposure.pack, exposure.question_id, exposure.on)


def _assessment_batch(batch: memory.BatchSpec) -> assessment.BatchSpec:
    return assessment.BatchSpec(
        batch.id, batch.profile_id, batch.pack, batch.focus_id, batch.purpose, batch.opened_on,
        batch.closes_on, batch.sequence, batch.min_independent,
        tuple(assessment.BatchAssignment(item.attempt_id, item.question_id) for item in batch.assignments),
    )


def _store_batch(batch: assessment.BatchSpec) -> memory.BatchSpec:
    return memory.BatchSpec(
        batch.id, batch.profile_id, batch.pack, batch.focus_id, batch.purpose, batch.opened_on,
        batch.closes_on, batch.sequence, batch.min_independent,
        tuple(memory.BatchAssignment(item.attempt_id, item.question_id) for item in batch.assignments),
    )


def planning_basis(request: PlanningRequest, activity: tuple[date, ...], *, candidate: dict | None = None) -> str:
    """Track the facts passed to the planner, independently of wording, trigger or revision."""
    body = {
        "as_of": request.on, "pack": asdict(request.pack), "profile": asdict(request.profile),
        "goal": request.constraints.goal, "daily_minutes": request.constraints.daily_minutes,
        "day_budgets": sorted(request.constraints.day_budgets), "state": asdict(request.state),
        "assessments": [asdict(item) for item in sorted(request.assessments, key=lambda item: item.focus_id)],
        "confirmed_missed": sorted(request.confirmed_missed), "activity": sorted(activity),
    }
    if candidate is not None:
        body["candidate"] = candidate
    canonical = json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=date.isoformat)
    return "v1:" + sha256(canonical.encode("utf-8")).hexdigest()


class LocalRuntime:
    """Bind the real catalog, SQLite ports and a host-controlled clock and planner."""

    def __init__(self, catalog: ExamPackCatalog, store: memory.LearnerMemory, clock: Callable[[], date],
                 planner: LocalPlanner) -> None:
        self.catalog = catalog
        self.store = store
        self.clock = clock
        self.planner = planner

    def plan(self, request: PlanningRequest, evidence: PlanningEvidence) -> PlanDecision:
        if isinstance(self.planner, ALite):
            return self.planner.plan_with_history(request, assessment_activity_days=evidence.activity,
                                                  observations=evidence.observations)
        return self.planner(request, assessment_activity_days=evidence.activity)

    def basis(self, request: PlanningRequest, evidence: PlanningEvidence) -> str:
        candidate = None
        if isinstance(self.planner, ALite):
            candidate = {"algorithm": "a_lite_v1",
                         "config": self.planner.config.node_values(),
                         "observations": [asdict(item) for item in evidence.observations]}
        return planning_basis(request, evidence.activity, candidate=candidate)

    def today(self) -> date:
        def read(_):
            today = self.clock()
            if type(today) is not date:
                raise TypeError("Local clock must return a calendar date")
            return today

        return run_skill("local_clock", read, None, date)

    def enroll(self, access: ProfileAccess, ref: PackRef, title: str, exam_date: date,
               constraints: StudyConstraints) -> ProgressSnapshot:
        edition = self.catalog.edition(ref)
        on = self.today()
        if not isinstance(title, str) or type(exam_date) is not date:
            raise InputError("考试名称或考试日期无效")
        start = StartRequest(edition.fingerprint, title, constraints.goal, on, exam_date, constraints.daily_minutes)
        start.validate()
        profile = ExamProfile(access.profile_id, start.material_id, title, constraints.goal, on, exam_date,
                              constraints.daily_minutes, edition.focuses)
        state = LearnerState()
        request = PlanningRequest(profile, ref, constraints, state, on, 1, "initial")
        evidence = PlanningEvidence((), (), ())
        plan = run_skill("planning", lambda initial: self.plan(initial, evidence), request, PlanDecision)
        self.store.create_profile(access, profile, edition.pack, constraints, plan, state,
                                  planning_basis=self.basis(request, evidence), question_policy=edition.question_policy)
        return self.store.read_progress(access)

    def issue(
        self, access: ProfileAccess, snapshot: ProgressSnapshot, focus_id: str, *,
        purpose: Literal["practice", "diagnostic", "retest"], count: int, minimum: int, closes_on: date | None,
    ) -> QuestionOffers:
        on = self.today()
        expires = on if closes_on is None else closes_on
        edition = self.catalog.edition(snapshot.pack)
        pack = edition.pack
        if (type(minimum) is not int or type(count) is not int or not 1 <= minimum <= count
                or purpose not in ("practice", "diagnostic", "retest")):
            raise InputError("发题用途、题数或诊断门槛无效")
        policy = edition.question_policy
        if isinstance(self.planner, ALite) and purpose != "practice" and not policy:
            assessment._check_profile(snapshot.profile, focus_id, on)
            assessment._check_profile(snapshot.profile, focus_id, expires)
            if expires < on:
                raise InputError("发题有效期无效")
            return QuestionOffers((), 0, count, reason="insufficient_eligible_questions")
        issued, exposures = self.store.read_question_history(access, pack.ref)
        batch_id = None if purpose == "practice" else uuid4().hex
        offers = practice.issue_questions(
            access, snapshot.profile, pack, focus_id, purpose=purpose, issued_on=on, expires_on=expires,
            count=count, issued_history=tuple(map(_practice_issue, issued)),
            exposures=tuple(map(_practice_exposure, exposures)), batch_id=batch_id,
            question_policy=policy, exposed_families=self.store.read_exposed_families(access) if policy else None,
        )
        if not offers.issues:
            return QuestionOffers((), offers.available, offers.shortfall, reason="insufficient_eligible_questions")
        stored = tuple(map(_store_issue, offers.issues))
        if batch_id is None:
            practice_issue, = stored
            self.store.register_practice(access, practice_issue)
        else:
            sequence = max((batch.sequence for batch in self.store.read_batches(access, pack.ref)
                            if batch.focus_id == focus_id), default=0) + 1
            batch = assessment.BatchSpec(
                batch_id, access.profile_id, pack.ref, focus_id, purpose, on, expires, sequence, minimum,
                tuple(assessment.BatchAssignment(item.attempt_id, item.question_id) for item in offers.issues),
            )
            self.store.register_batch(access, _store_batch(batch), stored)
        items = tuple(QuestionOffer(
            item.attempt_id, practice.visible_question(access, snapshot.profile, pack, item, on),
        ) for item in offers.issues)
        return QuestionOffers(items, offers.available, 0, batch_id)

    def question(self, access: ProfileAccess, snapshot: ProgressSnapshot, attempt_id: str) -> practice.VisibleQuestion:
        issue = _practice_issue(self.store.read_issue(access, attempt_id))
        return practice.visible_question(access, snapshot.profile, self.catalog(snapshot.pack), issue, self.today())

    def capture(self, access: ProfileAccess, snapshot: ProgressSnapshot, event: memory.AnswerSubmission,
                on: date) -> Attempt:
        if isinstance(self.planner, ALite):
            issue = self.store.read_issue(access, event.attempt_id)
            if (issue.purpose != "practice"
                    and issue.question_id not in self.catalog.edition(snapshot.pack).question_policy):
                raise InputError("未审核题族的题目不能用于新独立测评")
        return self.store.capture_answer(access, event, on)

    def reveal_feedback(
        self, access: ProfileAccess, snapshot: ProgressSnapshot, attempt_id: str,
    ) -> practice.PracticeFeedback:
        issue = _practice_issue(self.store.read_issue(access, attempt_id))
        measured = self.store.read_score(access, attempt_id)
        if measured is None:
            raise InputError("练习作答尚无有效提交")
        on = self.today()
        feedback = practice.reveal_practice_feedback(
            access, snapshot.profile, self.catalog(snapshot.pack), issue, measured.score, on,
        )
        self.store.record_exposure(access, attempt_id, on)
        return feedback

    def score_is_pending(self, access: ProfileAccess, snapshot: ProgressSnapshot, accepted: memory.StoredScore) -> bool:
        return (accepted.batch_id is not None and accepted.score.independent and accepted.score.status == "scored"
                and self.store.read_batch_outcome(access, accepted.batch_id,
                                                  through_version=snapshot.decision.plan.version) is None)

    def evidence(self, access: ProfileAccess, snapshot: ProgressSnapshot, on: date,
                 fresh: ScoreResult | None) -> PlanningEvidence:
        version = snapshot.decision.plan.version
        activity = set(self.store.read_assessment_activity_days(access, snapshot.pack, through_version=version))
        incoming = None
        if fresh is not None and fresh.attempt.purpose != "practice":
            incoming = self.store.read_issue(access, fresh.attempt.id).batch_id
            if fresh.independent and fresh.status == "scored":
                activity.add(fresh.attempt.on)
        batches = tuple(batch for batch in self.store.read_batches(access, snapshot.pack) if batch.opened_on <= on)
        if not batches:
            return PlanningEvidence((), (), tuple(sorted(activity)))
        edition = self.catalog.edition(snapshot.pack)
        pack = edition.pack
        observe = isinstance(self.planner, ALite)
        policy = edition.question_policy if observe else {}
        outcomes = []
        observations = []
        resolved = defaultdict(list)
        for stored in batches:
            batch = _assessment_batch(stored)
            persisted = self.store.read_batch_outcome(access, batch.id, through_version=version)
            records = self.store.read_scoring_history(access, batch.pack, batch.focus_id,
                                                      batch_id=batch.id, through_version=version)
            scores = tuple(item.score for item in records)
            if fresh is not None and incoming == batch.id:
                scores = (*scores, fresh)
            result = assessment.evaluate_batch(batch, scores, on, pack=pack,
                                               completed_on=persisted.closed_on if persisted else None)
            resolved[batch.focus_id].append(result)
            if observe:
                qualified = set(result.assessment.attempt_ids)
                for score in scores:
                    attempt = score.attempt
                    family = policy.get(attempt.question_id)
                    if family and score.status == "scored" and (attempt.id in qualified or attempt.answer_seen):
                        observations.append(IndependentObservation(
                            batch.focus_id, family[0], attempt.id, batch.sequence, attempt.on,
                            score.points, score.max_points, attempt.answer_seen,
                        ))
            if result.completed_on is not None:
                outcome = memory.BatchOutcome(batch.id, result.completed_on, result.assessment)
                if outcome != persisted:
                    outcomes.append(outcome)
        active = []
        for _, results in sorted(resolved.items()):
            current = assessment.active_diagnosis(tuple(results))
            if current is not None:
                active.append(current.assessment)
        # Older scores and outcomes remain in storage. Only the active batch can
        # change measured ability, and historical exposure markers remain effective.
        active_refs = {attempt_id for item in active for attempt_id in item.attempt_ids}
        observations = [item for item in observations if item.answer_seen or item.attempt_id in active_refs]
        return PlanningEvidence(tuple(active), tuple(outcomes), tuple(sorted(activity)),
                                tuple(sorted(observations, key=lambda item: item.attempt_id)))
