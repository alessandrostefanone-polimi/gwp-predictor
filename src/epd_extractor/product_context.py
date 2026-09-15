"""Typed, document-local product evidence. No benchmark identity or values enter here."""

import hashlib
import re

from .models import ContextKind, IndicatorResult, ProductContext, TableLayout
from .normalization import normalize_module, normalize_text, normalized_key


def classify_context(label: str | None, *, product_position: bool = False) -> ContextKind:
    text = normalize_text(label)
    key = normalized_key(text)
    if not text or re.fullmatch(r"product(?:column|row)\d+", key):
        return "unknown"
    if normalize_module(text) or re.fullmatch(
        r"(?:product(?:ion)?stage|constructionstage|endoflifestage|usestage|"
        r"fasediproduzione|transport|disposal|wasteprocessing)",
        key,
    ):
        return "lifecycle_stage"
    if key in {
        "environmentalperformance",
        "environmentalinformation",
        "environmentalresults",
        "performanceambientali",
        "performanceambientalidettaglioprodotti",
        "prestazioniambientali",
        "results",
        "risultati",
        "resourceuse",
        "wastecategories",
    }:
        return "section_title"
    # An isolated Italian plant heading; a product suffix makes this a different case.
    if re.fullmatch(r"[A-ZÀ-ÖØ-Ý '\-]+\s*\([A-Z]{2}\)", text):
        return "plant"
    if product_position or re.search(
        r"\b(product|prodotto|type|tipo|model|modello|variant|variante)\b|\d+\s*[x×]\s*\d+",
        text,
        re.IGNORECASE,
    ):
        return "product"
    return "unknown"


def context_id(scope_id: str, label: str) -> str:
    digest = hashlib.sha256(f"{scope_id}\0{normalized_key(label)}".encode()).hexdigest()[:16]
    return f"context-{digest}"


def attach_context_ids(
    results: list[IndicatorResult], layouts: list[TableLayout]
) -> list[ProductContext]:
    """Scope labels by physical evidence. Equal names in unrelated tables stay distinct."""
    slots = {s.slot_id: s for layout in layouts for s in layout.slots}
    cells = {c.cell_id: c for layout in layouts for c in layout.cells}
    contexts: dict[str, ProductContext] = {}
    for cell in cells.values():
        if not (cell.column_header or cell.row_header):
            continue
        kind = classify_context(cell.text)
        if kind in {"unknown", "product"}:
            continue
        identity = context_id(cell.cell_id, cell.text)
        contexts[identity] = ProductContext(
            context_id=identity,
            label=cell.text,
            kind=kind,
            scope="table",
            page_no=cell.page_no,
            source_cell_ids=[cell.cell_id],
        )
    for result in results:
        if result.product:
            identity = context_id(f"page{result.page_no}", result.product)
            result.product_context_id = identity
            contexts[identity] = ProductContext(
                context_id=identity,
                label=result.product,
                kind=classify_context(result.product, product_position=True),
                scope="page",
                page_no=result.page_no,
            )
        for value in result.values:
            if not value.product:
                continue
            slot = slots.get(value.slot_id)
            evidence = [
                cid
                for cid in (slot.header_cell_ids if slot else [])
                if normalized_key(cells[cid].text) == normalized_key(value.product)
            ]
            # A shared spanning header is one identity across its module columns.
            scope = (
                "|".join(evidence)
                or value.slot_id
                or f"page{result.page_no}:table{result.table_index}"
            )
            identity = context_id(scope, value.product)
            value.product_context_id = identity
            context = contexts.setdefault(
                identity,
                ProductContext(
                    context_id=identity,
                    label=value.product,
                    kind=classify_context(value.product, product_position=True),
                    scope=slot.axis if slot else "column",
                    page_no=result.page_no,
                    source_cell_ids=evidence,
                ),
            )
            if value.slot_id and value.slot_id not in context.slot_ids:
                context.slot_ids.append(value.slot_id)
    return list(contexts.values())
