"""Offline synthetic extraction, reviewed release, and fixed version lookup."""

import argparse
from dataclasses import asdict, replace
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from astrometric.contracts import Focus, InputError
from astrometric.exam_pack import ExamPackCatalog, QuestionReview, RuleDraft
from astrometric.phase2_contracts import PackRef, RuleRef


SOURCE = Path(__file__).with_name("ecology.txt")
SOURCE_SHA256 = "e4f3c6276e63d6f2eab460b2fca0c505446852271c9b535c6ae78874b477325f"
REF = PackRef("wp1-synthetic-ecology", "1")
NEXT = replace(REF, version="2")
FINGERPRINTS = {
    REF: "95768dfa424d5a163690a1ccebe4a57e1c90ca2b5112b129cb71433f8b7e8fb7",
    NEXT: "01308c3c656fe07b490a9e27cdfa5b94adf1fa701f70ecf106fc5388d3ec891b",
}
ROLES = ("分解者", "生产者", "消费者")


def inspect_source(path: Path) -> dict:
    catalog = ExamPackCatalog()
    source = catalog.extract(path, use="synthetic")
    ref = PackRef("synthetic-inspection", "1")
    edition = catalog.publish(ref, (source,))
    return {
        "sha256": source.sha256,
        "format": source.format,
        "extractor": source.extractor_version,
        "candidate_questions": [
            {"line": unit.source.line, "page": unit.source.page, "type": unit.kind,
             "options": [label for label, _ in unit.choices_candidate]}
            for unit in source.units if unit.numbered
        ],
        "candidate_statuses": [item.status for item in edition.candidates],
        "heuristic_candidates": len(source.heuristic_candidates),
        "published_questions": len(catalog(ref).questions),
    }


def sample_catalog() -> tuple[ExamPackCatalog, PackRef]:
    catalog = ExamPackCatalog()
    # Canonical line endings for this synthetic fixture, independent of Git checkout configuration.
    with TemporaryDirectory(prefix="passpoint-wp1-demo-") as folder:
        path = Path(folder) / SOURCE.name
        path.write_bytes(SOURCE.read_text(encoding="utf-8").encode("utf-8"))
        source = catalog.extract(path, use="synthetic")
    if source.sha256 != SOURCE_SHA256:
        raise InputError("合成样例原文已变化，须复核并重新发布版本")
    anchors = {unit.source.line: unit.source for unit in source.units if unit.numbered}
    scope = Focus("roles", "营养角色", "human_review", tuple(item.unit_id for item in anchors.values()))

    # Explicit fictional reviewer data. Raw parser suggestions are not used to fill reviewed text or rules.
    confirmed = (
        (3, "forest", "森林地表上一株绿植在食物链中承担什么角色？", ROLES),
        (5, "pond", "池塘中的草食动物在典型食物链中承担什么角色？", ROLES),
        (7, "fungus", "一种真菌分解掉落的枯枝。在该场景中它承担什么角色？", ROLES),
        (9, "algae", "以藻类为食的水生动物在典型食物链中承担什么角色？", ROLES),
        (11, "spider", "在不会结网的蜘蛛中，靠伏击捕食昆虫的蜘蛛是什么角色？", ROLES),
        (13, "plants", "另选两种可以作为生产者的生物。", ("水草", "绿藻", "动物")),
    )
    reviews = tuple(QuestionReview(question, anchors[line], scope.id, f"synthetic-review:{question}", prompt, choices)
                    for line, question, prompt, choices in confirmed)
    approved = (
        ("forest", "生产者", 1, "single_choice_exact"),
        ("pond", "消费者", 2, "single_choice_exact"),
        ("fungus", "分解者", 1, "single_choice_exact"),
        ("algae", None, 1, "single_choice_exact"),
        ("plants", "水草", 1, "multiple_choice"),
    )
    by_question = {item.question_id: item for item in reviews}
    rules = tuple(RuleDraft(question, by_question[question].source, by_question[question].review_ref,
                            RuleRef(question, "1"), answer, points, kind)
                  for question, answer, points, kind in approved)
    catalog.publish(REF, (source,), focuses=(scope,), reviews=reviews, rule_drafts=rules,
                    expected_fingerprint=FINGERPRINTS[REF])
    increased = replace(rules[0], ref=RuleRef("forest", "2"), max_points=2)
    catalog.publish(NEXT, (source,), focuses=(scope,), reviews=reviews, rule_drafts=(increased,) + rules[1:],
                    expected_fingerprint=FINGERPRINTS[NEXT])
    return catalog, REF


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inspect", type=Path, help="Inspect a self-authored synthetic PDF or TXT")
    args = parser.parse_args()
    if args.inspect is not None:
        status = inspect_source(args.inspect)
    else:
        catalog, ref = sample_catalog()
        edition = catalog.edition(ref)
        status = {
            "use": edition.pack.use,
            "source_sha256": edition.sources[0].sha256,
            "extractor": edition.sources[0].extractor_version,
            "edition_fingerprints": {item.version: catalog.edition(item).fingerprint for item in (ref, NEXT)},
            "focuses": [item.id for item in edition.focuses],
            "scorable_questions": sum(item.status == "scorable" for item in edition.candidates),
            "candidates": [{"status": item.status, "reason": item.reason, "line": item.source.line}
                           for item in edition.candidates if item.status != "scorable"],
            "learner_view": asdict(catalog.visible_question(ref, "forest")),
        }
    print(json.dumps(status, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
