"""Optional value-free LLM adjudication for ambiguous product contexts."""

import hashlib
import json
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

from epd_benchmark.models import ProductAlignmentCandidate, SourceRecord

PROMPT_VERSION = "product-alignment-v1"


@dataclass(frozen=True)
class OllamaProductAdjudicator:
    """Choose among pre-ranked product IDs using identity metadata only."""

    model: str = "qwen3.5:4b"
    endpoint: str = "http://127.0.0.1:11434/api/chat"
    timeout: float = 60
    cache_dir: Path | None = None

    def __post_init__(self) -> None:
        parsed = urlparse(self.endpoint)
        if parsed.scheme != "http" or parsed.hostname not in {"127.0.0.1", "localhost", "::1"}:
            raise ValueError("The Ollama adjudicator endpoint must be a local HTTP URL.")

    def _request_data(
        self, record: SourceRecord, candidates: tuple[ProductAlignmentCandidate, ...]
    ) -> dict:
        return {
            "prompt_version": PROMPT_VERSION,
            "record": {
                "name": record.name,
                "reference_product": record.reference_product,
                "product_names": record.product_names,
                "manufacturer": record.manufacturer,
                "geography": record.geography,
                "declared_unit": record.declared_unit,
                "registration_number": record.registration_number,
                "pdf_url": record.pdf_url,
            },
            "candidates": [candidate.model_dump(mode="json") for candidate in candidates],
        }

    def _cache_path(self, request_data: dict) -> Path | None:
        if self.cache_dir is None:
            return None
        serialized = json.dumps(
            {"model": self.model, "request": request_data},
            ensure_ascii=False,
            sort_keys=True,
        ).encode("utf-8")
        key = hashlib.sha256(serialized).hexdigest()
        return self.cache_dir / f"{key}.json"

    def __call__(
        self, record: SourceRecord, candidates: tuple[ProductAlignmentCandidate, ...]
    ) -> str | None:
        request_data = self._request_data(record, candidates)
        cache_path = self._cache_path(request_data)
        if cache_path is not None and cache_path.exists():
            cached = json.loads(cache_path.read_text(encoding="utf-8"))
            return self._validated_selection(cached.get("selected_context_id"), candidates)

        payload = {
            "model": self.model,
            "stream": False,
            "format": "json",
            "options": {"temperature": 0},
            "messages": [
                {
                    "role": "system",
                    "content": (
                        "Align one digital EPD product record to one PDF product context. "
                        "Use only the supplied identity labels and provenance. Environmental "
                        "indicator values are deliberately unavailable. Return JSON only as "
                        '{"selected_context_id":"product-..."} or '
                        '{"selected_context_id":null} when the evidence is insufficient.'
                    ),
                },
                {
                    "role": "user",
                    "content": json.dumps(request_data, ensure_ascii=False, sort_keys=True),
                },
            ],
        }
        request = urllib.request.Request(
            self.endpoint,
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json", "Accept": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                body = json.loads(response.read().decode("utf-8"))
            content = body.get("message", {}).get("content", "")
            decision = json.loads(content) if isinstance(content, str) else content
            selected = self._validated_selection(
                decision.get("selected_context_id") if isinstance(decision, dict) else None,
                candidates,
            )
        except (OSError, TimeoutError, ValueError, TypeError, json.JSONDecodeError):
            selected = None

        if cache_path is not None:
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            cache_path.write_text(
                json.dumps({"selected_context_id": selected}, indent=2) + "\n",
                encoding="utf-8",
            )
        return selected

    @staticmethod
    def _validated_selection(
        selected: object, candidates: tuple[ProductAlignmentCandidate, ...]
    ) -> str | None:
        valid_ids = {candidate.context_id for candidate in candidates}
        return str(selected) if selected in valid_ids else None
