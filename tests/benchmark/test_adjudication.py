import json

import pytest

from epd_benchmark.adjudication import OllamaProductAdjudicator
from epd_benchmark.models import ProductAlignmentCandidate, SourceRecord


def _record() -> SourceRecord:
    return SourceRecord(
        source="fixture",
        record_id="record-1",
        name="Example product",
        profile="en15804-a2-ef30",
        dataset_url="https://example.test/record-1",
        attribution="fixture",
    )


def _candidates() -> tuple[ProductAlignmentCandidate, ...]:
    return (
        ProductAlignmentCandidate(
            context_id="product-alpha",
            product="Alpha",
            normalized_product="alpha",
            score=0.4,
            confidence=0.9,
        ),
        ProductAlignmentCandidate(
            context_id="product-beta",
            product="Beta",
            normalized_product="beta",
            score=0.39,
            confidence=0.9,
        ),
    )


def test_ollama_adjudicator_sends_value_free_candidates_and_caches(monkeypatch, tmp_path):
    requests = []

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return None

        def read(self):
            return json.dumps(
                {"message": {"content": '{"selected_context_id":"product-alpha"}'}}
            ).encode()

    def fake_urlopen(request, timeout):
        requests.append(json.loads(request.data.decode("utf-8")))
        return Response()

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    adjudicator = OllamaProductAdjudicator(cache_dir=tmp_path)

    assert adjudicator(_record(), _candidates()) == "product-alpha"
    assert adjudicator(_record(), _candidates()) == "product-alpha"
    assert len(requests) == 1
    serialized_prompt = requests[0]["messages"][1]["content"]
    assert "expected_value" not in serialized_prompt
    assert "extracted_value" not in serialized_prompt
    assert '"value"' not in serialized_prompt


def test_ollama_adjudicator_rejects_non_local_endpoint():
    with pytest.raises(ValueError, match="local HTTP URL"):
        OllamaProductAdjudicator(endpoint="https://example.test/api/chat")
