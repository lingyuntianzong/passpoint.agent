from dataclasses import asdict, replace
from datetime import timedelta
from hashlib import sha256
import unittest

from astrometric.agent import run_skill
from astrometric.assessment import BatchAssignment, BatchSpec, active_diagnosis, diagnose, evaluate_batch, score_attempt
from astrometric.contracts import InputError
from astrometric.phase2_contracts import (
    Assessment, Attempt, DiagnosisRequest, ExamPack, PackRef, ProfileAccess, Question, RuleRef,
    ScoreRequest, ScoreResult, ScoringRule, SourceRef,
)
from astrometric.practice import (
    AnswerExposure, ReviewedExplanation, capture_attempt, issue_questions, reveal_practice_feedback, visible_question,
)
from examples.phase2.samples import ECOLOGY, LEARNER, REVIEW, START, ecology_pack
from examples.wp2.demo import LATER, THIRD, synthetic_pack


class ScoringTest(unittest.TestCase):
    def setUp(self):
        self.pack = ecology_pack()
        self.attempt = Attempt("try-1", ECOLOGY.id, self.pack.ref, "diagnostic", START, "diagnostic", False, "消费者")

    def score(self, **changes):
        return run_skill("scoring", score_attempt, ScoreRequest(self.pack, replace(self.attempt, **changes)), ScoreResult)

    def diagnostic(self, *scores):
        request = DiagnosisRequest(ECOLOGY.id, self.pack.ref, "roles", REVIEW, scores)
        return run_skill("diagnostic", diagnose, request, Assessment)

    def test_scoring_port_distinguishes_zero_unanswered_unscorable_and_invalid(self):
        zero = self.score()
        self.assertEqual((zero.status, zero.points, zero.max_points), ("scored", 0, 1))
        self.assertEqual(zero.rule, self.pack.questions[1].rule)
        self.assertEqual(zero.source, self.pack.questions[1].source)
        absent = self.score(answer=None)
        self.assertEqual((absent.status, absent.points, absent.max_points), ("unanswered", None, None))
        candidate = self.score(question_id="candidate", answer="取样方式")
        self.assertEqual((candidate.status, candidate.points, candidate.max_points), ("unscorable", None, None))
        for invalid in ("", " 消费者", "A", False):
            with self.subTest(invalid=invalid), self.assertRaises(InputError):
                self.score(answer=invalid)

    def test_missing_or_incompatible_rule_never_infers_an_answer(self):
        self.pack = replace(self.pack, rules=())
        self.assertEqual(self.score(answer="生产者").status, "unscorable")
        rule = ScoringRule(self.pack.questions[1].rule, "未列为选项", 1)
        self.pack = replace(self.pack, rules=(rule,))
        self.assertEqual(self.score(answer="生产者").status, "unscorable")
        self.pack = replace(self.pack, rules=(rule, rule))
        with self.assertRaises(InputError):
            self.score(answer="生产者")

    def test_fixed_versions_recompute_old_and_alternate_discipline_weights(self):
        raw = "网络地址中哪一段用于标记子网？".encode()
        source = SourceRef(sha256(raw).hexdigest(), "subnet-item", line=1)
        first_ref, second_ref = RuleRef("network", "1"), RuleRef("network", "2")
        item = Question("subnet", "network", raw.decode(), ("10", "20"), source, "synthetic-check", first_ref)
        earlier = ExamPack(PackRef("synthetic-network", "1"), "synthetic", (item,), (ScoringRule(first_ref, "10", 3),))
        newer = ExamPack(PackRef("synthetic-network", "2"), "synthetic", (replace(item, rule=second_ref),),
                         (ScoringRule(second_ref, "20", 5),))
        attempt = replace(self.attempt, question_id="subnet", pack=earlier.ref, answer="10")
        before = score_attempt(ScoreRequest(earlier, attempt))
        after = score_attempt(ScoreRequest(newer, replace(attempt, pack=newer.ref)))
        self.assertEqual((before.points, before.max_points, before.rule), (3, 3, first_ref))
        self.assertEqual((after.points, after.max_points, after.rule), (0, 5, second_ref))
        self.assertEqual(score_attempt(ScoreRequest(earlier, attempt)), before)
        with self.assertRaises(InputError):
            score_attempt(ScoreRequest(newer, attempt))

    def test_profile_and_source_membership_checked_when_profile_is_present(self):
        for changes in ({"profile_id": "foreign"}, {"on": ECOLOGY.exam_date}):
            with self.subTest(changes=changes), self.assertRaises(InputError):
                score_attempt(ScoreRequest(self.pack, replace(self.attempt, **changes)), profile=ECOLOGY)
        focus = replace(ECOLOGY.focuses[0], unit_ids=("unrelated",))
        with self.assertRaises(InputError):
            score_attempt(ScoreRequest(self.pack, self.attempt), profile=replace(ECOLOGY, focuses=(focus,)))

    def test_diagnosis_aggregates_distinct_questions_and_deduplicates_replays(self):
        wrong = self.score()
        right = self.score(id="try-2", question_id="retest", answer="消费者")
        same_question = self.score(id="try-3", on=REVIEW, answer="生产者")
        combined = self.diagnostic(same_question, right, wrong, wrong)
        self.assertEqual((combined.points, combined.max_points, combined.attempt_ids), (1, 2, ("try-1", "try-2")))
        self.assertEqual(combined, self.diagnostic(wrong, same_question, right))
        self.assertEqual(self.diagnostic(wrong).points, 0)

    def test_diagnosis_keeps_unknown_and_never_accepts_conflicting_id(self):
        practice = self.score(purpose="practice", answer="生产者")
        exposed = self.score(id="try-2", answer_seen=True)
        unanswered = self.score(id="try-3", answer=None)
        unknown = self.diagnostic(unanswered, exposed, practice)
        self.assertEqual((unknown.points, unknown.max_points, unknown.attempt_ids), (None, None, ()))
        with self.assertRaises(InputError):
            self.diagnostic(practice, self.score())
        with self.assertRaises(InputError):
            self.diagnostic(unanswered, replace(unanswered, attempt=replace(unanswered.attempt, answer_seen=True)))

    def test_diagnosis_rejects_wrong_scope_or_future(self):
        wrong_scope = self.score(question_id="sampling", answer="取样方式")
        wrong_profile = self.score(profile_id="foreign")
        future = self.score(on=THIRD)
        wrong_pack = replace(self.score(), attempt=replace(self.attempt, pack=replace(self.pack.ref, version="2")))
        for result in (wrong_pack, wrong_profile, wrong_scope, future):
            with self.subTest(result=result), self.assertRaises(InputError):
                self.diagnostic(result)

    def test_diagnosis_rejects_missing_source_and_invalid_scored_rule_reference(self):
        result = self.score()
        for changes in ({"source": None}, {"rule": RuleRef("producer", "")}, {"rule": "invalid-rule"}):
            with self.subTest(changes=changes), self.assertRaises(InputError):
                self.diagnostic(replace(result, **changes))


class BatchTest(unittest.TestCase):
    def setUp(self):
        self.pack, self.profile = synthetic_pack()
        self.batch = self.spec("diagnostic", START, REVIEW, 1, (1, 2))

    def spec(self, name, opened, closes, sequence, questions, minimum=2, purpose="diagnostic"):
        assignments = tuple(BatchAssignment(f"try-{number}", f"roles-{number}") for number in questions)
        return BatchSpec(name, self.profile.id, self.pack.ref, "roles", purpose, opened, closes, sequence, minimum,
                         assignments)

    def score(self, number, answer, on=START, purpose="diagnostic", exposed=False):
        attempt = Attempt(f"try-{number}", self.profile.id, self.pack.ref, f"roles-{number}", on,
                          purpose, exposed, answer)
        return score_attempt(ScoreRequest(self.pack, attempt))

    def test_batch_all_roster_responses_close_early_and_aggregate(self):
        first = self.score(1, "生产者")
        second = self.score(2, "生产者")
        open_batch = evaluate_batch(self.batch, (first, first), START, pack=self.pack)
        self.assertEqual((open_batch.status, open_batch.completed_on, open_batch.received, open_batch.independent_count),
                         ("open", None, 1, 1))
        self.assertEqual(open_batch.assessment.attempt_ids, ())
        completed = evaluate_batch(self.batch, (first, second), START, pack=self.pack)
        self.assertEqual((completed.status, completed.completed_on, completed.assessment.points,
                          completed.assessment.max_points, completed.assessment.attempt_ids),
                         ("complete", START, 1, 2, ("try-1", "try-2")))

    def test_batch_unanswered_and_exposed_complete_but_do_not_supply_evidence(self):
        first = self.score(1, None)
        second = self.score(2, "消费者", exposed=True)
        result = evaluate_batch(self.batch, (first, second), START, pack=self.pack)
        self.assertEqual((result.status, result.received, result.independent_count), ("insufficient", 2, 0))
        self.assertIsNone(result.assessment.points)
        self.assertIsNone(active_diagnosis((result,)))

    def test_deadline_is_inclusive_and_late_score_uses_original_batch(self):
        first = self.score(1, "生产者")
        second = self.score(2, "生产者", REVIEW)
        boundary = evaluate_batch(self.batch, (first,), REVIEW, pack=self.pack)
        self.assertEqual(boundary.status, "open")
        closed = evaluate_batch(self.batch, (first,), THIRD, pack=self.pack)
        self.assertEqual((closed.status, closed.completed_on, closed.assessment.on), ("insufficient", THIRD, REVIEW))
        late = evaluate_batch(self.batch, (first, second), LATER, pack=self.pack, completed_on=closed.completed_on)
        self.assertEqual((late.status, late.completed_on, late.assessment.on, late.assessment.points,
                          late.assessment.max_points), ("complete", THIRD, REVIEW, 1, 2))

    def test_correction_removing_evidence_preserves_recorded_closure(self):
        first = self.score(1, "生产者")
        second = self.score(2, "消费者")
        closed = evaluate_batch(self.batch, (first, second), START, pack=self.pack)
        corrected = evaluate_batch(self.batch, (first,), REVIEW, pack=self.pack, completed_on=closed.completed_on)
        self.assertEqual((corrected.status, corrected.completed_on, corrected.assessment.on), ("insufficient", START, START))
        self.assertIsNone(corrected.assessment.points)

    def test_valid_retest_supersedes_and_late_old_history_does_not_reactivate(self):
        older_spec = replace(self.batch, min_independent=1)
        first = self.score(1, "分解者")
        early = evaluate_batch(older_spec, (first,), THIRD, pack=self.pack)
        retest_spec = self.spec("retest", THIRD, LATER, 2, (3,), minimum=1, purpose="retest")
        pending = evaluate_batch(retest_spec, (), THIRD, pack=self.pack)
        self.assertEqual(active_diagnosis((pending, early)), early)
        retest = evaluate_batch(retest_spec, (self.score(3, "分解者", THIRD, "retest"),), THIRD, pack=self.pack)
        late = evaluate_batch(older_spec, (first, self.score(2, "消费者", REVIEW)), LATER,
                              pack=self.pack, completed_on=early.completed_on)
        self.assertEqual(late.assessment.max_points, 2)
        self.assertEqual(active_diagnosis((late, retest)), retest)

    def test_same_day_active_order_uses_trusted_sequence(self):
        earlier_spec = self.spec("early", START, START, 1, (1,), minimum=1)
        later_spec = self.spec("late", START, START, 2, (2,), minimum=1, purpose="retest")
        earlier = evaluate_batch(earlier_spec, (self.score(1, "生产者"),), START, pack=self.pack)
        later = evaluate_batch(later_spec, (self.score(2, "生产者", purpose="retest"),), START, pack=self.pack)
        self.assertEqual(active_diagnosis((later, earlier)), later)
        with self.assertRaises(InputError):
            active_diagnosis((replace(later, batch=replace(later.batch, sequence=1)), earlier))
        for duplicate in (earlier.batch.assignments[0], BatchAssignment("another-id", "roles-1")):
            with self.subTest(duplicate=duplicate), self.assertRaises(InputError):
                active_diagnosis((replace(later, batch=replace(later.batch, assignments=(duplicate,))), earlier))

    def test_batch_rejects_swapped_roster_late_capture_wrong_purpose_and_forged_score(self):
        first = self.score(1, "消费者")
        wrong_bind = replace(first, attempt=replace(first.attempt, id="try-2"))
        wrong_points = replace(first, points=1)
        late_capture = self.score(2, "消费者", THIRD)
        wrong_source = replace(first, source=self.pack.questions[1].source)
        wrong_purpose = self.score(2, "消费者", REVIEW, "retest")
        for result in (wrong_bind, wrong_points, wrong_source, late_capture, wrong_purpose, self.score(3, "分解者")):
            with self.subTest(result=result), self.assertRaises(InputError):
                evaluate_batch(self.batch, (result,), THIRD, pack=self.pack)
        with self.assertRaises(InputError):
            replace(self.batch, assignments=(self.batch.assignments[0], BatchAssignment("other-id", "roles-1")))
        with self.assertRaises(InputError):
            evaluate_batch(self.batch, (first,), START, pack=self.pack, completed_on=REVIEW)


class IssuanceAndPracticeTest(unittest.TestCase):
    def setUp(self):
        self.pack, self.profile = synthetic_pack()
        self.access = ProfileAccess(LEARNER, self.profile.id)

    def issue(
        self, purpose="practice", count=1, history=(), exposures=(), on=START, expires=REVIEW,
        batch_id=None, reserve=1, ids=("issue-1", "issue-2", "issue-3"),
    ):
        return issue_questions(self.access, self.profile, self.pack, "roles", purpose=purpose, issued_on=on,
                               expires_on=expires, count=count, issued_history=history, exposures=exposures,
                               batch_id=batch_id, retest_reserve=reserve, new_id=iter(ids).__next__)

    def capture(self, issue, answer, on=START, exposures=()):
        return capture_attempt(self.access, self.profile, self.pack, issue, answer, on, exposures=exposures)

    def test_visible_question_excludes_rule_review_and_exposure(self):
        issue, = self.issue().issues
        visible = visible_question(self.access, self.profile, self.pack, issue, START)
        self.assertEqual(set(asdict(visible)), {"id", "prompt", "choices"})
        self.assertEqual(visible.id, issue.question_id)

    def test_issue_rejects_foreign_access_version_range_expired_and_wrong_purpose(self):
        issue, = self.issue().issues
        for bad in (replace(issue, pack=replace(issue.pack, version="2")), replace(issue, focus_id="fake"),
                    replace(issue, access=replace(issue.access, learner_id="foreign")), replace(issue, batch_id="x")):
            with self.subTest(issue=bad), self.assertRaises(InputError):
                self.capture(bad, "生产者")
        with self.assertRaises(InputError):
            self.capture(issue, "生产者", THIRD)
        with self.assertRaises(InputError):
            self.issue(purpose="diagnostic")
        with self.assertRaises(InputError):
            self.issue(expires=ECOLOGY.exam_date)

    def test_practice_feedback_exposes_reviewed_answer_with_source_only_to_practice(self):
        practice, = self.issue().issues
        selected = self.pack.questions[0]
        result = score_attempt(ScoreRequest(self.pack, self.capture(practice, "消费者")))
        feedback = reveal_practice_feedback(self.access, self.profile, self.pack, practice, result, START)
        self.assertEqual((feedback.answer, feedback.rule, feedback.source, feedback.review_ref),
                         ("生产者", selected.rule, selected.source, selected.review_ref))
        repeated = self.capture(practice, "生产者", START, (feedback.exposure,))
        self.assertTrue(repeated.answer_seen)
        self.assertFalse(result.attempt.answer_seen)
        diagnosis, = self.issue(purpose="diagnostic", batch_id="initial").issues
        scored = score_attempt(ScoreRequest(self.pack, self.capture(diagnosis, "生产者")))
        with self.assertRaises(InputError):
            reveal_practice_feedback(self.access, self.profile, self.pack, diagnosis, scored, START)
        with self.assertRaises(InputError):
            reveal_practice_feedback(self.access, self.profile, self.pack, practice, replace(result, points=1), START)

    def test_trusted_exposure_snapshot_changes_eligibility_at_capture(self):
        issue, = self.issue(purpose="diagnostic", batch_id="initial").issues
        exposed = AnswerExposure(self.access, self.pack.ref, issue.question_id, START)
        before = self.capture(issue, "生产者")
        after = self.capture(issue, "生产者", exposures=(exposed,))
        self.assertTrue(score_attempt(ScoreRequest(self.pack, before)).independent)
        self.assertFalse(score_attempt(ScoreRequest(self.pack, after)).independent)
        with self.assertRaises(InputError):
            self.capture(issue, "生产者", exposures=(replace(exposed, on=REVIEW),))
        with self.assertRaises(InputError):
            self.capture(issue, "生产者", exposures=(replace(exposed, pack=replace(exposed.pack, version="2")),))

    def test_practice_curated_explanation_requires_exact_pack_rule_source_and_review(self):
        practice, = self.issue().issues
        question = self.pack.questions[0]
        score = score_attempt(ScoreRequest(self.pack, self.capture(practice, "生产者")))
        note = ReviewedExplanation(self.pack.ref, question.id, question.source, question.review_ref, question.rule,
                                   "绿色植物通过光合作用制造有机物，属于生产者。")
        result = reveal_practice_feedback(self.access, self.profile, self.pack, practice, score, START,
                                          reviewed_explanation=note)
        self.assertTrue(result.explanation.endswith(note.text))
        for changes in ({"review_ref": "foreign"}, {"rule": replace(note.rule, version="2")},
                        {"source": self.pack.questions[1].source}, {"pack": replace(note.pack, version="2")}):
            with self.subTest(changes=changes), self.assertRaises(InputError):
                reveal_practice_feedback(self.access, self.profile, self.pack, practice, score, START,
                                         reviewed_explanation=replace(note, **changes))

    def test_retest_reserve_excludes_prior_issued_and_exposed_questions(self):
        practice, = self.issue().issues
        diagnosis = self.issue(purpose="diagnostic", count=2, history=(practice,), batch_id="initial",
                               ids=("diag-1", "diag-2")).issues
        shortfall = self.issue(purpose="diagnostic", history=(practice, *diagnosis), batch_id="need-more",
                              ids=("diag-3",))
        self.assertEqual((shortfall.available, shortfall.shortfall, shortfall.issues), (0, 1, ()))
        retest, = self.issue(purpose="retest", history=(practice, *diagnosis), batch_id="retest",
                             ids=("ret-1",), on=REVIEW).issues
        self.assertNotIn(retest.question_id, {issue.question_id for issue in (practice, *diagnosis)})
        self.assertEqual(self.issue(purpose="retest", history=(practice, *diagnosis), batch_id="retest",
                                    exposures=(AnswerExposure(self.access, self.pack.ref, retest.question_id, REVIEW),),
                                    on=REVIEW).shortfall, 1)

    def test_practice_never_reveals_live_measurement_and_preserves_fresh_reserve(self):
        diagnosis = self.issue(purpose="diagnostic", count=3, batch_id="initial").issues
        blocked = self.issue(history=diagnosis, ids=("practice-1",), on=REVIEW)
        self.assertEqual((blocked.available, blocked.shortfall), (0, 1))
        practice, = self.issue(history=diagnosis, ids=("practice-1",), on=THIRD,
                               expires=THIRD + timedelta(days=1)).issues
        self.assertIn(practice.question_id, {issue.question_id for issue in diagnosis})

    def test_issuer_refuses_duplicate_ids_reopened_batch_and_unscorable_candidate(self):
        with self.assertRaises(InputError):
            self.issue(count=2, ids=("same", "same"))
        first, = self.issue(purpose="diagnostic", batch_id="initial").issues
        with self.assertRaises(InputError):
            self.issue(purpose="diagnostic", history=(first,), batch_id="initial")
        pack = replace(self.pack, rules=())
        result = issue_questions(self.access, self.profile, pack, "roles", purpose="practice", issued_on=START,
                                 expires_on=START, count=1, issued_history=(), exposures=())
        self.assertEqual((result.issues, result.available, result.shortfall), ((), 0, 1))


if __name__ == "__main__":
    unittest.main()
