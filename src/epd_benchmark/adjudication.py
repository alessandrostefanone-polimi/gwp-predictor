"""Optional value-free LLM adjudication for ambiguous product contexts."""

import hashlib
import json
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

from epd_benchmark.models import (
    AdjudicationAttempt,
    ProductAlignmentCandidate,
    SourceRecord,
)

PROMPT_VERSION = "product-alignment-v2"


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
        return self.adjudicate(record, candidates).selected_context_id

    def adjudicate(
        self, record: SourceRecord, candidates: tuple[ProductAlignmentCandidate, ...]
    ) -> AdjudicationAttempt:
        started = time.perf_counter()
        if not candidates:
            return AdjudicationAttempt(
                status="no_eligible_candidates", model=self.model, prompt_version=PROMPT_VERSION
            )
        request_data = self._request_data(record, candidates)
        cache_path = self._cache_path(request_data)
        if cache_path is not None and cache_path.exists():
            try:
                cached = json.loads(cache_path.read_text(encoding="utf-8"))
                attempt = AdjudicationAttempt.model_validate(cached.get("attempt", {}))
            except (OSError, ValueError, TypeError, AttributeError):
                attempt = None
            if attempt and attempt.status in {"selected", "abstained"}:
                if attempt.status == "abstained" or self._validated_selection(
                    attempt.selected_context_id, candidates
                ):
                    return attempt.model_copy(
                        update={"cached": True, "elapsed_seconds": time.perf_counter() - started}
                    )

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
            raw_selection = (
                decision.get("selected_context_id") if isinstance(decision, dict) else None
            )
            selected = self._validated_selection(raw_selection, candidates)
            if not isinstance(decision, dict) or "selected_context_id" not in decision:
                attempt = AdjudicationAttempt(
                    status="invalid_response", error="Missing selected_context_id field."
                )
            elif raw_selection is None:
                attempt = AdjudicationAttempt(status="abstained")
            elif selected:
                attempt = AdjudicationAttempt(status="selected", selected_context_id=selected)
            else:
                attempt = AdjudicationAttempt(
                    status="invalid_response", error="Selection is not a supplied candidate ID."
                )
        except TimeoutError:
            attempt = AdjudicationAttempt(status="timeout", error="Ollama request timed out.")
        except urllib.error.URLError as exc:
            attempt = AdjudicationAttempt(
                status="timeout" if isinstance(exc.reason, TimeoutError) else "request_failed",
                error=str(exc),
            )
        except (ValueError, TypeError, AttributeError):
            attempt = AdjudicationAttempt(
                status="invalid_response", error="Invalid Ollama JSON response."
            )
        except OSError as exc:
            attempt = AdjudicationAttempt(status="request_failed", error=str(exc))
        attempt.model = self.model
        attempt.prompt_version = PROMPT_VERSION
        attempt.elapsed_seconds = time.perf_counter() - started
        if cache_path is not None:
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            # Transport/format failures are auditable but must not poison retry caches.
            target = (
                cache_path
                if attempt.status in {"selected", "abstained"}
                else cache_path.with_suffix(".attempt.json")
            )
            target.write_text(
                json.dumps(
                    {
                        "selected_context_id": attempt.selected_context_id,
                        "attempt": attempt.model_dump(mode="json"),
                        "request": request_data,
                    },
                    indent=2,
                )
                + "\n",
                encoding="utf-8",
            )
        return attempt

    @staticmethod
    def _validated_selection(
        selected: object, candidates: tuple[ProductAlignmentCandidate, ...]
    ) -> str | None:
        valid_ids = {candidate.context_id for candidate in candidates}
        return selected if isinstance(selected, str) and selected in valid_ids else None
