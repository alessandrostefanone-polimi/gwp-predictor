"""Acquire reproducible public benchmark artifacts from a source adapter."""

import hashlib
import json
import time
from datetime import datetime, timezone
from pathlib import Path

from epd_benchmark.adapters.base import BenchmarkSource
from epd_benchmark.models import BenchmarkManifest, ManifestEntry, SourceRecord


def _write_json(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def _relative(path: Path, root: Path) -> str:
    return path.resolve().relative_to(root.resolve()).as_posix()


def _fallback_record(source: BenchmarkSource, summary: dict) -> SourceRecord:
    record_id = str(summary.get("uuid", "unknown"))
    compliance = " ".join(
        str(item.get("name", ""))
        for item in summary.get("compliance", [])
        if isinstance(item, dict)
    ).casefold()
    profile = "en15804-a1" if "15804+a1" in compliance else "en15804-a2-ef30"
    return SourceRecord(
        source=source.name,
        record_id=record_id,
        name=str(summary.get("name") or record_id),
        version=str(summary.get("version")) if summary.get("version") else None,
        registration_number=summary.get("regNo"),
        owner=summary.get("owner"),
        profile=profile,
        dataset_url=f"{source.endpoint}/processes/{record_id}",
        attribution="Official public digital EPD source",
    )


def fetch_benchmark(
    source: BenchmarkSource,
    workspace: Path,
    *,
    limit: int,
    start_index: int = 0,
    request_delay: float = 0.25,
    force: bool = False,
) -> BenchmarkManifest:
    """Fetch official JSON/PDF pairs and write a portable acquisition manifest."""

    workspace = workspace.expanduser().resolve()
    workspace.mkdir(parents=True, exist_ok=True)
    entries: list[ManifestEntry] = []
    for summary in source.list_records(limit, start_index):
        record_id = str(summary.get("uuid", ""))
        record_dir = workspace / "raw" / source.name / record_id
        dataset_path = record_dir / "dataset.json"
        try:
            if dataset_path.exists() and not force:
                dataset = json.loads(dataset_path.read_text(encoding="utf-8"))
            else:
                dataset = source.fetch_dataset(record_id)
                _write_json(dataset_path, dataset)
            record = source.build_record(summary, dataset)
        except Exception as exc:
            record = _fallback_record(source, summary)
            entries.append(
                ManifestEntry(
                    record=record,
                    dataset_path=_relative(dataset_path, workspace),
                    fetch_status="download_failed",
                    error=f"Digital dataset retrieval failed: {exc}",
                )
            )
            time.sleep(request_delay)
            continue

        if not record.pdf_url:
            entries.append(
                ManifestEntry(
                    record=record,
                    dataset_path=_relative(dataset_path, workspace),
                    fetch_status="missing_pdf",
                    error="The official digital record does not expose a PDF URL.",
                )
            )
            time.sleep(request_delay)
            continue

        url_key = hashlib.sha256(record.pdf_url.encode("utf-8")).hexdigest()
        pdf_path = workspace / "pdf-cache" / f"{url_key}.pdf"
        try:
            if pdf_path.exists() and not force:
                pdf_hash = _sha256(pdf_path)
            else:
                pdf_hash = source.download_pdf(record.pdf_url, pdf_path)
            status = "ready"
            error = None
        except Exception as exc:
            pdf_hash = None
            status = "download_failed"
            error = f"Official PDF download failed: {exc}"
        entries.append(
            ManifestEntry(
                record=record,
                dataset_path=_relative(dataset_path, workspace),
                pdf_path=_relative(pdf_path, workspace) if pdf_path.exists() else None,
                pdf_sha256=pdf_hash,
                fetch_status=status,
                error=error,
            )
        )
        time.sleep(request_delay)

    manifest = BenchmarkManifest(
        created_at=datetime.now(timezone.utc),
        source=source.name,
        source_endpoint=source.endpoint,
        requested_limit=limit,
        start_index=start_index,
        entries=entries,
    )
    (workspace / "manifest.json").write_text(
        manifest.model_dump_json(indent=2) + "\n", encoding="utf-8"
    )
    return manifest
