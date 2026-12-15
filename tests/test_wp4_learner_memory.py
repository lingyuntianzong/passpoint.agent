import json
import sqlite3
import subprocess
import sys
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import asdict, replace
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier

from astrometric.contracts import Ability, InputError, LearnerState, Material, StudyEvent
from astrometric.learner_memory import (
    AnswerExposure, AnswerSubmission, BatchAssignment, BatchOutcome, BatchSpec, IssuedQuestion, LearnerMemory,
)
from astrometric.phase2_contracts import Assessment, CommitProgressResult, MissedDay, PackRef, ProfileAccess, ReuseRequest
from astrometric.storage import APPLICATION_ID, SCHEMA_VERSION, Store
from examples.phase2.samples import ECOLOGY, EXAM, REVIEW, START, ecology_pack
from examples.wp4.demo import SCORE_DAY, SOURCE, TARGET, make_batch, plan, seed, synthetic_score, write_request


PACK = ecology_pack().ref
EARLY = "early-answer"
LATE = "late-answer"


class LearnerMemoryTests(unittest.TestCase):
    def setUp(self):
        self.folder = self.enterContext(TemporaryDirectory())
        self.path = Path(self.folder) / "wp4-test.sqlite3"
        self.memory = self.enterContext(LearnerMemory(self.path))
        seed(self.memory)

    def practice(self, attempt_id="practice-answer", question_id="practice", on=START, expires_on=REVIEW):
        issue = IssuedQuestion(SOURCE, PACK, "roles", question_id, attempt_id, "practice", on, expires_on)
        self.memory.register_practice(SOURCE, issue)
        return issue

    def sampling(self):
        batch = make_batch(self.memory, "sampling", ((EARLY, "sampling"),))
        raw = AnswerSubmission(EARLY, "取样方式")
        result = synthetic_score(self.memory.capture_answer(SOURCE, raw, SCORE_DAY))
        return batch, raw, result

    def test_s06_reuse_is_explicit_related_minimal_and_revocable(self):
        memory = self.memory
        _, _, score = self.sampling()
        memory.commit_progress(write_request(memory, event=score, on=SCORE_DAY))
        reuse = ReuseRequest(TARGET, SOURCE.profile_id, "sample-comparison")
        self.assertEqual(memory.read_reusable_evidence(reuse), ())
        memory.grant_reuse(TARGET, SOURCE.profile_id, "wrong-scope", (("roles", "sample-comparison"),), SCORE_DAY)
        self.assertEqual(memory.read_reusable_evidence(reuse), ())
        for grant_id in ("grant-a", "grant-b"):
            memory.grant_reuse(TARGET, SOURCE.profile_id, grant_id, (("sampling", "sample-comparison"),), SCORE_DAY)
        (record,) = memory.read_reusable_evidence(reuse)
        self.assertEqual(asdict(record), dict(source_profile_id=SOURCE.profile_id, source_focus_id="sampling",
                                             target_focus_id="sample-comparison", evidence_ref=EARLY,
                                             on=SCORE_DAY, points=1, max_points=1, grant_ref="grant-a"))
        other_user = replace(TARGET, learner_id="different-synthetic-user")
        with self.assertRaisesRegex(InputError, "^档案不可访问$"):
            memory.read_reusable_evidence(replace(reuse, target=other_user))
        with self.assertRaisesRegex(InputError, "^档案不可访问$"):
            memory.read_reusable_evidence(replace(reuse, source_profile_id="missing"))
        for grant_id in ("grant-a", "grant-b"):
            memory.revoke_reuse(TARGET, grant_id, SCORE_DAY)
        self.assertEqual(memory.read_reusable_evidence(reuse), ())
        self.assertEqual(memory.read_scoring_history(SOURCE, PACK, "sampling")[0].score, score)
        self.assertEqual(memory.read_progress(TARGET).decision.plan.version, 1)

    def test_history_is_authorized_version_pinned_and_tracks_actual_date(self):
        memory = self.memory
        batch, raw, score = self.sampling()
        current = SCORE_DAY + timedelta(days=1)
        assessment = Assessment(SOURCE.profile_id, PACK, "sampling", SCORE_DAY, (EARLY,), 1, 1)
        memory.commit_assessed_progress(write_request(memory, event=score, on=current, assessments=(assessment,)),
                                        batch_outcomes=(BatchOutcome(batch.id, current, assessment),))
        self.assertEqual(memory.read_scoring_history(SOURCE, PACK, "sampling", through_version=1), ())
        self.assertEqual(memory.read_scoring_history(SOURCE, PACK, "sampling", batch_id=batch.id)[0].score, score)
        self.assertEqual(memory.read_scoring_history(SOURCE, PACK, "roles"), ())
        self.assertEqual(memory.read_assessment_activity_days(SOURCE, PACK, through_version=1), ())
        self.assertEqual(memory.read_assessment_activity_days(SOURCE, PACK), (SCORE_DAY,))
        self.assertEqual(memory.read_progress(SOURCE).assessments, (assessment,))
        self.assertIsNone(memory.read_batch_outcome(SOURCE, batch.id, through_version=1))
        self.assertEqual(memory.read_batch_outcome(SOURCE, batch.id), BatchOutcome(batch.id, current, assessment))
        self.assertEqual(memory.read_plan(SOURCE, 1).plan.as_of, START)
        self.assertEqual(memory.read_plan(SOURCE, 2).plan.as_of, current)
        unauthorized = replace(SOURCE, learner_id="other")
        for action in (
            lambda: memory.read_scoring_history(unauthorized, PACK, "sampling"),
            lambda: memory.read_plan(unauthorized, 2), lambda: memory.read_issue(unauthorized, EARLY),
            lambda: memory.read_receipt(unauthorized, raw),
            lambda: memory.read_scoring_history(SOURCE, PackRef(PACK.id, "2"), "sampling"),
            lambda: memory.read_scoring_history(SOURCE, PACK, "roles", batch_id=batch.id),
            lambda: memory.read_scoring_history(SOURCE, PACK, "sampling", through_version=3),
            lambda: memory.read_question_history(unauthorized, PACK),
        ):
            with self.subTest(action=action), self.assertRaises(InputError):
                action()

    def test_late_evidence_keeps_original_batch_and_cutoff(self):
        memory = self.memory
        old = make_batch(memory, "roles", ((EARLY, "diagnostic"), (LATE, "practice")), minimum=2)
        early = synthetic_score(memory.capture_answer(SOURCE, AnswerSubmission(EARLY, "生产者"), START))
        first = write_request(memory, event=early)
        memory.commit_progress(first)
        later = SCORE_DAY + timedelta(days=1)
        newer = make_batch(memory, "roles", (("retest-id", "retest"),), name="retest",
                           sequence=2, on=later, closes_on=later, purpose="retest")
        retest = synthetic_score(memory.capture_answer(SOURCE, AnswerSubmission("retest-id", "消费者"), later))
        unknown = Assessment(SOURCE.profile_id, PACK, "roles", SCORE_DAY)
        active = Assessment(SOURCE.profile_id, PACK, "roles", later, ("retest-id",), 1, 1)
        memory.commit_assessed_progress(write_request(memory, event=retest, on=later, assessments=(active,)),
                                        batch_outcomes=(BatchOutcome(old.id, later, unknown),
                                                        BatchOutcome(newer.id, later, active)))
        late = synthetic_score(memory.capture_answer(SOURCE, AnswerSubmission(LATE, "消费者"), SCORE_DAY))
        revised = Assessment(SOURCE.profile_id, PACK, "roles", SCORE_DAY, (EARLY, LATE), 1, 2)
        memory.commit_assessed_progress(write_request(memory, event=late, on=later),
                                        batch_outcomes=(BatchOutcome(old.id, later, revised),))
        self.assertEqual(memory.read_progress(SOURCE).assessments, (active,))
        self.assertEqual(memory.read_batch_outcome(SOURCE, old.id, through_version=3).assessment, unknown)
        self.assertEqual(memory.read_batch_outcome(SOURCE, old.id).assessment, revised)
        self.assertEqual([item.score for item in memory.read_scoring_history(SOURCE, PACK, "roles", batch_id=old.id)],
                         [early, late])
        self.assertEqual(memory.read_assessment_activity_days(SOURCE, PACK), (START, SCORE_DAY, later))

    def test_reserved_question_and_batch_roster_are_atomic_under_contention(self):
        prepare = Barrier(2)

        def register(sequence):
            with LearnerMemory(self.path) as connection:
                prepare.wait(timeout=8)
                try:
                    make_batch(connection, "roles", ((f"id-{sequence}", "diagnostic"),),
                               name=f"race-{sequence}", sequence=sequence)
                except InputError:
                    return False
                return True

        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(sorted(pool.map(register, (1, 2))), [False, True])
        (issued,), exposures = self.memory.read_question_history(SOURCE, PACK)
        self.assertEqual(exposures, ())
        self.assertEqual(self.memory.read_batch(SOURCE, issued.batch_id).assignments,
                         (BatchAssignment(issued.attempt_id, "diagnostic"),))
        losing_id = "race-1" if issued.batch_id == "race-2" else "race-2"
        with self.assertRaises(InputError):
            self.memory.read_batch(SOURCE, losing_id)
        with self.assertRaises(InputError):
            self.practice(question_id="diagnostic")

    def test_exposure_requires_committed_practice_and_does_not_change_replay(self):
        memory = self.memory
        first = self.practice()
        with self.assertRaises(InputError):
            memory.record_exposure(SOURCE, first.attempt_id, START)
        raw = AnswerSubmission(first.attempt_id, "生产者")
        original = memory.capture_answer(SOURCE, raw, START)
        self.assertFalse(original.answer_seen)
        self.assertIsNone(memory.read_receipt(SOURCE, raw))
        with self.assertRaises(InputError):
            memory.record_exposure(SOURCE, first.attempt_id, START)
        score = synthetic_score(original)
        request = write_request(memory, event=score)
        memory.commit_progress(request)
        memory.record_exposure(SOURCE, first.attempt_id, START)
        second = self.practice("same-day-later")
        after = memory.capture_answer(SOURCE, AnswerSubmission(second.attempt_id, "生产者"), START)
        self.assertTrue(after.answer_seen)
        self.assertEqual(memory.read_captured_answer(SOURCE, first.attempt_id), original)
        self.assertEqual(memory.capture_answer(SOURCE, raw, EXAM), original)
        self.assertEqual(memory.read_receipt(SOURCE, raw), CommitProgressResult(2, True))
        self.assertEqual(memory.commit_progress(request), CommitProgressResult(2, True))
        self.assertEqual(memory.read_question_history(SOURCE, PACK)[1],
                         (AnswerExposure(SOURCE, PACK, first.question_id, START),))
        self.assertEqual(memory.read_assessment_activity_days(SOURCE, PACK), ())
        with self.assertRaises(InputError):
            make_batch(memory, "roles", ((LATE, first.question_id),))

    def test_capture_rejects_forged_or_invalid_and_binds_event_id_before_scoring(self):
        memory = self.memory
        first = self.practice()
        raw = AnswerSubmission(first.attempt_id, "生产者")
        for action in (
            lambda: memory.capture_answer(TARGET, raw, START),
            lambda: memory.capture_answer(SOURCE, raw, SCORE_DAY),
            lambda: memory.capture_answer(SOURCE, replace(raw, attempt_id="forged"), START),
            lambda: memory.capture_answer(SOURCE, replace(raw, answer="bad choice"), START),
            lambda: memory.commit_progress(write_request(
                memory, event=StudyEvent(first.attempt_id, START, "roles", "ready", 0))),
        ):
            with self.subTest(action=action), self.assertRaises(InputError):
                action()
        self.assertIsNone(memory.read_captured_answer(SOURCE, first.attempt_id))
        captured = memory.capture_answer(SOURCE, raw, REVIEW)
        with self.assertRaises(InputError):
            memory.capture_answer(SOURCE, replace(raw, answer=None), REVIEW)
        with self.assertRaises(InputError):
            memory.read_receipt(SOURCE, replace(raw, answer=None))
        score = synthetic_score(captured)
        for fabricated in (
            replace(score, max_points=2), replace(score, attempt=replace(captured, answer_seen=True)),
            replace(score, source=replace(score.source, line=99)),
        ):
            with self.subTest(result=fabricated), self.assertRaises(InputError):
                memory.commit_progress(write_request(memory, event=fabricated))
        self.assertEqual(memory.read_progress(SOURCE).decision.plan.version, 1)
        self.assertIsNone(memory.read_receipt(SOURCE, raw))
        self.assertEqual(memory.commit_progress(write_request(memory, event=score)), CommitProgressResult(2, False))

    def test_receipts_reject_different_payload_and_event_types_before_business_logic(self):
        memory = self.memory
        _, raw, score = self.sampling()
        committed = memory.commit_progress(write_request(memory, event=score, on=SCORE_DAY))
        self.assertEqual(committed, CommitProgressResult(2, False))
        with self.assertRaisesRegex(InputError, "类型或载荷"):
            memory.read_receipt(SOURCE, replace(raw, answer="标题"))
        with self.assertRaisesRegex(InputError, "类型或载荷"):
            memory.read_receipt(SOURCE, MissedDay(EARLY, START, SCORE_DAY))
        study = StudyEvent("study-1", START, "sampling", "ready", 10)
        memory.commit_progress(write_request(memory, event=study, on=SCORE_DAY))
        self.assertEqual(memory.read_receipt(SOURCE, raw), CommitProgressResult(2, True))
        self.assertEqual(memory.read_receipt(SOURCE, study), CommitProgressResult(3, True))
        self.assertEqual(memory.read_study_history(SOURCE, through_version=2), ())
        self.assertEqual(memory.read_study_history(SOURCE, through_version=3), (study,))
        for event in (replace(study, minutes=0), AnswerSubmission(study.id, None), MissedDay(study.id, START, SCORE_DAY)):
            with self.subTest(event=event), self.assertRaises(InputError):
                memory.read_receipt(SOURCE, event)

    def test_commit_concurrency_duplicate_and_version_conflict(self):
        memory = self.memory
        _, raw, score = self.sampling()
        request = write_request(memory, event=score, on=SCORE_DAY)
        ready = Barrier(2)

        def racing_commit(candidate):
            with LearnerMemory(self.path) as connection:
                ready.wait(timeout=8)
                try:
                    return connection.commit_progress(candidate)
                except InputError as exc:
                    return str(exc)

        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertCountEqual(pool.map(racing_commit, (request, request)),
                                  (CommitProgressResult(2, False), CommitProgressResult(2, True)))
        self.assertEqual(memory.read_receipt(SOURCE, raw), CommitProgressResult(2, True))
        ready = Barrier(2)
        new = tuple(write_request(memory, event=StudyEvent(f"study-{i}", START, "roles", "ready", 10), on=SCORE_DAY)
                    for i in (1, 2))
        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = tuple(pool.map(racing_commit, new))
        self.assertIn(CommitProgressResult(3, False), outcomes)
        self.assertTrue(any(isinstance(item, str) and "版本冲突" in item for item in outcomes))
        self.assertEqual(len(memory.read_study_history(SOURCE)), 1)
        self.assertEqual(len(memory.read_scoring_history(SOURCE, PACK, "sampling")), 1)

    def test_rollback_and_committed_lost_response_are_distinct_across_connections(self):
        memory = self.memory
        batch, raw, score = self.sampling()
        state = LearnerState({"sampling": Ability("ready", 1, START)}, {START.isoformat(): 5})
        assessment = Assessment(SOURCE.profile_id, PACK, "sampling", SCORE_DAY, (EARLY,), 1, 1)
        request = write_request(memory, event=score, on=SCORE_DAY, state=state, assessments=(assessment,))
        outcomes = (BatchOutcome(batch.id, SCORE_DAY, assessment),)
        with closing(sqlite3.connect(self.path, isolation_level=None)) as db:
            db.execute("""CREATE TRIGGER injected_failure BEFORE INSERT ON memory_batch_outcomes
                          BEGIN SELECT RAISE(ABORT, 'synthetic write failure'); END""")
        with self.assertRaisesRegex(sqlite3.IntegrityError, "synthetic write failure"):
            memory.commit_assessed_progress(request, batch_outcomes=outcomes)
        with LearnerMemory(self.path) as observer:
            self.assertEqual(observer.read_progress(SOURCE).decision.plan.version, 1)
            self.assertEqual(observer.read_progress(SOURCE).state, LearnerState())
            self.assertEqual(observer.read_scoring_history(SOURCE, PACK, "sampling"), ())
            self.assertIsNone(observer.read_receipt(SOURCE, raw))
            self.assertIsNotNone(observer.read_captured_answer(SOURCE, raw.attempt_id))
            self.assertIsNone(observer.read_batch_outcome(SOURCE, batch.id))

        def commit_then_disconnect():
            with LearnerMemory(self.path) as host:
                host.commit_assessed_progress(request, batch_outcomes=outcomes)
                raise OSError("synthetic response loss")

        with closing(sqlite3.connect(self.path, isolation_level=None)) as db:
            db.execute("DROP TRIGGER injected_failure")
        with self.assertRaisesRegex(OSError, "synthetic response loss"):
            commit_then_disconnect()
        with LearnerMemory(self.path) as observer:
            self.assertEqual(observer.read_receipt(SOURCE, raw), CommitProgressResult(2, True))
            self.assertEqual(observer.read_progress(SOURCE).state, state)
            self.assertEqual(observer.read_progress(SOURCE).assessments, (assessment,))
            self.assertEqual(observer.read_batch_outcome(SOURCE, batch.id), outcomes[0])
            self.assertEqual(observer.commit_assessed_progress(request, batch_outcomes=outcomes),
                             CommitProgressResult(2, True))
            self.assertEqual(len(observer.read_scoring_history(SOURCE, PACK, "sampling")), 1)

    def test_correction_updates_current_evidence_and_preserves_authorized_history(self):
        memory = self.memory
        batch, raw, score = self.sampling()
        assessment = Assessment(SOURCE.profile_id, PACK, "sampling", SCORE_DAY, (EARLY,), 1, 1)
        request = write_request(memory, event=score, on=SCORE_DAY, assessments=(assessment,))
        memory.commit_assessed_progress(request, batch_outcomes=(BatchOutcome(batch.id, SCORE_DAY, assessment),))
        unchanged = write_request(memory, on=SCORE_DAY)
        with self.assertRaises(InputError):
            memory.correct_progress(unchanged, invalidate_attempt_ids=(EARLY,))
        self.assertEqual(memory.read_progress(SOURCE).assessments, (assessment,))
        change = write_request(memory, on=SCORE_DAY, assessments=(), reason="合成更正")
        self.assertEqual(memory.correct_progress(change, invalidate_attempt_ids=(EARLY,)), CommitProgressResult(3, False))
        self.assertEqual(memory.read_scoring_history(SOURCE, PACK, "sampling"), ())
        self.assertEqual(memory.read_scoring_history(SOURCE, PACK, "sampling", through_version=2)[0].score, score)
        self.assertEqual(memory.read_receipt(SOURCE, raw), CommitProgressResult(2, True))
        self.assertEqual(memory.read_assessment_activity_days(SOURCE, PACK), ())
        self.assertTrue(memory.read_batch_outcome(SOURCE, batch.id).stale)
        self.assertIsNone(memory.read_batch_outcome(SOURCE, batch.id).assessment.points)
        self.assertEqual(memory.read_batch_outcome(SOURCE, batch.id, through_version=2).assessment, assessment)
        self.assertEqual(memory.read_plan(SOURCE, 3).reasons, ("合成更正",))

    def test_stop_delete_and_restore_never_expand_grants_or_bypass_access(self):
        memory = self.memory
        _, raw, score = self.sampling()
        memory.commit_progress(write_request(memory, event=score, on=SCORE_DAY))
        reuse = ReuseRequest(TARGET, SOURCE.profile_id, "sample-comparison")
        memory.grant_reuse(TARGET, SOURCE.profile_id, "grant-1", (("sampling", "sample-comparison"),), SCORE_DAY)
        memory.set_profile_status(SOURCE, "stopped", SCORE_DAY)
        self.assertEqual(memory.read_reusable_evidence(reuse), ())
        for action in (
            lambda: memory.read_receipt(SOURCE, raw), lambda: memory.read_progress(SOURCE),
            lambda: memory.set_profile_status(replace(SOURCE, learner_id="other"), "active", SCORE_DAY),
        ):
            with self.subTest(action=action), self.assertRaisesRegex(InputError, "^档案不可访问$"):
                action()
        memory.set_profile_status(SOURCE, "active", SCORE_DAY)
        self.assertEqual(len(memory.read_reusable_evidence(reuse)), 1)
        memory.set_profile_status(SOURCE, "deleted", SCORE_DAY)
        with self.assertRaises(InputError):
            memory.read_scoring_history(SOURCE, PACK, "sampling")
        memory.set_profile_status(SOURCE, "active", SCORE_DAY)
        self.assertEqual(memory.read_reusable_evidence(reuse), ())
        self.assertEqual(memory.read_receipt(SOURCE, raw), CommitProgressResult(2, True))

    def test_unanswered_is_saved_without_activity_and_daily_backfill_resolves_missed(self):
        memory = self.memory
        make_batch(memory, "roles", ((EARLY, "diagnostic"),))
        raw = AnswerSubmission(EARLY, None)
        score = synthetic_score(memory.capture_answer(SOURCE, raw, START))
        memory.commit_progress(write_request(memory, event=score))
        self.assertEqual(memory.read_scoring_history(SOURCE, PACK, "roles")[0].score.status, "unanswered")
        self.assertEqual(memory.read_assessment_activity_days(SOURCE, PACK), ())
        missed = MissedDay("no-study", START, REVIEW)
        memory.commit_progress(write_request(memory, event=missed))
        self.assertEqual(memory.read_progress(SOURCE).confirmed_missed, (START,))
        supplied = LearnerState({}, {START.isoformat(): 5})
        backfill = StudyEvent("backfill", START, "roles", "ready", 5)
        memory.commit_progress(write_request(memory, event=backfill, state=supplied))
        self.assertEqual(memory.read_progress(SOURCE).confirmed_missed, ())
        self.assertEqual(memory.read_study_history(SOURCE), (missed, backfill))
        self.assertEqual(memory.read_receipt(SOURCE, raw), CommitProgressResult(2, True))

    def test_fresh_process_recovers_state_issues_assessment_and_receipt(self):
        memory = self.memory
        batch, _, score = self.sampling()
        memory.commit_progress(write_request(memory, event=score, on=SCORE_DAY))
        script = """
from pathlib import Path
import json
import sys
from astrometric.learner_memory import AnswerSubmission, LearnerMemory
from examples.wp4.demo import SOURCE
from examples.phase2.samples import ecology_pack
with LearnerMemory(Path(sys.argv[1])) as m:
    result = m.read_progress(SOURCE)
    issue = m.read_issue(SOURCE, 'early-answer')
    attempt = m.read_captured_answer(SOURCE, 'early-answer')
    score = m.read_scoring_history(SOURCE, ecology_pack().ref, 'sampling')[0]
    receipt = m.read_receipt(SOURCE, AnswerSubmission(attempt.id, attempt.answer))
    print(json.dumps([result.decision.plan.version, issue.batch_id, attempt.on.isoformat(), score.score.points,
                      receipt.applied_plan_version, receipt.duplicate]))
"""
        completed = subprocess.run([sys.executable, "-B", "-X", "utf8", "-c", script, str(self.path)],
                                   check=True, capture_output=True, encoding="utf-8", timeout=15)
        self.assertEqual(json.loads(completed.stdout), [2, batch.id, SCORE_DAY.isoformat(), 1, 2, True])


class LegacyCompatibilityTests(unittest.TestCase):
    def test_extension_on_copied_phase1_db_and_backup_recovery(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            path = root / "phase1.sqlite3"
            old_profile = replace(ECOLOGY, id="legacy-synthetic")
            v1 = Store(path)
            with v1.transaction():
                v1.save_material(old_profile.material_id, Material(
                    b"synthetic", None, {"source": {}, "stats": {}}, None, old_profile.focuses,
                ))
                v1.save_profile(old_profile)
                v1.save_state(old_profile.id, LearnerState())
                v1.save_plan(old_profile.id, plan(old_profile, 1, START).plan)
                v1.save_event(old_profile.id, StudyEvent("old-event", START, "roles", "ready", 0), 1)
            backup = root / "extension-copy.sqlite3"
            recovery = root / "restoration-copy.sqlite3"
            for destination in (backup, recovery):
                with closing(sqlite3.connect(destination)) as db:
                    v1.db.backup(db)
            v1.close()
            before = path.read_bytes()
            with LearnerMemory(backup) as memory:
                with self.assertRaisesRegex(InputError, "^档案不可访问$"):
                    memory.read_progress(ProfileAccess(SOURCE.learner_id, old_profile.id))
                seed(memory)
            self.assertEqual(path.read_bytes(), before)
            for destination in (backup, recovery):
                legacy = Store(destination)
                try:
                    self.assertEqual(legacy.profile(old_profile.id), old_profile)
                    self.assertEqual(legacy.plan(old_profile.id, 1)["version"], 1)
                    self.assertEqual(legacy.events(old_profile.id)[0]["id"], "old-event")
                    self.assertEqual(legacy.db.execute("PRAGMA user_version").fetchone()[0], SCHEMA_VERSION)
                    self.assertEqual(legacy.db.execute("PRAGMA application_id").fetchone()[0], APPLICATION_ID)
                    with self.assertRaises(InputError):
                        legacy.profile(SOURCE.profile_id)
                    self.assertEqual(legacy.db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
                    self.assertEqual(legacy.db.execute("PRAGMA foreign_key_check").fetchall(), [])
                finally:
                    legacy.close()
            with closing(sqlite3.connect(recovery)) as db:
                self.assertIsNone(db.execute("SELECT 1 FROM sqlite_schema WHERE name = 'memory_schema'").fetchone())

    def test_unknown_or_partial_layout_is_rejected_without_mutation(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            for name, update in (("orphan", "CREATE TABLE memory_profiles (legacy TEXT)"),
                                 ("foreign", "PRAGMA user_version = 17")):
                path = root / f"{name}.sqlite3"
                legacy = Store(path)
                legacy.db.execute(update)
                legacy.close()
                before = path.read_bytes()
                with self.subTest(name=name), self.assertRaises(InputError):
                    LearnerMemory(path)
                self.assertEqual(path.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
