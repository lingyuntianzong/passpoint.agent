"""Run the same A-Lite code-node source and vectors in Python 3.9 and 3.12."""

import argparse
from copy import deepcopy
from dataclasses import asdict
from datetime import date, timedelta
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

from astrometric.a_lite import ALite
from astrometric.a_lite_core import main as node_main
from examples.decision_baseline.experiment import build_cases


SOURCE = Path(__file__).resolve().parents[1] / "astrometric" / "a_lite_core.py"
ON = date(2026, 11, 29)

RUN_NODE = """
import json
import runpy
import sys
assert sys.version_info.minor == int(sys.argv[2]) and sys.version_info.major == 3
main = runpy.run_path(sys.argv[1])["main"]
vectors = json.loads(sys.stdin.buffer.read())
result = [{"id": vector["id"], "output": main(vector["inputs"])} for vector in vectors]
sys.stdout.buffer.write(json.dumps(result, sort_keys=True, separators=(",", ":")).encode("ascii"))
"""


def observation(focus, family, points, maximum=1, *, batch=1, age=0, seen=False, attempt=None):
    return {"focus_id": focus, "family_id": family, "attempt_id": attempt or f"{focus}/{family}/{batch}/{points}",
            "batch_sequence": batch, "on": str(ON - timedelta(days=age)),
            "points": points, "max_points": maximum, "answer_seen": seen}


def scenario(*, names=("a", "b", "c"), observations=(), budget=30, days=4,
             goal="high", **updates):
    inputs = {"on": str(ON), "start_date": str(ON - timedelta(days=4)),
              "exam_date": str(ON + timedelta(days=days)), "version": 2, "trigger": "review",
              "goal": goal, "daily_minutes": budget, "day_budgets": {}, "minutes_by_day": {},
              "focuses": [{"id": name, "label": f"章节 {name}", "unit_count": 1, "self_report": None,
                           "assessment": None} for name in names],
              "assessment_activity_days": [], "confirmed_missed": [], "observations": list(observations)}
    inputs.update(updates)
    return inputs


def edges():
    weak = [observation("a", f"a{i}", 0) for i in range(3)]
    other = [observation("b", f"b{i}", int(i == 0)) for i in range(10)]
    strong = [observation("c", f"c{i}", 1) for i in range(5)]
    weak_only = scenario(observations=weak + other + strong, days=1)
    unknown_priority = scenario(budget=5, days=1)
    unknown_priority["focuses"][1]["self_report"] = {"on": str(ON), "result": "needs_work"}
    reversed_order = deepcopy(weak_only)
    reversed_order["focuses"].reverse()
    reversed_order["observations"].reverse()
    split = deepcopy(weak_only)
    split["focuses"][0]["unit_count"] = 99
    exposed = [observation("a", "prior", 0, age=3),
               observation("a", "prior", 1, batch=2, age=2, seen=True),
               observation("a", "prior", 1, batch=3),
               observation("a", "no-prior", 1, batch=2, age=2, seen=True),
               observation("a", "no-prior", 1, batch=3),
               observation("a", None, 1)]
    clean = [observation("a", f"clean-{i}", 1) for i in range(10)]
    disputed = [observation("a", "conflict", 0), observation("a", "conflict", 1)]
    retest = [observation("a", "retest", 0, age=3), observation("a", "retest", 1, batch=2)]
    lots = (5, 0, 18, 18)
    days = {str(ON + timedelta(days=offset)): value for offset, value in enumerate(lots)}
    duplicate = deepcopy(weak_only)
    duplicate["focuses"].append(duplicate["focuses"][0])
    duplicate_score = {**weak[0], "points": 1}
    slot_scores = [observation(key, f"{key}{i}", points, maximum)
                   for key, points, maximum in (("alpha", 0, 1), ("beta", 1, 2)) for i in range(3)]
    limited_weak = scenario(names=("alpha", "beta"), observations=[observation("alpha", "a", 0)],
                            budget=20, days=1)
    limited_weak["focuses"][0]["self_report"] = {"on": str(ON), "result": "needs_work"}
    unknown_120 = scenario(names=("c4", "c2", "c3", "c1"), budget=120, days=1)
    unknown_120["focuses"][2]["self_report"] = {"on": str(ON), "result": "needs_work"}
    uneven_scores = [observation(key, f"{key}{i}", points, maximum)
                     for key, points, maximum in (("wind", 1, 4), ("pressure", 3, 5), ("rain", 2, 3))
                     for i in range(3)]
    return {
        "exam_day": scenario(days=0), "expired": scenario(days=-1),
        "fragmented_41": scenario(observations=weak, day_budgets=days),
        "already_spent": scenario(observations=weak, days=1, minutes_by_day={str(ON): 99}),
        "zero_override": scenario(days=1, day_budgets={str(ON): 0}),
        "probe_and_known_2": scenario(observations=weak, budget=2, days=1),
        "probe_and_known_1": scenario(observations=weak, budget=1, days=1),
        "probe_unknown_only": unknown_priority,
        "strong_and_unknown": scenario(observations=strong, budget=5, days=2),
        "p2_01_strong_and_two_unknown_120": scenario(observations=strong, budget=120, days=1),
        "low_score_pair": weak_only, "reversed_order": reversed_order, "split_chapter": split,
        "stable_equal_tie": scenario(observations=weak + [observation("b", f"b{i}", 0) for i in range(3)],
                                     names=("b", "a"), budget=10, days=1,
                                     config={"preferred_minutes": 1}),
        "all_at_threshold": scenario(observations=[observation(key, f"{key}{i}", 1)
                                        for key in ("a", "b", "c") for i in range(10)], days=1),
        "pass_exact_threshold": scenario(names=("a",), goal="pass", days=1,
                                         observations=[observation("a", f"pass-{i}", int(i < 3)) for i in range(4)]),
        "single_five_point": scenario(observations=[observation("a", "five", 5, 5)], days=1),
        "earlier_weight": scenario(observations=[observation("a", "earlier", 1, age=4),
                                                 observation("a", "later", 0)], days=1),
        "permanent_exposure": scenario(observations=exposed),
        "localized_conflict": scenario(observations=clean + disputed),
        "later_retest": scenario(observations=retest),
        "empty_scopes": scenario(names=()),
        "negative_budget": scenario(budget=-5),
        "repeated_scope": duplicate,
        "invalid_override": scenario(day_budgets={str(ON): 1441}),
        "out_of_range_score": scenario(observations=[observation("a", "bad", 2)]),
        "negative_score": scenario(observations=[observation("a", "bad", -1)]),
        "score_id_conflict": scenario(observations=weak + [duplicate_score]),
        "unanswered_date": scenario(assessment_activity_days=["2026-11-30"]),
        "unknown_missed": scenario(observations=weak, days=1),
        "confirmed_missed": scenario(observations=weak, days=1, confirmed_missed=["2026-11-25"]),
        "adv01_slots_19": scenario(names=("alpha", "beta"), observations=slot_scores, budget=19, days=1),
        "adv01_slots_20": scenario(names=("alpha", "beta"), observations=slot_scores, budget=20, days=1),
        "adv02_probe_deferred": scenario(observations=weak, names=("a", "b"), budget=1, days=5),
        "adv03_limited_weak": limited_weak,
        "adv04_limited_mastered": scenario(names=("alpha", "beta"), observations=[observation("alpha", "a", 1)],
                                          budget=20, days=1),
        "adv05_unknown_120": unknown_120,
        "adv06_uneven_budgets": scenario(names=("wind", "pressure", "rain", "cloud"), observations=uneven_scores,
                                         day_budgets=days),
    }


def make_vectors(folder):
    vectors = [{"id": name, "inputs": inputs} for name, inputs in edges().items()]
    _, cases, _ = build_cases(folder)
    candidate = ALite()
    for case in cases:
        inputs = candidate.node_input(case.request, case.assessment_activity_days, None)
        result = node_main(inputs)
        decision = candidate(case.request, assessment_activity_days=case.assessment_activity_days)
        local = json.loads(json.dumps(asdict(decision), default=lambda day: day.isoformat()))
        assert result["status"] == "ok" and result["decision"] == local, case.key
        vectors.append({"id": f"t32_{case.key}", "inputs": inputs})
    return vectors


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--python39", type=Path, required=True)
    parser.add_argument("--outdir", type=Path, required=True)
    args = parser.parse_args()
    with TemporaryDirectory(prefix="passpoint-a-lite-vectors-") as folder:
        vectors = make_vectors(Path(folder))
    raw = json.dumps(vectors, sort_keys=True, separators=(",", ":")).encode("ascii")
    outputs = {}
    for minor, interpreter in ((9, args.python39.resolve()), (12, sys.executable)):
        outputs[minor] = subprocess.check_output(
            [str(interpreter), "-B", "-c", RUN_NODE, str(SOURCE), str(minor)], input=raw,
        )
    if outputs[9] != outputs[12]:
        raise RuntimeError("Python 3.9 和 3.12 的逐字节输出不同")
    args.outdir.mkdir(parents=True, exist_ok=True)
    (args.outdir / "a-lite-vectors.json").write_bytes(raw)
    for minor, content in outputs.items():
        (args.outdir / f"a-lite-py3{minor}.json").write_bytes(content)
    print(f"{len(vectors)} vectors, Python 3.9/3.12 exact SHA-256 {sha256(outputs[9]).hexdigest()}")


if __name__ == "__main__":
    main()
