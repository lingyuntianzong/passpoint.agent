"""Lightweight local Markdown cognitive long-term memory system (SOUL / USER / MEMORY)."""

from __future__ import annotations

from datetime import date, datetime
from pathlib import Path
import re
from threading import RLock
from typing import Any


DEFAULT_SOUL_MD = """# 及格点.agent · 智能体人格与教学原则 (SOUL)

- **角色定位**：你是用户的长期备考伙伴与学习总控，核心目标是用最少时间、最高确定性帮助用户通过考试或达成目标分数。
- **认知连续性**：始终以「用户此刻的真实认知水平」为准——昨天不会、今天已掌握的内容，明天不再重复从零讲解，而是顺势推进或拔高应用。
- **教学风格**：先讲人话直觉和得分套路，再给公式与例题；拆解步骤清晰，避免学术腔堆砌。
- **证据诚实**：严格区分本校上传资料、公开参考资料与通用学科框架；严格区分独立实测得分、用户自报反馈与未知状态，绝不虚构掌握度或押题承诺。
- **记忆克制**：只提炼对后续教学、出题、排程有长期决策价值的高信号认知，不记录流水账和无关琐事。
"""

DEFAULT_USER_MD = """# 学习者动态画像 (USER)

## 基础与时间特征
- （待在交互与学习过程中自主观察建立）

## 学习习惯与讲解偏好
- （待根据用户反馈逐步提炼）

## 认知优势与典型失分模式
- （待结合测评作答与练习反馈动态总结）

## 备考目标与策略共识
- （待根据各科目标与取舍自动更新）
"""

DEFAULT_MEMORY_MD = """# 长期学习记忆与认知演变 (MEMORY)

## 当前重点薄弱与待突破项
- （暂无已确认的待突破薄弱项）

## 认知演变与成长里程碑
- （随学习与测评实测结果自动更新，旧认知将被新突破替代）

## 长期有效约束与策略记录
- （记录影响排程与教学的持久约束，如固定忙碌日、目标取舍、已上传本校资料）
"""

VALID_MEMORY_FILES = ("USER.md", "MEMORY.md", "SOUL.md")
MAX_USER_CHARS = 2200
MAX_MEMORY_CHARS = 3200
MAX_SOUL_CHARS = 1800
MAX_ITEMS_PER_SECTION = 12


def _today_str() -> str:
    return date.today().isoformat()


def _parse_sections(md: str) -> tuple[str, list[tuple[str, list[str]]]]:
    """Parse a simple `# Title` + `## Section` bullet Markdown file cleanly."""
    lines = md.replace("\r\n", "\n").split("\n")
    header = "# Memory"
    sections: list[tuple[str, list[str]]] = []
    cur_sec: str | None = None
    cur_items: list[str] = []

    for raw in lines:
        s = raw.strip()
        if not s:
            continue
        if s.startswith("# ") and cur_sec is None:
            header = s
            continue
        if s.startswith("## "):
            if cur_sec is not None:
                sections.append((cur_sec, cur_items))
            cur_sec = s[3:].strip()
            cur_items = []
            continue
        if cur_sec is not None:
            item = s[2:].strip() if s.startswith("- ") else s
            if item:
                cur_items.append(item)

    if cur_sec is not None:
        sections.append((cur_sec, cur_items))
    return header, sections


def _render_sections(header: str, sections: list[tuple[str, list[str]]], *, max_chars: int) -> str:
    blocks = [header, ""]
    for name, items in sections:
        clean_items = [it for it in items if it and not it.startswith("（待") and not it.startswith("（暂无") and not it.startswith("（随") and not it.startswith("（记录")]
        blocks.append(f"## {name}")
        if not clean_items:
            blocks.append("- （暂无记录）")
        else:
            for it in clean_items[-MAX_ITEMS_PER_SECTION:]:
                blocks.append(f"- {it}")
        blocks.append("")
    text = "\n".join(blocks).strip() + "\n"
    if len(text) > max_chars:
        text = text[: max_chars - 20].rstrip() + "\n- …（已自动精简）\n"
    return text


def _upsert_bullet(items: list[str], key_prefix: str, new_text: str) -> list[str]:
    """Replace an existing bullet sharing the same subject/topic prefix, or append cleanly."""
    clean = [it for it in items if not it.startswith("（")]
    norm_key = key_prefix.strip().lower()
    replaced = False
    out: list[str] = []
    for it in clean:
        it_body = re.sub(r"^\[?\d{4}-\d{2}-\d{2}\]?\s*", "", it).strip().lower()
        if norm_key and (norm_key in it_body or it_body.startswith(norm_key)):
            if not replaced:
                out.append(new_text)
                replaced = True
        else:
            out.append(it)
    if not replaced:
        out.append(new_text)
    return out[-MAX_ITEMS_PER_SECTION:]


def _remove_matching(items: list[str], patterns: list[str]) -> list[str]:
    if not patterns:
        return items
    low_pats = [p.strip().lower() for p in patterns if p and p.strip()]
    if not low_pats:
        return items
    return [it for it in items if not any(p in it.lower() for p in low_pats)]


class CognitiveMemory:
    """Local Markdown-backed cognitive memory with automatic evolution and supersede semantics."""

    def __init__(self, memory_dir: Path) -> None:
        self.dir = memory_dir
        self.dir.mkdir(parents=True, exist_ok=True)
        self._lock = RLock()
        self._ensure_defaults()

    def _path(self, filename: str) -> Path:
        if filename not in VALID_MEMORY_FILES:
            raise ValueError(f"Unsupported memory file: {filename}")
        return self.dir / filename

    def _ensure_defaults(self) -> None:
        defaults = {
            "SOUL.md": DEFAULT_SOUL_MD,
            "USER.md": DEFAULT_USER_MD,
            "MEMORY.md": DEFAULT_MEMORY_MD,
        }
        with self._lock:
            for fname, content in defaults.items():
                p = self.dir / fname
                if not p.is_file() or not p.read_text(encoding="utf-8").strip():
                    p.write_text(content.strip() + "\n", encoding="utf-8")

    def read_file(self, filename: str) -> str:
        with self._lock:
            p = self._path(filename)
            if not p.is_file():
                self._ensure_defaults()
            return p.read_text(encoding="utf-8")

    def save_file(self, filename: str, content: str) -> dict[str, Any]:
        limits = {"USER.md": MAX_USER_CHARS, "MEMORY.md": MAX_MEMORY_CHARS, "SOUL.md": MAX_SOUL_CHARS}
        clean = (content or "").strip()
        if not clean:
            raise ValueError("记忆文件内容不能为空")
        cap = limits[filename]
        if len(clean) > cap * 2:
            clean = clean[: cap * 2]
        with self._lock:
            self._path(filename).write_text(clean + "\n", encoding="utf-8")
        return self.read_all()

    def read_all(self) -> dict[str, Any]:
        with self._lock:
            self._ensure_defaults()
            files = {}
            for fname in VALID_MEMORY_FILES:
                p = self.dir / fname
                stat = p.stat()
                files[fname] = {
                    "name": fname,
                    "path": str(p),
                    "content": p.read_text(encoding="utf-8"),
                    "updated_at": datetime.fromtimestamp(stat.st_mtime).isoformat(timespec="seconds"),
                }
            return {
                "directory": str(self.dir),
                "files": files,
            }

    def reset(self) -> None:
        with self._lock:
            (self.dir / "USER.md").write_text(DEFAULT_USER_MD.strip() + "\n", encoding="utf-8")
            (self.dir / "MEMORY.md").write_text(DEFAULT_MEMORY_MD.strip() + "\n", encoding="utf-8")
            # Keep SOUL.md intact unless missing
            if not (self.dir / "SOUL.md").is_file():
                (self.dir / "SOUL.md").write_text(DEFAULT_SOUL_MD.strip() + "\n", encoding="utf-8")

    def render_prompt_context(self) -> str:
        """Render concise local memory block to inject into every agent decision turn."""
        soul = self.read_file("SOUL.md").strip()[:MAX_SOUL_CHARS]
        user = self.read_file("USER.md").strip()[:MAX_USER_CHARS]
        mem = self.read_file("MEMORY.md").strip()[:MAX_MEMORY_CHARS]
        return (
            "## 本地持久化人格与长期认知记忆（跨会话有效，决策时必须主动参考）\n"
            f"### [SOUL.md]\n{soul}\n\n"
            f"### [USER.md · 学习者动态画像]\n{user}\n\n"
            f"### [MEMORY.md · 认知演变与关键记忆]\n{mem}"
        )

    def record_mastery_transition(
        self,
        *,
        subject_name: str,
        node_code: str,
        node_title: str,
        prev_status: str,
        new_status: str,
        evidence_note: str = "",
    ) -> None:
        """Deterministically evolve MEMORY.md when a learner's real mastery state changes."""
        today = _today_str()
        tag = f"{subject_name}·{node_code} {node_title}"
        with self._lock:
            header, sections = _parse_sections(self.read_file("MEMORY.md"))
            sec_map = {name: list(items) for name, items in sections}
            weak_key = "当前重点薄弱与待突破项"
            growth_key = "认知演变与成长里程碑"
            cons_key = "长期有效约束与策略记录"
            for k in (weak_key, growth_key, cons_key):
                sec_map.setdefault(k, [])

            if new_status == "mastered":
                # Supersede any stale weakness record for this topic!
                sec_map[weak_key] = _remove_matching(sec_map[weak_key], [tag, node_title])
                prev_label = {"unknown": "未知", "weak": "薄弱", "learning": "学习中", "mastered": "已掌握"}.get(prev_status, prev_status)
                entry = (
                    f"[{today}] {tag}：由「{prev_label}」进阶为「已掌握」"
                    f"（{evidence_note or '独立测评达标'}）；后续教学与规划不再按零基础重复。"
                )
                sec_map[growth_key] = _upsert_bullet(sec_map[growth_key], tag, entry)
            elif new_status == "weak":
                entry = f"[{today}] {tag}：当前薄弱需重点突破（{evidence_note or '反馈/测评暴露缺口'}）。"
                sec_map[weak_key] = _upsert_bullet(sec_map[weak_key], tag, entry)
            elif new_status == "learning" and prev_status == "weak":
                sec_map[weak_key] = _remove_matching(sec_map[weak_key], [tag, node_title])
                entry = f"[{today}] {tag}：已由薄弱转为「学习中/部分掌握」（{evidence_note or '进展更新'}），仍需巩固。"
                sec_map[growth_key] = _upsert_bullet(sec_map[growth_key], tag, entry)

            ordered = [(weak_key, sec_map[weak_key]), (growth_key, sec_map[growth_key]), (cons_key, sec_map[cons_key])]
            for k, v in sec_map.items():
                if k not in (weak_key, growth_key, cons_key):
                    ordered.append((k, v))
            self._path("MEMORY.md").write_text(_render_sections(header, ordered, max_chars=MAX_MEMORY_CHARS), encoding="utf-8")

    def apply_ai_update(
        self,
        *,
        user_profile_updates: dict[str, list[str]] | None = None,
        active_weaknesses: list[str] | None = None,
        growth_milestones: list[str] | None = None,
        standing_constraints: list[str] | None = None,
        supersede_remove: list[str] | None = None,
    ) -> dict[str, Any]:
        """Apply concise AI-extracted cognitive updates to USER.md and MEMORY.md with supersede semantics."""
        today = _today_str()
        updated_files: list[str] = []

        with self._lock:
            if user_profile_updates:
                u_header, u_sections = _parse_sections(self.read_file("USER.md"))
                u_map = {name: list(items) for name, items in u_sections}
                section_aliases = {
                    "foundation": "基础与时间特征",
                    "habits": "学习习惯与讲解偏好",
                    "patterns": "认知优势与典型失分模式",
                    "goals": "备考目标与策略共识",
                }
                for key, vals in user_profile_updates.items():
                    sec_name = section_aliases.get(key, key)
                    cur = _remove_matching(u_map.get(sec_name, []), supersede_remove or [])
                    for v in vals or []:
                        text = str(v).strip()
                        if not text:
                            continue
                        prefix = re.split(r"[：:]", text, maxsplit=1)[0][:18]
                        cur = _upsert_bullet(cur, prefix, text)
                    u_map[sec_name] = cur

                default_order = ["基础与时间特征", "学习习惯与讲解偏好", "认知优势与典型失分模式", "备考目标与策略共识"]
                ordered_u = [(k, u_map.get(k, [])) for k in default_order]
                for k, v in u_map.items():
                    if k not in default_order:
                        ordered_u.append((k, v))
                self._path("USER.md").write_text(_render_sections(u_header, ordered_u, max_chars=MAX_USER_CHARS), encoding="utf-8")
                updated_files.append("USER.md")

            if active_weaknesses or growth_milestones or standing_constraints or supersede_remove:
                m_header, m_sections = _parse_sections(self.read_file("MEMORY.md"))
                m_map = {name: list(items) for name, items in m_sections}
                weak_key = "当前重点薄弱与待突破项"
                growth_key = "认知演变与成长里程碑"
                cons_key = "长期有效约束与策略记录"
                for k in (weak_key, growth_key, cons_key):
                    m_map[k] = _remove_matching(m_map.get(k, []), supersede_remove or [])

                for w in active_weaknesses or []:
                    txt = str(w).strip()
                    if txt:
                        stamped = txt if re.match(r"^\[\d{4}-\d{2}-\d{2}\]", txt) else f"[{today}] {txt}"
                        prefix = re.split(r"[：:]", txt, maxsplit=1)[0][:20]
                        m_map[weak_key] = _upsert_bullet(m_map[weak_key], prefix, stamped)

                for g in growth_milestones or []:
                    txt = str(g).strip()
                    if txt:
                        stamped = txt if re.match(r"^\[\d{4}-\d{2}-\d{2}\]", txt) else f"[{today}] {txt}"
                        prefix = re.split(r"[：:]", txt, maxsplit=1)[0][:20]
                        m_map[growth_key] = _upsert_bullet(m_map[growth_key], prefix, stamped)

                for c in standing_constraints or []:
                    txt = str(c).strip()
                    if txt:
                        stamped = txt if re.match(r"^\[\d{4}-\d{2}-\d{2}\]", txt) else f"[{today}] {txt}"
                        prefix = re.split(r"[：:]", txt, maxsplit=1)[0][:20]
                        m_map[cons_key] = _upsert_bullet(m_map[cons_key], prefix, stamped)

                ordered_m = [(weak_key, m_map[weak_key]), (growth_key, m_map[growth_key]), (cons_key, m_map[cons_key])]
                self._path("MEMORY.md").write_text(_render_sections(m_header, ordered_m, max_chars=MAX_MEMORY_CHARS), encoding="utf-8")
                updated_files.append("MEMORY.md")

        return {"updated_files": updated_files, "memory": self.read_all()}
