"""T2-FINAL probes using the real package ports and disposable SQLite."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, fields, replace
from datetime import timedelta
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Barrier
import unittest
from unittest.mock import Mock

from astrometric import assessment, learner_memory, practice
from astrometric.adaptive_planning import plan_study
from astrometric.contracts import InputError, LearnerState, SkillError, StudyEvent
from astrometric.local_orchestration import CommittedResultUnavailable, LocalAgent, Presentation
from astrometric.phase2_contracts import (
    CommitProgressRequest, MissedDay, PlanningRequest, ProfileAccess, ScoreRequest, StudyConstraints,
)
from examples.phase2.samples import EXAM, LEARNER, REVIEW, START
from examples.wp1.demo import sample_catalog


LATE = REVIEW + timedelta(days=1)
AFTER = LATE + timedelta(days=1)


def to_storage_issue(issue: practice.IssuedQuestion) -> learner_memory.IssuedQuestion:
    return learner_memory.IssuedQuestion(
        issue.access, issue.pack, issue.focus_id, issue.question_id, issue.attempt_id, issue.purpose,
        issue.issued_on, issue.expires_on, issue.batch_id,
    )


def to_practice_issue(issue: learner_memory.IssuedQuestion) -> practice.IssuedQuestion:
    return practice.IssuedQuestion(
        issue.access, issue.pack, issue.focus_id, issue.question_id, issue.attempt_id, issue.purpose,
        issue.issued_on, issue.expires_on, issue.batch_id,
    )


def to_storage_batch(batch: assessment.BatchSpec) -> learner_memory.BatchSpec:
    return learner_memory.BatchSpec(
        batch.id, batch.profile_id, batch.pack, batch.focus_id, batch.purpose, batch.opened_on, batch.closes_on,
        batch.sequence, batch.min_independent,
        tuple(learner_memory.BatchAssignment(item.attempt_id, item.question_id) for item in batch.assignments),
    )


def to_assessment_batch(batch: learner_memory.BatchSpec) -> assessment.BatchSpec:
    return assessment.BatchSpec(
        batch.id, batch.profile_id, batch.pack, batch.focus_id, batch.purpose, batch.opened_on, batch.closes_on,
        batch.sequence, batch.min_independent,
        tuple(assessment.BatchAssignment(item.attempt_id, item.question_id) for item in batch.assignments),
    )


def to_practice_exposure(exposure: learner_memory.AnswerExposure) -> practice.AnswerExposure:
    return practice.AnswerExposure(exposure.access, exposure.pack, exposure.question_id, exposure.on)


class T2IntegrationTest(unittest.TestCase):
    def setUp(self):
        folder = Path(self.enterContext(TemporaryDirectory(prefix="passpoint-t2-")))
        self.db = folder / "synthetic.sqlite3"
        self.store = self.enterContext(learner_memory.LearnerMemory(self.db))
        self.catalog, ref = sample_catalog()
        self.pack = self.catalog(ref)
        self.on = START
        self.constraints = StudyConstraints("pass", 30)
        self.access = ProfileAccess(LEARNER, "t2-synthetic-profile")
        self.profile = self.agent().enroll(
            self.access.profile_id, ref, title="合成联合验收", exam_date=EXAM, constraints=self.constraints,
        ).profile
        self.focus_id, = (item.id for item in self.profile.focuses)

    def plan(self, version, on, assessments=(), *, state=None, activity=(), trigger="initial"):
        return plan_study(
            PlanningRequest(
                self.profile, self.pack.ref, self.constraints, state if state is not None else LearnerState(),
                on, version, trigger, assessments,
            ),
            assessment_activity_days=activity,
        )

    def issue(self, purpose, opened, closes, ids, *, batch_id=None):
        history, exposed = self.store.read_question_history(self.access, self.pack.ref)
        candidates = practice.issue_questions(
            self.access, self.profile, self.pack, self.focus_id,
            purpose=purpose, issued_on=opened, expires_on=closes, count=len(ids), batch_id=batch_id,
            issued_history=tuple(map(to_practice_issue, history)),
            exposures=tuple(map(to_practice_exposure, exposed)), new_id=iter(ids).__next__,
        )
        self.assertEqual(candidates.shortfall, 0)
        return candidates.issues

    def batch(self, batch_id, purpose, opened, closes, ids, sequence, *, min_independent=1):
        issues = self.issue(purpose, opened, closes, ids, batch_id=batch_id)
        batch = assessment.BatchSpec(
            batch_id, self.profile.id, self.pack.ref, self.focus_id, purpose, opened, closes, sequence, min_independent,
            tuple(assessment.BatchAssignment(item.attempt_id, item.question_id) for item in issues),
        )
        self.store.register_batch(self.access, to_storage_batch(batch), tuple(map(to_storage_issue, issues)))
        return batch, issues

    def answer(self, issue, *, correct=True):
        question = next(item for item in self.pack.questions if item.id == issue.question_id)
        rule = next(item for item in self.pack.rules if item.ref == question.rule)
        choice = rule.answer if correct else next(item for item in question.choices if item != rule.answer)
        return learner_memory.AnswerSubmission(issue.attempt_id, choice)

    def capture_and_score(self, answer, on):
        attempt = self.store.capture_answer(self.access, answer, on)
        return assessment.score_attempt(ScoreRequest(self.pack, attempt), profile=self.profile)

    def commit(self, score, on, *, active=(), outcome=None):
        previous = self.store.read_progress(self.access)
        version = previous.decision.plan.version
        activity = set(self.store.read_assessment_activity_days(self.access, self.pack.ref, through_version=version))
        if score.independent and score.status == "scored":
            activity.add(score.attempt.on)
        plan = self.plan(version + 1, on, active, state=previous.state, activity=tuple(sorted(activity)),
                         trigger="assessment")
        request = CommitProgressRequest(self.access, version, self.constraints, plan, previous.state, score, active)
        if outcome is None:
            return self.store.commit_progress(request)
        return self.store.commit_assessed_progress(request, batch_outcomes=(
            learner_memory.BatchOutcome(outcome.batch.id, outcome.completed_on, outcome.assessment),
        ))

    def agent(self, *, planner=plan_study, learner=LEARNER, store=None, model=None):
        return LocalAgent.from_modules(
            learner_id=learner, catalog=self.catalog, store=store if store is not None else self.store,
            clock=lambda: self.on, planner=planner, model=model,
        )

    def select(self, offer, *, correct=True):
        question = next(item for item in self.pack.questions if item.id == offer.question.id)
        rule = next(item for item in self.pack.rules if item.ref == question.rule)
        return rule.answer if correct else next(choice for choice in question.choices if choice != rule.answer)

    def test_int01_real_batch_roundtrip_late_score_and_independent_retest(self):
        original, issues = self.batch("original", "diagnostic", START, REVIEW, ("first", "late"), 1)
        first_raw = self.answer(issues[0], correct=False)
        first = self.capture_and_score(first_raw, START)
        waiting = self.capture_and_score(self.answer(issues[1]), REVIEW)
        self.assertIsNone(self.store.read_receipt(self.access, learner_memory.AnswerSubmission(
            waiting.attempt.id, waiting.attempt.answer,
        )))
        closed = assessment.evaluate_batch(original, (first,), LATE, pack=self.pack)
        self.assertEqual((closed.status, closed.assessment.points, closed.assessment.max_points), ("complete", 0, 1))
        self.assertEqual(self.commit(first, LATE, active=(closed.assessment,), outcome=closed).applied_plan_version, 2)

        retest, (held,) = self.batch("retest", "retest", LATE, LATE, ("retest-id",), 2)
        self.assertNotIn(held.question_id, {item.question_id for item in issues})
        improved = self.capture_and_score(self.answer(held), LATE)
        better = assessment.evaluate_batch(retest, (improved,), LATE, pack=self.pack)
        self.assertEqual(self.commit(improved, LATE, active=(better.assessment,), outcome=better).applied_plan_version, 3)

        with learner_memory.LearnerMemory(self.db) as reopened:
            stored_batch = reopened.read_batch(self.access, original.id)
            self.assertIs(type(stored_batch), learner_memory.BatchSpec)
            self.assertIs(type(stored_batch.assignments[0]), learner_memory.BatchAssignment)
            self.assertEqual(asdict(stored_batch), asdict(original))
            self.assertNotEqual(stored_batch, original)
            with self.assertRaises(InputError):
                replace(original, assignments=stored_batch.assignments)
            self.assertEqual(to_assessment_batch(stored_batch), original)
            stored_issue = reopened.read_issue(self.access, issues[1].attempt_id)
            self.assertIs(type(stored_issue), learner_memory.IssuedQuestion)
            self.assertNotEqual(stored_issue, issues[1])
            self.assertEqual(to_practice_issue(stored_issue), issues[1])
            stored = reopened.read_scoring_history(self.access, self.pack.ref, self.focus_id,
                                                   batch_id=original.id, through_version=3)
            self.assertEqual(tuple(item.score for item in stored), (first,))
            self.assertEqual(reopened.read_captured_answer(self.access, waiting.attempt.id), waiting.attempt)
            first_summary = reopened.read_batch_outcome(self.access, original.id, through_version=3)

        updated = assessment.evaluate_batch(
            to_assessment_batch(stored_batch), (stored[0].score, waiting, waiting), AFTER,
            pack=self.pack, completed_on=first_summary.closed_on,
        )
        self.assertEqual((updated.assessment.points, updated.assessment.max_points), (1, 2))
        selected = assessment.active_diagnosis((updated, better))
        self.assertEqual(selected, better)
        self.assertEqual(self.commit(waiting, AFTER, active=(selected.assessment,), outcome=updated).applied_plan_version, 4)
        current = self.store.read_progress(self.access)
        self.assertEqual(current.assessments, (better.assessment,))
        self.assertEqual(self.store.read_batch_outcome(self.access, original.id).assessment, updated.assessment)
        self.assertEqual(self.store.read_batch_outcome(self.access, original.id, through_version=2), first_summary)
        self.assertEqual(self.store.read_assessment_activity_days(self.access, self.pack.ref), (START, REVIEW, LATE))
        self.assertEqual(current.decision.plan.as_of, AFTER)
        self.assertEqual(self.store.read_receipt(self.access, first_raw).applied_plan_version, 2)

    def test_int02_and_int03_exposure_roundtrip_keeps_frozen_capture_and_receipt(self):
        issue, = self.issue("practice", START, REVIEW, ("practice-id",))
        self.store.register_practice(self.access, to_storage_issue(issue))
        raw = self.answer(issue)
        score = self.capture_and_score(raw, START)
        self.assertEqual(score.attempt, practice.capture_attempt(
            self.access, self.profile, self.pack, issue, raw.answer, START, exposures=(),
        ))
        self.assertFalse(score.attempt.answer_seen)
        self.assertEqual(self.commit(score, START).applied_plan_version, 2)
        feedback = practice.reveal_practice_feedback(self.access, self.profile, self.pack, issue, score, START)
        self.store.record_exposure(self.access, issue.attempt_id, feedback.exposure.on)

        with learner_memory.LearnerMemory(self.db) as reopened:
            stored_issues, (exposure,) = reopened.read_question_history(self.access, self.pack.ref)
            self.assertEqual(tuple(map(to_practice_issue, stored_issues)), (issue,))
            self.assertIs(type(exposure), learner_memory.AnswerExposure)
            self.assertNotEqual(exposure, feedback.exposure)
            self.assertEqual(to_practice_exposure(exposure), feedback.exposure)
            self.assertEqual(reopened.capture_answer(self.access, raw, REVIEW), score.attempt)
            receipt = reopened.read_receipt(self.access, raw)
            self.assertEqual((receipt.applied_plan_version, receipt.duplicate), (2, True))
            with self.assertRaises(InputError):
                reopened.read_receipt(self.access, replace(raw, answer=None))
            with self.assertRaises(InputError):
                reopened.read_receipt(self.access, StudyEvent(raw.attempt_id, START, self.focus_id, "ready", 5))
            with self.assertRaises(InputError):
                reopened.read_receipt(replace(self.access, learner_id="other"), raw)

        second, = self.issue("practice", REVIEW, REVIEW, ("practice-again",))
        self.assertEqual(second.question_id, issue.question_id)
        self.store.register_practice(self.access, to_storage_issue(second))
        next_score = self.capture_and_score(self.answer(second), REVIEW)
        self.assertTrue(next_score.attempt.answer_seen)
        self.assertFalse(next_score.independent)
        self.assertEqual(self.store.read_assessment_activity_days(self.access, self.pack.ref), ())

    def test_int01_and_int03_entry_captures_raw_answer_and_waits_for_complete_batch(self):
        agent = self.agent()
        offered = agent.issue_assessment(
            self.profile.id, self.focus_id, purpose="diagnostic", count=2, min_independent=2, closes_on=START,
        )
        first, second = offered.items
        self.assertIsNone(self.store.read_captured_answer(self.access, first.attempt_id))
        visible = agent.question(self.profile.id, first.attempt_id)
        self.assertEqual({field.name for field in fields(visible)}, {"id", "prompt", "choices"})
        self.assertEqual(asdict(visible), asdict(self.catalog.visible_question(self.pack.ref, first.question.id)))
        with self.assertRaises(InputError):
            agent.question(self.profile.id, "forged")
        with self.assertRaises(InputError):
            self.agent(learner="other").question(self.profile.id, first.attempt_id)
        with self.assertRaises(InputError):
            agent.submit_answer(self.profile.id, first.attempt_id, answer="not-a-choice")
        self.assertIsNone(self.store.read_captured_answer(self.access, first.attempt_id))
        partial = agent.submit_answer(self.profile.id, first.attempt_id, answer=self.select(first, correct=False))
        self.assertEqual((partial.score.status, partial.score.points, partial.receipt.applied_plan_version),
                         ("scored", 0, 2))
        self.assertTrue(partial.diagnosis_pending)
        self.assertEqual(partial.snapshot.assessments, ())
        self.assertIsNone(self.store.read_batch_outcome(self.access, offered.batch_id))
        complete = agent.submit_answer(self.profile.id, second.attempt_id, answer=self.select(second))
        self.assertFalse(complete.diagnosis_pending)
        current, = complete.snapshot.assessments
        self.assertEqual((current.points, current.max_points), (1, 2))
        self.assertEqual(set(current.attempt_ids), {first.attempt_id, second.attempt_id})
        self.assertEqual(self.store.read_batch_outcome(self.access, offered.batch_id).assessment, current)
        self.assertEqual(self.store.read_assessment_activity_days(self.access, self.pack.ref), (START,))

    def test_int02_replay_bypasses_unavailable_business_and_requires_matching_raw_request(self):
        event = StudyEvent("feedback", START, self.focus_id, "ready", 5)
        first = self.agent().submit_feedback(self.profile.id, event)
        self.assertEqual(first.receipt.applied_plan_version, 2)
        self.on = REVIEW
        current = self.agent().show(self.profile.id)
        unavailable = Mock(side_effect=OSError("synthetic planning outage"))
        model = Mock()
        agent = self.agent(planner=unavailable, model=model)
        replay = agent.submit_feedback(self.profile.id, event, presentation=Presentation(explain=True))
        self.assertEqual((replay.receipt.applied_plan_version, replay.receipt.duplicate), (2, True))
        self.assertEqual(replay.snapshot, current.snapshot)
        with self.assertRaises(InputError):
            agent.submit_feedback(self.profile.id, replace(event, minutes=20))
        with self.assertRaises(InputError):
            agent.confirm_missed(self.profile.id, MissedDay(event.id, START, REVIEW))
        with self.assertRaises(InputError):
            self.agent(planner=unavailable, learner="another-learner").submit_feedback(self.profile.id, event)
        unavailable.assert_not_called()
        model.explain.assert_not_called()

    def test_int01_unanswered_finishes_slot_without_becoming_evidence(self):
        agent = self.agent()
        insufficient = agent.issue_assessment(
            self.profile.id, self.focus_id, purpose="diagnostic", count=3, min_independent=3, closes_on=START,
        )
        self.assertEqual((insufficient.items, insufficient.available, insufficient.shortfall), ((), 2, 1))
        self.assertEqual(self.store.read_batches(self.access, self.pack.ref), ())
        offered = agent.issue_assessment(self.profile.id, self.focus_id, purpose="diagnostic", count=2,
                                         min_independent=2, closes_on=START)
        skipped, measured = offered.items
        first = agent.submit_answer(self.profile.id, skipped.attempt_id, answer=None)
        self.assertEqual((first.score.status, first.score.points, first.score.max_points), ("unanswered", None, None))
        last = agent.submit_answer(self.profile.id, measured.attempt_id, answer=self.select(measured, correct=False))
        self.assertEqual((last.score.status, last.score.points), ("scored", 0))
        self.assertFalse(last.diagnosis_pending)
        self.assertEqual(last.snapshot.assessments, ())
        outcome = self.store.read_batch_outcome(self.access, offered.batch_id)
        self.assertEqual((outcome.assessment.attempt_ids, outcome.assessment.points), ((), None))

    def test_int03_same_schedule_refreshes_stale_explanation_and_keeps_history(self):
        agent = self.agent()
        offered = agent.issue_assessment(self.profile.id, self.focus_id, purpose="diagnostic", count=2,
                                         min_independent=1, closes_on=START)
        wrong, correct = offered.items
        agent.submit_answer(self.profile.id, wrong.attempt_id, answer=self.select(wrong, correct=False))
        completed = agent.submit_answer(self.profile.id, correct.attempt_id, answer=self.select(correct))
        self.assertEqual((completed.snapshot.assessments[0].points, completed.snapshot.assessments[0].max_points),
                         (1, 2))
        stored = self.store.read_progress(self.access)
        version = stored.decision.plan.version
        stale = replace(stored.decision, plan=replace(stored.decision.plan, version=version + 1))
        self.store.correct_progress(
            CommitProgressRequest(self.access, version, self.constraints, stale, stored.state),
            invalidate_attempt_ids=(correct.attempt_id,),
        )
        # A correction can leave the previous explanation in an existing revision.
        refreshed = agent.show(self.profile.id)
        self.assertEqual(refreshed.receipt.applied_plan_version, version + 2)
        after, = refreshed.snapshot.assessments
        self.assertEqual((after.points, after.max_points, after.attempt_ids), (0, 1, (wrong.attempt_id,)))
        updated = refreshed.snapshot.decision
        self.assertEqual((len(updated.plan.tasks), updated.plan.remaining_minutes), (10, 300))
        self.assertEqual(stale.plan.tasks, updated.plan.tasks)
        self.assertEqual(stale.confirm_dates, updated.confirm_dates)
        self.assertIn(correct.attempt_id, "".join(stale.reasons))
        self.assertNotIn(correct.attempt_id, "".join(updated.reasons))
        self.assertIn(wrong.attempt_id, "".join(updated.reasons))
        self.assertTrue(refreshed.plan_change.basis_changed)
        self.assertEqual(agent.plan_at(self.profile.id, version + 1), stale)
        self.assertTrue(agent.compare_plans(self.profile.id, version + 1, version + 2).basis_changed)
        self.assertIsNone(agent.show(self.profile.id).receipt)

        def reword(request, *, assessment_activity_days=()):
            plan = plan_study(request, assessment_activity_days=assessment_activity_days)
            return replace(plan, reasons=("仅调整表达。",))

        wording = self.agent(planner=reword).show(self.profile.id)
        self.assertIsNone(wording.receipt)
        self.assertEqual(wording.snapshot.decision, updated)
        with self.assertRaises(InputError):
            self.agent(learner="other").plan_at(self.profile.id, version)

    def test_int01_entry_late_capture_after_fault_updates_original_and_preserves_retest(self):
        agent = self.agent()
        diagnostic = agent.issue_assessment(self.profile.id, self.focus_id, purpose="diagnostic", count=2,
                                            min_independent=1, closes_on=REVIEW)
        first, late = diagnostic.items
        agent.submit_answer(self.profile.id, first.attempt_id, answer=self.select(first, correct=False))
        self.on = REVIEW
        pending_choice = self.select(late)
        unavailable = Mock(side_effect=OSError("synthetic planning outage"))
        with self.assertLogs("astrometric.agent", level="WARNING"):
            with self.assertRaises(SkillError):
                self.agent(planner=unavailable).submit_answer(self.profile.id, late.attempt_id, answer=pending_choice)
        self.assertIsNone(self.store.read_receipt(
            self.access, learner_memory.AnswerSubmission(late.attempt_id, pending_choice),
        ))
        self.on = LATE
        first_diagnosis, = agent.show(self.profile.id).snapshot.assessments
        self.assertEqual((first_diagnosis.points, first_diagnosis.max_points), (0, 1))
        offered = agent.issue_assessment(self.profile.id, self.focus_id, purpose="retest", count=1,
                                         min_independent=1, closes_on=LATE)
        held, = offered.items
        self.assertNotIn(held.question.id, {first.question.id, late.question.id})
        retested = agent.submit_answer(self.profile.id, held.attempt_id, answer=self.select(held))
        self.on = AFTER
        delayed = agent.submit_answer(self.profile.id, late.attempt_id, answer=pending_choice)
        self.assertEqual(delayed.snapshot.assessments, retested.snapshot.assessments)
        self.assertFalse(delayed.diagnosis_pending)
        old = self.store.read_batch_outcome(self.access, diagnostic.batch_id)
        self.assertEqual((old.assessment.points, old.assessment.max_points, old.closed_on), (1, 2, LATE))
        history = self.store.read_scoring_history(self.access, self.pack.ref, self.focus_id,
                                                 batch_id=diagnostic.batch_id)
        self.assertEqual(history[-1].score.attempt.on, REVIEW)
        self.assertEqual(agent.plan_at(self.profile.id, history[-1].plan_version).plan.as_of, AFTER)
        self.assertEqual(self.store.read_assessment_activity_days(self.access, self.pack.ref), (START, REVIEW, LATE))

    def test_int02_concurrent_replays_apply_same_event_once(self):
        event = StudyEvent("concurrent", START, self.focus_id, "ready", 7)
        overlap = Barrier(2)

        def synchronized_plan(request, *, assessment_activity_days=()):
            overlap.wait(timeout=10)
            return plan_study(request, assessment_activity_days=assessment_activity_days)

        def submit():
            with learner_memory.LearnerMemory(self.db) as store:
                return self.agent(store=store, planner=synchronized_plan).submit_feedback(self.profile.id, event)

        with ThreadPoolExecutor(max_workers=2) as pool:
            replies = [pool.submit(submit) for _ in range(2)]
            results = [future.result(timeout=20) for future in replies]
        self.assertEqual(sorted(result.receipt.duplicate for result in results), [False, True])
        self.assertEqual({result.receipt.applied_plan_version for result in results}, {2})
        self.assertEqual(self.store.read_study_history(self.access), (event,))
        self.assertEqual(self.store.read_progress(self.access).state.minutes_by_day, {START.isoformat(): 7})

    def test_int02_fresh_process_replays_successful_answer_after_lost_response(self):
        agent = self.agent()
        offer, = agent.issue_practice(self.profile.id, self.focus_id).items
        selected = self.select(offer)
        read = agent._read_progress
        initial = self.store.read_progress(self.access)

        def fail_post_commit(access):
            if read(access).decision.plan.version != initial.decision.plan.version:
                raise OSError("synthetic read outage after commit")
            return read(access)

        agent._read_progress = fail_post_commit
        with self.assertLogs("astrometric.agent", level="WARNING"):
            with self.assertRaises(CommittedResultUnavailable) as raised:
                agent.submit_answer(self.profile.id, offer.attempt_id, answer=selected)
        self.assertEqual(raised.exception.receipt.applied_plan_version, 2)
        code = """
import json
from dataclasses import asdict
from pathlib import Path
import sys
from astrometric.learner_memory import LearnerMemory
from astrometric.local_orchestration import LocalAgent
from examples.phase2.samples import LEARNER, REVIEW
from examples.wp1.demo import sample_catalog
def unavailable(*args, **kwargs):
    raise AssertionError("replay reached planning")
with LearnerMemory(Path(sys.argv[1])) as store:
    catalog, _ = sample_catalog()
    agent = LocalAgent.from_modules(learner_id=LEARNER, catalog=catalog, store=store,
                                    clock=lambda: REVIEW, planner=unavailable)
    agent._score = unavailable
    agent._load_pack = unavailable
    reply = agent.submit_answer(sys.argv[2], sys.argv[3], answer=sys.argv[4])
    print(json.dumps({"receipt": asdict(reply.receipt), "latest": reply.snapshot.decision.plan.version,
                      "score": reply.score.points}))
"""
        observed = subprocess.check_output([
            sys.executable, "-B", "-X", "utf8", "-c", code, str(self.db), self.profile.id, offer.attempt_id, selected,
        ], cwd=Path(__file__).resolve().parents[1])
        self.assertEqual(json.loads(observed), {
            "receipt": {"applied_plan_version": 2, "duplicate": True}, "latest": 2, "score": 1,
        })
        self.assertEqual(len(self.store.read_scoring_history(self.access, self.pack.ref, self.focus_id)), 1)

    def test_int03_actual_activity_missed_confirmation_practice_exposure_and_model_outage(self):
        agent = self.agent()
        issued, = agent.issue_practice(self.profile.id, self.focus_id, expires_on=REVIEW).items
        with self.assertRaises(InputError):
            agent.practice_feedback(self.profile.id, issued.attempt_id)
        self.assertEqual(agent.submit_answer(self.profile.id, issued.attempt_id, answer=None).score.status, "unanswered")
        feedback = agent.practice_feedback(self.profile.id, issued.attempt_id)
        self.assertTrue(feedback.answer)
        self.assertFalse(hasattr(feedback, "exposure"))
        next_issue, = agent.issue_practice(self.profile.id, self.focus_id).items
        self.assertEqual(next_issue.question.id, issued.question.id)
        agent.submit_answer(self.profile.id, next_issue.attempt_id, answer=self.select(next_issue))
        self.assertTrue(self.store.read_score(self.access, next_issue.attempt_id).score.attempt.answer_seen)
        measurement = agent.issue_assessment(self.profile.id, self.focus_id, purpose="diagnostic", count=1,
                                             min_independent=1, closes_on=START)
        attempt, = measurement.items
        self.assertNotEqual(attempt.question.id, issued.question.id)
        model = Mock()
        model.explain.side_effect = OSError("synthetic model outage")
        with self.assertLogs("astrometric.local_orchestration", level="WARNING"):
            measured = self.agent(model=model).submit_answer(
                self.profile.id, attempt.attempt_id, answer=self.select(attempt), presentation=Presentation(explain=True),
            )
        self.assertEqual(measured.model["status"], "unavailable")
        self.assertEqual(measured.snapshot.state.minutes_by_day, {})
        with self.assertRaises(InputError):
            agent.practice_feedback(self.profile.id, attempt.attempt_id)
        self.on = REVIEW
        self.assertIn(START, agent.show(self.profile.id).snapshot.decision.confirm_dates)
        confirmed = agent.confirm_missed(self.profile.id, MissedDay("missed", START, REVIEW))
        self.assertIn(START, confirmed.snapshot.confirmed_missed)
        self.assertNotIn(START, confirmed.snapshot.decision.confirm_dates)
        self.assertEqual(self.store.read_assessment_activity_days(self.access, self.pack.ref), (START,))
        backfilled = agent.submit_feedback(self.profile.id, StudyEvent("minutes", START, self.focus_id, "ready", 10))
        self.assertNotIn(START, backfilled.snapshot.confirmed_missed)
        self.assertEqual(backfilled.snapshot.state.minutes_by_day[START.isoformat()], 10)
