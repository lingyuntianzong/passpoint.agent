"""FastAPI server for PassPoint.agent Autonomous System (Round 2: Projects + Co-Owned Workspace)."""

from __future__ import annotations

from datetime import date
import json
from pathlib import Path
from typing import Any

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from .agent_loop import grade_assessment_submission, run_autonomous_turn
from .config import ConfigManager, get_db_path
from .db import Database
from .file_ingest import extract_text_from_upload
from .planner import build_multi_subject_plan


WEB_DIR = Path(__file__).resolve().parent / "web"


class ChatRequest(BaseModel):
    session_id: str
    message: str


class CreateSessionRequest(BaseModel):
    title: str = "新的备考对话"
    project_subject_id: str | None = None
    reset_workspace: bool = False


class UpdateSessionRequest(BaseModel):
    title: str | None = None
    project_subject_id: str | None = None
    pinned: bool | None = None
    clear_project: bool = False


class ViewUpdateRequest(BaseModel):
    active_window: str | None = None
    active_subject_id: str | None = None
    active_node_id: str | None = None
    active_batch_id: str | None = None


class CreateSubjectRequest(BaseModel):
    name: str
    exam_date: str
    target_goal: str = "pass"
    foundation_level: str = "zero"
    target_score_note: str = ""


class AssignSourceRequest(BaseModel):
    subject_id: str | None = None


class TaskStatusRequest(BaseModel):
    status: str
    actual_minutes: int | None = None
    notes: str = ""
    replan: bool = False


class NodeMasteryRequest(BaseModel):
    self_report: str | None = None
    mastery_status: str | None = None
    add_minutes: int = 0
    note: str = ""
    replan: bool = True


class AssessmentAnswersRequest(BaseModel):
    answers: dict[str, str]


class ModelSettingsRequest(BaseModel):
    api_key: str | None = None
    base_url: str | None = None
    model: str | None = None


class MemorySaveRequest(BaseModel):
    content: str


def create_app(db_path: Path | None = None) -> FastAPI:
    resolved_db_path = db_path if db_path is not None else get_db_path()
    app = FastAPI(title="PassPoint.agent · 及格点自主备考智能体", version="2.3.1")
    db = Database(resolved_db_path)
    cfg_mgr = ConfigManager(resolved_db_path.parent)

    app.state.db = db
    app.state.cfg_mgr = cfg_mgr

    if WEB_DIR.is_dir():
        app.mount("/static", StaticFiles(directory=str(WEB_DIR)), name="static")

    @app.get("/")
    async def index() -> FileResponse:
        return FileResponse(WEB_DIR / "index.html", headers={"Cache-Control": "no-cache"})

    @app.get("/ping")
    async def ping() -> dict[str, Any]:
        return {"status": "Healthy", "ok": True}

    @app.get("/api/health")
    async def health() -> dict[str, Any]:
        cfg = cfg_mgr.load()
        summary = cfg.public_summary()
        return {
            "ok": True,
            "model_configured": cfg.configured,
            "model": cfg.model,
            "storage_backend": summary["storage_backend"],
        }

    @app.get("/api/bootstrap")
    async def bootstrap(session_id: str | None = None, project_subject_id: str | None = None) -> dict[str, Any]:
        session = None
        if session_id:
            session = db.get_session(session_id)
        if not session and project_subject_id:
            session = db.get_or_create_default_session(project_subject_id=project_subject_id)
        if not session:
            session = db.get_or_create_default_session()
        return {
            "session": session,
            "messages": db.list_messages(session["id"]),
            "snapshot": db.workspace_snapshot(session["id"]),
            "model_config": cfg_mgr.load().public_summary(),
            "consent": db.get_consent(),
        }

    @app.post("/api/consent/accept")
    async def accept_consent() -> dict[str, Any]:
        consent = db.accept_consent()
        return {"ok": True, "consent": consent}

    @app.get("/api/memory")
    async def get_memory() -> dict[str, Any]:
        return {"ok": True, "memory": db.memory.read_all()}

    @app.put("/api/memory/{filename}")
    async def save_memory_file(filename: str, req: MemorySaveRequest, session_id: str | None = None) -> dict[str, Any]:
        try:
            mem = db.memory.save_file(filename, req.content)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
        return {"ok": True, "memory": mem, "snapshot": db.workspace_snapshot(session_id)}

    @app.post("/api/sessions")
    async def create_session(req: CreateSessionRequest) -> dict[str, Any]:
        if req.reset_workspace:
            db.reset_workspace()
        session = db.create_session(req.title, project_subject_id=req.project_subject_id)
        return {
            "session": session,
            "messages": [],
            "snapshot": db.workspace_snapshot(session["id"]),
        }

    @app.patch("/api/sessions/{session_id}")
    async def update_session(session_id: str, req: UpdateSessionRequest) -> dict[str, Any]:
        if not db.get_session(session_id):
            raise HTTPException(status_code=404, detail="对话不存在")
        proj = None if req.clear_project else (req.project_subject_id if req.project_subject_id is not None else ...)
        db.update_session_view(
            session_id,
            title=req.title,
            project_subject_id=proj,  # type: ignore[arg-type]
            pinned=req.pinned,
        )
        return {"ok": True, "session": db.get_session(session_id), "snapshot": db.workspace_snapshot(session_id)}

    @app.delete("/api/sessions/{session_id}")
    async def delete_session(session_id: str) -> dict[str, Any]:
        db.delete_session(session_id)
        next_sess = db.get_or_create_default_session()
        return {
            "ok": True,
            "session": next_sess,
            "messages": db.list_messages(next_sess["id"]),
            "snapshot": db.workspace_snapshot(next_sess["id"]),
        }

    @app.post("/api/sessions/{session_id}/view")
    async def update_view(session_id: str, req: ViewUpdateRequest) -> dict[str, Any]:
        if not db.get_session(session_id):
            raise HTTPException(status_code=404, detail="Session not found")
        db.update_session_view(
            session_id,
            active_window=req.active_window,
            active_subject_id=req.active_subject_id if req.active_subject_id is not None else ...,  # type: ignore[arg-type]
            active_node_id=req.active_node_id if req.active_node_id is not None else ...,           # type: ignore[arg-type]
            active_batch_id=req.active_batch_id if req.active_batch_id is not None else ...,        # type: ignore[arg-type]
        )
        return {"ok": True, "session": db.get_session(session_id)}

    @app.post("/api/subjects")
    async def create_subject(req: CreateSubjectRequest, session_id: str | None = None) -> dict[str, Any]:
        if not req.name.strip():
            raise HTTPException(status_code=400, detail="科目名称不能为空")
        try:
            date.fromisoformat(req.exam_date)
        except Exception:
            raise HTTPException(status_code=400, detail="考试日期格式须为 YYYY-MM-DD") from None
        subj = db.upsert_subject(
            name=req.name.strip(),
            exam_date=req.exam_date,
            target_goal=req.target_goal,
            foundation_level=req.foundation_level,
            target_score_note=req.target_score_note,
        )
        sess = db.create_session(f"{subj['name']} · 备考对话", project_subject_id=subj["id"])
        return {
            "ok": True,
            "subject": subj,
            "session": sess,
            "messages": [],
            "snapshot": db.workspace_snapshot(sess["id"]),
        }

    @app.delete("/api/subjects/{subject_id}")
    async def delete_subject(subject_id: str, session_id: str | None = None) -> dict[str, Any]:
        if not db.delete_subject(subject_id):
            raise HTTPException(status_code=404, detail="学科项目不存在")
        if db.list_subjects(active_only=True):
            build_multi_subject_plan(db, trigger_reason="移除学科项目，重新协调其余科目计划")
        sid = session_id if (session_id and db.get_session(session_id)) else db.get_or_create_default_session()["id"]
        return {"ok": True, "snapshot": db.workspace_snapshot(sid)}

    @app.post("/api/chat/stream")
    async def chat_stream(req: ChatRequest) -> StreamingResponse:
        if not req.message.strip():
            raise HTTPException(status_code=400, detail="消息不能为空")
        session = db.get_session(req.session_id) or db.get_or_create_default_session()

        async def event_generator():
            try:
                async for ev in run_autonomous_turn(db, cfg_mgr, session["id"], req.message.strip()):
                    payload = json.dumps(ev, ensure_ascii=False)
                    yield f"data: {payload}\n\n"
            except Exception as exc:
                err = json.dumps({"type": "error", "message": f"服务端处理异常：{exc}"}, ensure_ascii=False)
                yield f"data: {err}\n\n"

        return StreamingResponse(
            event_generator(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )

    @app.post("/api/upload")
    async def upload_material(
        file: UploadFile = File(...),
        session_id: str = Form(""),
        subject_id: str = Form(""),
    ) -> dict[str, Any]:
        raw = await file.read()
        if len(raw) > 15 * 1024 * 1024:
            raise HTTPException(status_code=400, detail="单文件大小上限 15MB")
        parsed = extract_text_from_upload(file.filename or "uploaded.txt", raw)
        if not parsed.get("ok"):
            raise HTTPException(status_code=400, detail=parsed.get("error", "文件解析失败"))
        text = parsed["text"]
        target_sid = subject_id.strip() or None
        if not target_sid and session_id:
            sess = db.get_session(session_id)
            if sess and sess.get("project_subject_id"):
                target_sid = sess["project_subject_id"]
        src = db.add_source(
            subject_id=target_sid,
            kind="uploaded_file",
            title=parsed["filename"],
            url="",
            query="用户本地上传资料",
            snippet=text[:300],
            extracted_content=text,
            verified_notes=f"用户上传 {parsed['kind'].upper()}（共 {len(text)} 字）",
        )
        if target_sid:
            db.assign_source_to_subject(src["id"], target_sid)
        sid = session_id or db.get_or_create_default_session()["id"]
        return {
            "ok": True,
            "source": src,
            "char_count": len(text),
            "snapshot": db.workspace_snapshot(sid),
        }

    @app.post("/api/sources/{source_id}/assign")
    async def assign_source(source_id: str, req: AssignSourceRequest, session_id: str | None = None) -> dict[str, Any]:
        updated = db.assign_source_to_subject(source_id, req.subject_id or None)
        if not updated:
            raise HTTPException(status_code=404, detail="资料不存在")
        return {"ok": True, "source": updated, "snapshot": db.workspace_snapshot(session_id)}

    @app.post("/api/tasks/{task_id}/status")
    async def set_task_status(task_id: str, req: TaskStatusRequest, session_id: str | None = None) -> dict[str, Any]:
        try:
            updated = db.update_task_status(
                task_id, status=req.status, actual_minutes=req.actual_minutes, notes=req.notes
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
        if not updated:
            raise HTTPException(status_code=404, detail="任务不存在")
        if req.replan:
            build_multi_subject_plan(db, trigger_reason=f"任务状态更新（{updated['title']}），自适应调整")
        return {"ok": True, "task": updated, "snapshot": db.workspace_snapshot(session_id)}

    @app.post("/api/nodes/{node_id}/mastery")
    async def set_node_mastery(node_id: str, req: NodeMasteryRequest, session_id: str | None = None) -> dict[str, Any]:
        updated = db.update_node_mastery(
            node_id,
            self_report=req.self_report,
            mastery_status=req.mastery_status,
            add_minutes=req.add_minutes,
            note=req.note or "用户在知识地图手动更新状态",
        )
        if not updated:
            raise HTTPException(status_code=404, detail="知识模块不存在")
        if req.replan:
            build_multi_subject_plan(db, trigger_reason=f"章节「{updated['title']}」状态更新，重排计划")
        return {"ok": True, "node": updated, "snapshot": db.workspace_snapshot(session_id)}

    @app.post("/api/assessments/{batch_id}/draft")
    async def save_assessment_draft(batch_id: str, req: AssessmentAnswersRequest) -> dict[str, Any]:
        batch = db.save_assessment_draft(batch_id, req.answers)
        if not batch:
            return JSONResponse(
                status_code=404,
                content={"ok": False, "detail": "该测评批次不存在或已被清理，已同步最新状态。", "snapshot": db.workspace_snapshot()},
            )
        return {"ok": True, "batch_id": batch_id}

    @app.post("/api/assessments/{batch_id}/submit")
    async def submit_assessment(
        batch_id: str, req: AssessmentAnswersRequest, session_id: str | None = None
    ) -> Any:
        try:
            res = await grade_assessment_submission(db, cfg_mgr, batch_id, req.answers)
        except ValueError as exc:
            return JSONResponse(
                status_code=404,
                content={
                    "ok": False,
                    "detail": str(exc),
                    "stale_batch": True,
                    "snapshot": db.workspace_snapshot(session_id),
                },
            )
        if not res.get("ok", True):
            return JSONResponse(
                status_code=503,
                content={
                    "ok": False,
                    "grading_failed": bool(res.get("grading_failed", True)),
                    "failed_question_ids": res.get("failed_question_ids", []),
                    "detail": res.get("error", "模型批改失败，未写入零分，请稍后重试。"),
                    "snapshot": db.workspace_snapshot(session_id),
                },
            )
        return {
            "ok": True,
            "batch": res["batch"],
            "plan": res["plan"],
            "snapshot": db.workspace_snapshot(session_id),
        }

    @app.get("/api/plans/{version}")
    async def get_plan_version(version: int) -> dict[str, Any]:
        plan = db.get_study_plan(version)
        if not plan:
            raise HTTPException(status_code=404, detail="计划版本不存在")
        return {"ok": True, "plan": plan}

    @app.post("/api/plan/replan")
    async def trigger_replan(session_id: str | None = None) -> dict[str, Any]:
        plan = build_multi_subject_plan(db, trigger_reason="用户手动触发多科重排")
        return {"ok": True, "plan": plan, "snapshot": db.workspace_snapshot(session_id)}

    @app.get("/api/settings/model")
    async def get_model_settings() -> dict[str, Any]:
        return cfg_mgr.load().public_summary()

    @app.post("/api/settings/model")
    async def save_model_settings(req: ModelSettingsRequest) -> dict[str, Any]:
        cfg = cfg_mgr.save(api_key=req.api_key, base_url=req.base_url, model=req.model)
        return {"ok": True, "model_config": cfg.public_summary()}

    @app.post("/api/settings/model/test")
    async def test_model_settings(req: ModelSettingsRequest) -> Any:
        result = await cfg_mgr.test_and_save(
            base_url=req.base_url or "",
            model=req.model or "",
            api_key=req.api_key,
        )
        if not result.get("ok"):
            return JSONResponse(status_code=400, content=result)
        return result

    @app.post("/api/workspace/reset")
    async def reset_workspace() -> dict[str, Any]:
        db.reset_workspace()
        session = db.create_session("全局多科统筹")
        return {
            "ok": True,
            "session": session,
            "messages": [],
            "snapshot": db.workspace_snapshot(session["id"]),
        }

    return app


app = create_app()
