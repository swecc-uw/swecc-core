import argparse
import asyncio
import os
import sys
from pathlib import Path

import httpx
from evals.cases import CASES_PATH, load_cases
from evals.openrouter import OpenRouter
from evals.pipeline import ask_all
from evals.provider import ModelId
from evals.report import grade, render, summarize
from evals.runner import Run, run

RESULTS = Path(__file__).parent / "results"


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m evals")
    parser.add_argument("--cases", type=Path, default=CASES_PATH)
    commands = parser.add_subparsers(dest="command", required=True)
    run_command = commands.add_parser("run", help="ask every model every case and save the answers")
    run_command.add_argument("--models", nargs="+", required=True)
    run_command.add_argument("--repeats", type=int, default=3)
    run_command.add_argument("--out", type=Path, default=RESULTS / "run.json")
    ask_command = commands.add_parser(
        "ask", help="put every case to the real knowledge service, once per model"
    )
    ask_command.add_argument("--models", nargs="+", required=True)
    ask_command.add_argument("--repeats", type=int, default=3)
    ask_command.add_argument("--out", type=Path, default=RESULTS / "ask.json")
    ask_command.add_argument(
        "--pooled",
        action="store_true",
        help="search every case's messages for each question, not only the case's own",
    )
    report_command = commands.add_parser("report", help="grade saved answers and write the report")
    report_command.add_argument("run", type=Path, nargs="?", default=RESULTS / "run.json")
    report_command.add_argument("--out", type=Path, default=RESULTS / "report.html")
    return parser


async def _run(arguments: argparse.Namespace) -> None:
    api_key = os.environ.get("OPENROUTER_API_KEY")
    if not api_key:
        sys.exit("OPENROUTER_API_KEY is not set")
    async with httpx.AsyncClient(timeout=httpx.Timeout(120)) as client:
        provider = OpenRouter(client, api_key)
        models = tuple(ModelId(model) for model in arguments.models)
        cases = load_cases(arguments.cases)
        if arguments.command == "ask":
            log = arguments.out.with_suffix(".service.log")
            result = await ask_all(
                provider, models, cases, arguments.repeats, arguments.pooled, log
            )
        else:
            result = await run(provider, models, cases, arguments.repeats)
    arguments.out.parent.mkdir(parents=True, exist_ok=True)
    arguments.out.write_text(result.model_dump_json(indent=2) + "\n")
    print(f"saved {len(result.attempts)} attempts to {arguments.out}")
    _print_ranking(result, arguments.cases)


def _report(arguments: argparse.Namespace) -> None:
    result = Run.model_validate_json(arguments.run.read_bytes())
    arguments.out.parent.mkdir(parents=True, exist_ok=True)
    arguments.out.write_text(render(result, load_cases(arguments.cases)))
    _print_ranking(result, arguments.cases)
    print(f"report written to {arguments.out}")


def _print_ranking(result: Run, cases: Path) -> None:
    print(f"{'model':<38}{'passed':>8}{'score':>7}{'first token':>13}{'total':>9}{'reasoning':>11}")
    for summary in summarize(grade(result, load_cases(cases))):
        first = summary.median_first_token_seconds
        total = summary.median_total_seconds
        print(
            f"{summary.model:<38}{f'{summary.passed}/{summary.attempts}':>8}"
            f"{summary.mean_score:>7.0%}"
            f"{'n/a' if first is None else f'{first:.2f} s':>13}"
            f"{'n/a' if total is None else f'{total:.2f} s':>9}"
            f"{summary.reasoning:>11}"
        )


def main() -> None:
    arguments = _parser().parse_args()
    if arguments.command in ("run", "ask"):
        asyncio.run(_run(arguments))
    else:
        _report(arguments)


main()
