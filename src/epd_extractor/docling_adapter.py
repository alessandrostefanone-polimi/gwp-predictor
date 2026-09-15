"""Docling conversion boundary used by the extraction pipeline."""

import os
from pathlib import Path


def convert_pdf(
    path: str | Path,
    ocr: str = "auto",
    page_range: tuple[int, int] | None = None,
) -> object:
    """Convert a local PDF and return its raw Docling document."""

    pdf_path = Path(path).expanduser().resolve()
    if not pdf_path.exists():
        raise FileNotFoundError(f"PDF file not found: {pdf_path}")
    if pdf_path.suffix.casefold() != ".pdf":
        raise ValueError(f"Expected a PDF file, got: {pdf_path}")

    from docling.datamodel.base_models import InputFormat
    from docling.datamodel.pipeline_options import PdfPipelineOptions
    from docling.document_converter import DocumentConverter, PdfFormatOption

    os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS", "1")
    os.environ.setdefault("DOCLING_INFERENCE_COMPILE_TORCH_MODELS", "false")
    options = PdfPipelineOptions()
    options.do_picture_description = False
    # Auto favors the PDF text layer. Scanned documents can explicitly enable OCR.
    options.do_ocr = ocr == "on"
    if options.do_ocr:
        options.ocr_options.force_full_page_ocr = True
    converter = DocumentConverter(
        format_options={InputFormat.PDF: PdfFormatOption(pipeline_options=options)}
    )
    kwargs = {"page_range": page_range} if page_range else {}
    return converter.convert(pdf_path, **kwargs).document


def export_pages_markdown(document: object) -> dict[int, str]:
    """Export every page independently for scoring and text fallback."""

    pages = getattr(document, "pages", {}) or {}
    return {
        page_no: document.export_to_markdown(page_no=page_no) for page_no in sorted(pages.keys())
    }
