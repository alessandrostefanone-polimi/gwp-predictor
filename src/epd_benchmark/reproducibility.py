"""Freeze experiment inputs and prevent incompatible cache reuse."""

import hashlib
import json
import platform
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def source_fingerprint() -> str:
    """Include both Python packages and indicator catalogs, including uncommitted edits."""
    root = Path(__file__).resolve().parents[1]
    files = sorted(
        path
        for package in ("epd_benchmark", "epd_extractor")
        for path in (root / package).rglob("*")
        if path.suffix in {".py", ".csv"}
    )
    evidence = {path.relative_to(root).as_posix(): file_sha256(path) for path in files}
    for name in ("pyproject.toml", "uv.lock"):
        path = root.parent / name
        if path.is_file():
            evidence[name] = file_sha256(path)
    return hashlib.sha256(json.dumps(evidence, sort_keys=True).encode()).hexdigest()


def runtime_versions() -> dict[str, str]:
    result = {"python": platform.python_version()}
    for package in ("docling", "pypdfium2", "pydantic", "rapidocr", "onnxruntime", "torch"):
        try:
            result[package] = version(package)
        except PackageNotFoundError:
            result[package] = "not-installed"
    return result


def freeze_json(path: Path, payload: dict) -> None:
    """Create an immutable configuration stamp, or verify an identical resume."""
    normalized = json.loads(json.dumps(payload, sort_keys=True))
    if path.exists():
        if json.loads(path.read_text(encoding="utf-8")) != normalized:
            raise ValueError(
                f"Configuration or inputs changed for {path.parent.name}; use a new ID."
            )
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(normalized, indent=2) + "\n", encoding="utf-8")
