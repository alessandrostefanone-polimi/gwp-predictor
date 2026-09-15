"""Public EPD Italy soda4LCA benchmark adapter.

The adapter only calls the official read-only soda4LCA node and downloads PDFs
from official EPD Italy resource URLs exposed by those datasets.
"""

import re
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Iterable
from urllib.parse import parse_qs, urlencode, urlparse

from epd_benchmark.http import PublicHttpClient
from epd_benchmark.models import ExpectedValue, SourceRecord
from epd_extractor.indicators import IndicatorRegistry
from epd_extractor.models import ValueStatus
from epd_extractor.normalization import MISSING_STATUSES, normalize_module, normalize_text

from .base import BenchmarkSource

DATASTOCK_ID = "24493f94-1ca8-4cc7-a056-67cbe25aef5a"
DEFAULT_ENDPOINT = f"https://node.epditaly.it/resource/datastocks/{DATASTOCK_ID}"
TERMS_URL = (
    "https://www.epditaly.it/en/2025/10/27/"
    "terms-relating-to-the-use-of-epditaly-documents/"
)


def _walk_key(value: Any, target: str) -> Iterable[Any]:
    if isinstance(value, dict):
        for key, child in value.items():
            if key == target:
                yield child
            yield from _walk_key(child, target)
    elif isinstance(value, list):
        for child in value:
            yield from _walk_key(child, target)


def _english_description(reference: dict[str, Any]) -> str:
    descriptions = reference.get("shortDescription") or []
    if isinstance(descriptions, dict):
        descriptions = [descriptions]
    for description in descriptions:
        if isinstance(description, dict) and description.get("lang") == "en":
            return normalize_text(description.get("value"))
    for description in descriptions:
        if isinstance(description, dict) and description.get("value"):
            return normalize_text(description["value"])
    return ""


def _official_pdf_urls(dataset: dict[str, Any]) -> list[str]:
    urls: list[str] = []
    for collection in _walk_key(dataset, "resourceURLs"):
        candidates = collection if isinstance(collection, list) else [collection]
        for candidate in candidates:
            if not isinstance(candidate, str):
                continue
            starts = [match.start() for match in re.finditer(r"https://", candidate)]
            cleaned = candidate[starts[-1] :] if starts else candidate
            parsed = urlparse(cleaned)
            if parsed.scheme == "https" and parsed.path.casefold().endswith(".pdf"):
                urls.append(cleaned)
    return list(dict.fromkeys(urls))


def _infer_profile(summary: dict[str, Any], dataset: dict[str, Any]) -> str:
    compliance_names = {
        str(item.get("name", "")).casefold()
        for item in summary.get("compliance", [])
        if isinstance(item, dict)
    }
    if any("15804+a1" in name for name in compliance_names):
        return "en15804-a1"

    ef30 = {item.code: item.uuid for item in IndicatorRegistry("en15804-a2-ef30").definitions}
    ef31 = {item.code: item.uuid for item in IndicatorRegistry("en15804-a2-ef31").definitions}
    ef31_only = {
        uuid.casefold()
        for code, uuid in ef31.items()
        if ef30.get(code, "").casefold() != uuid.casefold()
    }
    method_uuids = {
        str(reference.get("refObjectId", "")).casefold()
        for reference in _walk_key(dataset.get("LCIAResults", {}), "referenceToLCIAMethodDataSet")
        if isinstance(reference, dict)
    }
    return "en15804-a2-ef31" if method_uuids & ef31_only else "en15804-a2-ef30"


def _declared_modules(dataset: dict[str, Any]) -> set[str]:
    texts: list[str] = []
    for advice in _walk_key(dataset, "useAdviceForDataSet"):
        candidates = advice if isinstance(advice, list) else [advice]
        for candidate in candidates:
            if isinstance(candidate, dict):
                candidate = candidate.get("value")
            if isinstance(candidate, str):
                texts.append(candidate)
    modules: set[str] = set()
    pattern = re.compile(r"\b([ABC])(\d)(?:\s*-\s*(?:[ABC])?(\d))?\b|\b(D)\b", re.I)
    for text in texts:
        for match in pattern.finditer(text):
            if match.group(4):
                modules.add("D")
                continue
            family, start, end = match.group(1).upper(), int(match.group(2)), match.group(3)
            if end:
                modules.update(f"{family}{number}" for number in range(start, int(end) + 1))
            else:
                modules.add(f"{family}{start}")
    return modules


def _module_parts(module: str) -> set[str]:
    """Expand one canonical module range for declaration compatibility checks."""

    match = re.fullmatch(r"([ABC])(\d)-\1(\d)", module)
    if not match:
        return {module}
    family, start, end = match.groups()
    return {f"{family}{number}" for number in range(int(start), int(end) + 1)}


def _module_is_declared(module: str, declared_modules: set[str]) -> bool:
    """Accept an aggregate when every constituent module is declared."""

    if not declared_modules or module in declared_modules:
        return True
    return _module_parts(module) <= declared_modules


def _value_status(raw_value: Any) -> tuple[Decimal | None, ValueStatus, str]:
    raw = normalize_text(raw_value)
    status = MISSING_STATUSES.get(raw.casefold())
    if status:
        return None, status, raw
    try:
        return Decimal(raw.replace(",", ".")), "value", raw
    except InvalidOperation:
        return None, "missing", raw


def _unit_from_item(item: dict[str, Any]) -> str | None:
    for reference in _walk_key(item.get("other", {}), "referenceToUnitGroupDataSet"):
        if isinstance(reference, dict):
            description = _english_description(reference)
            if description:
                return description
    for named_value in _walk_key(item.get("other", {}), "name"):
        if named_value != "referenceToUnitGroupDataSet":
            continue
        anies = item.get("other", {}).get("anies", []) or []
        for entry in anies if isinstance(anies, list) else [anies]:
            if isinstance(entry, dict) and entry.get("name") == named_value:
                reference = entry.get("value")
                if isinstance(reference, dict):
                    description = _english_description(reference)
                    if description:
                        return description
    return None


def _reference_product(dataset: dict[str, Any]) -> tuple[str | None, str | None]:
    """Return the declared reference-flow label and unit when available."""

    process_info = dataset.get("processInformation", {})
    quantitative = process_info.get("quantitativeReference", {})
    reference_ids = quantitative.get("referenceToReferenceFlow", []) or []
    if not isinstance(reference_ids, list):
        reference_ids = [reference_ids]
    reference_ids = {str(value) for value in reference_ids}
    exchanges = dataset.get("exchanges", {}).get("exchange", []) or []
    if isinstance(exchanges, dict):
        exchanges = [exchanges]
    for exchange in exchanges:
        if not isinstance(exchange, dict):
            continue
        is_reference = exchange.get("referenceFlow") is True
        if not is_reference and str(exchange.get("dataSetInternalID")) not in reference_ids:
            continue
        reference = exchange.get("referenceToFlowDataSet") or {}
        label = _english_description(reference) if isinstance(reference, dict) else ""
        flow_properties = exchange.get("flowProperties", []) or []
        if isinstance(flow_properties, dict):
            flow_properties = [flow_properties]
        unit = next(
            (
                str(item.get("referenceUnit"))
                for item in flow_properties
                if isinstance(item, dict)
                and item.get("referenceFlowProperty") is True
                and item.get("referenceUnit")
            ),
            None,
        )
        return label or None, unit
    return None, None


def _record_identity_metadata(dataset: dict[str, Any]) -> tuple[list[str], str | None]:
    """Collect concise product-name and geography hints from process metadata."""

    process_info = dataset.get("processInformation", {})
    names: list[str] = []
    for item in _walk_key(process_info.get("dataSetInformation", {}), "baseName"):
        candidates = item if isinstance(item, list) else [item]
        for candidate in candidates:
            if isinstance(candidate, dict) and candidate.get("value"):
                names.append(normalize_text(candidate["value"]))
    for item in _walk_key(process_info.get("technology", {}), "technologicalApplicability"):
        candidates = item if isinstance(item, list) else [item]
        for candidate in candidates:
            if isinstance(candidate, dict) and candidate.get("value"):
                names.append(normalize_text(candidate["value"]))
    location = (
        process_info.get("geography", {})
        .get("locationOfOperationSupplyOrProduction", {})
        .get("location")
    )
    return list(dict.fromkeys(name for name in names if name)), location


class EpdItalyAdapter(BenchmarkSource):
    """Read official public EPD Italy digital data and linked declarations."""

    name = "epditaly"

    def __init__(self, *, endpoint: str = DEFAULT_ENDPOINT, timeout: float = 60):
        self.endpoint = endpoint.rstrip("/")
        self.http = PublicHttpClient(
            {"node.epditaly.it", "www.epditaly.it", "epditaly.it"}, timeout=timeout
        )

    def list_records(self, limit: int, start_index: int = 0) -> Iterable[dict[str, Any]]:
        remaining = limit
        offset = start_index
        while remaining > 0:
            page_size = min(remaining, 100)
            query = urlencode(
                {
                    "format": "json",
                    "view": "extended",
                    "pageSize": page_size,
                    "startIndex": offset,
                }
            )
            payload = self.http.get_json(f"{self.endpoint}/processes?{query}")
            records = payload.get("data") or []
            if not isinstance(records, list) or not records:
                break
            for record in records:
                if isinstance(record, dict):
                    yield record
                    remaining -= 1
                    if remaining == 0:
                        return
            offset += len(records)

    def fetch_dataset(self, record_id: str) -> dict[str, Any]:
        if not re.fullmatch(r"[0-9a-fA-F-]{36}", record_id):
            raise ValueError(f"Invalid EPD record UUID: {record_id}")
        query = urlencode({"format": "json", "view": "extended"})
        return self.http.get_json(f"{self.endpoint}/processes/{record_id}?{query}")

    def build_record(
        self, summary: dict[str, Any], dataset: dict[str, Any]
    ) -> SourceRecord:
        record_id = str(summary["uuid"])
        pdf_urls = _official_pdf_urls(dataset)
        pdf_version = (
            parse_qs(urlparse(pdf_urls[0]).query).get("version", [None])[0]
            if pdf_urls
            else None
        )
        record_version = str(summary.get("version")) if summary.get("version") else None
        reference_product, declared_unit = _reference_product(dataset)
        product_names, geography = _record_identity_metadata(dataset)
        return SourceRecord(
            source=self.name,
            record_id=record_id,
            name=normalize_text(summary.get("name")) or record_id,
            version=record_version,
            registration_number=summary.get("regNo"),
            owner=summary.get("owner"),
            reference_product=reference_product,
            product_names=product_names,
            manufacturer=summary.get("owner"),
            geography=geography,
            declared_unit=declared_unit,
            profile=_infer_profile(summary, dataset),
            dataset_url=f"{self.endpoint}/processes/{record_id}",
            pdf_url=pdf_urls[0] if pdf_urls else None,
            pdf_version=pdf_version,
            revision_match=(
                record_version == pdf_version
                if record_version is not None and pdf_version is not None
                else None
            ),
            source_terms_url=TERMS_URL,
            attribution="EPDItaly — official public soda4LCA dataset and linked EPD",
        )

    def normalize_ground_truth(
        self, record: SourceRecord, dataset: dict[str, Any]
    ) -> tuple[list[ExpectedValue], list[str]]:
        registry = IndicatorRegistry(record.profile)
        by_uuid = {definition.uuid.casefold(): definition for definition in registry.definitions}
        declared_modules = _declared_modules(dataset)
        items: list[tuple[dict[str, Any], str]] = []
        lcia = dataset.get("LCIAResults", {}).get("LCIAResult", []) or []
        exchanges = dataset.get("exchanges", {}).get("exchange", []) or []
        items.extend(
            (item, "referenceToLCIAMethodDataSet")
            for item in lcia
            if isinstance(item, dict)
        )
        items.extend(
            (item, "referenceToFlowDataSet")
            for item in exchanges
            if isinstance(item, dict)
        )

        values: dict[tuple[str, str, str | None], ExpectedValue] = {}
        warnings: list[str] = []
        if record.pdf_url and record.version:
            linked_version = parse_qs(urlparse(record.pdf_url).query).get("version", [None])[0]
            if linked_version and linked_version != record.version:
                warnings.append(
                    f"Digital record version {record.version} links to a PDF URL tagged "
                    f"version {linked_version}; verify the revision in the PDF content."
                )
        for item, reference_key in items:
            reference = item.get(reference_key) or {}
            if not isinstance(reference, dict):
                continue
            raw_indicator = _english_description(reference)
            definition = by_uuid.get(str(reference.get("refObjectId", "")).casefold())
            definition = definition or registry.match(raw_indicator)
            if definition is None:
                continue
            unit = _unit_from_item(item) or definition.unit
            anies = item.get("other", {}).get("anies", []) or []
            if isinstance(anies, dict):
                anies = [anies]
            module_entries: list[
                tuple[str, str | None, Decimal | None, ValueStatus, str]
            ] = []
            for entry in anies:
                if not isinstance(entry, dict) or "module" not in entry or "value" not in entry:
                    continue
                module = normalize_module(entry.get("module"))
                if module is None:
                    continue
                if not _module_is_declared(module, declared_modules):
                    continue
                scenario = (
                    normalize_text(entry.get("scenario") or entry.get("scenarioName"))
                    or None
                )
                value, status, raw_value = _value_status(entry.get("value"))
                module_entries.append((module, scenario, value, status, raw_value))
            for module, scenario, value, status, raw_value in module_entries:
                expected = ExpectedValue(
                    indicator_code=definition.code,
                    indicator_uuid=definition.uuid,
                    raw_indicator=raw_indicator or definition.name,
                    module=module,
                    scenario=scenario,
                    unit=unit,
                    value=value,
                    status=status,
                    raw_value=raw_value,
                )
                key = (definition.code, module, scenario)
                previous = values.get(key)
                if previous and (previous.value, previous.status) != (value, status):
                    warnings.append(
                        f"Conflicting digital values for {definition.code}/{module}; kept first."
                    )
                    continue
                values.setdefault(key, expected)
        normalized = sorted(
            values.values(), key=lambda item: (item.indicator_code, item.module)
        )
        return normalized, warnings

    def download_pdf(self, url: str, destination: Path) -> str:
        return self.http.download_pdf(url, destination)
