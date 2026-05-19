import json
import operator
import re
import urllib.error
import urllib.request
from typing import Annotated, Any

from langchain.messages import SystemMessage
from langchain_ollama import ChatOllama
from langgraph.graph import END, START, MessagesState, StateGraph
from langgraph.types import Send
from src.tools import convert_pdf_doc
from typing_extensions import NotRequired, TypedDict


PDF_SOURCE_RE = re.compile(
    r"https?://[^\s\"'<>]+?\.pdf(?:\?[^\s\"'<>]*)?"
    r"|[A-Za-z]:\\[^\n\r\"'<>]+?\.pdf"
    r"|/[^\n\r\"'<>]+?\.pdf",
    re.IGNORECASE,
)


class State(MessagesState):
    llm_calls: NotRequired[int]
    document_source: NotRequired[str]
    document_markdown: NotRequired[str]
    document_tables: NotRequired[list[dict[str, Any]]]
    table_jobs: NotRequired[list[dict[str, Any]]]
    table_results: NotRequired[Annotated[list[dict[str, Any]], operator.add]]
    max_tables: NotRequired[int]
    compliance_database_url: NotRequired[str]


class WorkerState(TypedDict):
    table_job: dict[str, Any]
    compliance_database_url: NotRequired[str]


def _message_text(message: object) -> str:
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


def ingest_document(state: State) -> dict:
    document_source = find_document_source(state)
    converted_document = convert_pdf_doc(document_source)

    return {
        "document_source": document_source,
        "document_markdown": converted_document["markdown"],
        "document_tables": converted_document["tables"],
    }


def _json_from_message(content: str) -> Any:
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
    tables = state.get("document_tables", [])
    max_tables = state.get("max_tables")
    if max_tables:
        tables = tables[:max_tables]

    if not tables:
        return {"table_jobs": [], "llm_calls": state.get("llm_calls", 0)}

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

    return {"table_jobs": table_jobs, "llm_calls": state.get("llm_calls", 0) + 1}


def dispatch_table_workers(state: State) -> list[Send] | str:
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
        return {"status": "error", "error": str(exc)}


def process_table(state: WorkerState) -> dict:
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
)

worker_model = ChatOllama(
    model="qwen3.5:4b",
    temperature=0,
)

agent_builder = StateGraph(State)

agent_builder.add_node("ingest_document", ingest_document)
agent_builder.add_node("plan_table_work", plan_table_work)
agent_builder.add_node("process_table", process_table)
agent_builder.add_node("llm_call", llm_call)

agent_builder.add_edge(START, "ingest_document")
agent_builder.add_edge("ingest_document", "plan_table_work")
agent_builder.add_conditional_edges(
    "plan_table_work", dispatch_table_workers, ["process_table", "llm_call"]
)
agent_builder.add_edge("process_table", "llm_call")
agent_builder.add_edge("llm_call", END)

agent = agent_builder.compile()


if __name__ == "__main__":
    from langchain.messages import HumanMessage

    messages = [
        HumanMessage(
            content="describe the document at this path: C:\\Users\\WALL\\repos\\gwp-predictor\\notebooks\\ocr\\epd.pdf"
        )
    ]
    messages = agent.invoke({"messages": messages}, config={"max_concurrency": 4})
    for m in messages["messages"]:
        m.pretty_print()
