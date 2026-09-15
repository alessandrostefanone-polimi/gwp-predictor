"""Cached and optionally parallel benchmark execution."""

import json
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime, timezone
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

from epd_benchmark.adapters import EpdItalyAdapter
from epd_benchmark.adjudication import OllamaProductAdjudicator
from epd_benchmark.comparison import compare_extraction
from epd_benchmark.models import (
    BenchmarkManifest,
    EvaluationRun,
    ManifestEntry,
    RecordEvaluation,
    ToleranceConfig,
)
from epd_extractor import extract_epd
from epd_extractor.models import DocumentExtraction


def _adapter(name: str):
    if name == "epditaly":
        return EpdItalyAdapter()
    raise ValueError(f"Unsupported benchmark source: {name}")


def _package_version() -> str:
    try:
        return version("epd-extractor")
    except PackageNotFoundError:
        return "development"


def _evaluate_entry(payload: dict) -> RecordEvaluation:
    workspace = Path(payload["workspace"])
    run_dir = Path(payload["run_dir"])
    entry = ManifestEntry.model_validate(payload["entry"])
    tolerance = ToleranceConfig.model_validate(payload["tolerance"])
    record_dir = run_dir / "records" / entry.record.record_id
    record_dir.mkdir(parents=True, exist_ok=True)
    if entry.fetch_status != "ready" or not entry.pdf_path:
        return RecordEvaluation(
            record=entry.record,
            status="normalization_failed",
            pdf_path=entry.pdf_path,
            pdf_sha256=entry.pdf_sha256,
            error=entry.error or "Source artifacts are not ready.",
        )

    try:
        dataset = json.loads((workspace / entry.dataset_path).read_text(encoding="utf-8"))
        expected, warnings = _adapter(entry.record.source).normalize_ground_truth(
            entry.record, dataset
        )
        if not expected:
            raise ValueError("No supported ILCD+EPD values were found in the digital record.")
        (record_dir / "expected.json").write_text(
            json.dumps(
                [item.model_dump(mode="json") for item in expected],
                ensure_ascii=False,
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
    except Exception as exc:
        return RecordEvaluation(
            record=entry.record,
            status="normalization_failed",
            pdf_path=entry.pdf_path,
            pdf_sha256=entry.pdf_sha256,
            error=str(exc),
        )

    extraction_path = record_dir / "extraction.json"
    extraction_cache = (
        run_dir / "extractions" / f"{entry.pdf_sha256 or entry.record.record_id}.json"
    )
    try:
        if extraction_path.exists() and not payload["force"]:
            extraction = DocumentExtraction.model_validate_json(
                extraction_path.read_text(encoding="utf-8")
            )
        elif extraction_cache.exists():
            extraction = DocumentExtraction.model_validate_json(
                extraction_cache.read_text(encoding="utf-8")
            )
        else:
            requested_profile = (
                entry.record.profile
                if payload["profile_mode"] == "source"
                else payload["profile_mode"]
            )
            extraction = extract_epd(
                workspace / entry.pdf_path,
                profile=requested_profile,
                ocr=payload["ocr"],
            )
            extraction_cache.parent.mkdir(parents=True, exist_ok=True)
            extraction_cache.write_text(
                extraction.model_dump_json(indent=2) + "\n", encoding="utf-8"
            )
        if extraction.evaluation_mode != "automated":
            raise ValueError("Oracle extractions cannot be reused in an automated run.")
        extraction_path.write_text(extraction.model_dump_json(indent=2) + "\n", encoding="utf-8")
        if not extraction.results:
            return RecordEvaluation(
                record=entry.record,
                status="extraction_failed",
                pdf_path=entry.pdf_path,
                pdf_sha256=entry.pdf_sha256,
                extraction_path=extraction_path.relative_to(run_dir).as_posix(),
                warnings=warnings + extraction.warnings,
                error="No ILCD+EPD indicators were extracted from the PDF.",
            )
    except Exception as exc:
        return RecordEvaluation(
            record=entry.record,
            status="extraction_failed",
            pdf_path=entry.pdf_path,
            pdf_sha256=entry.pdf_sha256,
            extraction_path=extraction_path.relative_to(run_dir).as_posix(),
            warnings=warnings,
            error=str(exc),
        )

    evaluation = compare_extraction(
        entry.record,
        expected,
        extraction,
        tolerance,
        pdf_path=entry.pdf_path,
        pdf_sha256=entry.pdf_sha256,
        extraction_path=extraction_path.relative_to(run_dir).as_posix(),
        warnings=warnings,
        product_adjudicator=(
            OllamaProductAdjudicator(
                model=payload["product_adjudicator_model"],
                endpoint=payload["ollama_endpoint"],
                cache_dir=run_dir / "alignments",
            )
            if payload["product_adjudicator"] == "ollama"
            else None
        ),
    )
    evaluation.extraction = None
    (record_dir / "comparison.json").write_text(
        evaluation.model_dump_json(indent=2) + "\n", encoding="utf-8"
    )
    return evaluation


def evaluate_benchmark(
    workspace: Path,
    *,
    run_id: str,
    tolerance: ToleranceConfig,
    profile_mode: str = "source",
    ocr: str = "auto",
    workers: int = 1,
    force: bool = False,
    product_adjudicator: str = "none",
    product_adjudicator_model: str = "qwen3.5:4b",
    ollama_endpoint: str = "http://127.0.0.1:11434/api/chat",
) -> tuple[EvaluationRun, Path]:
    """Evaluate every ready manifest entry and save a reproducible run."""

    workspace = workspace.expanduser().resolve()
    manifest_path = workspace / "manifest.json"
    manifest = BenchmarkManifest.model_validate_json(manifest_path.read_text(encoding="utf-8"))
    run_dir = workspace / "runs" / run_id
    if (run_dir / "run.json").exists():
        previous = EvaluationRun.model_validate_json(
            (run_dir / "run.json").read_text(encoding="utf-8")
        )
        if previous.evaluation_mode != "automated":
            raise ValueError("An oracle run cannot be overwritten by automated evaluation.")
    run_dir.mkdir(parents=True, exist_ok=True)
    extraction_cache = run_dir / "extractions"
    if force and extraction_cache.exists():
        for cached in extraction_cache.glob("*.json"):
            cached.unlink()
    payloads = [
        {
            "workspace": str(workspace),
            "run_dir": str(run_dir),
            "entry": entry.model_dump(mode="json"),
            "tolerance": tolerance.model_dump(mode="json"),
            "profile_mode": profile_mode,
            "ocr": ocr,
            "force": force,
            "product_adjudicator": product_adjudicator,
            "product_adjudicator_model": product_adjudicator_model,
            "ollama_endpoint": ollama_endpoint,
        }
        for entry in manifest.entries
    ]
    if workers > 1:
        with ProcessPoolExecutor(max_workers=workers) as executor:
            records = list(executor.map(_evaluate_entry, payloads))
    else:
        records = [_evaluate_entry(payload) for payload in payloads]
    run = EvaluationRun(
        run_id=run_id,
        created_at=datetime.now(timezone.utc),
        source_manifest=str(manifest_path),
        extractor_version=_package_version(),
        profile_mode=profile_mode,
        ocr=ocr,
        product_adjudicator=product_adjudicator,
        product_adjudicator_model=(
            product_adjudicator_model if product_adjudicator == "ollama" else None
        ),
        tolerance=tolerance,
        records=records,
    )
    (run_dir / "run.json").write_text(run.model_dump_json(indent=2) + "\n", encoding="utf-8")
    return run, run_dir
