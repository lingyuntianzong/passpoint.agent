from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, replace
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from astrometric.agent import run_skill
from astrometric.contracts import Focus, InputError, MaterialRequest
from astrometric.exam_pack import ExamPackCatalog, QuestionReview, RuleDraft, SemanticCandidate, SemanticEvidence
from astrometric.materials import analyze_material
from astrometric.phase2_contracts import ExamPack, LoadExamPack, PackRef, RuleRef
from examples.wp1.demo import FINGERPRINTS, NEXT, inspect_source, sample_catalog


def text_pdf(*pages: tuple[str, ...]) -> bytes:
    """Build plain synthetic PDF pages without an extra runtime dependency."""
    page_ids = tuple(4 + index * 2 for index in range(len(pages)))
    refs = " ".join(f"{number} 0 R" for number in page_ids)
    objects = [b"<< /Type /Catalog /Pages 2 0 R >>",
               f"<< /Type /Pages /Kids [{refs}] /Count {len(pages)} >>".encode(),
               b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    for number, lines in zip(page_ids, pages):
        objects.append((f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
                        f"/Resources << /Font << /F1 3 0 R >> >> /Contents {number + 1} 0 R >>").encode())
        # All texts are supplied by these tests and contain plain PDF-safe ASCII.
        body = b"BT /F1 12 Tf 14 TL 70 720 Td\n" + b"\n".join(f"({row}) Tj T*".encode() for row in lines) + b"\nET"
        objects.append(f"<< /Length {len(body)} >>\nstream\n".encode() + body + b"\nendstream")
    data = bytearray(b"%PDF-1.4\n")
    offsets = []
    for number, obj in enumerate(objects, 1):
        offsets.append(len(data))
        data.extend(f"{number} 0 obj\n".encode() + obj + b"\nendobj\n")
    start = len(data)
    data.extend(f"xref\n0 {len(offsets) + 1}\n0000000000 65535 f \n".encode())
    for offset in offsets:
        data.extend(f"{offset:010} 00000 n \n".encode())
    data.extend(f"trailer << /Size {len(offsets) + 1} /Root 1 0 R >>\nstartxref\n{start}\n%%EOF\n".encode())
    return bytes(data)


class ExamPackTest(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(TemporaryDirectory()))
        self.source_path = self.folder / "source.txt"
        self.source_path.write_bytes("# 自编地质学\n\n6. 哪个是火成岩？\nA. 花岗岩 B. 页岩\n".encode())
        self.catalog = ExamPackCatalog()
        self.source = self.catalog.extract(self.source_path, use="synthetic")
        self.location = next(unit.source for unit in self.source.units if unit.numbered)
        self.focus = Focus("rock", "岩石类型", "human_review", (self.location.unit_id,))
        self.review = QuestionReview("rock-1", self.location, self.focus.id, "synthetic-review-rock-1",
                                     "哪个是火成岩？", ("花岗岩", "页岩"))
        self.draft = RuleDraft(self.review.question_id, self.location, self.review.review_ref,
                              RuleRef("rock", "1"), "花岗岩", 2)
        self.ref = PackRef("synthetic-rock", "1")

    def publish(self, ref=None, **values):
        defaults = {"focuses": (self.focus,), "reviews": (self.review,), "rule_drafts": (self.draft,)}
        return self.catalog.publish(self.ref if ref is None else ref, (self.source,), **(defaults | values))

    def test_txt_locator_matches_raw_bytes_and_two_options_are_tentative(self):
        unit = next(unit for unit in self.source.units if unit.numbered)
        raw = self.source_path.read_bytes()
        self.assertEqual(unit.source.sha256, sha256(raw).hexdigest())
        self.assertEqual((unit.source.line, unit.source.page), (3, None))
        self.assertTrue(raw.decode().splitlines()[unit.source.line - 1].startswith("6. "))
        self.assertEqual((unit.kind, unit.prompt_candidate), ("choice", "哪个是火成岩?"))
        self.assertEqual(unit.choices_candidate, (("A", "花岗岩"), ("B", "页岩")))
        edition = self.catalog.publish(self.ref, (self.source,))
        self.assertEqual(edition.candidates[0].status, "unreviewed")
        self.assertEqual((edition.pack.questions, edition.pack.rules), ((), ()))

    def test_pdf_locations_preserve_actual_page_and_extracted_line(self):
        path = self.folder / "synthetic.pdf"
        raw = text_pdf(("Multiple choice:", "2. Which rock is igneous?", "A. Granite B. Slate"),
                       ("12. Explain the difference between these processes.",), ())
        path.write_bytes(raw)
        source = self.catalog.extract(path, use="synthetic")
        self.assertEqual(source.sha256, sha256(raw).hexdigest())
        questions = [item for item in source.units if item.numbered]
        self.assertEqual([(q.source.page, q.source.line) for q in questions], [(1, 2), (2, 1)])
        self.assertEqual(questions[0].choices_candidate, (("A", "Granite"), ("B", "Slate")))
        self.assertTrue(questions[1].text.startswith("12. Explain"))

    def test_no_text_damaged_pdf_and_bad_utf8_have_explicit_errors(self):
        for filename, raw, message in (
            ("empty.pdf", text_pdf(()), "未提取"),
            ("broken.pdf", b"no PDF", "无法解析 PDF"),
            ("encoded.txt", b"\xff\xfb", "UTF-8"),
            ("blank.txt", b"  \n", "资料为空"),
            ("unknown.png", b"42", "PDF 或 UTF-8 TXT"),
        ):
            path = self.folder / filename
            path.write_bytes(raw)
            with self.subTest(filename=filename), self.assertRaisesRegex(InputError, message):
                self.catalog.extract(path, use="synthetic")

    def test_real_load_port_and_learner_projection_are_distinct(self):
        catalog, ref = sample_catalog()
        load: LoadExamPack = catalog
        pack = run_skill("pack", load, ref, ExamPack)
        edition = catalog.edition(ref)
        self.assertEqual(pack.ref, ref)
        self.assertEqual(len(pack.questions), 6)
        self.assertEqual(len(pack.rules), 3)
        self.assertEqual({issue.reason for issue in edition.candidates},
                         {None, "missing_review", "missing_answer", "missing_rule", "unsupported_rule"})
        for question in pack.questions:
            focus, = [focus for focus in edition.focuses if focus.id == question.focus_id]
            self.assertIn(question.source.unit_id, focus.unit_ids)
            view = asdict(catalog.visible_question(ref, question.id))
            self.assertEqual(set(view), {"id", "prompt", "choices"})
            self.assertNotIn("原文答案批注", repr(view))
            if question.rule is not None:
                rule, = [item for item in pack.rules if item.ref == question.rule]
                self.assertIn(rule.answer, question.choices)
                self.assertIsNotNone(question.review_ref)
        with self.assertRaises(InputError):
            catalog.visible_question(ref, "missing-review")
        self.assertEqual(catalog.edition(ref).fingerprint, FINGERPRINTS[ref])
        self.assertEqual(catalog.edition(NEXT).fingerprint, FINGERPRINTS[NEXT])

    def test_local_grant_is_bound_to_bytes_and_rechecked_on_every_lookup(self):
        grants = set()
        catalog = ExamPackCatalog(lambda ref, digest: (ref, digest) in grants)
        digest = sha256(self.source_path.read_bytes()).hexdigest()
        with patch("astrometric.exam_pack._extract_material") as extract:
            for use, ref in (("authorized_local", "signed"), ("authorized_local", None),
                             ("synthetic", "signed"), ("public", None)):
                with self.subTest(use=use, ref=ref), self.assertRaisesRegex(InputError, "许可无效"):
                    catalog.extract(self.source_path, use=use, authorization_ref=ref)
            extract.assert_not_called()
        grants.add(("signed", digest))
        source = catalog.extract(self.source_path, use="authorized_local", authorization_ref="signed")
        edition = catalog.publish(self.ref, (source,))
        self.assertEqual(catalog(self.ref), edition.pack)
        self.source_path.write_bytes(self.source_path.read_bytes() + b"\n")
        with self.assertRaisesRegex(InputError, "许可无效"):
            catalog.extract(self.source_path, use="authorized_local", authorization_ref="signed")
        self.assertEqual(catalog(self.ref).authorization_ref, "signed")
        grants.clear()
        with self.assertRaisesRegex(InputError, "许可无效"):
            catalog(self.ref)
        with self.assertRaisesRegex(InputError, "许可无效"):
            catalog.publish(replace(self.ref, version="2"), (source,))

    def test_fixed_versions_are_append_only_and_rule_revisions_keep_old_results_replayable(self):
        old = self.publish()
        self.assertIs(old, self.publish())
        changed_rule = replace(self.draft, max_points=3)
        next_ref = replace(self.ref, version="2026-11-28-edition")
        with self.assertRaisesRegex(InputError, "题包版本已存在"):
            self.publish(rule_drafts=(changed_rule,))
        with self.assertRaisesRegex(InputError, "新规则版本"):
            self.publish(next_ref, rule_drafts=(changed_rule,))
        self.publish(next_ref, rule_drafts=(replace(changed_rule, ref=RuleRef("rock", "revised")),))
        self.assertEqual((self.catalog(self.ref).rules[0].max_points, self.catalog(next_ref).rules[0].max_points), (2, 3))
        for ref in (PackRef("synthetic-rock", ""), PackRef("synthetic-rock", "latest"), PackRef("other", "1")):
            with self.subTest(ref=ref), self.assertRaises(InputError):
                self.catalog(ref)

    def test_restart_bootstrap_rechecks_pinned_edition_and_rejects_foreign_extraction(self):
        old = self.publish()
        fresh = ExamPackCatalog()
        with self.assertRaisesRegex(InputError, "同一可信题包目录"):
            fresh.publish(self.ref, (self.source,))
        with self.assertRaisesRegex(InputError, "同一可信题包目录"):
            self.catalog.publish(self.ref, (replace(self.source, units=()),))
        new_path = self.folder / "renamed.txt"
        new_path.write_bytes(self.source_path.read_bytes())
        reextracted = fresh.extract(new_path, use="synthetic")
        self.assertTrue(old.fingerprint)
        with self.assertRaisesRegex(InputError, "固定版本摘要"):
            fresh.publish(self.ref, (reextracted,), focuses=(self.focus,), reviews=(self.review,),
                          rule_drafts=(replace(self.draft, max_points=500),), expected_fingerprint=old.fingerprint)
        with self.assertRaisesRegex(InputError, "题包版本不可用"):
            fresh(self.ref)
        fresh.publish(self.ref, (reextracted,), focuses=(self.focus,), reviews=(self.review,),
                      rule_drafts=(self.draft,), expected_fingerprint=old.fingerprint)
        self.assertEqual(fresh(self.ref), old.pack)

    def test_mismatched_source_hash_anchor_or_focus_rejects_review(self):
        for changes in ({"sha256": "0" * 64}, {"unit_id": "missing"}, {"line": 4}, {"page": 1}):
            review = replace(self.review, source=replace(self.location, **changes))
            with self.subTest(changes=changes), self.assertRaisesRegex(InputError, "来源.*不匹配"):
                self.publish(reviews=(review,), rule_drafts=())
        other = next(unit.source.unit_id for unit in self.source.units if not unit.numbered)
        with self.assertRaisesRegex(InputError, "学习范围不匹配"):
            self.publish(focuses=(replace(self.focus, unit_ids=(other,)),))

    def test_invalid_choices_duplicate_ids_and_unknown_focus_units_reject_publication(self):
        for choices in ((), ("duplicate", "duplicate"), (" ", "valid")):
            with self.subTest(choices=choices), self.assertRaisesRegex(InputError, "选项.*无效"):
                self.publish(reviews=(replace(self.review, choices=choices),))
        with self.assertRaisesRegex(InputError, "审核题目 ID"):
            self.publish(reviews=(self.review, self.review))
        for focuses in ((self.focus, self.focus), (replace(self.focus, unit_ids=("fake",)),)):
            with self.subTest(focuses=focuses), self.assertRaisesRegex(InputError, "资料单元引用无效"):
                self.publish(focuses=focuses)

    def test_independent_astronomy_source_replays_without_scoring(self):
        path = Path(__file__).parents[1] / "examples" / "wp1" / "astronomy.txt"
        result = inspect_source(path)
        self.assertEqual(result["sha256"], sha256(path.read_bytes()).hexdigest())
        self.assertEqual(result["candidate_questions"], [
            {"line": 3, "page": None, "type": "choice", "options": ["A", "B", "C"]},
            {"line": 7, "page": None, "type": "choice", "options": ["A", "B", "C"]},
            {"line": 12, "page": None, "type": "open", "options": []},
        ])
        self.assertEqual(result["candidate_statuses"], ["unreviewed"] * 3)
        self.assertEqual(result["published_questions"], 0)

    def test_invalid_rules_become_reviewed_candidates_and_wrong_rule_evidence_is_rejected(self):
        drafts = (
            (replace(self.draft, answer=None), "missing_answer"),
            (replace(self.draft, answer="未列选项"), "invalid_rule"),
            (replace(self.draft, max_points=True), "invalid_rule"),
            (replace(self.draft, ref=RuleRef("rock", "")), "invalid_rule"),
            (replace(self.draft, kind="rubric"), "unsupported_rule"),
        )
        for version, (draft, reason) in enumerate(drafts, 2):
            with self.subTest(draft=draft, reason=reason):
                edition = self.publish(replace(self.ref, version=str(version)), rule_drafts=(draft,))
                self.assertEqual((edition.candidates[0].status, edition.candidates[0].reason),
                                 ("reviewed_unscorable", reason))
                self.assertIsNone(edition.pack.questions[0].rule)
                self.assertEqual(edition.pack.rules, ())
        for draft in (replace(self.draft, review_ref="unrelated"),
                      replace(self.draft, source=replace(self.location, line=4)),
                      replace(self.draft, evidence=replace(self.location, line=4))):
            with self.subTest(draft=draft), self.assertRaisesRegex(InputError, "不匹配"):
                self.publish(rule_drafts=(draft,))
        with self.assertRaisesRegex(InputError, "唯一的已审核题目"):
            self.publish(reviews=())

    def test_multi_source_unit_ids_do_not_collide_and_rules_can_trace_secondary_source(self):
        answer_path = self.folder / "answer.txt"
        answer_path.write_bytes(b"# Synthetic source\n\n6. Recorded answer for the fictional quiz\n")
        answer = self.catalog.extract(answer_path, use="synthetic")
        anchor, = [unit.source for unit in answer.units if unit.numbered]
        self.assertNotEqual(anchor.unit_id, self.location.unit_id)
        self.assertEqual(anchor.line, 3)
        draft = replace(self.draft, evidence=anchor)
        edition = self.catalog.publish(self.ref, (self.source, answer), focuses=(self.focus,),
                                       reviews=(self.review,), rule_drafts=(draft,))
        self.assertEqual(edition.rule_drafts[0].evidence, anchor)
        self.assertEqual(edition.pack.questions[0].source, self.location)
        with self.assertRaisesRegex(InputError, "摘要重复"):
            self.catalog.publish(self.ref, (self.source, self.source))

    def test_model_stub_has_source_and_versions_and_never_publishes_question_review(self):
        candidate = SemanticCandidate("suggestion", "岩石分类", (self.location.unit_id,), "合成模型建议")
        evidence = SemanticEvidence(self.source.sha256, "local-test-model-1", "test-template-1", (candidate,))
        provider = Mock(return_value=evidence)
        arguments = {"model_version": evidence.model_version, "prompt_version": evidence.prompt_version}
        result = self.catalog.propose_semantics(self.source, provider, **arguments)
        request = provider.call_args.args[0]
        self.assertEqual((request.sha256, request.units), (self.source.sha256, self.source.units))
        self.assertEqual((request.model_version, request.prompt_version), (evidence.model_version, evidence.prompt_version))
        edition = self.catalog.publish(self.ref, (self.source,), semantics=(result,))
        self.assertEqual(edition.semantics, (evidence,))
        self.assertEqual(edition.candidates[0].status, "unreviewed")
        self.assertFalse(edition.pack.questions or edition.pack.rules)
        invalid = (replace(evidence, sha256="0" * 64), replace(evidence, model_version="other"),
                   replace(evidence, candidates=(replace(candidate, unit_ids=("other",)),)))
        for bad in invalid:
            provider.return_value = bad
            with self.subTest(bad=bad), self.assertRaises(InputError):
                self.catalog.propose_semantics(self.source, provider, **arguments)

    def test_exact_duplicate_source_cannot_be_released_as_two_independent_questions(self):
        self.source_path.write_bytes(b"Multiple choice:\n1. Largest planet? A. Mars B. Jupiter\n"
                                     b"4. Largest planet? A. Mars B. Jupiter\n")
        source = self.catalog.extract(self.source_path, use="synthetic")
        numbered = tuple(unit.source for unit in source.units if unit.numbered)
        scope = Focus("planets", "Planet sizes", "human_review", tuple(anchor.unit_id for anchor in numbered))
        first, second = (QuestionReview(str(i), anchor, scope.id, "synthetic-review", "Largest planet?", ("Mars", "Jupiter"))
                         for i, anchor in enumerate(numbered, 1))
        self.assertEqual(len(source.duplicate_groups), 1)
        with self.assertRaisesRegex(InputError, "重复题"):
            self.catalog.publish(self.ref, (source,), focuses=(scope,), reviews=(first, second))

    def test_competing_publications_never_replace_an_existing_edition(self):
        drafts = self.draft, replace(self.draft, ref=RuleRef("rock", "alternate"), max_points=3)

        def release(draft):
            try:
                return self.publish(rule_drafts=(draft,)).pack
            except InputError:
                return None

        with ThreadPoolExecutor(max_workers=2) as executor:
            results = [pack for pack in executor.map(release, drafts) if pack is not None]
        self.assertEqual(results, [self.catalog(self.ref)])

    def test_existing_material_review_keeps_automatic_snapshot_separate(self):
        material = analyze_material(MaterialRequest(self.source_path))
        unit, = [unit for unit in material.analysis["units"] if unit["number"] is not None]
        path = self.folder / "review.json"
        annotation = {"sha256": sha256(self.source_path.read_bytes()).hexdigest(), "basis": "合成审核",
                      "knowledge": [{"id": "chapter", "name": "岩石", "topics": [{"id": "rock", "name": "岩石类型"}]}],
                      "labels": {unit["label"]: ["rock"]}, "families": []}
        path.write_text(json.dumps(annotation), encoding="utf-8")
        reviewed = analyze_material(MaterialRequest(self.source_path, path))
        self.assertEqual(reviewed.analysis, material.analysis)
        self.assertEqual(reviewed.focuses[0].evidence, "human_review")
        annotation["sha256"] = "0" * 64
        path.write_text(json.dumps(annotation), encoding="utf-8")
        with self.assertRaisesRegex(InputError, "摘要不匹配"):
            analyze_material(MaterialRequest(self.source_path, path))
