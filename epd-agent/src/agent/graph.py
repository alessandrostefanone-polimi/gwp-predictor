"""LangGraph agent for reading local EPD PDF documents."""

from __future__ import annotations

import json
import operator
import re
import urllib.error
import urllib.request
from pathlib import Path
from typing import Annotated, Any

from docling.document_converter import DocumentConverter
from langchain_ollama import ChatOllama
from langchain.messages import SystemMessage
from langgraph.graph import END, START, MessagesState, StateGraph
from langgraph.types import Send
from typing_extensions import NotRequired, TypedDict


PDF_SOURCE_RE = re.compile(
    r"https?://[^\s\"'<>]+?\.pdf(?:\?[^\s\"'<>]*)?"
    r"|[A-Za-z]:\\[^\n\r\"'<>]+?\.pdf"
    r"|/[^\n\r\"'<>]+?\.pdf",
    re.IGNORECASE,
)


class Context(TypedDict):
    """Context parameters for the agent.

    Set these when creating assistants OR when invoking the graph.
    See: https://langchain-ai.github.io/langgraph/cloud/how-tos/configuration_cloud/
    """

    my_configurable_param: str


class State(MessagesState):
    """Input state for the agent.

    Defines the initial structure of incoming data.
    See: https://langchain-ai.github.io/langgraph/concepts/low_level/#state
    """

    llm_calls: NotRequired[int]
    document_source: NotRequired[str]
    document_markdown: NotRequired[str]
    document_tables: NotRequired[list[dict[str, Any]]]
    table_jobs: NotRequired[list[dict[str, Any]]]
    table_results: NotRequired[Annotated[list[dict[str, Any]], operator.add]]
    max_tables: NotRequired[int]
    compliance_database_url: NotRequired[str]


class WorkerState(TypedDict):
    """State sent to one table worker."""

    table_job: dict[str, Any]
    compliance_database_url: NotRequired[str]


def _message_text(message: object) -> str:
    """Extract plain text from a LangChain message."""

    content = getattr(message, "content", message)
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for part in content:
            if isinstance(part, dict) and "text" in part:
                parts.append(str(part["text"]))
            else:
                parts.append(str(part))
        return "\n".join(parts)
    return str(content)


def find_document_source(state: State) -> str:
    """Find a PDF path or URL in the state or conversation."""

    configured_source = state.get("document_source")
    if configured_source:
        return configured_source

    for message in reversed(state.get("messages", [])):
        match = PDF_SOURCE_RE.search(_message_text(message))
        if match:
            return match.group(0).rstrip(").,;")

    raise ValueError(
        "No PDF document source found. Include a local .pdf path, a PDF URL, "
        "or pass document_source in the graph input."
    )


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
        table_id = f"table_{index}"
        exported_tables.append(
            {
                "table_id": table_id,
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
    """Call one Docling table export method with version-tolerant arguments."""

    method = getattr(table, method_name, None)
    if method is None:
        return ""

    try:
        return str(method(doc=doc))
    except TypeError:
        return str(method())


def _export_table_dataframe(table: object, doc: object) -> dict[str, Any]:
    """Export a Docling table dataframe as JSON-safe records."""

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
    """Return a Docling table caption when available."""

    caption_method = getattr(table, "caption_text", None)
    if callable(caption_method):
        try:
            return str(caption_method(doc))
        except TypeError:
            return str(caption_method())
    return str(caption_method or "")


def _table_preview(markdown: str, records: list[dict[str, Any]]) -> str:
    """Build a compact table preview for the planner."""

    if markdown:
        return "\n".join(markdown.splitlines()[:8])
    return json.dumps(records[:5], ensure_ascii=False)


def _json_safe(value: Any) -> Any:
    """Convert Pydantic/Docling objects into JSON-safe values."""

    if hasattr(value, "model_dump"):
        return _json_safe(value.model_dump(mode="json"))
    if isinstance(value, dict):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [_json_safe(item) for item in value]
    return value


def ingest_document(state: State) -> dict:
    """Mandatory first step: find and convert the PDF document."""

    document_source = find_document_source(state)
    converted_document = convert_pdf_doc(document_source)

    return {
        "document_source": document_source,
        "document_markdown": converted_document["markdown"],
        "document_tables": converted_document["tables"],
    }


def _json_from_message(content: str) -> Any:
    """Parse JSON from a model response, including fenced JSON."""

    text = content.strip()
    fenced_match = re.search(r"```(?:json)?\s*(.*?)```", text, re.DOTALL | re.IGNORECASE)
    if fenced_match:
        text = fenced_match.group(1).strip()

    try:
        return json.loads(text)
    except json.JSONDecodeError:
        object_match = re.search(r"(\{.*\}|\[.*\])", text, re.DOTALL)
        if object_match:
            return json.loads(object_match.group(1))
        raise


def _fallback_table_jobs(tables: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Create simple extraction jobs if planner JSON parsing fails."""

    return [
        {
            "table_id": table["table_id"],
            "classification": "unknown",
            "goal": "Extract structured data and identify EPD compliance-relevant fields.",
            "expected_fields": [],
            "compliance_checks": [],
            "markdown": table["markdown"],
            "data": table["data"],
            "columns": table["columns"],
            "shape": table["shape"],
            "page_no": table["page_no"],
            "caption": table["caption"],
            "provenance": table["provenance"],
        }
        for table in tables
    ]


def plan_table_work(state: State) -> dict:
    """Classify extracted tables and plan worker jobs."""

    tables = state.get("document_tables", [])
    max_tables = state.get("max_tables")
    if max_tables:
        tables = tables[:max_tables]

    if not tables:
        return {
            "table_jobs": [],
            "llm_calls": state.get("llm_calls", 0),
        }

    table_catalog = [
        {
            "table_id": table["table_id"],
            "caption": table["caption"],
            "page_no": table["page_no"],
            "shape": table["shape"],
            "columns": table["columns"],
            "preview": table["preview"],
        }
        for table in tables
    ]

    planner_response = model.invoke(
        [
            SystemMessage(
                content=(
                    "You are an orchestration agent for Environmental Product "
                    "Declaration PDF analysis. Classify every table and create one "
                    "worker job per table. Return only JSON with this shape:\n"
                    '{"jobs":[{"table_id":"table_1","classification":"string",'
                    '"goal":"string","expected_fields":["string"],'
                    '"compliance_checks":["string"]}]}\n\n'
                    "Use classifications such as product_info, declared_unit, "
                    "lca_results, modules, scenarios, verification, composition, "
                    "technical_data, or unknown.\n\n"
                    f"Document source: {state['document_source']}\n"
                    "Tables exported from doc.tables:\n"
                    f"{json.dumps(table_catalog, ensure_ascii=False)}"
                )
            )
        ]
    )

    tables_by_id = {table["table_id"]: table for table in tables}
    try:
        parsed = _json_from_message(str(planner_response.content))
        planned_jobs = parsed["jobs"] if isinstance(parsed, dict) else parsed
        table_jobs = []
        for job in planned_jobs:
            table = tables_by_id.get(job.get("table_id"))
            if not table:
                continue
            table_jobs.append(
                {
                    **job,
                    "markdown": table["markdown"],
                    "html": table["html"],
                    "data": table["data"],
                    "columns": table["columns"],
                    "shape": table["shape"],
                    "page_no": table["page_no"],
                    "caption": table["caption"],
                    "provenance": table["provenance"],
                }
            )
    except (KeyError, TypeError, json.JSONDecodeError):
        table_jobs = _fallback_table_jobs(tables)

    return {
        "table_jobs": table_jobs,
        "llm_calls": state.get("llm_calls", 0) + 1,
    }


def dispatch_table_workers(state: State) -> list[Send] | str:
    """Fan out one worker task per planned table."""

    table_jobs = state.get("table_jobs", [])
    if not table_jobs:
        return "llm_call"

    return [
        Send(
            "process_table",
            {
                "table_job": table_job,
                "compliance_database_url": state.get("compliance_database_url", ""),
            },
        )
        for table_job in table_jobs
    ]


def query_compliance_database(
    database_url: str, table_job: dict[str, Any]
) -> dict[str, Any]:
    """POST one table job to an external compliance database endpoint."""

    if not database_url:
        return {"status": "not_configured"}

    request_data = json.dumps(table_job).encode("utf-8")
    request = urllib.request.Request(
        database_url,
        data=request_data,
        headers={"Content-Type": "application/json", "Accept": "application/json"},
        method="POST",
    )

    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            response_text = response.read().decode("utf-8", errors="replace")
            try:
                response_body: Any = json.loads(response_text)
            except json.JSONDecodeError:
                response_body = response_text
            return {
                "status": "ok",
                "http_status": response.status,
                "body": response_body,
            }
    except (urllib.error.URLError, TimeoutError) as exc:
        return {
            "status": "error",
            "error": str(exc),
        }


def process_table(state: WorkerState) -> dict:
    """Extract and compliance-check one table with the lighter worker model."""

    table_job = state["table_job"]
    database_result = query_compliance_database(
        state.get("compliance_database_url", ""), table_job
    )
    database_instruction = (
        "Use the compliance database result below when assessing compliance."
        if state.get("compliance_database_url")
        else "No compliance database URL was provided. List the database checks that should be performed."
    )

    worker_response = worker_model.invoke(
        [
            SystemMessage(
                content=(
                    "You are a table extraction worker for EPD documents. Extract "
                    "structured data from exactly one table and assess compliance "
                    "using the provided checks. Return only JSON with this shape:\n"
                    '{"table_id":"string","classification":"string",'
                    '"extracted_data":{},"compliance":{"status":"pass|fail|'
                    'needs_review","findings":["string"]},"notes":["string"]}\n\n'
                    f"{database_instruction}\n\n"
                    f"Compliance database result:\n{json.dumps(database_result, ensure_ascii=False)}\n\n"
                    f"Worker job:\n{json.dumps(table_job, ensure_ascii=False)}"
                )
            )
        ]
    )

    try:
        result = _json_from_message(str(worker_response.content))
        if not isinstance(result, dict):
            raise TypeError("Worker response JSON was not an object.")
    except (TypeError, json.JSONDecodeError):
        result = {
            "table_id": table_job["table_id"],
            "classification": table_job.get("classification", "unknown"),
            "extracted_data": {},
            "compliance": {
                "status": "needs_review",
                "findings": ["Worker response was not valid JSON."],
            },
            "notes": [str(worker_response.content)],
        }

    return {"table_results": [result]}


def llm_call(state: State) -> dict:
    """Answer the user using document ingestion and table worker outputs."""

    table_results = state.get("table_results", [])

    return {
        "messages": [
            model.invoke(
                [
                    SystemMessage(
                        content=(
                            "You are a helpful assistant that analyzes EPD PDF "
                            "documents. The document has already been ingested with "
                            "Docling and its tables have been processed by parallel "
                            "workers. Describe the document and summarize the table "
                            "extraction/compliance findings. Use only the converted "
                            "markdown and worker results below.\n\n"
                            f"Document source: {state['document_source']}\n\n"
                            "Worker table results:\n"
                            f"{json.dumps(table_results, ensure_ascii=False)}\n\n"
                            f"Converted document markdown:\n{state['document_markdown']}"
                        )
                    )
                ]
                + state.get("messages", [])
            )
        ],
        "llm_calls": state.get("llm_calls", 0) + 1,
    }


model = ChatOllama(
    model="nemotron3:33b",
    temperature=0,
    # other params...
)

worker_model = ChatOllama(
    model="qwen3.5:4b",
    temperature=0,
)


# Define the graph
graph = (
    StateGraph(State, context_schema=Context)
    .add_node("ingest_document", ingest_document)
    .add_node("plan_table_work", plan_table_work)
    .add_node("process_table", process_table)
    .add_node("llm_call", llm_call)
    .add_edge(START, "ingest_document")
    .add_edge("ingest_document", "plan_table_work")
    .add_conditional_edges("plan_table_work", dispatch_table_workers, ["process_table", "llm_call"])
    .add_edge("process_table", "llm_call")
    .add_edge("llm_call", END)
    .compile(name="New Graph")
)
