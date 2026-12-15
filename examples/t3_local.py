"""Run the trusted local Agent with a self-authored pack and disposable SQLite."""

from dataclasses import asdict
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from astrometric.contracts import StudyEvent
from astrometric.learner_memory import LearnerMemory
from astrometric.local_orchestration import LocalAgent
from astrometric.phase2_contracts import MissedDay, StudyConstraints
from examples.phase2.samples import EXAM, LEARNER, REVIEW, START
from examples.wp1.demo import sample_catalog


def main() -> None:
    catalog, pack = sample_catalog()
    on = START
    profile = "synthetic-t3-local"
    focus, = catalog.edition(pack).focuses

    def entry(store):
        # Only the host clock is fixed to the dates of this synthetic scenario.
        return LocalAgent.from_modules(learner_id=LEARNER, catalog=catalog, store=store, clock=lambda: on)

    with TemporaryDirectory(prefix="passpoint-t3-demo-") as folder:
        db = Path(folder) / "synthetic.sqlite3"
        with LearnerMemory(db) as store:
            agent = entry(store)
            initial = agent.enroll(profile, pack, title="合成生态学", exam_date=EXAM,
                                   constraints=StudyConstraints("pass", 30))
            practice, = agent.issue_practice(profile, focus.id).items
            agent.submit_answer(profile, practice.attempt_id, answer=practice.question.choices[0])
            tutorial = agent.practice_feedback(profile, practice.attempt_id)

            offered = agent.issue_assessment(profile, focus.id, purpose="diagnostic", count=1,
                                             min_independent=1, closes_on=START)
            initial_item, = offered.items
            initial_answer = "生产者"  # A deliberately wrong answer to this synthetic fixture's diagnostic question.
            measured = agent.submit_answer(profile, initial_item.attempt_id, answer=initial_answer)

            on = REVIEW
            review = agent.show(profile)
            confirmed = agent.confirm_missed(profile, MissedDay("confirmed-first-day", START, REVIEW))
            offered_again = agent.issue_assessment(profile, focus.id, purpose="retest", count=1,
                                                   min_independent=1, closes_on=REVIEW)
            retest, = offered_again.items
            result = agent.submit_answer(profile, retest.attempt_id, answer="消费者")
            agent.submit_feedback(profile, StudyEvent("performed-learning", REVIEW, focus.id, "ready", 10))

        with LearnerMemory(db) as reopened:
            agent = entry(reopened)
            duplicate = agent.submit_answer(profile, initial_item.attempt_id, answer=initial_answer)
            current, = duplicate.snapshot.assessments
            stable = agent.show(profile)
            changes = agent.compare_plans(profile, confirmed.snapshot.decision.plan.version,
                                          result.snapshot.decision.plan.version)
            previous = agent.plan_at(profile, measured.snapshot.decision.plan.version)
            print(json.dumps({
                "synthetic": True, "pack": asdict(pack), "initial_minutes": initial.decision.plan.remaining_minutes,
                "pending_confirmation": [item.day.isoformat() for item in review.reminders],
                "confirmed_missed": [day.isoformat() for day in confirmed.snapshot.confirmed_missed],
                "practice_source_line": tutorial.source.line,
                "diagnostic": asdict(measured.score), "retest": asdict(result.score),
                "active_points": [current.points, current.max_points],
                "recovered_version": duplicate.snapshot.decision.plan.version,
                "same_day_added_version": stable.receipt is not None,
                "first_receipt": asdict(duplicate.receipt),
                "planned_versions_compared": [changes.previous_version, changes.current_version],
                "plan_basis_changed": changes.basis_changed,
                "retained_initial_diagnosis_version": previous.plan.version,
            }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
