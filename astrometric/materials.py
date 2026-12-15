from collections import defaultdict
from copy import deepcopy
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from .contracts import Focus, InputError, Material, MaterialRequest


def _read_material_bytes(path: Path) -> bytes:
    if path.suffix.lower() not in {".pdf", ".txt"}:
        raise InputError("考试资料须为 PDF 或 UTF-8 TXT")
    try:
        raw = path.read_bytes()
    except OSError:
        raise InputError("无法读取考试资料") from None
    if not raw.strip():
        raise InputError("考试资料为空")
    return raw


def _extract_material(path: Path, raw: bytes) -> dict:
    from pdfminer.pdfexceptions import PDFException
    from pdfplumber.utils.exceptions import PdfminerException
    from . import _material_parser as engine

    # Parse the same bytes used for source authorization and audit.
    with TemporaryDirectory(prefix="astrometric-") as folder:
        source = Path(folder) / path.name
        source.write_bytes(raw)
        try:
            analysis = engine.analyze(source, Path(folder) / "output", with_figures=False)
        except UnicodeError:
            raise InputError("TXT 资料须使用 UTF-8 编码") from None
        except (PDFException, PdfminerException):
            raise InputError("无法解析 PDF 资料，请检查文件格式与访问密码") from None
    if not any(unit["lines"] for unit in analysis["units"]):
        raise InputError("未提取到可用的资料内容，扫描件需先做 OCR 或人工转录")
    return analysis


def analyze_material(request: MaterialRequest) -> Material:
    raw = _read_material_bytes(request.path)
    try:
        raw_review = request.review.read_bytes() if request.review else None
    except OSError:
        raise InputError("无法读取审核文件") from None
    analysis = _extract_material(request.path, raw)

    from . import _material_parser as engine

    review = None
    if raw_review is not None:
        try:
            annotation = json.loads(raw_review.decode("utf-8-sig"))
            # Overlay the human data on a copy. The automatic snapshot stays intact.
            reviewed = deepcopy(analysis)
            engine.apply_review(reviewed, annotation)
            review = {
                **reviewed["review"],
                "units": [
                    {"id": unit["id"], "topic_ids": unit.get("reviewed_topic_ids", []),
                     "review_flags": unit["review_flags"]}
                    for unit in reviewed["units"]
                ],
                "figures": reviewed["figures"],
            }
        except (KeyError, ValueError, TypeError, AttributeError, IndexError):
            raise InputError("审核 JSON 格式无效、引用无效或与资料摘要不匹配") from None

    focuses = []
    if review:
        focuses = [
            Focus(f"review:{topic['id']}", topic["name"], "human_review", tuple(topic["unit_ids"]))
            for chapter in review["knowledge"] for topic in chapter["topics"] if topic["unit_ids"]
        ]
    if not focuses:
        duplicates = {unit_id for group in analysis["exact_duplicates"]
                      for unit_id in group["unit_ids"] if unit_id != group["representative_id"]}
        by_type = defaultdict(list)
        for unit in analysis["units"]:
            if unit["id"] not in duplicates:
                by_type[unit["type"]].append(unit["id"])
        focuses = [
            Focus(f"type:{kind}", engine.TYPES[kind], "structural_group", tuple(unit_ids))
            for kind, unit_ids in sorted(by_type.items())
        ]
    if len({focus.id for focus in focuses}) != len(focuses):
        raise InputError("学习范围的标识重复，请检查审核 JSON")
    return Material(raw, raw_review, analysis, review, tuple(focuses))
