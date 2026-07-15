"""Command-line interface for EPD PDF extraction."""

import argparse
import json
import sys
from pathlib import Path

from pydantic import ValidationError

from .models import ExtractionOptions
from .pipeline import extract_epd


def build_parser() -> argparse.ArgumentParser:
    """Create the CLI argument parser."""

    parser = argparse.ArgumentParser(
        prog="epd-extract",
        description="Extract ILCD+EPD indicators from an EPD PDF document.",
    )
    parser.add_argument("pdf", type=Path, help="Path to the input PDF")
    parser.add_argument("-o", "--output", type=Path, help="Write JSON to this file")
    parser.add_argument("--pretty", action="store_true", help="Pretty-print JSON")
    parser.add_argument(
        "--profile",
        default="auto",
        choices=("auto", "en15804-a1", "en15804-a2-ef30", "en15804-a2-ef31"),
    )
    parser.add_argument("--ocr", default="auto", choices=("auto", "on", "off"))
    parser.add_argument("--no-fallback", action="store_true")
    parser.add_argument("--debug-dir", type=Path)
    return parser


def main(argv: list[str] | None = None) -> int:
    """Run the extractor and return a process exit code."""

    args = build_parser().parse_args(argv)
    try:
        options = ExtractionOptions(
            profile=args.profile,
            ocr=args.ocr,
            include_fallback=not args.no_fallback,
            debug_dir=args.debug_dir,
        )
        extraction = extract_epd(args.pdf, options)
    except (FileNotFoundError, ValueError, ValidationError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:  # Docling/backend errors need a stable CLI failure code.
        print(f"conversion failed: {exc}", file=sys.stderr)
        return 3

    payload = json.dumps(
        extraction.model_dump(mode="json"),
        ensure_ascii=False,
        indent=2 if args.pretty else None,
    )
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(payload + "\n", encoding="utf-8")
    else:
        print(payload)
    return 0 if extraction.results else 4


if __name__ == "__main__":
    raise SystemExit(main())

