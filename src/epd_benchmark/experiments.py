"""Configurable paired ablations with frozen inputs and condition-specific runs."""

import csv
import json
import re
from collections import Counter
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .models import BenchmarkManifest, EvaluationRun, ExtractionFeatures, ToleranceConfig
from .reporting import generate_report
from .reproducibility import file_sha256, freeze_json, runtime_versions, source_fingerprint
from .runner import evaluate_benchmark

SAFE_ID = r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,79}$"


class ExperimentCondition(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(pattern=SAFE_ID)
    description: str = ""
    enabled: bool = True
    backend: Literal["pipeline", "external_json"] = "pipeline"
    features: ExtractionFeatures | None = None
    external_extractions_dir: Path | None = None
    product_adjudicator: Literal["none", "ollama"] = "none"
    product_adjudicator_model: str = "qwen3.5:4b"

    @model_validator(mode="after")
    def validate_backend(self):
        if self.backend == "pipeline":
            if self.external_extractions_dir is not None:
                raise ValueError("A pipeline condition cannot specify external_extractions_dir.")
            self.features = self.features or ExtractionFeatures()
        elif self.features is not None or self.external_extractions_dir is None:
            raise ValueError(
                "external_json requires external_extractions_dir and has no pipeline features."
            )
        return self


class ExperimentConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    schema_version: Literal["1"] = "1"
    profile_mode: Literal["auto", "source", "en15804-a1", "en15804-a2-ef30", "en15804-a2-ef31"] = (
        "auto"
    )
    ocr: Literal["auto", "on", "off"] = "auto"
    tolerance: ToleranceConfig = Field(default_factory=ToleranceConfig)
    ollama_endpoint: str = "http://127.0.0.1:11434/api/chat"
    conditions: list[ExperimentCondition] = Field(min_length=1)

    @model_validator(mode="after")
    def validate_conditions(self):
        names = [condition.name for condition in self.conditions]
        if len(names) != len(set(names)):
            raise ValueError("Condition names must be unique.")
        if self.tolerance.absolute < 0 or self.tolerance.relative < 0:
            raise ValueError("Tolerances must be nonnegative.")
        return self


def load_experiment_config(path: Path) -> ExperimentConfig:
    config = ExperimentConfig.model_validate_json(path.read_text(encoding="utf-8"))
    for condition in config.conditions:
        if condition.external_extractions_dir is not None:
            directory = condition.external_extractions_dir.expanduser()
            condition.external_extractions_dir = (
                directory if directory.is_absolute() else path.resolve().parent / directory
            ).resolve()
    return config


def _input_fingerprints(workspace: Path, manifest: BenchmarkManifest) -> dict:
    inputs = {}
    for entry in manifest.entries:
        for relative in (entry.dataset_path, entry.pdf_path):
            if relative is None or relative in inputs:
                continue
            path = workspace / relative
            inputs[relative] = file_sha256(path) if path.is_file() else None
        if entry.fetch_status == "ready" and entry.pdf_path:
            actual = inputs[entry.pdf_path]
            if not entry.pdf_sha256:
                raise ValueError(f"Ready record {entry.record.record_id} has no PDF SHA-256.")
            if actual is not None and actual != entry.pdf_sha256:
                raise ValueError(f"PDF content differs from its manifest hash: {entry.pdf_path}")
    return inputs


def _counts(record) -> dict:
    statuses = Counter(diff.status for diff in record.diffs)
    return {
        "status": record.status,
        "agreeing": sum(
            statuses[s] for s in ("match_exact", "match_within_tolerance", "match_status")
        ),
        "missing": statuses["missing_extraction"],
        "publication_unknown": statuses["publication_unknown"],
        "numeric_differences": statuses["numeric_mismatch"],
        "represented_by_aggregate": statuses["represented_by_aggregate"],
        "error": record.error,
    }


def _write_comparison(directory: Path, runs: dict[str, tuple[EvaluationRun, dict]]) -> dict:
    summary = {
        "metric_interpretation": "Automated PDF/database agreement, not human-reference extraction accuracy.",
        "conditions": {name: result for name, (_, result) in runs.items()},
    }
    (directory / "summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    records = {
        name: {r.record.record_id: r for r in run.records} for name, (run, _) in runs.items()
    }
    ids = list(next(iter(records.values())))
    base_fields = ["record_id", "pdf_sha256"]
    metrics = [
        "status",
        "agreeing",
        "missing",
        "publication_unknown",
        "numeric_differences",
        "represented_by_aggregate",
        "error",
    ]
    fields = base_fields + [f"{name}.{metric}" for name in runs for metric in metrics]
    with (directory / "paired-records.csv").open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        for identity in ids:
            reference = next(iter(records.values()))[identity]
            row = {"record_id": identity, "pdf_sha256": reference.pdf_sha256}
            for name in runs:
                row.update(
                    {
                        f"{name}.{key}": value
                        for key, value in _counts(records[name][identity]).items()
                    }
                )
            writer.writerow(row)
    # Use the existing report's unique-PDF aggregation: records sharing one PDF
    # must not be presented as independent documents.
    with (directory / "paired-pdfs.csv").open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=["condition", "pdf_id", "details_json"])
        writer.writeheader()
        for name, (_, report) in runs.items():
            for pdf in report["unique_pdf_level"]["pdfs"]:
                writer.writerow(
                    {
                        "condition": name,
                        "pdf_id": pdf["pdf_id"],
                        "details_json": json.dumps(pdf, ensure_ascii=False),
                    }
                )
    lines = [
        "# Modular extraction experiment",
        "",
        summary["metric_interpretation"],
        "",
        "| Condition | Evaluated records | Missing | Unknown publication | Numeric differences |",
        "|---|---:|---:|---:|---:|",
    ]
    for name, (run, report) in runs.items():
        statuses = Counter(diff.status for record in run.records for diff in record.diffs)
        lines.append(
            f"| {name} | {report['records_evaluated']}/{report['records_total']} | "
            f"{statuses['missing_extraction']} | {statuses['publication_unknown']} | "
            f"{statuses['numeric_mismatch']} |"
        )
    lines.extend(
        [
            "",
            "Failed/abstained records remain in the paired files; their empty diffs are not successes.",
            "",
            "## Per-condition reports",
            "",
        ]
    )
    for name, (run, _) in runs.items():
        lines.append(f"- [{name}](../../runs/{run.run_id}/reports/report.html)")
    (directory / "report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return summary


def run_experiment(
    workspace: Path,
    config: ExperimentConfig,
    *,
    experiment_id: str,
    workers: int = 1,
    conditions: list[str] | None = None,
    dry_run: bool = False,
) -> dict:
    """Run identical samples/settings through explicitly selected extraction conditions."""
    if not re.fullmatch(SAFE_ID, experiment_id):
        raise ValueError(
            "experiment_id must be a simple name of 1-80 letters, digits, '.', '_' or '-'."
        )
    if workers < 1:
        raise ValueError("workers must be positive")
    workspace = workspace.expanduser().resolve()
    manifest_path = workspace / "manifest.json"
    manifest = BenchmarkManifest.model_validate_json(manifest_path.read_text(encoding="utf-8"))
    record_ids = [entry.record.record_id for entry in manifest.entries]
    if len(record_ids) != len(set(record_ids)):
        raise ValueError("Manifest contains duplicate record IDs.")
    requested = (
        conditions if conditions is not None else [c.name for c in config.conditions if c.enabled]
    )
    if not requested or len(requested) != len(set(requested)):
        raise ValueError("Select at least one condition, without duplicate names.")
    unknown = set(requested) - {c.name for c in config.conditions}
    if unknown:
        raise ValueError(f"Unknown conditions: {sorted(unknown)}")
    selected = [c for c in config.conditions if c.name in requested]
    fingerprints = _input_fingerprints(workspace, manifest)
    external = {}
    for condition in selected:
        if condition.backend != "external_json":
            continue
        external[condition.name] = {
            entry.pdf_sha256: file_sha256(path) if path.is_file() else None
            for entry in manifest.entries
            if entry.fetch_status == "ready" and entry.pdf_sha256
            for path in [condition.external_extractions_dir / f"{entry.pdf_sha256}.json"]
        }
    snapshot = {
        "experiment_id": experiment_id,
        "config": config.model_dump(mode="json"),
        "conditions": [c.name for c in selected],
        "manifest_sha256": file_sha256(manifest_path),
        "input_files": fingerprints,
        "external_files": external,
        "source_sha256": source_fingerprint(),
        "runtime": runtime_versions(),
        "workers": workers,
    }
    directory = workspace / "experiments" / experiment_id
    plan = {
        "directory": str(directory),
        "records": len(manifest.entries),
        "unique_pdfs": len({e.pdf_sha256 for e in manifest.entries if e.pdf_sha256}),
        "conditions": [
            {
                "name": c.name,
                "backend": c.backend,
                "features": c.features.model_dump() if c.features else None,
                "run_id": f"{experiment_id}--{c.name}",
            }
            for c in selected
        ],
        "missing_external_files": {
            name: [key for key, value in files.items() if value is None]
            for name, files in external.items()
        },
    }
    if dry_run:
        if (directory / "experiment.json").exists():
            freeze_json(directory / "experiment.json", snapshot)
        return plan
    if any(plan["missing_external_files"].values()):
        raise ValueError("External baseline files are missing; inspect --dry-run before executing.")
    freeze_json(directory / "experiment.json", snapshot)
    runs = {}
    for condition in selected:
        print(f"Experiment {experiment_id}: starting {condition.name}", flush=True)
        run, run_dir = evaluate_benchmark(
            workspace,
            run_id=f"{experiment_id}--{condition.name}",
            tolerance=config.tolerance,
            profile_mode=config.profile_mode,
            ocr=config.ocr,
            workers=workers,
            extraction_features=condition.features,
            extraction_backend=condition.backend,
            external_extractions_dir=condition.external_extractions_dir,
            product_adjudicator=condition.product_adjudicator,
            product_adjudicator_model=condition.product_adjudicator_model,
            ollama_endpoint=config.ollama_endpoint,
            experiment_context={"experiment_id": experiment_id, "condition": condition.name},
        )
        report = generate_report(run, run_dir)
        runs[condition.name] = (run, report)
        # Save partial paired results after each completed condition; an identical
        # rerun resumes from the condition caches and completes the matrix.
        _write_comparison(directory, runs)
    return {**plan, "summary": _write_comparison(directory, runs)}
