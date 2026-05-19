from pathlib import Path
from typing import Any

from docling.document_converter import DocumentConverter


def convert_pdf_doc(source: str | Path) -> dict[str, Any]:
    """Convert a PDF document and export Docling's table objects."""

    source_text = str(source)
    converter = DocumentConverter()

    if source_text.startswith(("http://", "https://")):
        doc = converter.convert(source_text).document
    else:
        pdf_path = Path(source_text)
        if not pdf_path.exists():
            raise FileNotFoundError(f"PDF file not found: {pdf_path}")
        if pdf_path.suffix.lower() != ".pdf":
            raise ValueError(f"Expected a PDF file, got: {pdf_path}")
        doc = converter.convert(pdf_path).document

    return {
        "markdown": doc.export_to_markdown(),
        "tables": export_docling_tables(doc),
    }


def export_docling_tables(doc: object) -> list[dict[str, Any]]:
    """Export tables from Docling's document object into JSON-safe records."""

    exported_tables = []
    for index, table in enumerate(getattr(doc, "tables", []) or [], start=1):
        markdown = _export_table_format(table, "export_to_markdown", doc)
        dataframe = _export_table_dataframe(table, doc)
        provenance = [_json_safe(item) for item in getattr(table, "prov", []) or []]
        page_numbers = [
            item.get("page_no")
            for item in provenance
            if isinstance(item, dict) and item.get("page_no") is not None
        ]

        exported_tables.append(
            {
                "table_id": f"table_{index}",
                "index": index - 1,
                "self_ref": str(getattr(table, "self_ref", "")),
                "caption": _table_caption(table, doc),
                "page_no": page_numbers[0] if page_numbers else None,
                "provenance": provenance,
                "markdown": markdown,
                "html": _export_table_format(table, "export_to_html", doc),
                "data": dataframe["records"],
                "columns": dataframe["columns"],
                "shape": dataframe["shape"],
                "preview": _table_preview(markdown, dataframe["records"]),
            }
        )

    return exported_tables


def _export_table_format(table: object, method_name: str, doc: object) -> str:
    method = getattr(table, method_name, None)
    if method is None:
        return ""

    try:
        return str(method(doc=doc))
    except TypeError:
        return str(method())


def _export_table_dataframe(table: object, doc: object) -> dict[str, Any]:
    method = getattr(table, "export_to_dataframe", None)
    if method is None:
        return {"records": [], "columns": [], "shape": {"rows": 0, "columns": 0}}

    try:
        dataframe = method(doc=doc)
    except TypeError:
        dataframe = method()

    records = dataframe.fillna("").to_dict(orient="records")
    columns = [str(column) for column in dataframe.columns]
    return {
        "records": _json_safe(records),
        "columns": columns,
        "shape": {"rows": int(dataframe.shape[0]), "columns": int(dataframe.shape[1])},
    }


def _table_caption(table: object, doc: object) -> str:
    caption_method = getattr(table, "caption_text", None)
    if callable(caption_method):
        try:
            return str(caption_method(doc))
        except TypeError:
            return str(caption_method())
    return str(caption_method or "")


def _table_preview(markdown: str, records: list[dict[str, Any]]) -> str:
    if markdown:
        return "\n".join(markdown.splitlines()[:8])
    return str(records[:5])


def _json_safe(value: Any) -> Any:
    if hasattr(value, "model_dump"):
        return _json_safe(value.model_dump(mode="json"))
    if isinstance(value, dict):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [_json_safe(item) for item in value]
    return value
