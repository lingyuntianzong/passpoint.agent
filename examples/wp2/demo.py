"""Self-authored synthetic WP2 scoring, practice and late retest demonstration."""

from dataclasses import asdict, replace
from datetime import date
from hashlib import sha256
from pathlib import Path
import json

from astrometric.assessment import BatchAssignment, BatchSpec, active_diagnosis, evaluate_batch, score_attempt
from astrometric.contracts import Focus
from astrometric.phase2_contracts import ExamPack, PackRef, ProfileAccess, Question, RuleRef, ScoreRequest, ScoringRule, SourceRef
from astrometric.practice import (
    ReviewedExplanation, capture_attempt, issue_questions, reveal_practice_feedback, visible_question,
)
from examples.phase2.samples import ECOLOGY, LEARNER, REVIEW, START


THIRD = date(2026, 11, 30)
LATER = date(2026, 12, 1)


def synthetic_pack():
    raw = Path(__file__).with_name("roles.txt").read_bytes()
    digest = sha256(raw).hexdigest()
    choices = ("生产者", "消费者", "分解者")
    answers = (choices[0], choices[1], choices[2], choices[0])
    prompts = raw.decode("utf-8").splitlines()
    rules = tuple(ScoringRule(RuleRef(f"role-{line}", "1"), answer, 1)
                  for line, answer in enumerate(answers, start=1))
    questions = tuple(Question(
        f"roles-{line}", "roles", prompt, choices, SourceRef(digest, f"wp2-line-{line}", line=line),
        f"synthetic-role-review-{line}", rule.ref,
    ) for line, (prompt, rule) in enumerate(zip(prompts, rules, strict=True), start=1))
    focus = Focus("roles", "营养角色", "human_review", tuple(question.source.unit_id for question in questions))
    return ExamPack(PackRef("wp2-synthetic-roles", "1"), "synthetic", questions, rules), replace(ECOLOGY, focuses=(focus,))


def main() -> None:
    pack, profile = synthetic_pack()
    access = ProfileAccess(LEARNER, profile.id)

    def score(issue, answer, on, exposures=()):
        attempt = capture_attempt(access, profile, pack, issue, answer, on, exposures=exposures)
        return score_attempt(ScoreRequest(pack, attempt), profile=profile)

    practice, = issue_questions(access, profile, pack, "roles", purpose="practice", issued_on=START,
                                expires_on=START, count=1, issued_history=(), exposures=(),
                                new_id=lambda: "practice-1").issues
    item = pack.questions[0]
    reviewed_explanation = ReviewedExplanation(pack.ref, item.id, item.source, item.review_ref, item.rule,
                                               "能利用光能制造有机物的绿色植物属于生产者。")
    feedback = reveal_practice_feedback(access, profile, pack, practice,
                                        score(practice, "消费者", START), START,
                                        reviewed_explanation=reviewed_explanation)
    exposure = (feedback.exposure,)
    diagnostic_ids = iter(("diagnostic-1", "diagnostic-2"))
    diagnostic = issue_questions(access, profile, pack, "roles", purpose="diagnostic", issued_on=START,
                                 expires_on=REVIEW, count=2, issued_history=(practice,), exposures=exposure,
                                 batch_id="diagnostic", new_id=diagnostic_ids.__next__).issues
    batch = BatchSpec("diagnostic", profile.id, pack.ref, "roles", "diagnostic", START, REVIEW, 1, 1,
                      tuple(BatchAssignment(issue.attempt_id, issue.question_id) for issue in diagnostic))
    first = score(diagnostic[0], "生产者", START, exposure)
    later_score = score(diagnostic[1], "分解者", REVIEW, exposure)
    pending = evaluate_batch(batch, (first,), START, pack=pack)
    completed = evaluate_batch(batch, (first,), THIRD, pack=pack)

    retest, = issue_questions(access, profile, pack, "roles", purpose="retest", issued_on=THIRD,
                              expires_on=THIRD, count=1, issued_history=(practice, *diagnostic),
                              exposures=exposure, batch_id="retest", new_id=lambda: "retest-1").issues
    retest_batch = BatchSpec("retest", profile.id, pack.ref, "roles", "retest", THIRD, THIRD, 2, 1,
                            (BatchAssignment(retest.attempt_id, retest.question_id),))
    retested = evaluate_batch(retest_batch, (score(retest, "生产者", THIRD, exposure),), THIRD, pack=pack)
    late = evaluate_batch(batch, (first, first, later_score), LATER, pack=pack, completed_on=completed.completed_on)
    active = active_diagnosis((late, retested))

    print(json.dumps({
        "synthetic": True,
        "pack": asdict(pack.ref),
        "practice_visible": asdict(visible_question(access, profile, pack, practice, START)),
        "practice_feedback_sources": {"source": asdict(feedback.source), "rule": asdict(feedback.rule)},
        "practice_explanation": feedback.explanation,
        "pending_diagnosis": [pending.status, pending.assessment.points, pending.assessment.max_points],
        "first_diagnosis": [completed.assessment.points, completed.assessment.max_points],
        "late_original_diagnosis": [late.assessment.points, late.assessment.max_points],
        "active_diagnosis": [active.batch.id, active.assessment.points, active.assessment.max_points],
        "active_attempt_ids": active.assessment.attempt_ids,
        "late_actual_activity": later_score.attempt.on,
        "late_original_close": late.completed_on,
    }, ensure_ascii=False, indent=2, default=str))


if __name__ == "__main__":
    main()
