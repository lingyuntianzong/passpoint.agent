"""Trusted local import, review and release of fixed exam pack editions."""

from collections import defaultdict
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from hashlib import sha256
import json
from pathlib import Path
from threading import RLock
from typing import Literal

from . import _material_parser as parser
from .contracts import Focus, InputError, Skill
from .materials import _extract_material, _read_material_bytes
from .phase2_contracts import ExamPack, PackRef, Question, RuleRef, ScoringRule, SourceRef, valid_points


PACK_EXTRACTOR_VERSION = "wp1-1"
PackUse = Literal["synthetic", "authorized_local"]
AuthorizeSource = Callable[[str, str], bool]


@dataclass(frozen=True)
class SourceUnit:
    source: SourceRef
    kind: str
    numbered: bool
    text: str = field(repr=False)
    prompt_candidate: str = field(repr=False)
    choices_candidate: tuple[tuple[str, str], ...] = field(repr=False)
    review_flags: tuple[str, ...]


@dataclass(frozen=True)
class SemanticCandidate:
    id: str
    label: str
    unit_ids: tuple[str, ...]
    basis: str


@dataclass(frozen=True)
class SourceExtraction:
    sha256: str
    format: Literal["txt", "pdf"]
    extractor_version: str
    use: PackUse
    authorization_ref: str | None
    units: tuple[SourceUnit, ...] = field(repr=False)
    heuristic_candidates: tuple[SemanticCandidate, ...] = field(repr=False)
    duplicate_groups: tuple[tuple[str, ...], ...] = field(repr=False)


@dataclass(frozen=True)
class SemanticRequest:
    sha256: str
    units: tuple[SourceUnit, ...] = field(repr=False)
    model_version: str
    prompt_version: str


@dataclass(frozen=True)
class SemanticEvidence:
    sha256: str
    model_version: str
    prompt_version: str
    candidates: tuple[SemanticCandidate, ...] = field(repr=False)


@dataclass(frozen=True)
class QuestionReview:
    question_id: str
    source: SourceRef
    focus_id: str
    review_ref: str
    prompt: str
    choices: tuple[str, ...]
    family_id: str | None = None
    purpose: Literal["practice", "diagnostic", "retest"] | None = None


@dataclass(frozen=True)
class RuleDraft:
    question_id: str
    source: SourceRef
    review_ref: str
    ref: RuleRef | None
    answer: str | None = field(repr=False)
    max_points: int | None
    kind: str = "single_choice_exact"
    evidence: SourceRef | None = None


@dataclass(frozen=True)
class CandidateStatus:
    source: SourceRef
    question_id: str | None
    status: Literal["unreviewed", "reviewed_unscorable", "scorable"]
    reason: str | None = None


@dataclass(frozen=True)
class PackEdition:
    pack: ExamPack = field(repr=False)
    focuses: tuple[Focus, ...]
    sources: tuple[SourceExtraction, ...] = field(repr=False)
    semantics: tuple[SemanticEvidence, ...] = field(repr=False)
    reviews: tuple[QuestionReview, ...] = field(repr=False)
    rule_drafts: tuple[RuleDraft, ...] = field(repr=False)
    candidates: tuple[CandidateStatus, ...]

    @property
    def fingerprint(self) -> str:
        data = asdict(self)
        for review in data["reviews"]:
            if review["family_id"] is None and review["purpose"] is None:
                del review["family_id"], review["purpose"]
        snapshot = json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        return sha256(snapshot.encode("utf-8")).hexdigest()

    @property
    def question_policy(self) -> dict[str, tuple[str, str]]:
        return {item.question_id: (item.family_id, item.purpose)
                for item in self.reviews if item.family_id is not None and item.purpose is not None}


@dataclass(frozen=True)
class VisibleQuestion:
    id: str
    prompt: str
    choices: tuple[str, ...]


def _identifier(value: object) -> bool:
    return isinstance(value, str) and bool(value) and value == value.strip()


def _valid_ref(ref: PackRef | RuleRef) -> bool:
    return isinstance(ref, (PackRef, RuleRef)) and _identifier(ref.id) and _identifier(ref.version)


def _validate_semantics(evidence: SemanticEvidence, source: SourceExtraction) -> None:
    if (not isinstance(evidence, SemanticEvidence) or evidence.sha256 != source.sha256
            or not _identifier(evidence.model_version) or not _identifier(evidence.prompt_version)
            or not isinstance(evidence.candidates, tuple)):
        raise InputError("语义候选缺少匹配的资料摘要、模型版本或提示词版本")
    available = {unit.source.unit_id for unit in source.units}
    seen = set()
    for candidate in evidence.candidates:
        if (not isinstance(candidate, SemanticCandidate) or not _identifier(candidate.id)
                or candidate.id in seen or not _identifier(candidate.label) or not _identifier(candidate.basis)
                or not isinstance(candidate.unit_ids, tuple) or not candidate.unit_ids
                or any(not _identifier(unit_id) for unit_id in candidate.unit_ids)
                or len(set(candidate.unit_ids)) != len(candidate.unit_ids)
                or not available.issuperset(candidate.unit_ids)):
            raise InputError("语义候选标识、依据或资料单元引用无效")
        seen.add(candidate.id)


def _prepare_focuses(units: tuple[SourceUnit, ...], supplied: tuple[Focus, ...]) -> dict[str, Focus]:
    if not supplied:
        by_kind = defaultdict(list)
        for unit in units:
            by_kind[unit.kind].append(unit.source.unit_id)
        supplied = tuple(Focus(f"type:{kind}", parser.TYPES[kind], "structural_group", tuple(unit_ids))
                         for kind, unit_ids in sorted(by_kind.items()))
    available = {unit.source.unit_id for unit in units}
    focuses = {}
    for focus in supplied:
        if (not isinstance(focus, Focus) or not _identifier(focus.id) or focus.id in focuses
                or not _identifier(focus.label) or focus.evidence not in ("human_review", "structural_group")
                or not isinstance(focus.unit_ids, tuple) or not focus.unit_ids
                or any(not _identifier(unit_id) for unit_id in focus.unit_ids)
                or len(set(focus.unit_ids)) != len(focus.unit_ids) or not available.issuperset(focus.unit_ids)):
            raise InputError("学习范围或资料单元引用无效")
        focuses[focus.id] = focus
    return focuses


def _review_questions(
    reviews: tuple[QuestionReview, ...], known: set[SourceRef], focuses: dict[str, Focus],
) -> dict[str, QuestionReview]:
    reviewed = {}
    locations = set()
    family_purposes = {}
    for review in reviews:
        if (not isinstance(review, QuestionReview) or not _identifier(review.question_id)
                or review.question_id in reviewed or not _identifier(review.review_ref)
                or not _identifier(review.prompt) or not isinstance(review.choices, tuple) or not review.choices
                or any(not _identifier(choice) for choice in review.choices)
                or len(set(review.choices)) != len(review.choices)):
            raise InputError("审核题目 ID、题干、选项或审核引用无效")
        if (not isinstance(review.source, SourceRef) or review.source not in known or review.source in locations
                or not _identifier(review.focus_id) or review.focus_id not in focuses
                or review.source.unit_id not in focuses[review.focus_id].unit_ids):
            raise InputError("审核题目来源与资料摘要、位置或学习范围不匹配")
        if review.family_id is not None or review.purpose is not None:
            if not _identifier(review.family_id) or review.purpose not in ("practice", "diagnostic", "retest"):
                raise InputError("题族审核须同时指定有效的题族和用途")
            if family_purposes.setdefault(review.family_id, review.purpose) != review.purpose:
                raise InputError("同一题族不能分配到不同用途")
        reviewed[review.question_id] = review
        locations.add(review.source)
    return reviewed


def _release_rules(
    drafts: tuple[RuleDraft, ...], reviewed: dict[str, QuestionReview], known: set[SourceRef],
) -> tuple[dict[str, RuleRef], tuple[ScoringRule, ...], dict[str, str]]:
    rules = {}
    bindings = {}
    reasons = dict.fromkeys(reviewed, "missing_rule")
    processed = set()
    for draft in drafts:
        if (not isinstance(draft, RuleDraft) or not _identifier(draft.question_id)
                or draft.question_id not in reviewed or draft.question_id in processed):
            raise InputError("评分草案须对应唯一的已审核题目")
        review = reviewed[draft.question_id]
        if (draft.source != review.source or draft.review_ref != review.review_ref
                or (draft.evidence is not None
                    and (not isinstance(draft.evidence, SourceRef) or draft.evidence not in known))):
            raise InputError("评分草案与已审核的题源、评分依据或审核记录不匹配")
        if ((draft.answer is not None and not isinstance(draft.answer, str))
                or (draft.max_points is not None and not isinstance(draft.max_points, int))
                or not isinstance(draft.kind, str)
                or (draft.ref is not None and (not isinstance(draft.ref, RuleRef)
                    or not isinstance(draft.ref.id, str) or not isinstance(draft.ref.version, str)))):
            raise InputError("评分草案的答案、分值、类型或版本格式无效")
        processed.add(draft.question_id)
        if not draft.answer:
            reasons[draft.question_id] = "missing_answer"
        elif draft.kind != "single_choice_exact":
            reasons[draft.question_id] = "unsupported_rule"
        elif (not isinstance(draft.ref, RuleRef) or not _valid_ref(draft.ref)
              or draft.answer not in review.choices or not valid_points(0, draft.max_points)):
            reasons[draft.question_id] = "invalid_rule"
        else:
            rule = ScoringRule(draft.ref, draft.answer, draft.max_points)
            if rule.ref in rules and rules[rule.ref] != rule:
                raise InputError("同一评分规则版本内容冲突")
            rules[rule.ref] = rule
            bindings[draft.question_id] = rule.ref
            del reasons[draft.question_id]
    return bindings, tuple(rules.values()), reasons


class ExamPackCatalog:
    """The trusted host owns approvals and bootstraps known releases, including old editions."""

    def __init__(self, authorize: AuthorizeSource | None = None) -> None:
        self._authorize = authorize
        self._sources: dict[tuple[PackUse, str | None, str, str], SourceExtraction] = {}
        self._editions: dict[PackRef, PackEdition] = {}
        self._rules: dict[tuple[str, RuleRef], ScoringRule] = {}
        self._lock = RLock()

    def _check_use(self, use: PackUse, authorization_ref: str | None, digest: str) -> None:
        if use == "synthetic" and authorization_ref is None:
            return
        if (use == "authorized_local" and _identifier(authorization_ref) and self._authorize is not None
                and self._authorize(authorization_ref, digest) is True):
            return
        raise InputError("资料用途或许可无效")

    def extract(self, path: Path, *, use: PackUse, authorization_ref: str | None = None) -> SourceExtraction:
        raw = _read_material_bytes(path)
        digest = sha256(raw).hexdigest()
        self._check_use(use, authorization_ref, digest)
        format_name = path.suffix.lower()[1:]
        key = (use, authorization_ref, digest, format_name)
        with self._lock:
            previous = self._sources.get(key)
        if previous is not None:
            return previous
        analysis = _extract_material(path, raw)

        unit_ids = {unit["id"]: f"{digest}:{unit['id']}" for unit in analysis["units"] if unit["lines"]}
        units = []
        for unit in analysis["units"]:
            if not unit["lines"]:
                continue
            first = unit["lines"][0]
            source = SourceRef(digest, unit_ids[unit["id"]], first["line"],
                               first["page"] if format_name == "pdf" else None)
            numbered = unit["number"] is not None
            prompt, choices = parser.choice_preview(unit) if numbered else (unit["raw_text"], ())
            kind = "choice" if choices and unit["type"] == "unknown" else unit["type"]
            units.append(SourceUnit(source, kind, numbered, unit["raw_text"], prompt, choices,
                                    tuple(unit["review_flags"])))
        heuristic = tuple(SemanticCandidate(item["id"], item["name"],
                                            tuple(unit_ids[key] for key in item["unit_ids"]), item["basis"])
                          for item in analysis["auto_topics"])
        duplicates = tuple(tuple(unit_ids[key] for key in item["unit_ids"]) for item in analysis["exact_duplicates"])
        extraction = SourceExtraction(digest, format_name, PACK_EXTRACTOR_VERSION, use, authorization_ref,
                                      tuple(units), heuristic, duplicates)
        with self._lock:
            return self._sources.setdefault(key, extraction)

    def _check_source(self, source: SourceExtraction) -> None:
        if (not isinstance(source, SourceExtraction) or not _identifier(source.sha256)
                or source.format not in ("pdf", "txt") or source.use not in ("synthetic", "authorized_local")
                or (source.authorization_ref is not None and not _identifier(source.authorization_ref))):
            raise InputError("资料必须先由同一可信题包目录提取")
        key = (source.use, source.authorization_ref, source.sha256, source.format)
        with self._lock:
            if self._sources.get(key) is not source:
                raise InputError("资料必须先由同一可信题包目录提取")
        self._check_use(source.use, source.authorization_ref, source.sha256)

    def propose_semantics(
        self, source: SourceExtraction, provider: Skill[SemanticRequest, SemanticEvidence], /, *,
        model_version: str, prompt_version: str,
    ) -> SemanticEvidence:
        self._check_source(source)
        if not _identifier(model_version) or not _identifier(prompt_version):
            raise InputError("语义候选请求缺少模型或提示词版本")
        result = provider(SemanticRequest(source.sha256, source.units, model_version, prompt_version))
        _validate_semantics(result, source)
        if (result.model_version, result.prompt_version) != (model_version, prompt_version):
            raise InputError("语义候选提供方返回的版本不匹配")
        return result

    def publish(
        self, ref: PackRef, sources: tuple[SourceExtraction, ...], /, *, focuses: tuple[Focus, ...] = (),
        reviews: tuple[QuestionReview, ...] = (), rule_drafts: tuple[RuleDraft, ...] = (),
        semantics: tuple[SemanticEvidence, ...] = (), expected_fingerprint: str | None = None,
    ) -> PackEdition:
        sources = tuple(sources)
        if not isinstance(ref, PackRef) or not _valid_ref(ref) or not sources:
            raise InputError("题包须包含有效的固定版本和资料")
        reviews, rule_drafts, semantics = tuple(reviews), tuple(rule_drafts), tuple(semantics)
        for source in sources:
            self._check_source(source)
        by_digest = {source.sha256: source for source in sources}
        if len(by_digest) != len(sources):
            raise InputError("题包内资料摘要重复")
        use, authorization_ref = sources[0].use, sources[0].authorization_ref
        if any((item.use, item.authorization_ref) != (use, authorization_ref) for item in sources):
            raise InputError("同一题包版本的资料须具有相同用途与许可引用")
        for evidence in semantics:
            if not isinstance(evidence, SemanticEvidence) or evidence.sha256 not in by_digest:
                raise InputError("语义候选来源不属于题包")
            _validate_semantics(evidence, by_digest[evidence.sha256])

        units = tuple(unit for source in sources for unit in source.units)
        known = {unit.source for unit in units}
        scopes = _prepare_focuses(units, focuses)
        reviewed = _review_questions(reviews, known, scopes)
        reviewed_units = {review.source.unit_id for review in reviews}
        if any(len(reviewed_units.intersection(group)) > 1 for source in sources for group in source.duplicate_groups):
            raise InputError("同一原文重复题不得作为多个已审核题发布")
        bindings, rules, reasons = _release_rules(rule_drafts, reviewed, known)
        if any(item.family_id is not None for item in reviews) and any(
            reviewed[question_id].family_id is None for question_id in bindings
        ):
            raise InputError("启用题族审核的题包须标记所有可评题目的题族和用途")
        by_location = {review.source: review.question_id for review in reviews}
        questions = tuple(Question(item.question_id, item.focus_id, item.prompt, item.choices, item.source,
                                   item.review_ref, bindings.get(item.question_id)) for item in reviews)
        candidates = []
        for unit in units:
            question_id = by_location.get(unit.source)
            if question_id in bindings:
                candidates.append(CandidateStatus(unit.source, question_id, "scorable"))
            elif question_id is not None:
                candidates.append(CandidateStatus(unit.source, question_id, "reviewed_unscorable", reasons[question_id]))
            elif unit.numbered:
                candidates.append(CandidateStatus(unit.source, None, "unreviewed", "missing_review"))
        pack = ExamPack(ref, use, questions, rules, authorization_ref)
        edition = PackEdition(pack, tuple(scopes.values()), sources, semantics, reviews, rule_drafts, tuple(candidates))
        if expected_fingerprint is not None and edition.fingerprint != expected_fingerprint:
            raise InputError("题包内容与固定版本摘要不匹配")

        with self._lock:
            previous = self._editions.get(ref)
            if previous is not None:
                if edition != previous:
                    raise InputError("题包版本已存在，内容变更须发布新版本")
                return previous
            for rule in rules:
                prior_rule = self._rules.get((ref.id, rule.ref))
                if prior_rule is not None and prior_rule != rule:
                    raise InputError("答题规则内容变更须发布新规则版本")
            self._rules.update({(ref.id, rule.ref): rule for rule in rules})
            self._editions[ref] = edition
        return edition

    def edition(self, ref: PackRef, /) -> PackEdition:
        if not isinstance(ref, PackRef) or not _valid_ref(ref):
            raise InputError("题包须指定有效的固定版本")
        with self._lock:
            edition = self._editions.get(ref)
        if edition is None:
            raise InputError("题包版本不可用")
        for source in edition.sources:
            self._check_use(source.use, source.authorization_ref, source.sha256)
        return edition

    def __call__(self, ref: PackRef, /) -> ExamPack:
        return self.edition(ref).pack

    def visible_question(self, ref: PackRef, question_id: str, /) -> VisibleQuestion:
        question = next((item for item in self(ref).questions if item.id == question_id), None)
        if question is None:
            raise InputError("题目不可用")
        return VisibleQuestion(question.id, question.prompt, question.choices)
