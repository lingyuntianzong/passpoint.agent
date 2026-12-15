"""Real file ingestion for user-uploaded exam materials (PDF, DOCX, TXT, MD, CSV, JSON)."""

from __future__ import annotations

import io
from pathlib import Path
from typing import Any


MAX_EXTRACTED_CHARS = 36000


def extract_text_from_upload(filename: str, content: bytes) -> dict[str, Any]:
    """Extract readable text from an uploaded study file."""
    if not content:
        return {"ok": False, "filename": filename, "error": "上传的文件为空"}

    suffix = Path(filename).suffix.lower()
    if suffix in (".txt", ".md", ".markdown", ".csv", ".json"):
        for enc in ("utf-8-sig", "utf-8", "gb18030", "gbk"):
            try:
                text = content.decode(enc).strip()
                if not text:
                    return {"ok": False, "filename": filename, "error": "文件内容为空"}
                return {
                    "ok": True,
                    "filename": filename,
                    "kind": suffix.lstrip("."),
                    "text": text[:MAX_EXTRACTED_CHARS],
                    "truncated": len(text) > MAX_EXTRACTED_CHARS,
                    "pages": 1,
                }
            except Exception:
                continue
        text = content.decode("utf-8", errors="replace").strip()
        return {
            "ok": True,
            "filename": filename,
            "kind": suffix.lstrip("."),
            "text": text[:MAX_EXTRACTED_CHARS],
            "truncated": len(text) > MAX_EXTRACTED_CHARS,
            "pages": 1,
        }

    if suffix == ".docx":
        try:
            import docx  # python-docx

            document = docx.Document(io.BytesIO(content))
            parts = [p.text.strip() for p in document.paragraphs if p.text.strip()]
            for tbl in document.tables:
                for row in tbl.rows:
                    cells = [c.text.strip() for c in row.cells if c.text.strip()]
                    if cells:
                        parts.append(" | ".join(cells))
            text = "\n".join(parts).strip()
            if not text:
                return {"ok": False, "filename": filename, "error": "DOCX 文档未提取到有效文字（可能全为图片）"}
            return {
                "ok": True,
                "filename": filename,
                "kind": "docx",
                "text": text[:MAX_EXTRACTED_CHARS],
                "truncated": len(text) > MAX_EXTRACTED_CHARS,
                "pages": 1,
            }
        except Exception as exc:
            return {"ok": False, "filename": filename, "error": f"DOCX 解析失败：{exc}"}

    if suffix == ".pdf":
        # Prefer pypdf (installed cleanly in runtime), fallback to pdfplumber
        text = ""
        page_count = 0
        last_err = None
        try:
            import pypdf  # type: ignore

            reader = pypdf.PdfReader(io.BytesIO(content))
            page_count = len(reader.pages)
            pages = []
            for idx, page in enumerate(reader.pages[:80], 1):
                pt = (page.extract_text() or "").strip()
                if pt:
                    pages.append(f"--- 第 {idx} 页 ---\n{pt}")
            text = "\n\n".join(pages).strip()
        except Exception as exc:
            last_err = exc
            try:
                import pdfplumber  # type: ignore

                with pdfplumber.open(io.BytesIO(content)) as pdf:
                    page_count = len(pdf.pages)
                    pages = []
                    for idx, p in enumerate(pdf.pages[:80], 1):
                        pt = (p.extract_text() or "").strip()
                        if pt:
                            pages.append(f"--- 第 {idx} 页 ---\n{pt}")
                text = "\n\n".join(pages).strip()
                last_err = None
            except Exception as exc2:
                last_err = exc2

        if last_err is not None and not text:
            return {"ok": False, "filename": filename, "error": f"PDF 解析失败：{last_err}"}
        if not text:
            return {
                "ok": False,
                "filename": filename,
                "error": f"该 PDF（共 {page_count} 页）未提取到可复制文本，可能是纯扫描图片版 PDF；请导出文字版 PDF/DOCX/TXT 或直接粘贴重点内容。",
            }
        return {
            "ok": True,
            "filename": filename,
            "kind": "pdf",
            "text": text[:MAX_EXTRACTED_CHARS],
            "truncated": len(text) > MAX_EXTRACTED_CHARS,
            "pages": page_count,
        }

    return {"ok": False, "filename": filename, "error": f"暂不支持的文件格式：{suffix}（支持 PDF / DOCX / TXT / MD / CSV / JSON）"}
