"""CLI for acquiring and evaluating public EPD benchmark samples."""

import argparse
import sys
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path

from epd_benchmark.adapters import EpdItalyAdapter
from epd_benchmark.ingest import fetch_benchmark
from epd_benchmark.models import EvaluationRun, ToleranceConfig
from epd_benchmark.reporting import generate_report
from epd_benchmark.runner import evaluate_benchmark


def _positive_int(value: str) -> int:
    parsed = int(value)
    if parsed < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return parsed


def _nonnegative_int(value: str) -> int:
    parsed = int(value)
    if parsed < 0:
        raise argparse.ArgumentTypeError("must not be negative")
    return parsed


def _nonnegative_float(value: str) -> float:
    parsed = float(value)
    if parsed < 0:
        raise argparse.ArgumentTypeError("must not be negative")
    return parsed


def _nonnegative_decimal(value: str) -> Decimal:
    try:
        parsed = Decimal(value)
    except InvalidOperation as exc:
        raise argparse.ArgumentTypeError("must be a decimal number") from exc
    if parsed < 0:
        raise argparse.ArgumentTypeError("must not be negative")
    return parsed


def _adapter(name: str, timeout: float):
    if name == "epditaly":
        return EpdItalyAdapter(timeout=timeout)
    raise ValueError(f"Unsupported source: {name}")


def _add_fetch_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--source", choices=("epditaly",), default="epditaly")
    parser.add_argument("--workspace", type=Path, default=Path("benchmark-data"))
    parser.add_argument("--limit", type=_positive_int, default=10)
    parser.add_argument("--start-index", type=_nonnegative_int, default=0)
    parser.add_argument("--request-delay", type=_nonnegative_float, default=0.25)
    parser.add_argument("--timeout", type=float, default=60)
    parser.add_argument("--force-download", action="store_true")


def _add_evaluate_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--workspace", type=Path, default=Path("benchmark-data"))
    parser.add_argument("--run-id")
    parser.add_argument(
        "--absolute-tolerance",
        type=_nonnegative_decimal,
        default=Decimal("0.000001"),
    )
    parser.add_argument("--relative-tolerance", type=_nonnegative_decimal, default=Decimal("0.001"))
    parser.add_argument("--no-rounding-tolerance", action="store_true")
    parser.add_argument(
        "--profile",
        dest="profile_mode",
        choices=("source", "auto", "en15804-a1", "en15804-a2-ef30", "en15804-a2-ef31"),
        default="source",
    )
    parser.add_argument("--ocr", choices=("auto", "on", "off"), default="auto")
    parser.add_argument("--workers", type=_positive_int, default=1)
    parser.add_argument("--force-extraction", action="store_true")
    parser.add_argument(
        "--product-adjudicator",
        choices=("none", "ollama"),
        default="none",
        help="Use a value-free local LLM only after deterministic product alignment abstains.",
    )
    parser.add_argument("--product-adjudicator-model", default="qwen3.5:4b")
    parser.add_argument(
        "--ollama-endpoint",
        default="http://127.0.0.1:11434/api/chat",
        help="Local Ollama chat endpoint; non-local URLs are rejected.",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="epd-benchmark",
        description="Evaluate EPD PDF extraction against official digital EPD records.",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    experiment = commands.add_parser("experiment", help="Run a frozen matrix of extraction conditions")
    experiment.add_argument("--workspace", type=Path, default=Path("benchmark-data"))
    experiment.add_argument("--config", type=Path, required=True)
    experiment.add_argument("--experiment-id", required=True)
    experiment.add_argument("--conditions", nargs="+", help="Run only the named conditions")
    experiment.add_argument("--workers", type=_positive_int, default=1)
    experiment.add_argument("--dry-run", action="store_true", help="Validate and print the plan without extracting")
    oracle = commands.add_parser(
        "oracle-replay", help="Replay a manual identity map as an oracle diagnostic"
    )
    oracle.add_argument("run_dir", type=Path)
    oracle.add_argument("--header-map", type=Path, required=True)
    oracle.add_argument("--output-dir", type=Path, required=True)
    fetch = commands.add_parser("fetch", help="Download official public dataset/PDF pairs")
    _add_fetch_options(fetch)
    evaluate = commands.add_parser("evaluate", help="Run extraction and compare values")
    _add_evaluate_options(evaluate)
    report = commands.add_parser("report", help="Regenerate reports for an existing run")
    report.add_argument("run_dir", type=Path)
    run = commands.add_parser("run", help="Fetch, evaluate, and report")
    _add_fetch_options(run)
    run.add_argument("--run-id")
    run.add_argument("--absolute-tolerance", type=_nonnegative_decimal, default=Decimal("0.000001"))
    run.add_argument("--relative-tolerance", type=_nonnegative_decimal, default=Decimal("0.001"))
    run.add_argument("--no-rounding-tolerance", action="store_true")
    run.add_argument(
        "--profile",
        dest="profile_mode",
        choices=("source", "auto", "en15804-a1", "en15804-a2-ef30", "en15804-a2-ef31"),
        default="source",
    )
    run.add_argument("--ocr", choices=("auto", "on", "off"), default="auto")
    run.add_argument("--workers", type=_positive_int, default=1)
    run.add_argument("--force-extraction", action="store_true")
    run.add_argument("--product-adjudicator", choices=("none", "ollama"), default="none")
    run.add_argument("--product-adjudicator-model", default="qwen3.5:4b")
    run.add_argument("--ollama-endpoint", default="http://127.0.0.1:11434/api/chat")
    return parser


def _run_id(value: str | None) -> str:
    return value or datetime.now(timezone.utc).strftime("run-%Y%m%dT%H%M%SZ")


def _tolerance(args) -> ToleranceConfig:
    return ToleranceConfig(
        absolute=args.absolute_tolerance,
        relative=args.relative_tolerance,
        use_pdf_rounding=not args.no_rounding_tolerance,
    )


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.command == "experiment":
            import json

            from epd_benchmark.experiments import load_experiment_config, run_experiment

            result = run_experiment(
                args.workspace, load_experiment_config(args.config),
                experiment_id=args.experiment_id, workers=args.workers,
                conditions=args.conditions, dry_run=args.dry_run,
            )
            if args.dry_run:
                print(json.dumps(result, indent=2))
            else:
                print(f"Experiment report: {Path(result['directory']) / 'report.md'}")
                for name, summary in result["summary"]["conditions"].items():
                    print(f"{name}: {summary['records_evaluated']}/{summary['records_total']} records evaluated")
            return 0
        if args.command == "oracle-replay":
            from epd_benchmark.oracle import replay_oracle

            run = replay_oracle(args.run_dir, args.header_map, args.output_dir)
            generate_report(run, args.output_dir)
            print(f"ORACLE DIAGNOSTIC: {args.output_dir / 'reports' / 'report.html'}")
            return 0
        if args.command in {"fetch", "run"}:
            adapter = _adapter(args.source, args.timeout)
            print(f"Using official source: {adapter.endpoint}", file=sys.stderr)
            print(
                "Downloaded source artifacts remain local and are excluded from Git.",
                file=sys.stderr,
            )
            manifest = fetch_benchmark(
                adapter,
                args.workspace,
                limit=args.limit,
                start_index=args.start_index,
                request_delay=args.request_delay,
                force=args.force_download,
            )
            ready = sum(entry.fetch_status == "ready" for entry in manifest.entries)
            print(f"Fetched {ready}/{len(manifest.entries)} usable PDF/dataset pairs.")
            if args.command == "fetch":
                return 0 if ready else 4
        if args.command in {"evaluate", "run"}:
            run, run_dir = evaluate_benchmark(
                args.workspace,
                run_id=_run_id(args.run_id),
                tolerance=_tolerance(args),
                profile_mode=args.profile_mode,
                ocr=args.ocr,
                workers=args.workers,
                force=args.force_extraction,
                product_adjudicator=args.product_adjudicator,
                product_adjudicator_model=args.product_adjudicator_model,
                ollama_endpoint=args.ollama_endpoint,
            )
            summary = generate_report(run, run_dir)
            print(f"Report: {run_dir / 'reports' / 'report.html'}")
            print(
                f"Records with extraction errors: {summary['records_with_errors']}/"
                f"{summary['records_evaluated']}; Unverified PDF/database differences: "
                f"{summary['records_with_inconsistencies']} records, "
                f"{summary['numeric_inconsistencies']} cells"
            )
            return 0
        run_dir = args.run_dir.expanduser().resolve()
        run = EvaluationRun.model_validate_json((run_dir / "run.json").read_text(encoding="utf-8"))
        generate_report(run, run_dir)
        print(f"Report: {run_dir / 'reports' / 'report.html'}")
        return 0
    except Exception as exc:  # Present a stable CLI error for source and backend failures.
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
