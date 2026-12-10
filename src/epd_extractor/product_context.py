"""Typed, document-local product evidence. No benchmark identity or values enter here."""

import hashlib
import re

from .models import ContextKind, IndicatorResult, ProductContext, TableLayout
from .normalization import normalize_module, normalize_text, normalized_key


def clean_product_label(label: str) -> str:
    """Separate identities from captions, preserving distinguishing product attributes."""
    text = normalize_text(label).strip(" *_`")
    caption = re.search(
        r"\((?:\d+(?:[.,]\d+)?\s*(?:ton(?:ne)?s?|kg|m[23³²])\s+)(.+?)\s+product\)",
        text,
        re.I,
    )
    if caption:
        return caption.group(1).strip()
    heading = re.search(r"\b(?:del prodotto|for (?:the )?product)\s+(.+)$", text, re.I)
    if heading:
        return heading.group(1).strip()
    return text


def complete_product_label(label: str) -> bool:
    text = clean_product_label(label)
    if re.fullmatch(r"[\d\s.,/\-]+(?:\s*[RN])?", text, re.I):
        return False
    if len(re.findall(r"\d+[.,]\d+[eE][+\-]\d+", text)) > 1:
        return False
    if re.search(r"\b(?:performance|dettaglio|prodotti)\b", text, re.I):
        return False
    if re.search(r"\bCEM", text, re.I):
        return bool(
            re.search(
                r"\bCEM\s*[IVX]+(?:\s*/?\s*[A-Z](?:-[A-Z]+)?)?(?:\s*\([A-Z \-]+\))?\s*\d+[.,]\d+\s*[RN]",
                text,
                re.I,
            )
        )
    return (
        bool(re.search(r"[A-Za-z]{3,}", text))
        or (len(re.findall(r"[A-Za-z]", text)) >= 3 and bool(re.search(r"\d", text)))
    ) and classify_context(text) not in {"plant", "lifecycle_stage", "section_title"}


def classify_context(label: str | None, *, product_position: bool = False) -> ContextKind:
    text = normalize_text(label)
    key = normalized_key(text)
    if not text or re.fullmatch(r"product(?:column|row)\d+", key):
        return "unknown"
    if (
        re.fullmatch(r"[\d\s.,/\-]+(?:\s*[RN])?", text, re.I)
        or len(re.findall(r"\d+[.,]\d+[eE][+\-]\d+", text)) > 1
    ):
        return "unknown"
    if normalize_module(text) or re.fullmatch(
        r"(?:product(?:ion)?stage|constructionstage|endoflifestage|usestage|"
        r"fasediproduzione|transport|disposal|wasteprocessing|"
        r"deconstructiondemolition|reuserecoveryrecyclingpotential)",
        key,
    ):
        return "lifecycle_stage"
    if key in {
        "environmentalperformance",
        "environmentalproductdeclaration",
        "environmentalinformation",
        "environmentalresults",
        "performanceambientali",
        "performanceambientalidettaglioprodotti",
        "prestazioniambientali",
        "results",
        "risultati",
        "risultatiperunitadichiarata",
        "resultsperdeclaredunit",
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
    results: list[IndicatorResult], layouts: list[TableLayout], *, link_pages: bool = True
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
            result.product = clean_product_label(result.product)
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
            value.product = clean_product_label(value.product)
            slot = slots.get(value.slot_id)
            evidence = [
                cid
                for cid in ((slot.header_cell_ids if slot else []) + value.inherited_header_cell_ids)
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
    # Link explicit repeated identities across complementary result pages.
    # Equal labels in unrelated tables on the same page remain separate occurrences.
    keys: dict[str, set[tuple]] = {}
    for result in results:
        for value in result.values:
            identity = value.product_context_id or result.product_context_id
            if identity:
                keys.setdefault(identity, set()).add(
                    (result.indicator.code, value.module, value.scenario)
                )
    replacements: dict[str, str] = {}
    ordered = sorted(contexts.values(), key=lambda c: (c.page_no, c.context_id))
    for current in ordered:
        current.page_numbers = [current.page_no]
        if not link_pages or current.kind != "product" or not complete_product_label(current.label):
            continue
        earlier_pages = [
            c.page_no for c in ordered if c.page_no < current.page_no and c.kind == "product"
        ]
        preceding_page = max(earlier_pages, default=-1)
        previous = [
            c
            for c in ordered
            if c.page_no == preceding_page
            and c.kind == "product"
            and normalized_key(c.label) == normalized_key(current.label)
        ]
        peers = [
            c
            for c in ordered
            if c.page_no == current.page_no
            and c.kind == "product"
            and normalized_key(c.label) == normalized_key(current.label)
        ]
        if len(previous) != 1 or len(peers) != 1:
            continue
        prior = previous[0]
        # A changed plant heading is evidence against cross-page identity reuse.
        plants = [
            {normalized_key(c.label) for c in ordered if c.page_no == page and c.kind == "plant"}
            for page in (prior.page_no, current.page_no)
        ]
        if all(plants) and plants[0] != plants[1]:
            continue
        root_id = replacements.get(prior.context_id, prior.context_id)
        if keys.get(root_id, set()) & keys.get(current.context_id, set()):
            continue
        replacements[current.context_id] = root_id
        root = contexts[root_id]
        root.page_numbers = sorted(set(root.page_numbers + [current.page_no]))
        root.slot_ids = list(dict.fromkeys(root.slot_ids + current.slot_ids))
        root.source_cell_ids = list(dict.fromkeys(root.source_cell_ids + current.source_cell_ids))
        root.evidence.append(
            f"Repeated identity on page {current.page_no}; complementary indicators/modules."
        )
        keys.setdefault(root_id, set()).update(keys.get(current.context_id, set()))
    for result in results:
        result.product_context_id = replacements.get(
            result.product_context_id, result.product_context_id
        )
        for value in result.values:
            value.product_context_id = replacements.get(
                value.product_context_id, value.product_context_id
            )
    return [c for identity, c in contexts.items() if identity not in replacements]
