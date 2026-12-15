"""Export and check reproducible WP3 inputs for the AgentArts code node."""

import argparse
from copy import deepcopy
from dataclasses import asdict
from datetime import date, timedelta
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

from astrometric.adaptive_planning import plan_study, planning_node_input
from astrometric.learner_memory import LearnerMemory
from astrometric.local_orchestration import LocalAgent
from astrometric.phase2_contracts import StudyConstraints
from astrometric.wp3_core import main as platform_main
from examples.decision_baseline.experiment import build_cases
from examples.decision_baseline.fixtures import Scope, build_catalog


NODE_SOURCE = Path(__file__).resolve().parents[1] / "astrometric" / "wp3_core.py"
NODE_RUNNER = """
import json
import runpy
import sys

node = runpy.run_path(sys.argv[1])["main"]
vectors = json.loads(sys.stdin.buffer.read().decode("utf-8"))
for vector in vectors:
    assert node(vector["inputs"]) == vector["expected"], vector["id"]
print("Python {}.{}.{}: {} vectors passed".format(*sys.version_info[:3], len(vectors)))
"""


def _check_vector(key, request, days, result):
    inputs = planning_node_input(request, assessment_activity_days=days)
    expected = {"status": "ok", "decision": asdict(result), "error": ""}
    expected = json.loads(json.dumps(expected, default=lambda day: day.isoformat()))
    assert platform_main(inputs) == expected, key
    return {"id": key, "inputs": inputs, "expected": expected}


def _local_entry_vectors(folder):
    catalog, ref = build_catalog(folder, (Scope("wind", "风向", 3),), "platform-entry")
    on = date(2026, 11, 29)
    vectors = []

    def capture(request, *, assessment_activity_days):
        result = plan_study(request, assessment_activity_days=assessment_activity_days)
        vectors.append(_check_vector(f"local_{request.trigger}", request, assessment_activity_days, result))
        return result

    with LearnerMemory(folder / "platform-entry.sqlite3") as store:
        agent = LocalAgent.from_modules(learner_id="synthetic-learner", catalog=catalog, store=store,
                                        clock=lambda: on, planner=capture)
        profile_id = "synthetic-profile"
        initial = agent.enroll(profile_id, ref, title="合成课程", exam_date=on + timedelta(days=3),
                               constraints=StudyConstraints("pass", 30))
        assert initial.decision.plan.version == 1
        report = agent.submit_focus_report(profile_id, event_id="focus-entry", on=on, focus_id="wind", minutes=7,
                                           self_report="needs_work")
        assert report.progress.snapshot.state.minutes_by_day == {on.isoformat(): 7}
        changed = agent.change_constraints(profile_id, on, StudyConstraints("pass", 24))
        assert changed.snapshot.decision.plan.version == 3
    return vectors


def make_vectors(folder: Path) -> list[dict]:
    _, cases, _ = build_cases(folder)
    vectors = [
        _check_vector(case.key, case.request, case.assessment_activity_days,
                      plan_study(case.request, assessment_activity_days=case.assessment_activity_days))
        for case in cases
    ]
    vectors.extend(_local_entry_vectors(folder))

    first = vectors[0]["inputs"]
    invalid = {"status": "invalid_input", "decision": {}, "error": "规划输入无效"}
    for key, value in (("daily_minutes", -1), ("version", True), ("on", "2026-02-30"), ("focuses", None)):
        inputs = {**first, key: value}
        assert platform_main(inputs) == invalid, key
        vectors.append({"id": f"invalid_{key}", "inputs": inputs, "expected": invalid})
    out_of_range = deepcopy(first)
    assessment = next(item["assessment"] for item in out_of_range["focuses"] if item["assessment"])
    assessment["points"] = assessment["max_points"] + 1
    assert platform_main(out_of_range) == invalid
    vectors.append({"id": "invalid_score", "inputs": out_of_range, "expected": invalid})
    return vectors


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--python39", type=Path, help="Check the exported vectors under this Python 3.9 interpreter")
    parser.add_argument("--vectors", type=Path, help="Write the synthetic vectors and their expected responses")
    parser.add_argument("--node-source", type=Path, help="Copy the exact shared planner source for the cloud code node")
    args = parser.parse_args()
    if not any((args.python39, args.vectors, args.node_source)):
        parser.error("Specify at least one output or interpreter")

    with TemporaryDirectory(prefix="passpoint-wp3-node-") as folder:
        vectors = make_vectors(Path(folder))
    payload = json.dumps(vectors, ensure_ascii=False, indent=2).encode("utf-8")
    print(f"Local planner and node adapter: {len(vectors)} vectors passed")
    if args.python39:
        subprocess.run(
            [str(args.python39.resolve()), "-B", "-c",
             "import sys; assert sys.version_info[:2] == (3, 9)"],
            check=True,
        )
        result = subprocess.run(
            [str(args.python39.resolve()), "-B", "-c", NODE_RUNNER, str(NODE_SOURCE)],
            input=payload, stdout=subprocess.PIPE, check=True,
        )
        print(result.stdout.decode("utf-8").strip())
    if args.vectors:
        args.vectors.write_bytes(payload + b"\n")
    if args.node_source:
        args.node_source.write_bytes(NODE_SOURCE.read_bytes())


if __name__ == "__main__":
    main()
