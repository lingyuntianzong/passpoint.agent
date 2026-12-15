"""Self-authored fixtures for independent work package development."""

from datetime import date
from hashlib import sha256
from pathlib import Path

from astrometric.contracts import ExamProfile, Focus
from astrometric.phase2_contracts import ExamPack, PackRef, Question, RuleRef, ScoringRule, SourceRef


SAMPLE_DIR = Path(__file__).parent
START = date(2026, 11, 28)
REVIEW = date(2026, 11, 29)
EXAM = date(2026, 12, 8)
LEARNER = "synthetic-learner"


def source(path: Path, line: int) -> tuple[SourceRef, str]:
    raw = path.read_bytes()
    return SourceRef(sha256(raw).hexdigest(), f"line-{line}", line=line), raw.decode("utf-8").splitlines()[line - 1]


def ecology_pack() -> ExamPack:
    path = SAMPLE_DIR / "ecology.txt"
    roles = ("生产者", "消费者", "分解者")
    producer = ScoringRule(RuleRef("producer", "1"), "生产者", 1)
    consumer = ScoringRule(RuleRef("consumer", "1"), "消费者", 1)
    questions = []
    for item_id, line, rule in (("practice", 2, producer), ("diagnostic", 3, producer), ("retest", 4, consumer)):
        location, prompt = source(path, line)
        questions.append(Question(item_id, "roles", prompt, roles, location,
                                  review_ref="synthetic-review-1", rule=rule.ref))
    location, prompt = source(path, 5)
    questions.append(Question("candidate", "sampling", prompt, ("取样方式", "标题"), location))
    sampling = ScoringRule(RuleRef("sampling", "1"), "取样方式", 1)
    location, prompt = source(path, 6)
    questions.append(Question("sampling", "sampling", prompt, ("取样方式", "标题"), location,
                              review_ref="synthetic-review-1", rule=sampling.ref))
    return ExamPack(PackRef("synthetic-ecology", "1"), "synthetic", tuple(questions), (producer, consumer, sampling))


def data_literacy_pack() -> ExamPack:
    location, prompt = source(SAMPLE_DIR / "data-literacy.txt", 2)
    question = Question("comparison", "sample-comparison", prompt, ("取样方式", "标题"), location)
    return ExamPack(PackRef("synthetic-data-literacy", "1"), "synthetic", (question,), ())


ECOLOGY = ExamProfile(
    "synthetic-profile-ecology", "synthetic-material-ecology", "合成生态学", "pass", START, EXAM, 30,
    (Focus("roles", "营养角色", "human_review", ("line-2", "line-3", "line-4")),
     Focus("sampling", "取样", "human_review", ("line-5", "line-6"))),
)
DATA_LITERACY = ExamProfile(
    "synthetic-profile-data-literacy", "synthetic-material-data-literacy", "合成数据素养", "pass", START, EXAM, 20,
    (Focus("sample-comparison", "比较样本", "structural_group", ("line-2",)),),
)
