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


@pytest.mark.parametrize(
    "content,status",
    [
        ('{"selected_context_id":null}', "abstained"),
        ('{"selected_context_id":"not-a-candidate"}', "invalid_response"),
        ('{"selected_context_id":[]}', "invalid_response"),
        ("{}", "invalid_response"),
        ("broken", "invalid_response"),
    ],
)
def test_adjudicator_records_response_outcomes(monkeypatch, tmp_path, content, status):
    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def read(self):
            return json.dumps({"message": {"content": content}}).encode()

    monkeypatch.setattr("urllib.request.urlopen", lambda *a, **k: Response())
    result = OllamaProductAdjudicator(cache_dir=tmp_path).adjudicate(_record(), _candidates())
    assert result.status == status
    assert result.selected_context_id is None
    assert result.model == "qwen3.5:4b"
    assert result.elapsed_seconds >= 0
    assert list(tmp_path.glob("*.json"))


def test_adjudicator_timeout_is_audited_and_retried(monkeypatch, tmp_path):
    calls = []

    def timeout(*args, **kwargs):
        calls.append(1)
        raise TimeoutError()

    monkeypatch.setattr("urllib.request.urlopen", timeout)
    adjudicator = OllamaProductAdjudicator(cache_dir=tmp_path)
    for _ in range(2):
        assert adjudicator.adjudicate(_record(), _candidates()).status == "timeout"
    assert len(calls) == 2
    assert list(tmp_path.glob("*.attempt.json"))
    assert adjudicator.adjudicate(_record(), ()).status == "no_eligible_candidates"


@pytest.mark.parametrize("cached", ["broken", "[]", '{"attempt":{"status":"selected"}}'])
def test_corrupt_cache_does_not_prevent_new_attempt(monkeypatch, tmp_path, cached):
    adjudicator = OllamaProductAdjudicator(cache_dir=tmp_path)
    cache = adjudicator._cache_path(adjudicator._request_data(_record(), _candidates()))
    cache.write_text(cached)

    def timeout(*args, **kwargs):
        raise TimeoutError()

    monkeypatch.setattr("urllib.request.urlopen", timeout)
    assert adjudicator.adjudicate(_record(), _candidates()).status == "timeout"
