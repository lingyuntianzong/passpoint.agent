from dataclasses import asdict
from datetime import date
import json
import logging
from uuid import uuid4

from .contracts import (
    ExamProfile, FeedbackRequest, InputError, LearnerState, Material, MaterialRequest,
    PlanRequest, Request, Response, Skill, SkillError, StartRequest, StudyEvent, StudyPlan,
)
from .materials import analyze_material
from .storage import Store, encode
from .study import make_plan, record_feedback


logger = logging.getLogger(__name__)


def run_skill(
    name: str, skill: Skill[Request, Response], request: Request, output_type: type[Response],
) -> Response:
    try:
        result = skill(request)
        if not isinstance(result, output_type):
            raise TypeError("Unexpected skill output type")
        return result
    except InputError:
        raise
    except Exception as error:
        logger.warning("skill_failed skill=%s error_type=%s", name, type(error).__name__)
        raise SkillError(f"业务模块执行失败（{name}）") from None


class Agent:
    def __init__(
        self,
        store: Store,
        *,
        analyzer: Skill[MaterialRequest, Material] = analyze_material,
        planner: Skill[PlanRequest, StudyPlan] = make_plan,
        feedback: Skill[FeedbackRequest, LearnerState] = record_feedback,
    ):
        self.store = store
        self.analyzer = analyzer
        self.planner = planner
        self.feedback = feedback

    def import_material(self, request: MaterialRequest) -> dict:
        material = run_skill("materials", self.analyzer, request, Material)
        material_id = uuid4().hex
        with self.store.transaction():
            self.store.save_material(material_id, material)
        return self.store.material(material_id)

    def start(self, request: StartRequest) -> dict:
        request.validate()
        focuses = self.store.focuses(request.material_id)
        profile = ExamProfile(
            uuid4().hex, request.material_id, request.title.strip(), request.goal,
            request.on, request.exam_date, request.daily_minutes, focuses,
        )
        state = LearnerState()
        plan = run_skill("planner", self.planner, PlanRequest(
            profile, state, request.on, 1, "initial",
        ), StudyPlan)
        with self.store.transaction():
            self.store.save_profile(profile)
            self.store.save_state(profile.id, state)
            self.store.save_plan(profile.id, plan)
        return self.show(profile.id, request.on)

    def show(self, profile_id: str, on: date, version: int | None = None) -> dict:
        with self.store.transaction():
            profile = self.store.profile(profile_id)
            state = self.store.state(profile_id)
            plan = self.store.plan(profile_id, version)
            if version is not None:
                return {"contract_version": 1, "profile": asdict(profile), "plan": plan}
            as_of = date.fromisoformat(plan["as_of"])
            if on < as_of:
                raise InputError("回访日期早于最新计划日期。可用 --version 查看旧计划")
            if on > as_of and as_of < profile.exam_date:
                updated = run_skill("planner", self.planner, PlanRequest(
                    profile, state, on, plan["version"] + 1, "date_advanced",
                ), StudyPlan)
                self.store.save_plan(profile_id, updated)
                plan = self.store.plan(profile_id)
            return self.snapshot(profile, state, plan)

    def submit_feedback(self, profile_id: str, event: StudyEvent) -> dict:
        with self.store.transaction():
            profile = self.store.profile(profile_id)
            event.validate(profile)
            existing = self.store.event(profile_id, event.id)
            if existing is not None:
                if json.loads(existing["data"]) != json.loads(encode(asdict(event))):
                    raise InputError("此学习事件 ID 已用于不同反馈")
                report = self.snapshot(profile, self.store.state(profile_id), self.store.plan(profile_id))
                return {**report, "applied_plan_version": existing["plan_version"], "duplicate": True}

            plan = self.store.plan(profile_id)
            as_of = max(event.on, date.fromisoformat(plan["as_of"]))
            state = run_skill("feedback", self.feedback, FeedbackRequest(
                self.store.state(profile_id), event,
            ), LearnerState)
            updated = run_skill("planner", self.planner, PlanRequest(
                profile, state, as_of, plan["version"] + 1, "feedback",
            ), StudyPlan)
            self.store.save_plan(profile_id, updated)
            self.store.save_state(profile_id, state)
            self.store.save_event(profile_id, event, updated.version)
            report = self.snapshot(profile, state, self.store.plan(profile_id))
            return {**report, "applied_plan_version": updated.version, "duplicate": False}

    def snapshot(self, profile: ExamProfile, state: LearnerState, plan: dict) -> dict:
        return {
            "contract_version": 1,
            "profile": asdict(profile),
            "learner_state": {
                "assessment_kind": "self_report_only",
                "abilities": {
                    focus.id: asdict(state.abilities[focus.id]) if focus.id in state.abilities else None
                    for focus in profile.focuses
                },
                "minutes_by_day": state.minutes_by_day,
            },
            "plan": plan,
            "events": self.store.events(profile.id),
        }
