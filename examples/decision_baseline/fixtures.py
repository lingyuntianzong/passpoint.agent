"""Self-authored synthetic question sources for the T3.2 experiments."""

from dataclasses import dataclass
from pathlib import Path

from astrometric.contracts import Focus
from astrometric.exam_pack import ExamPackCatalog, QuestionReview, RuleDraft
from astrometric.phase2_contracts import PackRef, RuleRef


@dataclass(frozen=True)
class Scope:
    id: str
    label: str
    items: int


WEATHER_SCOPES = (
    Scope("temperature", "气温读数", 12),
    Scope("pressure", "气压变化", 10),
    Scope("wind", "风向方位", 8),
    Scope("rain", "降水记录", 6),
    Scope("cloud", "云量统计", 4),
)


def _question(scope: Scope, index: int, number: int) -> tuple[str, tuple[str, str]]:
    # The source is intentionally elementary. Its data lets a trial choose correct or wrong responses exactly.
    observation = number + index + 20
    change = index % 7 + 1
    if scope.id == "temperature":
        prompt = f"气温传感器本次读数为 {observation} 度，前次低 {change} 度。前次读数是多少？"
        answer = observation - change
    elif scope.id == "pressure":
        prompt = f"气压记录从 {observation} 单位升高 {change} 单位。新的气压读数是多少？"
        answer = observation + change
    elif scope.id == "wind":
        prompt = f"风向起始角为 {observation} 度，顺时针转动 {change} 度。转动后角度是多少？"
        answer = (observation + change) % 360
    elif scope.id == "rain":
        prompt = f"降水桶首段量为 {observation} 毫米，第二段为 {change} 毫米。两段累计降水是多少？"
        answer = observation + change
    elif scope.id == "cloud":
        prompt = f"云量观察共 {observation} 张照片，其中 {change} 张无云。有云照片有多少张？"
        answer = observation - change
    else:
        prompt = f"{scope.label}的模拟仪表读数 {observation}，上调 {change} 后的读数是什么？"
        answer = observation + change
    return prompt, (str(answer + 1), str(answer))


def build_catalog(folder: Path, scopes: tuple[Scope, ...], scenario: str) -> tuple[ExamPackCatalog, PackRef]:
    """Publish synthetic material with the actual WP1 parser and reviewed rules."""

    ref = PackRef(f"synthetic-t32-{scenario}", "1")
    lines = ["合成观测试验｜选择题"]
    records = []
    for scope in scopes:
        for index in range(1, scope.items + 1):
            number = len(records) + 1
            prompt, choices = _question(scope, index, number)
            records.append((len(lines) + 1, f"{scope.id}-{index:03d}", scope.id, prompt, choices))
            lines.extend((f"{number}. {prompt}", f"A. {choices[0]} B. {choices[1]}"))
    path = folder / f"synthetic-{scenario}.txt"
    path.write_bytes(("\n".join(lines) + "\n").encode("utf-8"))

    catalog = ExamPackCatalog()
    source = catalog.extract(path, use="synthetic")
    anchors = {unit.source.line: unit.source for unit in source.units if unit.numbered}
    if tuple(anchors) != tuple(record[0] for record in records):
        raise RuntimeError("Synthetic source was not parsed with the expected question anchors")
    reviews = tuple(
        QuestionReview(key, anchors[line], focus_id, f"synthetic-review-{key}", prompt, choices)
        for line, key, focus_id, prompt, choices in records
    )
    rules = tuple(
        RuleDraft(item.question_id, item.source, item.review_ref, RuleRef(item.question_id, "1"), item.choices[1],
                  1, "single_choice_exact")
        for item in reviews
    )
    focuses = tuple(
        Focus(scope.id, scope.label, "human_review",
              tuple(item.source.unit_id for item in reviews if item.focus_id == scope.id))
        for scope in scopes
    )
    catalog.publish(ref, (source,), focuses=focuses, reviews=reviews, rule_drafts=rules)
    return catalog, ref
