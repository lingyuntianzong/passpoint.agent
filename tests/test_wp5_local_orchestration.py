from dataclasses import asdict, replace
from datetime import timedelta
from io import BytesIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock
from urllib.error import URLError

from astrometric.contracts import InputError, SkillError, StudyEvent
from astrometric.local_orchestration import CommittedResultUnavailable, PlanChange, Presentation
from astrometric.model import ChatCompletionsAdapter, ModelGateway, ModelSettings
from astrometric.phase2_contracts import Assessment, Attempt, MissedDay, ProfileAccess, StudyConstraints
from examples.phase2.samples import DATA_LITERACY, ECOLOGY, LEARNER, REVIEW, START, ecology_pack
from examples.wp5.fixtures import SyntheticProgress, synthetic_diagnosis, synthetic_plan, synthetic_score


class LocalOrchestrationTest(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(TemporaryDirectory(prefix="passpoint-wp5-test-")))
        self.backend = SyntheticProgress(self.folder / "wp5.sqlite3")
        self.agent = self.backend.agent()
        self.access = ProfileAccess(LEARNER, ECOLOGY.id)
        self.pack = ecology_pack()

    def issued(self, event_id="diagnosis-1", item="diagnostic", day=REVIEW, purpose="diagnostic", seen=False, *, backend=None):
        attempt = Attempt(event_id, ECOLOGY.id, self.pack.ref, item, day, purpose, seen, None)
        return (backend or self.backend).issue(self.access, attempt)

    def feedback(self, event_id="report-1", day=REVIEW, minutes=10):
        return StudyEvent(event_id, day, "roles", "needs_work", minutes)

    def test_s01_evidence_from_same_exam_and_budget_can_change_plan_through_ports(self):
        other = SyntheticProgress(self.folder / "other.sqlite3")
        weak = self.agent.submit_answer(ECOLOGY.id, self.issued(), answer="消费者").snapshot
        ready = other.agent().submit_answer(ECOLOGY.id, self.issued(backend=other), answer="生产者").snapshot
        self.assertEqual(weak.constraints, ready.constraints)
        self.assertEqual(weak.decision.plan.remaining_minutes, ready.decision.plan.remaining_minutes)
        self.assertEqual((weak.assessments[0].points, ready.assessments[0].points), (0, 1))
        self.assertNotEqual(weak.decision.plan.tasks[0].focus_id, ready.decision.plan.tasks[0].focus_id)

    def test_s02_confirming_missed_day_uses_remaining_budget_and_preserves_confirmation(self):
        first = self.backend.read(self.access)
        report = self.agent.show(ECOLOGY.id, REVIEW)
        self.assertEqual((first.decision.plan.remaining_days, first.decision.plan.remaining_minutes), (10, 300))
        self.assertEqual((report.snapshot.decision.plan.remaining_days, report.snapshot.decision.plan.remaining_minutes), (9, 270))
        event = MissedDay("first-missed", START, REVIEW)
        result = self.agent.confirm_missed(ECOLOGY.id, event)
        self.assertEqual(result.snapshot.confirmed_missed, (START,))
        self.assertEqual(result.snapshot.decision.confirm_dates, ())
        self.assertEqual([(item.kind, item.day) for item in result.reminders], [("confirmed_missed", START)])
        self.assertEqual(result.snapshot.decision.plan.remaining_minutes, 270)

    def test_s03_unknown_prompts_for_confirmation_and_late_feedback_resolves_it(self):
        result = self.agent.show(ECOLOGY.id, REVIEW)
        self.assertEqual([(item.kind, item.day) for item in result.reminders], [("confirm_progress", START)])
        self.assertEqual(result.snapshot.confirmed_missed, ())
        supplement = self.agent.submit_feedback(ECOLOGY.id, self.feedback(day=START, minutes=15))
        self.assertEqual(supplement.snapshot.state.minutes_by_day, {START.isoformat(): 15})
        self.assertEqual(supplement.snapshot.decision.plan.as_of, REVIEW)
        self.assertEqual(supplement.reminders, ())

    def test_s04_constraints_are_passed_and_written_with_the_plan(self):
        planner = Mock(side_effect=synthetic_plan)
        agent = self.backend.agent(plan=planner)
        constraints = StudyConstraints("high", 30, ((REVIEW, 12), (REVIEW + timedelta(days=1), 0)))
        changed = agent.change_constraints(ECOLOGY.id, REVIEW, constraints)
        request = planner.call_args.args[0]
        self.assertEqual((request.trigger, request.constraints), ("constraints_changed", constraints))
        self.assertEqual(changed.snapshot.constraints, constraints)
        self.assertEqual([task.minutes for task in changed.snapshot.decision.plan.tasks if task.on == REVIEW], [12])
        self.assertFalse(any(task.on == REVIEW + timedelta(days=1) for task in changed.snapshot.decision.plan.tasks))
        with self.assertRaises(InputError):
            agent.change_constraints(ECOLOGY.id, REVIEW, replace(constraints, day_budgets=((ECOLOGY.exam_date, 1),)))
        ended = agent.show(ECOLOGY.id, ECOLOGY.exam_date).snapshot
        self.assertEqual(ended.decision.plan.tasks, ())
        self.assertEqual(agent.show(ECOLOGY.id, ECOLOGY.exam_date + timedelta(days=1)).snapshot, ended)

    def test_s05_same_day_independent_scores_retest_and_late_attempt_are_retained_for_batch(self):
        diagnose = Mock(side_effect=synthetic_diagnosis)
        commit = Mock(side_effect=self.backend.commit)
        agent = self.backend.agent(diagnose=diagnose, commit=commit)
        initial = agent.submit_answer(ECOLOGY.id, self.issued(), answer="生产者")
        second = agent.submit_answer(ECOLOGY.id, self.issued("second", "retest"), answer="生产者")
        third = agent.submit_answer(ECOLOGY.id, self.issued("third", "diagnostic"), answer="生产者")
        retest_day = REVIEW + timedelta(days=1)
        issued = self.issued("retest-1", "retest", retest_day, "retest")
        retested = agent.submit_answer(ECOLOGY.id, issued, answer="消费者")
        late = agent.submit_answer(ECOLOGY.id, self.issued("older", day=START), answer="消费者")
        replay = agent.submit_answer(ECOLOGY.id, issued, answer="消费者")
        self.assertEqual([result.score.points for result in (initial, second, third, retested, late)], [1, 0, 1, 1, 0])
        self.assertFalse(initial.diagnosis_pending)
        for result in (second, third, retested, late, replay):
            self.assertTrue(result.diagnosis_pending)
            self.assertEqual(result.snapshot.assessments, initial.snapshot.assessments)
        self.assertEqual([result.receipt.applied_plan_version for result in (initial, second, third, retested, late, replay)],
                         [2, 3, 4, 5, 6, 5])
        self.assertTrue(replay.receipt.duplicate)
        self.assertEqual(late.snapshot.decision.plan.as_of, retest_day)
        self.assertEqual([call.args[0].event.attempt.id for call in commit.call_args_list],
                         ["diagnosis-1", "second", "third", "retest-1", "older", "retest-1"])
        diagnose.assert_called_once()

    def test_s06_reopens_sqlite_double_and_keeps_identity_and_reuse_scoped(self):
        result = self.agent.submit_feedback(ECOLOGY.id, self.feedback())
        reopened = SyntheticProgress(self.backend.path)
        self.assertEqual(reopened.agent().show(ECOLOGY.id, REVIEW).snapshot, result.snapshot)
        intruder = reopened.agent(learner_id="synthetic-unrelated")
        for profile in (ECOLOGY.id, "missing-profile"):
            with self.assertRaisesRegex(InputError, "^学习档案不可访问$"):
                intruder.show(profile, REVIEW)
        query = {"source_profile_id": ECOLOGY.id, "target_focus_id": "sample-comparison"}
        self.assertEqual(reopened.agent().reusable_evidence(DATA_LITERACY.id, **query), ())
        reopened.grant = True
        items = reopened.agent().reusable_evidence(DATA_LITERACY.id, **query)
        self.assertEqual((items[0].source_focus_id, items[0].target_focus_id), ("sampling", "sample-comparison"))
        self.assertEqual(reopened.agent().show(DATA_LITERACY.id, REVIEW).snapshot.assessments, ())
        reopened.grant = False
        self.assertEqual(reopened.agent().reusable_evidence(DATA_LITERACY.id, **query), ())

    def test_s07_style_and_reminder_switches_leave_the_committed_snapshot_equal(self):
        friendly = self.agent.show(ECOLOGY.id, REVIEW, presentation=Presentation(friendly=True))
        silent = self.agent.show(ECOLOGY.id, REVIEW, presentation=Presentation(reminders=False))
        style_only = self.agent.show(ECOLOGY.id, REVIEW, presentation=Presentation(friendly=True, reminders=False))
        reminders_only = self.agent.show(ECOLOGY.id, REVIEW, presentation=Presentation())
        for result in (silent, style_only, reminders_only):
            self.assertEqual(result.snapshot, friendly.snapshot)
            self.assertIsNone(result.receipt)
        self.assertIsNone(silent.message)
        self.assertFalse(silent.reminders)
        self.assertTrue(style_only.message)
        self.assertFalse(style_only.reminders)
        self.assertIsNone(reminders_only.message)
        self.assertTrue(reminders_only.reminders)

    def test_s08_rejects_missing_question_wrong_version_and_illegal_answer_before_scoring(self):
        score = Mock(side_effect=synthetic_score)
        agent = self.backend.agent(score=score)
        issued = self.issued()
        record = self.backend.read_issued(self.access, issued)
        misses = (replace(record, question_id="missing"), replace(record, pack=replace(self.pack.ref, version="other")),
                  replace(record, profile_id=DATA_LITERACY.id), replace(record, answer="生产者"))
        for issued in misses:
            with self.subTest(issued=issued.id), self.assertRaises(InputError):
                self.backend.agent(score=score, read_issued=Mock(return_value=issued)).submit_answer(
                    ECOLOGY.id, issued.id, answer="生产者",
                )
        with self.assertRaises(InputError):
            agent.submit_answer(ECOLOGY.id, self.issued(), answer="格式不匹配")
        score.assert_not_called()
        invalid = self.backend.agent(load_pack=lambda _: replace(self.pack, ref=replace(self.pack.ref, version="other")))
        with self.assertRaisesRegex(SkillError, "绑定版本"):
            invalid.question(ECOLOGY.id, self.issued())
        self.assertEqual(self.backend.read(self.access).decision.plan.version, 1)

    def test_s08_missing_points_and_exposure_do_not_turn_into_independent_assessments(self):
        question = self.agent.question(ECOLOGY.id, self.issued())
        self.assertEqual(set(asdict(question)), {"id", "prompt", "choices"})
        unscorable = self.agent.submit_answer(ECOLOGY.id, self.issued(item="candidate"), answer="取样方式")
        unanswered = self.agent.submit_answer(ECOLOGY.id, self.issued("skipped"), answer=None)
        seen = self.agent.submit_answer(ECOLOGY.id, self.issued("exposed", seen=True), answer="生产者")
        self.assertEqual((unscorable.score.status, unscorable.score.points), ("unscorable", None))
        self.assertEqual((unanswered.score.status, unanswered.score.points), ("unanswered", None))
        self.assertEqual((seen.score.status, seen.score.points, seen.score.independent), ("scored", 1, False))
        self.assertEqual(seen.snapshot.assessments, ())

    def test_s08_broken_business_modules_do_not_reach_commit_or_leak_logs(self):
        commit = Mock(side_effect=self.backend.commit)
        fail = Mock(side_effect=RuntimeError("sensitive credential and response"))
        for ports in ({"plan": fail}, {"diagnose": fail}, {"plan": Mock(return_value={})}):
            with self.subTest(port=next(iter(ports))), self.assertLogs("astrometric.agent", "WARNING") as logs:
                agent = self.backend.agent(commit=commit, **ports)
                with self.assertRaises(SkillError):
                    agent.submit_answer(ECOLOGY.id, self.issued(), answer="生产者")
                self.assertNotIn("sensitive credential", " ".join(logs.output))
        commit.assert_not_called()
        self.assertEqual(self.backend.read(self.access).decision.plan.version, 1)

    def test_s08_transaction_failure_rolls_back_and_same_id_can_be_retried(self):
        self.backend.fail_after_event = True
        explain = Mock(spec=ModelGateway)
        agent = self.backend.agent(model=explain)
        before = self.backend.read(self.access)
        with self.assertRaises(SkillError):
            agent.submit_feedback(ECOLOGY.id, self.feedback(), presentation=Presentation(explain=True))
        explain.explain.assert_not_called()
        self.assertEqual(self.backend.read(self.access), before)
        self.backend.fail_after_event = False
        saved = agent.submit_feedback(ECOLOGY.id, self.feedback())
        self.assertFalse(saved.receipt.duplicate)
        self.assertEqual(saved.snapshot.state.minutes_by_day[REVIEW.isoformat()], 10)

    def test_s08_stale_plan_requires_reload_and_recompute_without_overwriting_concurrent_write(self):
        commit = Mock(side_effect=self.backend.commit)

        def concurrent_then_commit(request):
            self.agent.submit_feedback(ECOLOGY.id, self.feedback("other", minutes=5))
            return commit(request)

        racing_agent = self.backend.agent(commit=concurrent_then_commit)
        with self.assertRaisesRegex(InputError, "重新读取档案并计算"):
            racing_agent.submit_feedback(ECOLOGY.id, self.feedback())
        self.assertEqual(self.backend.read(self.access).state.minutes_by_day[REVIEW.isoformat()], 5)
        saved = self.agent.submit_feedback(ECOLOGY.id, self.feedback())
        self.assertEqual(saved.snapshot.state.minutes_by_day[REVIEW.isoformat()], 15)

    def test_s08_model_outage_only_degrades_explanation_using_committed_anonymous_summary(self):
        wire_requests = []
        expected_versions = iter((2, 3))

        def open_offline(request, *, timeout):
            data = json.loads(request.data)
            facts = json.loads(data["messages"][1]["content"])
            version = next(expected_versions)
            self.assertEqual(facts["plan_version"], version)
            self.assertEqual(self.backend.read(self.access).decision.plan.version, version)
            wire_requests.append(facts)
            if version == 2:
                raise URLError("test network disconnected")
            content = json.dumps({"facts": facts, "explanation": "请查看保存的训练安排。"})
            return BytesIO(json.dumps({"choices": [{"finish_reason": "stop", "message": {"content": content}}]}).encode())

        settings = ModelSettings("chat-completions", "offline", "stub", "https://local-test.invalid", "test-value", 1)
        model = ModelGateway(ChatCompletionsAdapter(settings, opener=Mock(open=open_offline)), simulated=True)
        agent = self.backend.agent(model=model)
        display = Presentation(explain=True)
        failed = agent.submit_answer(ECOLOGY.id, self.issued(), answer="生产者", presentation=display)
        healthy = agent.submit_feedback(ECOLOGY.id, self.feedback(), presentation=display)
        self.assertEqual((failed.model["status"], failed.model["code"], healthy.model["status"]),
                         ("unavailable", "transport", "ok"))
        self.assertEqual((failed.snapshot.decision.plan.version, healthy.snapshot.decision.plan.version), (2, 3))
        self.assertEqual(healthy.snapshot, self.backend.read(self.access))
        encoded = json.dumps(wire_requests, ensure_ascii=False)
        for private in (ECOLOGY.id, ECOLOGY.title, LEARNER, self.issued(), "生产者", "test-value", self.pack.ref.id):
            self.assertNotIn(private, encoded)

    def test_replayed_event_returns_original_version_without_additional_minutes(self):
        original = self.agent.submit_feedback(ECOLOGY.id, self.feedback())
        current = self.agent.submit_feedback(ECOLOGY.id, self.feedback("second", minutes=3))
        replay = self.agent.submit_feedback(ECOLOGY.id, self.feedback())
        self.assertEqual(replay.snapshot, current.snapshot)
        self.assertEqual(replay.receipt.applied_plan_version, original.receipt.applied_plan_version)
        self.assertTrue(replay.receipt.duplicate)
        with self.assertRaises(InputError):
            self.agent.submit_feedback(ECOLOGY.id, self.feedback(minutes=11))
        self.assertEqual(self.backend.read(self.access).state.minutes_by_day[REVIEW.isoformat()], 13)

    def test_issued_lookup_rejects_forged_attempts_wrong_identity_and_missing_adapter(self):
        score = Mock(side_effect=synthetic_score)
        lookup = Mock(side_effect=self.backend.read_issued)
        agent = self.backend.agent(score=score, read_issued=lookup)
        issued = self.issued(seen=True)
        forged = replace(self.backend.read_issued(self.access, issued), answer_seen=False)
        for invalid in (forged, {"id": issued, "answer_seen": False}, "unknown-id"):
            with self.subTest(invalid=invalid), self.assertRaisesRegex(InputError, "发题记录不可访问"):
                agent.submit_answer(ECOLOGY.id, invalid, answer="生产者")
        intruder = self.backend.agent(learner_id="other", score=score, read_issued=lookup)
        with self.assertRaisesRegex(InputError, "学习档案不可访问"):
            intruder.question(ECOLOGY.id, issued)
        with self.assertRaisesRegex(InputError, "发题记录不可访问"):
            agent.question(DATA_LITERACY.id, issued)
        with self.assertRaisesRegex(SkillError, "尚未装配"):
            self.backend.agent(read_issued=None).submit_answer(ECOLOGY.id, issued, answer="生产者")
        wrong_id = self.backend.agent(read_issued=Mock(return_value=replace(forged, id="other-id")))
        with self.assertRaisesRegex(SkillError, "不同的作答 ID"):
            wrong_id.question(ECOLOGY.id, issued)
        score.assert_not_called()
        self.assertEqual(self.backend.read(self.access).decision.plan.version, 1)
        accepted = agent.submit_answer(ECOLOGY.id, issued, answer="生产者")
        lookup.assert_called_with(self.access, issued)
        self.assertFalse(accepted.score.independent)
        self.assertFalse(accepted.snapshot.assessments)

    def test_replay_during_dependency_failure_preserves_commit_and_can_retry(self):
        issued = self.issued()
        original = self.agent.submit_answer(ECOLOGY.id, issued, answer="生产者")
        failure = Mock(side_effect=RuntimeError("synthetic outage"))
        replay = self.backend.agent(diagnose=failure).submit_answer(ECOLOGY.id, issued, answer="生产者")
        failure.assert_not_called()
        self.assertTrue(replay.receipt.duplicate)
        self.assertEqual(replay.receipt.applied_plan_version, original.receipt.applied_plan_version)

        for port in ("score", "plan"):
            with self.subTest(port=port):
                commit = Mock(side_effect=self.backend.commit)
                with self.assertRaises(SkillError):
                    self.backend.agent(commit=commit, **{port: failure}).submit_answer(ECOLOGY.id, issued, answer="生产者")
                commit.assert_not_called()
                self.assertEqual(self.backend.read(self.access), original.snapshot)
        recovered = self.agent.submit_answer(ECOLOGY.id, issued, answer="生产者")
        self.assertEqual(recovered, replay)

    def test_replay_without_active_diagnosis_still_needs_diagnosis_service(self):
        issued = self.issued()
        unknown = Mock(side_effect=lambda req: Assessment(req.profile_id, req.pack, req.focus_id, req.on))
        original = self.backend.agent(diagnose=unknown).submit_answer(ECOLOGY.id, issued, answer="生产者")
        self.assertTrue(original.diagnosis_pending)
        commit = Mock(side_effect=self.backend.commit)
        with self.assertRaisesRegex(SkillError, "diagnosis"):
            self.backend.agent(diagnose=Mock(side_effect=RuntimeError), commit=commit).submit_answer(
                ECOLOGY.id, issued, answer="生产者",
            )
        commit.assert_not_called()
        self.assertEqual(self.backend.read(self.access), original.snapshot)
        recovered = self.backend.agent(diagnose=unknown).submit_answer(ECOLOGY.id, issued, answer="生产者")
        self.assertTrue(recovered.receipt.duplicate)

    def test_successful_commit_with_failed_reread_surfaces_receipt_and_retries_without_double_write(self):
        read = Mock(side_effect=[self.backend.read(self.access), OSError("private driver data")])
        event = self.feedback()
        with self.assertRaisesRegex(CommittedResultUnavailable, "档案已提交") as raised:
            self.backend.agent(read_progress=read).submit_feedback(ECOLOGY.id, event)
        self.assertEqual(raised.exception.receipt.applied_plan_version, 2)
        self.assertFalse(raised.exception.receipt.duplicate)
        self.assertNotIn("private", str(raised.exception))
        committed = self.backend.read(self.access)
        replay = self.agent.submit_feedback(ECOLOGY.id, event)
        self.assertEqual(replay.snapshot, committed)
        self.assertEqual(replay.receipt.applied_plan_version, 2)
        self.assertTrue(replay.receipt.duplicate)
        self.assertEqual(committed.state.minutes_by_day, {REVIEW.isoformat(): 10})

    def test_same_id_changed_score_or_different_event_type_cannot_overwrite(self):
        issued = self.issued("shared-id")
        before = self.agent.submit_answer(ECOLOGY.id, issued, answer="生产者").snapshot
        with self.assertRaises(InputError):
            self.agent.submit_answer(ECOLOGY.id, issued, answer="消费者")
        with self.assertRaises(InputError):
            self.agent.submit_feedback(ECOLOGY.id, self.feedback("shared-id"))
        with self.assertRaises(InputError):
            self.agent.confirm_missed(ECOLOGY.id, MissedDay("shared-id", START, REVIEW))
        self.assertEqual(self.backend.read(self.access), before)

    def test_plan_change_uses_previous_and_committed_versions_and_never_runs_on_replay(self):
        previous = self.backend.read(self.access).decision.plan

        def describe(before, after, *, confirmed_missed):
            self.assertEqual(self.backend.read(self.access).decision.plan, after)
            self.assertEqual((before, confirmed_missed), (previous, (START,)))
            return ("已移后 30 分钟",)

        compare = Mock(side_effect=describe)
        agent = self.backend.agent(describe_changes=compare)
        event = MissedDay("first-missed", START, REVIEW)
        written = agent.confirm_missed(ECOLOGY.id, event)
        self.assertEqual(written.plan_change, PlanChange(1, 2, ("已移后 30 分钟",)))
        replay = agent.confirm_missed(ECOLOGY.id, event)
        self.assertIsNone(replay.plan_change)
        self.assertTrue(replay.receipt.duplicate)
        self.assertEqual(written.snapshot, replay.snapshot)
        compare.assert_called_once()

    def test_plan_change_omits_concurrently_superseded_version_and_degrades_on_failure(self):
        compare = Mock(side_effect=RuntimeError("test comparator failure"))
        degraded = self.backend.agent(describe_changes=compare).submit_feedback(ECOLOGY.id, self.feedback())
        self.assertIsNone(degraded.plan_change)
        self.assertEqual(degraded.snapshot, self.backend.read(self.access))
        compare.assert_called_once()
        compare.reset_mock()

        def commit_then_new_version(request):
            receipt = self.backend.commit(request)
            self.agent.submit_feedback(ECOLOGY.id, self.feedback("concurrent", minutes=2))
            return receipt

        agent = self.backend.agent(describe_changes=compare, commit=commit_then_new_version)
        result = agent.submit_feedback(ECOLOGY.id, self.feedback("next", minutes=1))
        self.assertEqual((result.receipt.applied_plan_version, result.snapshot.decision.plan.version), (3, 4))
        self.assertIsNone(result.plan_change)
        compare.assert_not_called()

    def test_ports_can_be_replaced_without_changing_the_entry_point_or_schedule(self):
        plan = Mock(side_effect=synthetic_plan)
        read = Mock(side_effect=self.backend.read)
        alternate = self.backend.agent(plan=plan, read_progress=read)
        normal_result = self.agent.show(ECOLOGY.id, REVIEW)
        alternate_result = alternate.show(ECOLOGY.id, REVIEW)
        self.assertEqual(normal_result.snapshot, alternate_result.snapshot)
        plan.assert_called_once()
        read.assert_called_once_with(self.access)
