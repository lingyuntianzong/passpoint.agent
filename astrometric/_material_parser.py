"""本地通用考试资料分析实验。接收 PDF 或 UTF-8 文本，可选外置审核数据。"""
import argparse
from collections import Counter, defaultdict
from difflib import SequenceMatcher
from hashlib import sha256
from html import escape
import json
from pathlib import Path
import re
import unicodedata

import pdfplumber
import pypdfium2


TYPES = {
    "choice": "选择题", "judge": "判断题", "fill": "填空题",
    "open": "综合/开放题", "unknown": "题型待定", "passage": "资料段落",
}
HEADINGS = {
    "choice": r"单项选择题|不定项选择题|多项选择题|选择题|multiple[ -]choice",
    "judge": r"判断题|正误题|true\s*[/ -]\s*false",
    "fill": r"填空题|fill[ -]in(?: the blanks)?",
    "open": r"综合题|综合大题|计算题|简答题|证明题|问答题|free[ -]response(?:\s+questions?)?",
}
HEADING = re.compile(
    r"^(?:(?:[一二三四五六七八九十]+|\d+)\s*[.、．]\s*)?("
    + "|".join(HEADINGS.values()) + r")(?:\s*[:：]|\s*$)", re.I
)
NUMBER = re.compile(r"^([（(]\s*[)）]\s*)?(?:第\s*)?(\d{1,3})(?:\s*题\s*[:：、.]?|\s*[.．、])\s*(?=\D|$)")
OPTIONS = re.compile(r"(?<![A-Za-z])([A-H])\s*[.．、。)]\s*(?=\S)")
SPACED_OPTIONS = re.compile(r"(?<![A-Za-z])([A-D])\s+(?=[\u4e00-\u9fff])")
OPEN_PROMPT = re.compile(r"试[在分用求画计判确设]|设[计一]|说明|请|(?<!要)求(?=\S)|试证|证明|计算|画出|作图|explain|calculate|determine|solve|justify|show that", re.I)
CONTENT_HEADING = re.compile(r"^(?:#+\s+\S|(?:考试说明|复习重点|复习要点|阅读材料|附录|key points|instructions|passage)(?:[:：]|$))", re.I)
FIGURE = re.compile(r"如图|所示|[上下]图|图[示中上]|图\s*[\d（(]|fig(?:ure)?[ .]", re.I)
FORMULA = re.compile(r"(?:[A-Za-z\u0370-\u03ff]\s*[\u2200-\u22ff=<>±+′])|[=＝≤≥≠±°]|[\ue000-\uf8ff]|(?i:\d\s*(?:mm|r/min|N·m))")
METHOD = re.compile(r"[\u4e00-\u9fff]{2,12}(?:法|定理|公式)|\b[A-Za-z]+(?: [A-Za-z]+)? (?:method|test|rule|theorem)\b", re.I)
STOP = re.compile(r"[的了与和及或且之其上中为在若当由对时者把将使又用按则是有下为所如]|[\W\d_]+")
EN_STOP = set("the a an how is are this in to given that for and or of with at be will by from on which what it as questions question explain compare comparing number describe determine investigate investigating interested summarized according believes different".split())


def bbox(parts):
    return [round(f(p[i] for p in parts), 2) for i, f in enumerate((min, min, max, max))]


def box(item):
    return [round(item[k], 2) for k in ("x0", "top", "x1", "bottom")]


def normal(text):
    return unicodedata.normalize("NFKC", text)


def read_source(source):
    if source.suffix.lower() == ".txt":
        return [{
            "page": 1, "width": 1000, "height": len(text) * 18 + 18,
            "lines": [{"text": line.strip(), "bbox": [0, i * 18, 1, i * 18 + 13],
                       "page": 1, "line": i + 1} for i, line in enumerate(text) if line.strip()],
            "images": [], "curves": [], "lines_geom": [], "unit": "文本行位置",
        } for text in [source.read_text(encoding="utf-8-sig").splitlines()]]
    if source.suffix.lower() != ".pdf":
        raise ValueError("输入支持 PDF 或 UTF-8 文本")
    with pdfplumber.open(source) as document:
        return [{
            "page": page.page_number, "width": page.width, "height": page.height,
            "lines": [{"text": row["text"], "bbox": box(row), "page": page.page_number, "line": i}
                      for i, row in enumerate(page.extract_text_lines(
                          x_tolerance=2, y_tolerance=3, return_chars=False), 1)],
            "images": [box(obj) for obj in sorted(page.images, key=lambda x: (x["top"], x["x0"]))],
            "curves": [box(obj) for obj in page.curves],
            "lines_geom": [box(obj) for obj in page.lines],
            "unit": "pt，从左上起",
        } for page in document.pages]


def marginal_lines(pages):
    """Find repeated running matter, preserving the exact source separately."""
    def signature(row):
        return re.sub(r"\s+\d+$", "", normal(row["text"]).strip()).casefold()

    indexes = defaultdict(list)
    for page in pages:
        if page["unit"] != "pt，从左上起":
            continue
        for row in page["lines"]:
            pos = row["bbox"][1] / page["height"]
            text = signature(row)
            if (pos < 0.085 or pos > 0.91) and len(text) >= 10 and not NUMBER.match(text):
                indexes[text].append(row)
    return [row for items in indexes.values() if len({l["page"] for l in items}) >= 3 for row in items]


def split_units(pages, marginal):
    units = []
    active = None
    heading = None

    def start(line, number=None, explicit=None, mark=None):
        item = {
            "id": f"p{line['page']:02}-l{line['line']:03}", "number": number,
            "explicit": explicit, "mark": mark, "heading": heading,
            "lines": [line],
        }
        units.append(item)
        return item

    for page in pages:
        if not page["lines"]:
            units.append({"id": f"p{page['page']:02}-empty", "number": None, "explicit": None,
                          "mark": None, "heading": heading, "lines": [],
                          "empty_page": page["page"]})
        for line in page["lines"]:
            if (line["page"], line["line"]) in marginal:
                continue
            text = normal(line["text"])
            title = HEADING.match(text)
            match = NUMBER.match(text) if line["bbox"][0] <= page["width"] * 0.22 else None
            if title:
                heading = text
                kind = next(k for k, v in HEADINGS.items() if re.fullmatch(v, title[1], re.I))
                active = start(line, explicit=kind, mark="heading")
            elif CONTENT_HEADING.match(text):
                heading = text
                active = start(line, mark="section")
            elif match:
                explicit = active["explicit"] if active and heading else None
                active = start(line, int(match[2]), explicit, "judge" if match[1] else None)
            elif (active and active["number"] is None and page["unit"] == "文本行位置"
                  and active["lines"][-1]["line"] + 1 < line["line"]):
                active = start(line)
            elif active:
                active["lines"].append(line)
            else:
                active = start(line)
    return units


def page_bands(units, pages):
    bands = defaultdict(list)
    for unit in units:
        first = {}
        for line in unit["lines"]:
            first.setdefault(line["page"], line["bbox"][1])
        for page, top in first.items():
            bands[page].append((top, unit))
    for page in pages:
        rows = bands[page["page"]]
        for i, (top, unit) in enumerate(rows):
            end = rows[i + 1][0] if i + 1 < len(rows) else page["height"]
            # A continuing question owns the leading upper-margin region before any new anchor.
            unit.setdefault("regions", []).append({"page": page["page"],
                "bbox": [0, 0 if i == 0 and unit["lines"][0]["page"] < page["page"] else top,
                         round(page["width"], 2), end]})
    return bands


def overlaps_y(a, b):
    return max(a[1], b[1]) < min(a[3], b[3])


def collect_figures(pages, bands):
    figures = []
    previous = None
    for page in pages:
        number = page["page"]
        rows = bands[number]
        by_band = [(unit, next(r["bbox"] for r in unit["regions"] if r["page"] == number))
                   for _, unit in rows]
        for i, image in enumerate(page["images"], 1):
            candidates = [u["id"] for u, zone in by_band if overlaps_y(image, zone)]
            basis = "图框与题目页面区域相交"
            if (not candidates and previous and previous["number"] is not None and
                    (not by_band or image[3] <= by_band[0][1][1])):
                previous_text = "\n".join(row["text"] for row in previous["lines"])
                if FIGURE.search(previous_text):
                    candidates = [previous["id"]]
                    basis = "页首无前导文字的图，候选为上一页末尾有图引用的题"
            figures.append({"id": f"p{number:02}-img{i:02}", "page": number, "bbox": image,
                            "kind": "嵌入位图", "candidate_units": candidates, "path": None,
                            "basis": basis})
        for unit, zone in by_band:
            shapes = [curve for curve in page["curves"] if overlaps_y(curve, zone)]
            if len(shapes) < 5:
                continue
            bounds = bbox(shapes)
            if bounds[2] - bounds[0] < 20 or bounds[3] - bounds[1] < 12:
                continue
            # Include neighboring strokes crossing the vector region, plus padding for labels.
            vector_band = [zone[0], max(zone[1], bounds[1] - 10),
                           zone[2], min(zone[3], bounds[3] + 15)]
            near = [l for l in page["lines_geom"] if overlaps_y(l, vector_band)]
            bounds = bbox(shapes + near)
            prose_bottom = max((l["bbox"][3] for l in unit["lines"] if l["page"] == number
                                and l["bbox"][0] <= page["width"] * 0.22
                                and len(l["text"]) >= 20 and l["bbox"][3] <= bounds[1]),
                               default=zone[1])
            cropped = [max(0, bounds[0] - 16), max(prose_bottom, bounds[1] - 12),
                       min(page["width"], bounds[2] + 16), min(zone[3], bounds[3] + 20)]
            figures.append({"id": f"{unit['id']}-p{number:02}-vec", "page": number,
                            "bbox": [round(v, 2) for v in cropped], "kind": "矢量笔画区域",
                            "candidate_units": [unit["id"]], "path": None})
        previous = rows[-1][1] if rows else previous
    return figures


def type_units(units, pages, figures):
    tallies = Counter()
    for u in units:
        u["raw_text"] = "\n".join(l["text"] for l in u["lines"])
        u["text_pages"] = sorted({l["page"] for l in u["lines"]}) or [u["empty_page"]]
        u["figure_ids"] = [f["id"] for f in figures if u["id"] in f["candidate_units"]]
        u["pages"] = sorted(set(u["text_pages"]) | {f["page"] for f in figures if f["id"] in u["figure_ids"]})
        u["review_flags"] = []
        u["formula_evidence"] = [l for l in u["lines"] if FORMULA.search(l["text"])]
        text = normal(u["raw_text"])
        symbols = OPTIONS.findall(text)
        # Numeric recognition, type recognition and image recognition are separate checks.
        blanks = any(
            b[2] - b[0] >= 14 and b[3] - b[1] < 0.5
            for r in u.get("regions", []) for b in pages[r["page"] - 1]["lines_geom"]
            if r["bbox"][1] <= b[1] < r["bbox"][3]
        )
        if u["number"] is None:
            kind = "passage"
            if u["heading"] and re.search(r"重点|要点|key points", u["heading"], re.I):
                u["content_kind"] = "重点资料"
            else:
                u["content_kind"] = "资料段落"
            u["label"] = u["id"] if u["lines"] else u["id"] + "-review"
        else:
            if u["mark"] == "judge":
                kind = "judge"
            elif u["explicit"]:
                kind = u["explicit"]
            elif len(set(symbols)) >= 3 or SPACED_OPTIONS.findall(text) == list("ABCD") or (
                u["figure_ids"] and re.search(r"[（(]\s*[）)]", text)
                and re.search(r"[A-D]\s*[.) ]", text)
            ):
                kind = "choice"
            elif OPEN_PROMPT.search(text):
                kind = "open"
            elif blanks or re.search(r"_{2,}|＿{2,}", text):
                kind = "fill"
            else:
                kind = "unknown"
                u["review_flags"].append("题型缺少明确标题、选项或书写证据")
            tallies[kind, u["number"]] += 1
            repeat = tallies[kind, u["number"]]
            u["label"] = f"{kind}-{u['number']:02}" + (f"~{repeat}" if repeat > 1 else "")
            if repeat > 1:
                u["review_flags"].append("同题型印刷编号重复，保留独立记录")
        u["type"] = kind
        u["method_candidates"] = sorted(set(METHOD.findall(text)))
        if not u["lines"]:
            u["review_flags"].append("页面无可提文字，需 OCR 或人工复核")
        if u["formula_evidence"]:
            u["review_flags"].append("含公式候选，二维版式、上下标及符号需对照原页")
        if kind == "choice" and options_from(text) is None:
            u["review_flags"].append("选项分隔不唯一或为图形选项，保留原文与图形")
        u["options_candidate"] = options_from(text) if kind == "choice" else None
        if len(u["figure_ids"]) > 1 or (FIGURE.search(text) and not u["figure_ids"]):
            u["review_flags"].append("题面图示引用与位置候选需复核")


def _option_parts(text):
    found = list(OPTIONS.finditer(text))
    if not found:
        return text.strip(), ()
    parts = []
    for i, match in enumerate(found):
        end = found[i + 1].start() if i + 1 < len(found) else len(text)
        parts.append((match[1], text[match.end():end].strip()))
    return text[:found[0].start()].strip(), tuple(parts)


def options_from(text):
    _, parts = _option_parts(text)
    if tuple(label for label, _ in parts) != tuple("ABCD"):
        return None
    return dict(parts)


def choice_preview(unit):
    """Return a tentative question and contiguous A–H choices for human review."""
    prompt, parts = _option_parts(body(unit))
    if (not prompt or len(parts) < 2 or tuple(label for label, _ in parts) != tuple("ABCDEFGH"[:len(parts)])
            or any(not value for _, value in parts)):
        return body(unit).strip(), ()
    return prompt, parts


def body(unit):
    raw = normal(unit["raw_text"])
    match = NUMBER.match(raw)
    return raw[match.end():] if match else raw


def normalized_body(unit):
    return re.sub(r"\s+", "", body(unit)).casefold()


def weighted_terms(units):
    phrase_to_units = defaultdict(set)
    for unit in units:
        chunk = body(unit).split("\nA.", 1)[0]
        words = set(re.findall(r"[A-Za-z]{4,}", chunk.lower())) - EN_STOP
        for phrase in STOP.split(chunk):
            if re.fullmatch(r"[\u4e00-\u9fff]+", phrase):
                words.update(phrase[i:i+n] for n in (2, 3, 4, 5)
                             for i in range(max(0, len(phrase) - n + 1)))
        for word in words:
            phrase_to_units[word].add(unit["id"])
    ordered = sorted(
        ((w, ids) for w, ids in phrase_to_units.items() if 2 <= len(ids) <= max(2, len(units) * 0.65)),
        key=lambda p: (-len(p[1]) * min(len(p[0]), 5), -len(p[0]), p[0])
    )
    topics = []
    for term, matches in ordered:
        if any(term in t["name"] and matches == set(t["unit_ids"]) for t in topics):
            continue
        parent = next((t["id"] for t in topics if matches < set(t["unit_ids"]) and
                       len(matches) / len(t["unit_ids"]) >= 0.4 and
                       (term in t["name"] or t["name"] in term)), None)
        topics.append({"id": f"term-{len(topics)+1:02}", "name": term,
                       "parent": parent, "unit_ids": sorted(matches), "status": "候选",
                       "basis": "本资料复现词片及题目集合包含关系"})
        if len(topics) >= min(32, len(units) * 2):
            break
    return topics


def duplicates(units):
    text_groups = defaultdict(list)
    for u in units:
        text_groups[(u["type"], normalized_body(u))].append(u)
    groups = []
    candidates = []
    for (_, text), items in text_groups.items():
        if len(text) < 6 or len(items) < 2:
            continue
        members = [u["id"] for u in items]
        if any(u["figure_ids"] or u["formula_evidence"] for u in items):
            candidates.append({"unit_ids": members, "score": 1.0, "status": "同文本，公式或图像待核"})
        else:
            groups.append({"representative_id": members[0], "unit_ids": members})
    for i, u in enumerate(units):
        x = normalized_body(u)
        for v in units[i+1:]:
            if u["type"] != v["type"]:
                continue
            y = normalized_body(v)
            if x == y or min(len(x), len(y)) < 12 or min(len(x), len(y)) / max(len(x), len(y)) < 0.55:
                continue
            score = SequenceMatcher(None, x, y, autojunk=False).ratio()
            shared = set(u["auto_topic_ids"]) & set(v["auto_topic_ids"])
            union = set(u["auto_topic_ids"]) | set(v["auto_topic_ids"])
            if score >= 0.53 or (len(shared) >= 3 and len(shared) / len(union) >= 0.23):
                candidates.append({"unit_ids": [u["id"], v["id"]], "score": round(score, 4),
                                   "shared_topic_ids": sorted(shared),
                                   "status": "待人工复核题义与解法"})
    return groups, sorted(candidates, key=lambda a: (-a["score"], a["unit_ids"]))


def render_figures(pdf_path, out, figures):
    if not figures:
        return
    image_dir = out / "figures"
    image_dir.mkdir(exist_ok=True)
    document = pypdfium2.PdfDocument(pdf_path)
    try:
        for f in figures:
            page = document[f["page"]-1]
            width, height = page.get_size()
            x0, top, x1, bottom = f["bbox"]
            bitmap = page.render(scale=2.0, crop=(x0, height - bottom, width - x1, top))
            name = f"{f['id']}.png"
            bitmap.to_pil().save(image_dir / name)
            bitmap.close()
            page.close()
            f["path"] = "figures/" + name
    finally:
        document.close()


def apply_review(document, review):
    if review["sha256"] != document["source"]["sha256"]:
        raise ValueError("审核记录与资料摘要不匹配，禁止迁移旧记录")
    units = {u["label"]: u for u in document["units"]}
    figures = {f["id"]: f for f in document["figures"]}
    chapters = {c["id"]: c for c in review["knowledge"]}
    topics = {t["id"]: t for c in chapters.values() for t in c["topics"]}
    for topic in topics.values():
        topic["unit_ids"] = []
    for label, tags in review["labels"].items():
        unit = units[label]
        unit["reviewed_topic_ids"] = tags
        for tag in tags:
            topics[tag]["unit_ids"].append(unit["id"])
    for label, note in review.get("notes", {}).items():
        units[label]["review_flags"].append(note)
    for figure_id, resolution in review.get("figures", {}).items():
        figure = figures[figure_id]
        figure["review_note"] = resolution["note"]
        figure["reviewed_units"] = [units[label]["id"] for label in resolution["labels"]]
        figure["review_status"] = resolution["status"]
    for family in review["families"]:
        family["unit_ids"] = [units[label]["id"] for label in family.pop("labels")]
    for candidate in document["similarity_candidates"]:
        members = set(candidate["unit_ids"])
        candidate["reviewed_family_ids"] = [f["id"] for f in review["families"]
                                             if members <= set(f["unit_ids"])]
        if candidate["reviewed_family_ids"]:
            candidate["status"] = "与已审核方法题族一致，保持题目独立"
    document["review"] = {"basis": review["basis"], "knowledge": review["knowledge"],
                          "families": review["families"]}


def summarize(d):
    questions = [u for u in d["units"] if u["number"] is not None]
    primary = Counter()
    tasks_by_topic = {}
    if "review" in d:
        for chapter in d["review"]["knowledge"]:
            for concept in chapter["topics"]:
                tasks_by_topic[concept["id"]] = (chapter["name"], concept["name"])
        primary = Counter(tasks_by_topic[u["reviewed_topic_ids"][0]][0] for u in questions
                          if u.get("reviewed_topic_ids"))
    return {"questions_raw": len(questions),
            "questions_unique": len(questions) - sum(len(g["unit_ids"])-1 for g in d["exact_duplicates"]),
            "types": dict(Counter(u["type"] for u in questions)),
            "unassessed_type_count": sum(u["type"] == "unknown" for u in questions),
            "passages": len(d["units"]) - len(questions),
            "questions_flagged": sum(bool(u["review_flags"]) for u in questions),
            "linked_figures": sum(bool(u["figure_ids"]) for u in questions),
            "figure_candidates": len(d["figures"]),
            "formula_questions": sum(bool(u["formula_evidence"]) for u in questions),
            "concept_candidates": len(d["auto_topics"]),
            "reviewed_knowledge_count": len(tasks_by_topic) if "review" in d else None,
            "reviewed_multi_label_questions": sum(len(u.get("reviewed_topic_ids", [])) > 1 for u in questions),
            "reviewed_families": len(d["review"]["families"]) if "review" in d else None,
            "similarity_candidates": len(d["similarity_candidates"]),
            "reviewed_primary_chapters": dict(primary)}


def html_report(d):
    stats = d["stats"]
    quote = escape
    def bars(entries):
        maximum = max((number for _, number in entries), default=1)
        return "".join(f'<div class="bar"><span>{quote(label)}</span>'
                       f'<meter max="{maximum}" value="{number}"></meter><b>{number}</b></div>'
                       for label, number in entries)

    labels = {u["id"]: u["label"] for u in d["units"]}
    family_html = ""
    for family in d.get("review", {}).get("families", []):
        family_html += f"<li>{quote(family['name'])} · {quote('、'.join(labels[i] for i in family['unit_ids']))}</li>"
    rows = []
    for u in d["units"]:
        issues = "；".join(u["review_flags"]) or "—"
        refs = "、".join(u["figure_ids"]) or "—"
        rows.append(f'<tr><td>{quote(u["label"])}</td><td>{quote(TYPES[u["type"]])}</td>'
                    f'<td>{", ".join(map(str,u["pages"]))}</td><td>{quote(refs)}</td><td>{quote(issues)}</td></tr>')
    figures = "".join(f'<a href="{quote(f["path"])}">{quote(f["id"])}</a> '
                      for f in d["figures"] if f["path"])
    concept_entries = [(t["name"], len(t["unit_ids"])) for t in d["auto_topics"][:14]]
    return f'''<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>考试资料分析</title><style>
body{{font:16px/1.55 "Microsoft YaHei",sans-serif;color:#203447;background:#f4f7fa;margin:0}}main{{max-width:1050px;margin:auto;padding:30px}}
h1,h2{{line-height:1.2}}section{{background:#fff;border:1px solid #d9e3ed;border-radius:9px;padding:20px;margin:14px 0}}
.stats{{display:flex;flex-wrap:wrap;gap:8px 24px}}.stats strong{{font-size:25px;color:#117582;display:block}}
.bar{{display:grid;grid-template-columns:minmax(7rem,1fr) 2fr 2rem;align-items:center;gap:12px;margin:5px 0}}meter{{width:100%;height:18px;accent-color:#117582}}
table{{border-collapse:collapse;width:100%}}td,th{{text-align:left;padding:.5em;border-bottom:1px solid #d9e3ed}}.scroll{{overflow:auto}}a{{color:#095b7c}}
</style><main><h1>考试资料分析</h1><p>{quote(d["source"]["name"])} · {d["source"]["pages"]} 页/文本单元 · 本地研究</p>
<p>图表基于所处理资料。分项题量与历史出题频率、实际考试分值分别记录。</p>
<section class="stats"><span><strong>{stats["questions_raw"]}</strong>原始题目</span><span><strong>{stats["questions_unique"]}</strong>去除确认重复</span>
<span><strong>{stats["reviewed_families"] if stats["reviewed_families"] is not None else "待审"}</strong>人工确认题族组</span>
<span><strong>{stats["reviewed_knowledge_count"] if stats["reviewed_knowledge_count"] is not None else "待审"}</strong>人工审核知识点</span></section>
<section><h2>题型 · 按原始题目</h2>{bars([(TYPES[k], v) for k,v in stats["types"].items()])}</section>
<section><h2>人工审核的主章分布</h2>{bars(sorted(stats["reviewed_primary_chapters"].items(),key=lambda x:(-x[1],x[0]))) or "本次没有加载人工审核数据。"}</section>
<section><h2>自动发现的术语候选</h2><p>同一题可命中多项。条形显示含该词片的题数，候选需复核。</p>{bars(concept_entries)}</section>
<section><h2>审核题族</h2><ul>{family_html or "<li>等待审核</li>"}</ul><p>{figures}</p></section>
<section class="scroll"><h2>来源定位与复核</h2><table><thead><tr><th>题/资料 ID</th><th>题型</th><th>原页</th><th>图候选</th><th>待复核项</th></tr></thead><tbody>{''.join(rows)}</tbody></table></section>
</main></html>'''


def analyze(source, output, review_path=None, with_figures=True):
    pages = read_source(source)
    excluded = marginal_lines(pages)
    units = split_units(pages, {(row["page"], row["line"]) for row in excluded})
    bands = page_bands(units, pages)
    figures = collect_figures(pages, bands)
    type_units(units, pages, figures)
    questions = [u for u in units if u["number"] is not None]
    auto_topics = weighted_terms(questions)
    for u in units:
        u["auto_topic_ids"] = [t["id"] for t in auto_topics if u["id"] in t["unit_ids"]]
    exact, candidates = duplicates([u for u in questions if u["type"] != "unknown"])
    digest = sha256(source.read_bytes()).hexdigest()
    d = {"format": "research-v0", "source": {"name": source.name, "sha256": digest,
         "pages": len(pages), "coordinate_unit": pages[0]["unit"] if pages else None,
         "evidence_kind": "资料证据", "scoring": None, "exam_history": None},
         "units": units, "marginal_evidence": excluded, "figures": figures, "exact_duplicates": exact,
         "similarity_candidates": candidates, "auto_topics": auto_topics}
    if review_path:
        apply_review(d, json.loads(review_path.read_text(encoding="utf-8-sig")))
    output.mkdir(parents=True, exist_ok=True)
    if source.suffix.lower() == ".pdf" and with_figures:
        render_figures(source, output, figures)
    d["stats"] = summarize(d)
    (output / "analysis.json").write_text(json.dumps(d, ensure_ascii=False, indent=2)+"\n",encoding="utf-8")
    (output / "report.html").write_text(html_report(d), encoding="utf-8")
    return d


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="本地 PDF 或 UTF-8 文本")
    parser.add_argument("output", type=Path, help="分析输出目录")
    parser.add_argument("--review", type=Path, help="与源文件 SHA-256 绑定的可选审核 JSON")
    parser.add_argument("--no-figures", action="store_true", help="保留附图坐标但跳过导出")
    args = parser.parse_args()
    d = analyze(args.source, args.output, args.review, not args.no_figures)
    print(json.dumps(d["stats"], ensure_ascii=False))


if __name__ == "__main__":
    main()
