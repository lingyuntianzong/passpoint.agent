from dataclasses import replace
from datetime import date
from hashlib import sha256
import unittest
from unittest.mock import Mock

from astrometric.agent import run_skill
from astrometric.contracts import InputError, LearnerState, PlanRequest, SkillError, StudyEvent
from astrometric.phase2_contracts import (
    Assessment, Attempt, CommitProgress, CommitProgressRequest, CommitProgressResult,
    Diagnose, DiagnosisRequest, ExamPack, LoadExamPack, PlanDecision, PlanningRequest,
    PlanStudy, ProfileAccess, ProgressSnapshot, ReadProgress, ReadReusableEvidence,
    ReusableEvidence, ReuseRequest, ScoreAttempt, ScoreRequest, ScoreResult, StudyConstraints,
)
from astrometric.study import make_plan
from examples.phase2.samples import (
    DATA_LITERACY, ECOLOGY, LEARNER, REVIEW, SAMPLE_DIR, START, data_literacy_pack, ecology_pack,
)


def score_stub(request: ScoreRequest) -> ScoreResult:
    pack, attempt = request.pack, request.attempt
    item = next((item for item in pack.questions if item.id == attempt.question_id), None)
    if pack.ref != attempt.pack or item is None:
        raise InputError("题目或题包版本不匹配")
    if attempt.answer is None:
        return ScoreResult(attempt, item.focus_id, item.source, "unanswered", item.rule)
    if attempt.answer not in item.choices:
        raise InputError("答案不在选项范围")
    rule = next((rule for rule in pack.rules if rule.ref == item.rule), None)
    if item.review_ref is None or rule is None:
        return ScoreResult(attempt, item.focus_id, item.source, "unscorable", item.rule)
    points = rule.max_points if attempt.answer == rule.answer else 0
    return ScoreResult(attempt, item.focus_id, item.source, "scored", rule.ref, points, rule.max_points)


def diagnose_stub(request: DiagnosisRequest) -> Assessment:
    scope = (request.profile_id, request.pack, request.focus_id)
    independent = {}
    for score in request.scores:
        attempt = score.attempt
        if (attempt.profile_id, attempt.pack, score.focus_id) != scope or attempt.on > request.on:
            raise InputError("诊断证据超出范围或日期")
        if score.independent and score.status == "scored":
            previous = independent.setdefault(attempt.id, score)
            if previous != score:
                raise InputError("同一作答 ID 出现不同评分")
    if not independent:
        return Assessment(*scope, request.on)
    points = sum(score.points for score in independent.values())
    maximum = sum(score.max_points for score in independent.values())
    return Assessment(*scope, request.on, tuple(sorted(independent)), points, maximum)


class Phase2ContractTest(unittest.TestCase):
    def setUp(self):
        self.pack = ecology_pack()
        self.attempt = Attempt("try-1", ECOLOGY.id, self.pack.ref, "diagnostic", START, "diagnostic", False, "消费者")

    def diagnose(self, *scores):
        request = DiagnosisRequest(ECOLOGY.id, self.pack.ref, "roles", REVIEW, scores)
        port: Diagnose = diagnose_stub
        return run_skill("diagnosis", port, request, Assessment)

    def test_synthetic_sources_are_traceable_and_second_exam_has_no_scoring(self):
        for pack, name in ((self.pack, "ecology.txt"), (data_literacy_pack(), "data-literacy.txt")):
            with self.subTest(pack=pack.ref):
                raw = (SAMPLE_DIR / name).read_bytes()
                self.assertEqual(pack.use, "synthetic")
                self.assertIsNone(pack.authorization_ref)
                for question in pack.questions:
                    self.assertEqual(question.source.sha256, sha256(raw).hexdigest())
                    self.assertEqual(question.prompt, raw.decode().splitlines()[question.source.line - 1])
        self.assertFalse(data_literacy_pack().rules)

    def test_scored_zero_unanswered_and_unscorable_are_distinct(self):
        wrong = score_stub(ScoreRequest(self.pack, self.attempt))
        unanswered = score_stub(ScoreRequest(self.pack, replace(self.attempt, answer=None)))
        candidate = score_stub(ScoreRequest(self.pack, replace(self.attempt, question_id="candidate", answer="取样方式")))
        self.assertEqual((wrong.status, wrong.points, wrong.max_points), ("scored", 0, 1))
        self.assertEqual((unanswered.status, unanswered.points, unanswered.max_points), ("unanswered", None, None))
        self.assertEqual((candidate.status, candidate.points, candidate.max_points), ("unscorable", None, None))
        self.assertEqual((self.diagnose(wrong, wrong).points, self.diagnose(wrong, wrong).attempt_ids), (0, ("try-1",)))
        self.assertIsNone(self.diagnose(unanswered).points)

    def test_only_scored_independent_attempts_support_diagnosis(self):
        exposed = score_stub(ScoreRequest(self.pack, replace(self.attempt, answer_seen=True)))
        practice = score_stub(ScoreRequest(self.pack, replace(self.attempt, question_id="practice", purpose="practice")))
        self_report = StudyEvent("report-1", START, "roles", "ready", 10)
        self.assertEqual(self_report.source, "self_report")
        self.assertEqual(self.diagnose(exposed, practice).attempt_ids, ())
        retest = score_stub(ScoreRequest(self.pack, replace(
            self.attempt, id="try-2", question_id="retest", purpose="retest", on=REVIEW,
        )))
        self.assertEqual(self.diagnose(exposed, practice, retest).attempt_ids, ("try-2",))
        self.assertEqual(self.diagnose(retest).points, 1)

    def test_invalid_score_and_assessment_values_raise_input_error(self):
        score = score_stub(ScoreRequest(self.pack, self.attempt))
        for changes in ({"rule": None}, {"points": True}, {"points": 2}, {"status": "unscorable"}):
            with self.subTest(changes=changes), self.assertRaises(InputError):
                replace(score, **changes)
        with self.assertRaises(InputError):
            replace(self.diagnose(), points=0, max_points=1)
        with self.assertRaises(InputError):
            replace(self.diagnose(score), attempt_ids=("try-1", "try-1"))

    def test_rejects_missing_provenance_and_conflicting_budget_values(self):
        item = self.pack.questions[0]
        with self.assertRaises(InputError):
            replace(item, review_ref=None)
        with self.assertRaises(InputError):
            replace(item.source, line=0)
        with self.assertRaises(InputError):
            replace(self.pack, use="authorized_local")
        with self.assertRaises(InputError):
            StudyConstraints("pass", 30, ((REVIEW, 0), (REVIEW, 25)))
        with self.assertRaises(InputError):
            StudyConstraints("pass", 30, ((REVIEW, -1),))
        self.assertEqual(StudyConstraints("pass", 30, ((REVIEW, 0),)).day_budgets, ((REVIEW, 0),))

    def test_wrong_versions_profiles_out_of_range_evidence_and_bad_answer_are_rejected(self):
        for bad in (replace(self.attempt, pack=replace(self.pack.ref, version="other")),
                    replace(self.attempt, answer="不在选项中")):
            with self.subTest(bad=bad), self.assertRaises(InputError):
                run_skill("scoring", score_stub, ScoreRequest(self.pack, bad), ScoreResult)
        for bad in (replace(self.attempt, profile_id=DATA_LITERACY.id), replace(self.attempt, on=date(2026, 11, 30))):
            with self.subTest(bad=bad), self.assertRaises(InputError):
                self.diagnose(score_stub(ScoreRequest(self.pack, bad)))

    def test_contract_ports_chain_from_pinned_pack_to_versioned_commit(self):
        load: LoadExamPack = Mock(return_value=self.pack)
        score: ScoreAttempt = score_stub
        access = ProfileAccess(LEARNER, ECOLOGY.id)
        state = LearnerState()
        constraints = StudyConstraints(ECOLOGY.goal, ECOLOGY.daily_minutes)
        initial = PlanDecision(make_plan(PlanRequest(ECOLOGY, state, START, 1, "initial")), ("初始预算",))
        read: ReadProgress = Mock(return_value=ProgressSnapshot(ECOLOGY, self.pack.ref, constraints, state, initial))
        current = run_skill("read", read, access, ProgressSnapshot)
        pack = run_skill("pack", load, current.pack, ExamPack)
        scored = run_skill("scoring", score, ScoreRequest(pack, self.attempt), ScoreResult)
        assessment = self.diagnose(scored)
        proposal = PlanDecision(
            make_plan(PlanRequest(ECOLOGY, state, REVIEW, 2, "feedback")), ("合成诊断触发",), (START,),
        )
        plan: PlanStudy = Mock(return_value=proposal)
        plan_request = PlanningRequest(current.profile, current.pack, current.constraints, current.state,
                                       REVIEW, current.decision.plan.version + 1, "assessment", (assessment,))
        decision = run_skill("planning", plan, plan_request, PlanDecision)
        commit_request = CommitProgressRequest(access, current.decision.plan.version, current.constraints,
                                               decision, state, scored, (assessment,))
        commit: CommitProgress = Mock(return_value=CommitProgressResult(2, False))
        written = run_skill("commit", commit, commit_request, CommitProgressResult)
        self.assertEqual(written.applied_plan_version, decision.plan.version)
        self.assertEqual(decision.plan.version, current.decision.plan.version + 1)
        read.assert_called_once_with(access)
        load.assert_called_once_with(self.pack.ref)
        plan.assert_called_once_with(plan_request)
        commit.assert_called_once_with(commit_request)
        self.assertEqual(commit.call_args.args[0].assessments[0].attempt_ids, ("try-1",))
        self.assertEqual(commit.call_args.args[0].event.source, pack.questions[1].source)

    def test_failed_module_or_wrong_return_type_never_reaches_commit_in_chain(self):
        for plan in (Mock(side_effect=RuntimeError("test fault")), Mock(return_value={})):
            commit = Mock()
            request = PlanningRequest(ECOLOGY, self.pack.ref, StudyConstraints("pass", 30),
                                      LearnerState(), REVIEW, 2, "review")
            with self.subTest(plan=plan), self.assertRaises(SkillError):
                decision = run_skill("planning", plan, request, PlanDecision)
                commit(decision)
            commit.assert_not_called()

    def test_two_exam_reuse_port_carries_minimum_granted_scope(self):
        target = ProfileAccess(LEARNER, DATA_LITERACY.id)
        request = ReuseRequest(target, ECOLOGY.id, "sample-comparison")
        fact = ReusableEvidence(ECOLOGY.id, "sampling", "sample-comparison", "evidence-1", START, 1, 1, "grant-1")
        active_grant = set()

        def read_reuse(query: ReuseRequest) -> tuple[ReusableEvidence, ...]:
            if query.target != target or query.source_profile_id != ECOLOGY.id:
                raise InputError("学习档案不可访问")
            return (fact,) if query.target_focus_id in active_grant else ()

        port: ReadReusableEvidence = read_reuse
        self.assertEqual(port(request), ())
        active_grant.add(request.target_focus_id)
        self.assertEqual(port(request), (fact,))
        self.assertEqual(port(replace(request, target_focus_id="unrelated")), ())
        with self.assertRaises(InputError):
            port(replace(request, target=replace(target, learner_id="other-learner")))
        active_grant.clear()
        self.assertEqual(port(request), ())
