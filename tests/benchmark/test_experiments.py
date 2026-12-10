import csv
import json
from datetime import datetime, timezone
from types import SimpleNamespace as NS

import pytest

from epd_benchmark.cli import main
from epd_benchmark.experiments import ExperimentConfig, load_experiment_config, run_experiment
from epd_benchmark.models import (
    BenchmarkManifest,
    ExpectedValue,
    ExtractionFeatures,
    ManifestEntry,
    SourceRecord,
)
from epd_benchmark.reproducibility import file_sha256
from epd_extractor.indicators import IndicatorRegistry
from epd_extractor.models import DocumentExtraction, IndicatorResult, ModuleValue


def _extraction(pdf, features=None):
    features = features or {"table_continuation": True, "native_boundary_recovery": True}
    definition = IndicatorRegistry("en15804-a2-ef30").match("FW")
    count = 3 if features["native_boundary_recovery"] else 2
    values = [
        ModuleValue(module=f"A{i + 1}", value=i + 4, raw_value=str(i + 4)) for i in range(count)
    ]
    return DocumentExtraction(
        source_pdf=str(pdf),
        requested_profile="auto",
        detected_profile="en15804-a2",
        catalog_profile="en15804-a2-ef30",
        pdf_sha256=file_sha256(pdf),
        results=[
            IndicatorResult(
                indicator=definition,
                raw_label="FW",
                raw_unit="m3",
                values=values,
                page_no=1,
                table_index=0,
                orientation="row",
                source="table",
                confidence=0.9,
            )
        ]
        if features["table_continuation"]
        else [],
    )


@pytest.fixture
def sample(tmp_path, monkeypatch):
    pdf = tmp_path / "sample.pdf"
    pdf.write_bytes(b"synthetic PDF for orchestration tests")
    (tmp_path / "dataset.json").write_text("{}", encoding="utf-8")
    records = [
        SourceRecord(
            source="epditaly",
            record_id=f"record-{i}",
            name="Product Alpha",
            profile="en15804-a2-ef30",
            dataset_url="https://example.com/data",
            attribution="test",
        )
        for i in range(2)
    ]
    manifest = BenchmarkManifest(
        created_at=datetime.now(timezone.utc),
        source="epditaly",
        source_endpoint="https://example.com",
        requested_limit=2,
        start_index=0,
        entries=[
            ManifestEntry(
                record=record,
                dataset_path="dataset.json",
                pdf_path="sample.pdf",
                pdf_sha256=file_sha256(pdf),
                fetch_status="ready",
            )
            for record in records
        ],
    )
    (tmp_path / "manifest.json").write_text(manifest.model_dump_json(), encoding="utf-8")
    definition = IndicatorRegistry("en15804-a2-ef30").match("FW")
    expected = [
        ExpectedValue(
            indicator_code="FW",
            indicator_uuid=definition.uuid,
            raw_indicator="FW",
            module=f"A{i + 1}",
            unit="m3",
            value=i + 4,
            raw_value=str(i + 4),
        )
        for i in range(3)
    ]
    monkeypatch.setattr(
        "epd_benchmark.runner._adapter",
        lambda name: NS(normalize_ground_truth=lambda record, dataset: (expected, [])),
    )
    calls = []

    def extract(path, **kwargs):
        calls.append(kwargs)
        return _extraction(path, kwargs)

    monkeypatch.setattr("epd_benchmark.runner.extract_epd", extract)
    config = ExperimentConfig.model_validate(
        {
            "conditions": [
                {
                    "name": "base",
                    "features": {"table_continuation": False, "native_boundary_recovery": False},
                },
                {"name": "continuation", "features": {"native_boundary_recovery": False}},
                {"name": "native"},
            ]
        }
    )
    return tmp_path, pdf, config, calls


def test_paired_matrix_isolated_caches_shared_pdf_and_identical_resume(sample):
    workspace, _, config, calls = sample
    result = run_experiment(workspace, config, experiment_id="test")
    assert len(calls) == 3  # One extraction per condition, not one per record.
    assert [c["native_boundary_recovery"] for c in calls] == [False, False, True]
    summaries = result["summary"]["conditions"]
    assert summaries["base"]["records_extraction_failed"] == 2
    assert summaries["continuation"]["status_counts"]["missing_extraction"] == 2
    assert summaries["native"]["records_evaluated"] == 2
    directory = workspace / "experiments/test"
    assert (directory / "paired-records.csv").exists()
    assert (directory / "paired-pdfs.csv").exists()
    with (directory / "paired-pdfs.csv").open(newline="", encoding="utf-8") as stream:
        pdf_rows = list(csv.DictReader(stream))
    assert len(pdf_rows) == 3 and all(row["pdf_id"] for row in pdf_rows)
    assert "not human-reference extraction accuracy" in (directory / "report.md").read_text()
    assert len(list((workspace / "runs/test--native/extractions").glob("*.json"))) == 1
    run_experiment(workspace, config, experiment_id="test")
    assert len(calls) == 3


def test_dry_run_does_not_create_output_or_extract(sample):
    workspace, _, config, calls = sample
    result = run_experiment(workspace, config, experiment_id="plan", dry_run=True)
    assert result["unique_pdfs"] == 1 and result["records"] == 2
    assert not calls and not (workspace / "experiments").exists()


@pytest.mark.parametrize(
    "change", ["config", "dataset", "manifest", "code", "runtime", "selection"]
)
def test_resume_rejects_changed_experiment_inputs(sample, monkeypatch, change):
    workspace, _, config, _ = sample
    run_experiment(workspace, config, experiment_id="fixed")
    conditions = None
    if change == "config":
        config.ocr = "off"
    elif change == "dataset":
        (workspace / "dataset.json").write_text('{"changed":true}')
    elif change == "manifest":
        path = workspace / "manifest.json"
        path.write_text(path.read_text() + "\n")
    elif change == "code":
        monkeypatch.setattr("epd_benchmark.experiments.source_fingerprint", lambda: "different")
    elif change == "runtime":
        monkeypatch.setattr(
            "epd_benchmark.experiments.runtime_versions", lambda: {"python": "different"}
        )
    else:
        conditions = ["native"]
    with pytest.raises(ValueError, match="use a new ID"):
        run_experiment(workspace, config, experiment_id="fixed", conditions=conditions)


def test_invalid_pdf_hash_is_detected_before_any_extraction(sample):
    workspace, pdf, config, calls = sample
    pdf.write_bytes(b"modified PDF")
    with pytest.raises(ValueError, match="manifest hash"):
        run_experiment(workspace, config, experiment_id="invalid")
    assert not calls


def test_external_backend_contract_and_hash_validation(sample):
    workspace, pdf, _, calls = sample
    directory = workspace / "external"
    directory.mkdir()
    extraction = _extraction(pdf)
    path = directory / f"{file_sha256(pdf)}.json"
    path.write_text(extraction.model_dump_json(), encoding="utf-8")
    config = ExperimentConfig.model_validate(
        {
            "conditions": [
                {
                    "name": "external",
                    "backend": "external_json",
                    "external_extractions_dir": str(directory),
                }
            ]
        }
    )
    result = run_experiment(workspace, config, experiment_id="external-test")
    assert not calls
    assert result["summary"]["conditions"]["external"]["records_evaluated"] == 2
    extraction.pdf_sha256 = "0" * 64
    path.write_text(extraction.model_dump_json(), encoding="utf-8")
    with pytest.raises(ValueError, match="use a new ID"):
        run_experiment(workspace, config, experiment_id="external-test")
    result = run_experiment(workspace, config, experiment_id="external-bad-hash")
    assert result["summary"]["conditions"]["external"]["records_extraction_failed"] == 2


def test_external_missing_files_are_reported_in_plan_and_block_execution(sample):
    workspace, _, _, calls = sample
    config = ExperimentConfig.model_validate(
        {
            "conditions": [
                {
                    "name": "external",
                    "backend": "external_json",
                    "external_extractions_dir": str(workspace / "missing"),
                }
            ]
        }
    )
    plan = run_experiment(workspace, config, experiment_id="missing", dry_run=True)
    assert len(plan["missing_external_files"]["external"]) == 1
    with pytest.raises(ValueError, match="files are missing"):
        run_experiment(workspace, config, experiment_id="missing")
    assert not calls


def test_parallel_jobs_group_same_pdf_instead_of_racing(sample, monkeypatch):
    workspace, _, config, calls = sample
    jobs = []

    class Executor:
        def __init__(self, max_workers):
            assert max_workers == 2

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def map(self, function, groups):
            groups = list(groups)
            jobs.extend(groups)
            return map(function, groups)

    monkeypatch.setattr("epd_benchmark.runner.ProcessPoolExecutor", Executor)
    run_experiment(workspace, config, experiment_id="parallel", workers=2)
    assert len(jobs) == 3 and all(len(group) == 2 for group in jobs)
    assert len(calls) == 3


def test_invalid_feature_dependencies_and_unknown_config_are_rejected():
    with pytest.raises(ValueError, match="requires"):
        ExtractionFeatures(table_continuation=False)
    with pytest.raises(ValueError):
        ExperimentConfig.model_validate({"conditions": [{"name": "bad", "typo": True}]})
    with pytest.raises(ValueError, match="unique"):
        ExperimentConfig.model_validate({"conditions": [{"name": "same"}, {"name": "same"}]})


def test_cli_and_relative_external_config(sample):
    workspace, _, config, calls = sample
    path = workspace / "experiment.json"
    path.write_text(config.model_dump_json(), encoding="utf-8")
    assert (
        main(
            [
                "experiment",
                "--workspace",
                str(workspace),
                "--config",
                str(path),
                "--experiment-id",
                "cli",
                "--dry-run",
            ]
        )
        == 0
    )
    assert not calls
    path.write_text(
        json.dumps(
            {
                "conditions": [
                    {
                        "name": "external",
                        "backend": "external_json",
                        "external_extractions_dir": "outputs",
                    }
                ]
            }
        )
    )
    assert (
        load_experiment_config(path).conditions[0].external_extractions_dir == workspace / "outputs"
    )


def test_source_profile_conditions_keep_profile_specific_pdf_caches(sample):
    workspace, _, config, calls = sample
    path = workspace / "manifest.json"
    data = json.loads(path.read_text())
    data["entries"][1]["record"]["profile"] = "en15804-a1"
    path.write_text(json.dumps(data), encoding="utf-8")
    config.profile_mode = "source"
    run_experiment(workspace, config, experiment_id="source-profiles", conditions=["native"])
    assert len(calls) == 2
    assert {call["profile"] for call in calls} == {"en15804-a1", "en15804-a2-ef30"}
    assert len(list((workspace / "runs/source-profiles--native/extractions").glob("*.json"))) == 2


def test_interrupted_matrix_resumes_without_reextracting_completed_condition(sample, monkeypatch):
    import epd_benchmark.experiments as experiments

    workspace, _, config, calls = sample
    original = experiments.evaluate_benchmark

    def interrupted(*args, **kwargs):
        if kwargs["run_id"].endswith("--continuation"):
            raise RuntimeError("simulated interruption")
        return original(*args, **kwargs)

    monkeypatch.setattr(experiments, "evaluate_benchmark", interrupted)
    with pytest.raises(RuntimeError, match="interruption"):
        run_experiment(workspace, config, experiment_id="resume")
    assert len(calls) == 1
    assert (workspace / "experiments/resume/paired-records.csv").exists()
    monkeypatch.setattr(experiments, "evaluate_benchmark", original)
    run_experiment(workspace, config, experiment_id="resume")
    assert len(calls) == 3
