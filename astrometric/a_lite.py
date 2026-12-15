"""Frozen-type adapter for the isolated, Python 3.9 compatible A-Lite core."""

from dataclasses import asdict, dataclass
from datetime import date
from fractions import Fraction

from .a_lite_core import DEFAULTS, config_values, plan
from .adaptive_planning import planning_node_input
from .contracts import InputError, StudyPlan, StudyTask
from .phase2_contracts import PlanDecision, PlanningRequest


@dataclass(frozen=True)
class ALiteConfig:
    pass_threshold: Fraction = Fraction(DEFAULTS["pass_threshold"])
    high_threshold: Fraction = Fraction(DEFAULTS["high_threshold"])
    decay_days: int = DEFAULTS["decay_days"]
    sufficient_families: int = DEFAULTS["sufficient_families"]
    preferred_minutes: int = DEFAULTS["preferred_minutes"]
    max_probe_minutes: int = DEFAULTS["max_probe_minutes"]
    probe_share: Fraction = Fraction(DEFAULTS["probe_share"])

    def __post_init__(self):
        try:
            config_values(self.node_values())
        except (ValueError, TypeError, ZeroDivisionError) as error:
            raise InputError(str(error)) from error

    def node_values(self) -> dict:
        return {key: str(value) if isinstance(value, Fraction) else value for key, value in asdict(self).items()}


@dataclass(frozen=True)
class IndependentObservation:
    """The trusted host supplies the score and its capture-time binding."""

    focus_id: str
    family_id: str | None
    attempt_id: str
    batch_sequence: int
    on: date
    points: int
    max_points: int
    answer_seen: bool = False


class ALite:
    def __init__(self, config: ALiteConfig = ALiteConfig()):
        self.config = config

    def __call__(self, request: PlanningRequest, /, *,
                 assessment_activity_days: tuple[date, ...] = ()) -> PlanDecision:
        return self.plan_with_history(request, assessment_activity_days=assessment_activity_days, observations=None)

    def node_input(
        self, request: PlanningRequest, activity: tuple[date, ...],
        observations: tuple[IndependentObservation, ...] | None,
    ) -> dict:
        inputs = planning_node_input(request, assessment_activity_days=activity)
        inputs["config"] = self.config.node_values()
        inputs["observations"] = None if observations is None else [
            {**asdict(item), "on": item.on.isoformat()} for item in observations
        ]
        return inputs

    def plan_with_history(
        self, request: PlanningRequest, /, *, assessment_activity_days: tuple[date, ...],
        observations: tuple[IndependentObservation, ...] | None,
    ) -> PlanDecision:
        try:
            result = plan(self.node_input(request, assessment_activity_days, observations))["decision"]
        except (AttributeError, KeyError, OverflowError, TypeError, ValueError, ZeroDivisionError) as error:
            raise InputError(str(error)) from error
        proposal = result["plan"]
        tasks = tuple(StudyTask(date.fromisoformat(task["on"]), task["focus_id"], task["label"],
                                task["minutes"], task["basis"]) for task in proposal["tasks"])
        result_plan = StudyPlan(proposal["version"], date.fromisoformat(proposal["as_of"]), proposal["reason"],
                                proposal["remaining_days"], proposal["remaining_minutes"], tasks)
        return PlanDecision(result_plan, tuple(result["reasons"]),
                            tuple(date.fromisoformat(day) for day in result["confirm_dates"]))
