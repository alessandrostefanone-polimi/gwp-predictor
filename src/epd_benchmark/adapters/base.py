"""Interface implemented by benchmark data sources."""

from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any, Iterable

from epd_benchmark.models import ExpectedValue, SourceRecord


class BenchmarkSource(ABC):
    """Read-only access to official digital datasets and their source PDFs."""

    name: str
    endpoint: str

    @abstractmethod
    def list_records(self, limit: int, start_index: int = 0) -> Iterable[dict[str, Any]]:
        """List source records without downloading their PDFs."""

    @abstractmethod
    def fetch_dataset(self, record_id: str) -> dict[str, Any]:
        """Fetch the complete machine-readable dataset."""

    @abstractmethod
    def build_record(
        self, summary: dict[str, Any], dataset: dict[str, Any]
    ) -> SourceRecord:
        """Build canonical source metadata."""

    @abstractmethod
    def normalize_ground_truth(
        self, record: SourceRecord, dataset: dict[str, Any]
    ) -> tuple[list[ExpectedValue], list[str]]:
        """Normalize source values into canonical indicator/module cells."""

    @abstractmethod
    def download_pdf(self, url: str, destination: Path) -> str:
        """Download one official source PDF and return its SHA-256."""
