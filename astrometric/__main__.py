import argparse
from contextlib import closing
from datetime import date
import logging
from pathlib import Path
import sqlite3
import sys

from .agent import Agent
from .contracts import GOALS, RESULTS, InputError, MaterialRequest, SkillError, StartRequest, StudyEvent
from .model import ModelGateway, ModelRequest, ModelSettings
from .storage import Store, encode


logger = logging.getLogger(__name__)


class Parser(argparse.ArgumentParser):
    def error(self, message):
        # argparse's raw error can include user-provided argument values.
        raise InputError("命令或参数格式无效，请用 --help 查看用法")


def build_parser() -> argparse.ArgumentParser:
    parser = Parser(prog="python -m astrometric", description="及格点.agent（PassPoint.agent）本地备考助手")
    parser.add_argument("--db", type=Path, default=Path(".astrometric/agent.sqlite3"),
                        help="本地 SQLite 路径")
    commands = parser.add_subparsers(dest="command", required=True)

    material = commands.add_parser("import-material", help="导入 PDF 或 UTF-8 TXT")
    material.add_argument("source", type=Path)
    material.add_argument("--review", type=Path, help="可选的源文件绑定审核 JSON")
    inspect = commands.add_parser("material", help="查看资料摘要或完整证据")
    inspect.add_argument("material_id")
    inspect.add_argument("--evidence", action="store_true")

    start = commands.add_parser("start", help="创建考试档案和初始计划")
    start.add_argument("material_id")
    start.add_argument("--title", required=True)
    start.add_argument("--goal", choices=GOALS, required=True)
    start.add_argument("--exam-date", type=date.fromisoformat, required=True)
    start.add_argument("--daily-minutes", type=int, required=True)
    start.add_argument("--on", type=date.fromisoformat, help="建档日，默认本机日期")

    show = commands.add_parser("show", help="回访或查看指定版本的计划")
    show.add_argument("profile_id")
    show.add_argument("--on", type=date.fromisoformat, help="回访日，默认本机日期")
    show.add_argument("--version", type=int)
    show.add_argument("--explain", action="store_true", help="调用已配置的模型解释计划摘要")

    feedback = commands.add_parser("feedback", help="记录自报反馈并调整计划")
    feedback.add_argument("profile_id")
    feedback.add_argument("--event-id", required=True, help="同一反馈重试时复用原 ID")
    feedback.add_argument("--focus", required=True)
    feedback.add_argument("--result", choices=RESULTS, required=True)
    feedback.add_argument("--minutes", type=int, required=True)
    feedback.add_argument("--on", type=date.fromisoformat, help="学习发生日，默认本机日期")
    return parser


def dispatch(agent: Agent, args: argparse.Namespace) -> dict:
    if args.command == "import-material":
        return agent.import_material(MaterialRequest(args.source, args.review))
    if args.command == "material":
        return agent.store.material(args.material_id, args.evidence)
    on = args.on or date.today()
    if args.command == "start":
        return agent.start(StartRequest(
            args.material_id, args.title, args.goal, on, args.exam_date, args.daily_minutes,
        ))
    if args.command == "feedback":
        return agent.submit_feedback(args.profile_id, StudyEvent(
            args.event_id, on, args.focus, args.result, args.minutes,
        ))
    report = agent.show(args.profile_id, on, args.version)
    if args.explain:
        try:
            gateway = ModelGateway.from_settings(ModelSettings.from_env())
        except InputError:
            logger.warning("model_configuration_invalid")
            report["model"] = {"status": "unavailable", "code": "configuration"}
        else:
            report["model"] = gateway.explain(ModelRequest.from_report(report))
    return report


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")
    try:
        args = build_parser().parse_args(argv)
        with closing(Store(args.db)) as store:
            result = dispatch(Agent(store), args)
    except InputError as error:
        print(encode({"error": "invalid_input", "message": str(error)}), file=sys.stderr)
        return 2
    except SkillError as error:
        print(encode({"error": "skill_failed", "message": str(error)}), file=sys.stderr)
        return 1
    except (sqlite3.Error, OSError) as error:
        logger.error("local_storage_failure error_type=%s", type(error).__name__)
        print(encode({"error": "storage_failure", "message": "本地存储操作失败"}), file=sys.stderr)
        return 1
    print(encode(result))
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    raise SystemExit(main())
