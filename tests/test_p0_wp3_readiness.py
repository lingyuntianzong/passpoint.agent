from dataclasses import asdict, replace
from datetime import date, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from astrometric.contracts import InputError
from astrometric.learner_memory import LearnerMemory
from astrometric.local_orchestration import LocalAgent
from astrometric.phase2_contracts import PackRef, ProfileAccess, StudyConstraints
from examples.decision_baseline.fixtures import Scope, build_catalog
from examples.wp3_platform import make_vectors


DAY = date(2026, 11, 29)
MAIN_SCOPES = (Scope("temperature", "气温", 6), Scope("pressure", "气压", 5),
               Scope("wind", "风向", 5), Scope("rain", "降水", 5), Scope("cloud", "云量", 5))


def publish_policy(catalog, original, version, roles, *, families=None):
    edition = catalog.edition(original)
    ref = PackRef(original.id, version)
    reviews = tuple(replace(item, family_id=(families or {}).get(item.question_id, item.question_id),
                            purpose=roles[int(item.question_id.rsplit("-", 1)[1]) - 1])
                    for item in edition.reviews)
    catalog.publish(ref, edition.sources, focuses=edition.focuses, reviews=reviews, rule_drafts=edition.rule_drafts)
    return ref


class P0ReadinessTest(unittest.TestCase):
    def setUp(self):
        self.folder = TemporaryDirectory(prefix="passpoint-p0-")
        self.addCleanup(self.folder.cleanup)
        self.root = Path(self.folder.name)
        self.db = self.root / "readiness.sqlite3"

    def agent(self, catalog, store, learner="test-owner"):
        return LocalAgent.from_modules(learner_id=learner, catalog=catalog, store=store, clock=lambda: DAY)

    def enroll(self, agent, profile_id, pack):
        return agent.enroll(profile_id, pack, title="合成课程", exam_date=DAY + timedelta(days=3),
                            constraints=StudyConstraints("pass", 30))

    def offers(self, agent, profile, focus, purpose, count):
        return agent.issue_assessment(profile, focus, purpose=purpose, count=count, min_independent=count,
                                      closes_on=DAY)

    def test_int01_to_int03_focus_confirmation_across_restart_and_26_question_course(self):
        catalog, original = build_catalog(self.root, MAIN_SCOPES, "p0-course")
        ref = publish_policy(catalog, original, "2",
                             ("practice", "diagnostic", "diagnostic", "retest", "retest", "practice"),
                             families={"temperature-006": "temperature-001"})
        self.assertEqual(len(catalog(ref).questions), 26)
        focus_id, profile_id = "temperature", "course"
        payload = dict(event_id="focus-1", on=DAY, focus_id=focus_id, minutes=12)
        access = ProfileAccess("test-owner", profile_id)
        with LearnerMemory(self.db) as store:
            agent = self.agent(catalog, store)
            initial = self.enroll(agent, profile_id, ref)
            pending = agent.submit_focus_report(profile_id, **payload)
            self.assertEqual(asdict(pending), {"status": "pending_confirmation", "progress": None})
            self.assertEqual(store.read_progress(access), initial)
            reported = agent.submit_focus_report(profile_id, **payload, self_report="ready")
            self.assertEqual(reported.status, "recorded")
            self.assertEqual(reported.progress.snapshot.assessments, ())
            self.assertEqual(reported.progress.snapshot.state.minutes_by_day, {DAY.isoformat(): 12})
            self.assertEqual(sum(t.minutes for t in reported.progress.snapshot.decision.plan.tasks if t.on == DAY), 18)
            self.assertEqual(reported.progress.snapshot.state.abilities[focus_id].latest_self_report, "ready")
            self.assertIsNone(reported.progress.score)
            self.assertEqual(agent.submit_focus_report(profile_id, **payload, self_report="ready").progress.receipt.duplicate,
                             True)
            with self.assertRaises(InputError):
                agent.submit_focus_report(profile_id, **{**payload, "minutes": 13}, self_report="ready")
            with self.assertRaises(InputError):
                agent.submit_focus_report(profile_id, **{**payload, "event_id": "wrong"}, self_report="system_ready")
            with self.assertRaises(InputError):
                agent.submit_focus_report(profile_id, **{**payload, "event_id": "bad-time", "minutes": True},
                                          self_report="needs_work")
            practice = agent.issue_practice(profile_id, focus_id).items[0]
            scored = agent.submit_answer(profile_id, practice.attempt_id, answer=practice.question.choices[1])
            self.assertFalse(scored.score.independent)
            agent.practice_feedback(profile_id, practice.attempt_id)
            self.assertEqual(store.read_exposed_families(access), {"temperature-001"})
            self.assertEqual(store.read_progress(access).assessments, ())
            diagnostic = self.offers(agent, profile_id, focus_id, "diagnostic", 2)
            self.assertEqual(diagnostic.shortfall, 0)
            one, two = diagnostic.items
            self.assertTrue(agent.submit_answer(profile_id, one.attempt_id, answer=one.question.choices[0]).diagnosis_pending)
            assessed = agent.submit_answer(profile_id, two.attempt_id, answer=two.question.choices[0])
            self.assertEqual((assessed.snapshot.assessments[0].points, assessed.snapshot.assessments[0].max_points),
                             (0, 2))

        with LearnerMemory(self.db) as store:
            agent = self.agent(catalog, store)
            replay = agent.submit_focus_report(profile_id, **payload, self_report="ready").progress
            self.assertTrue(replay.receipt.duplicate)
            self.assertEqual(replay.snapshot.state.minutes_by_day, {DAY.isoformat(): 12})
            self.assertEqual(replay.snapshot.state.abilities[focus_id].reports, 1)
            self.assertEqual(replay.snapshot.assessments, assessed.snapshot.assessments)
            unchanged = agent.submit_focus_report(profile_id, event_id="focus-2", on=DAY, focus_id=focus_id,
                                                  minutes=4, self_report="ready").progress
            self.assertEqual(unchanged.snapshot.assessments, assessed.snapshot.assessments)
            retest = self.offers(agent, profile_id, focus_id, "retest", 2)
            self.assertEqual({item.question.id for item in retest.items}, {"temperature-004", "temperature-005"})
            for item in retest.items:
                improved = agent.submit_answer(profile_id, item.attempt_id, answer=item.question.choices[1])
            self.assertEqual((improved.snapshot.assessments[0].points, improved.snapshot.assessments[0].max_points),
                             (2, 2))
            exhausted = self.offers(agent, profile_id, focus_id, "retest", 1)
            self.assertEqual((exhausted.items, exhausted.available, exhausted.shortfall, exhausted.reason),
                             ((), 0, 1, "insufficient_eligible_questions"))
            self.assertEqual(store.read_progress(access).assessments, improved.snapshot.assessments)
            self.assertTrue(agent.issue_practice(profile_id, focus_id).items)

    def test_small_pool_exposure_survives_reopen_and_edition_change_but_respects_learner(self):
        focus = "wind"
        catalog, original = build_catalog(self.root, (Scope(focus, "风向", 3),), "p0-small")
        roles = ("practice", "diagnostic", "retest")
        first = publish_policy(catalog, original, "2", roles)
        latest = publish_policy(catalog, original, "3", roles,
                                families={"wind-001": "new-practice", "wind-003": "wind-001"})
        with LearnerMemory(self.db) as store:
            agent = self.agent(catalog, store)
            self.enroll(agent, "old", first)
            measured = self.offers(agent, "old", focus, "diagnostic", 1).items[0]
            baseline = agent.submit_answer("old", measured.attempt_id, answer=measured.question.choices[1])
            offer = agent.issue_practice("old", focus).items[0]
            agent.submit_answer("old", offer.attempt_id, answer=None)
            agent.practice_feedback("old", offer.attempt_id)
            self.assertEqual(agent.show("old").snapshot.assessments, baseline.snapshot.assessments)
        with LearnerMemory(self.db) as store:
            agent = self.agent(catalog, store)
            self.enroll(agent, "new", latest)
            exhausted = self.offers(agent, "new", focus, "retest", 1)
            self.assertEqual((exhausted.available, exhausted.shortfall, exhausted.batch_id), (0, 1, None))
            self.assertEqual(agent.show("new").snapshot.assessments, ())
            self.assertTrue(agent.issue_practice("new", focus).items)
            another = self.agent(catalog, store, "other-owner")
            self.enroll(another, "another", latest)
            self.assertEqual(len(self.offers(another, "another", focus, "retest", 1).items), 1)

    def test_variants_cannot_fill_a_two_family_batch(self):
        catalog, original = build_catalog(self.root, (Scope("wind", "风向", 3),), "p0-family")
        with self.assertRaises(InputError):
            publish_policy(catalog, original, "cross-role", ("practice", "diagnostic", "retest"),
                           families={"wind-002": "wind-001"})
        ref = publish_policy(catalog, original, "2", ("practice", "retest", "retest"),
                             families={"wind-003": "wind-002"})
        with LearnerMemory(self.db) as store:
            agent = self.agent(catalog, store)
            self.enroll(agent, "family", ref)
            first = self.offers(agent, "family", "wind", "retest", 2)
            self.assertEqual((first.items, first.available, first.shortfall), ((), 1, 1))
            one = self.offers(agent, "family", "wind", "retest", 1).items[0]
            result = agent.submit_answer("family", one.attempt_id, answer=one.question.choices[1])
            second = self.offers(agent, "family", "wind", "retest", 1)
            self.assertEqual((second.items, second.available), ((), 0))
            self.assertEqual(agent.show("family").snapshot.assessments, result.snapshot.assessments)

    def test_platform_vectors_have_equivalent_local_decisions(self):
        self.assertEqual(len(make_vectors(self.root)), 25)
