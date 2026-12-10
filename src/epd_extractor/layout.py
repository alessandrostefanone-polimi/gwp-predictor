"""Geometry artifacts and physical IDs, independent of product interpretation."""

import hashlib
import json

from .models import AxisSlot, LayoutCell, TableLayout
from .normalization import normalize_text


def table_id(page_no: int, table_index: int) -> str:
    return f"page{page_no}:table{table_index}"


def slot_id(page_no: int, table_index: int, axis: str, index: int) -> str:
    return f"{table_id(page_no, table_index)}:{axis}{index}"


def source_cell_ids(table: object, table_index: int, row: int, col: int | None = None) -> list[str]:
    page_no = next((p.page_no for p in getattr(table, "prov", []) or []), 0)
    identity = table_id(page_no, table_index)
    return [
        f"{identity}:cell{index}"
        for index, cell in enumerate(getattr(getattr(table, "data", None), "table_cells", []) or [])
        if cell.start_row_offset_idx <= row < cell.end_row_offset_idx
        and (col is None or cell.start_col_offset_idx <= col < cell.end_col_offset_idx)
    ]


def build_table_layout(table: object, table_index: int) -> TableLayout:
    page_no = next((p.page_no for p in getattr(table, "prov", []) or []), 0)
    identity = table_id(page_no, table_index)
    data = getattr(table, "data", None)
    cells = []
    for index, cell in enumerate(getattr(data, "table_cells", []) or []):
        box = getattr(cell, "bbox", None)
        coordinates = (
            {key: float(getattr(box, key)) for key in ("l", "t", "r", "b")}
            if box is not None and all(hasattr(box, key) for key in ("l", "t", "r", "b"))
            else None
        )
        origin = getattr(box, "coord_origin", None)
        cells.append(
            LayoutCell(
                cell_id=f"{identity}:cell{index}",
                page_no=page_no,
                table_id=identity,
                row_start=cell.start_row_offset_idx,
                row_end=cell.end_row_offset_idx,
                col_start=cell.start_col_offset_idx,
                col_end=cell.end_col_offset_idx,
                text=normalize_text(cell.text),
                bbox=coordinates,
                coord_origin=str(getattr(origin, "value", origin)) if origin is not None else None,
                column_header=getattr(cell, "column_header", False),
                row_header=getattr(cell, "row_header", False),
            )
        )
    rows = max([getattr(data, "num_rows", 0)] + [c.row_end for c in cells])
    columns = max([getattr(data, "num_cols", 0)] + [c.col_end for c in cells])
    slots = [
        AxisSlot(
            slot_id=slot_id(page_no, table_index, axis, index),
            table_id=identity,
            axis=axis,
            index=index,
            header_cell_ids=[
                c.cell_id for c in cells if (c.column_header and c.col_start <= index < c.col_end)
            ]
            if axis == "column"
            else [c.cell_id for c in cells if c.row_header and c.row_start <= index < c.row_end],
        )
        for axis, count in (("row", rows), ("column", columns))
        for index in range(count)
    ]
    return TableLayout(table_id=identity, page_no=page_no, cells=cells, slots=slots)


def layout_fingerprint(layouts: list[TableLayout]) -> str:
    """Bind overrides to the exact cached geometry/text, not just the source PDF."""
    serialized = [x.model_dump(mode="json") for x in layouts]
    for layout in serialized:
        for cell in layout["cells"]:
            # Optional native provenance must not invalidate legacy geometry maps
            # when the original Docling/OCR cells have no such evidence.
            if not cell["native_char_indices"]:
                cell.pop("native_char_indices")
            if cell["raw_text"] is None:
                cell.pop("raw_text")
    payload = json.dumps(serialized, sort_keys=True)
    return hashlib.sha256(payload.encode()).hexdigest()
