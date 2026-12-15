"""Drive the CLI with the team's distributable sample. Live calls are opt-in."""
import argparse
from contextlib import nullcontext
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory


ROOT = Path(__file__).resolve().parents[1]
ON = "2026-11-28"


def cli_command(db: Path, args: tuple[str, ...], mode: str) -> dict:
    cli = [sys.executable, "-B", "-m", "astrometric", "--db", str(db)]
    env = dict(os.environ)
    if mode != "live":
        env["ASTROMETRIC_MODEL_DRIVER"] = "mock" if mode == "mock" else "chat-completions"
        env.pop("ASTROMETRIC_MODEL_API_KEY", None)
    completed = subprocess.run(
        [*cli, *args], env=env, cwd=ROOT, capture_output=True, encoding="utf-8", timeout=90,
    )
    if completed.returncode:
        raise RuntimeError(f"CLI {args[0]} exited with code {completed.returncode}")
    return json.loads(completed.stdout)


def run_workflow(db: Path, evidence: dict, live: bool, *, run_command=cli_command) -> dict:
    def run(*args, mode="mock") -> dict:
        return run_command(db, args, mode)

    def check(condition: bool, message: str) -> None:
        if not condition:
            raise RuntimeError(message)

    def compare(stage: str, expected: dict) -> tuple[dict, dict]:
        local = run(*show, "--explain")
        mock = local.pop("model")
        record = {"stage": stage, "mock": mock}
        evidence["rounds"].append(record)
        check(local == expected, f"{stage}: mock changed the persisted snapshot")
        check(mock["status"] == "ok" and mock["simulated"], f"{stage}: mock failed")
        if live:
            evidence["live_attempts"] += 1
            remote = run(*show, "--explain", mode="live")
            response = remote.pop("model")
            record["live"] = response
            check(remote == expected, f"{stage}: live explanation changed the persisted snapshot")
            check(response["status"] == "ok" and response.get("simulated") is False,
                  f"{stage}: live model unavailable ({response.get('code', 'unknown')})")
            check(response["facts"] == mock["facts"], f"{stage}: provider facts diverged")
            check(any("\u4e00" <= char <= "\u9fff" for char in response["explanation"]),
                  f"{stage}: no Chinese text in model explanation")
        return mock["facts"], local

    material = run("import-material", "examples/ecology.txt")
    initial = run("start", material["id"], "--title", "集成验证样例", "--goal", "pass",
                  "--on", ON, "--exam-date", "2026-12-01", "--daily-minutes", "30")
    profile = initial["profile"]["id"]
    show = ("show", profile, "--on", ON)
    first, _ = compare("initial", initial)
    check((first["plan_version"], first["remaining_days"], first["remaining_minutes"],
           first["feedback_count"]) == (1, 3, 90, 0), "Unexpected initial plan")
    check(first["abilities"]["self_report_ready"] == 0, "Initial state includes unexplained feedback")

    feedback = ("feedback", profile, "--event-id", "t12-ready-1",
                "--focus", initial["plan"]["tasks"][0]["focus_id"], "--result", "ready",
                "--minutes", "15", "--on", ON)
    revised = run(*feedback)
    check(not revised.pop("duplicate") and revised.pop("applied_plan_version") == 2, "Feedback not applied")
    second, _ = compare("replanned", revised)
    check((second["plan_version"], second["remaining_minutes"], second["feedback_count"]) == (2, 75, 1),
          "Unexpected plan after feedback")
    check(second["last_feedback"]["result"] == "ready" and second["last_feedback"]["minutes"] == 15,
          "Feedback missing from explanation context")
    check(second["abilities"]["self_report_ready"] == 1, "Self-report state was not updated")
    check(second["next_tasks"][0]["kind"] != first["next_tasks"][0]["kind"],
          "Expected first task to change after feedback")

    duplicate = run(*feedback)
    check(duplicate.pop("duplicate") and duplicate.pop("applied_plan_version") == 2
          and duplicate == revised, "Retry was not idempotent")
    history = run("show", profile, "--version", "1")
    check(history["plan"] == initial["plan"], "Plan history changed")
    degraded = run(*show, "--explain", mode="missing-key")
    check(degraded.pop("model") == {"status": "unavailable", "code": "configuration"}
          and degraded == revised, "Configuration failure was not isolated")
    restored_facts, restored = compare("restored", revised)
    check(restored_facts == second, "Restart changed the explanation context")
    return {
        "material": material, "initial": initial, "replanned": revised,
        "duplicate": duplicate, "history": history, "restored": restored,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", help="Make at most three configured model requests")
    parser.add_argument("--evidence", type=Path, help="Save the synthetic inputs and explanations as JSON")
    args = parser.parse_args()
    if args.live and os.environ.get("ASTROMETRIC_MODEL_DRIVER") != "chat-completions":
        parser.error("--live requires ASTROMETRIC_MODEL_DRIVER=chat-completions")
    evidence = {"live": args.live, "live_attempts": 0, "rounds": [], "status": "incomplete"}
    with (args.evidence.open("x", encoding="utf-8") if args.evidence else nullcontext()) as output:
        try:
            with TemporaryDirectory(prefix="passpoint-verify-") as folder:
                run_workflow(Path(folder) / "workflow.sqlite3", evidence, args.live)
            evidence["status"] = "ok"
        except (RuntimeError, ValueError, subprocess.TimeoutExpired) as error:
            evidence["status"] = "failed"
            evidence["error"] = str(error)
        result = json.dumps(evidence, ensure_ascii=False, indent=2) + "\n"
        if output:
            output.write(result)
    print(result, end="")
    return 0 if evidence["status"] == "ok" else 1


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(main())
