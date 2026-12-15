"""Synthetic fixtures and a reproducible WP4-only SQLite exercise."""

from dataclasses import asdict
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
import json

from astrometric.contracts import StudyPlan, StudyTask
from astrometric.learner_memory import AnswerSubmission, BatchAssignment, BatchSpec, IssuedQuestion, LearnerMemory
from astrometric.phase2_contracts import (
    Assessment, CommitProgressRequest, PlanDecision, ProfileAccess, ReuseRequest, ScoreResult, StudyConstraints,
)
from examples.phase2.samples import DATA_LITERACY, ECOLOGY, LEARNER, REVIEW, START, data_literacy_pack, ecology_pack


SOURCE = ProfileAccess(LEARNER, ECOLOGY.id)
TARGET = ProfileAccess(LEARNER, DATA_LITERACY.id)
SCORE_DAY = date(2026, 11, 30)


def plan(profile, version, on, reason="合成计划"):
    tasks = () if on >= profile.exam_date else (
        StudyTask(on, profile.focuses[0].id, profile.focuses[0].label, 10, "unknown"),
    )
    return PlanDecision(StudyPlan(version, on, reason, max(0, (profile.exam_date - on).days), 10 if tasks else 0, tasks),
                        (reason,))


def seed(memory):
    for access, profile, pack in ((SOURCE, ECOLOGY, ecology_pack()), (TARGET, DATA_LITERACY, data_literacy_pack())):
        memory.create_profile(access, profile, pack, StudyConstraints(profile.goal, profile.daily_minutes),
                              plan(profile, 1, profile.start_date))


def make_batch(memory, focus_id, questions, *, name="initial", sequence=1, on=START, closes_on=SCORE_DAY,
               purpose="diagnostic", minimum=1):
    pack = ecology_pack().ref
    assignments = tuple(BatchAssignment(attempt_id, question_id) for attempt_id, question_id in questions)
    batch = BatchSpec(name, SOURCE.profile_id, pack, focus_id, purpose, on, closes_on, sequence, minimum, assignments)
    memory.register_batch(SOURCE, batch, tuple(IssuedQuestion(
        SOURCE, pack, focus_id, item.question_id, item.attempt_id, purpose, on, closes_on, batch.id,
    ) for item in assignments))
    return batch


def synthetic_score(attempt):
    """Stand-in for WP2 over the shared synthetic pack. The SQLite adapter is real."""
    pack = ecology_pack()
    question = next(item for item in pack.questions if item.id == attempt.question_id)
    rule = next(item for item in pack.rules if item.ref == question.rule)
    if attempt.answer is None:
        return ScoreResult(attempt, question.focus_id, question.source, "unanswered", rule.ref)
    return ScoreResult(attempt, question.focus_id, question.source, "scored", rule.ref,
                       rule.max_points if attempt.answer == rule.answer else 0, rule.max_points)


def write_request(memory, *, access=SOURCE, event=None, on=REVIEW, assessments=None, state=None, reason="合成回访"):
    snapshot = memory.read_progress(access)
    version = snapshot.decision.plan.version
    return CommitProgressRequest(access, version, snapshot.constraints, plan(snapshot.profile, version + 1, on, reason),
                                 snapshot.state if state is None else state, event,
                                 snapshot.assessments if assessments is None else assessments)


def main():
    with TemporaryDirectory() as folder:
        path = Path(folder) / "wp4-synthetic.sqlite3"
        pack = ecology_pack().ref
        with LearnerMemory(path) as memory:
            seed(memory)
            batch = make_batch(memory, "sampling", (("demo-attempt", "sampling"),))
            raw = AnswerSubmission("demo-attempt", "取样方式")
            score = synthetic_score(memory.capture_answer(SOURCE, raw, SCORE_DAY))
            assessment = Assessment(SOURCE.profile_id, pack, score.focus_id, SCORE_DAY, (score.attempt.id,),
                                    score.points, score.max_points)
            from astrometric.learner_memory import BatchOutcome
            applied = memory.commit_assessed_progress(
                write_request(memory, event=score, on=SCORE_DAY, assessments=(assessment,)),
                batch_outcomes=(BatchOutcome(batch.id, SCORE_DAY, assessment),),
            )
        with LearnerMemory(path) as memory:
            reused = ReuseRequest(TARGET, SOURCE.profile_id, "sample-comparison")
            before = len(memory.read_reusable_evidence(reused))
            memory.grant_reuse(TARGET, SOURCE.profile_id, "demo-grant", (("sampling", "sample-comparison"),), SCORE_DAY)
            authorized = len(memory.read_reusable_evidence(reused))
            memory.revoke_reuse(TARGET, "demo-grant", SCORE_DAY)
            revoked = len(memory.read_reusable_evidence(reused))
            history = memory.read_scoring_history(SOURCE, pack, "sampling", batch_id=batch.id, through_version=2)
            print(json.dumps({
                "fixture": "synthetic", "score_provider": "fixture", "applied": asdict(applied),
                "replay": asdict(memory.read_receipt(SOURCE, raw)),
                "versions": [memory.read_plan(SOURCE, version).plan.version for version in (1, 2)],
                "activity_days": [item.isoformat() for item in memory.read_assessment_activity_days(SOURCE, pack)],
                "history": {"count": len(history), "batch": history[0].batch_id},
                "reuse": [before, authorized, revoked],
            }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
