from __future__ import annotations

import json
import re
import threading
import uuid
from collections import OrderedDict
from pathlib import Path
from typing import Any
from urllib.parse import unquote

import httpx
from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel, Field

from kg_core.config import AppConfig, load_config
from kg_core.ollama_client import OllamaClusterClient, validate_model_name
from kg_core.security import build_basic_auth_dependency

STATIC_DIR = Path(__file__).resolve().parent / "static"
MAX_SESSIONS = 256
MAX_TURNS_PER_SESSION = 40


class ChatRequest(BaseModel):
    message: str
    session_id: str | None = None
    chat_llm_key: str = "chat"
    cypher_llm_key: str = "cypher"
    chat_model_override: str | None = None
    cypher_model_override: str | None = None


class SelectLLMRequest(BaseModel):
    llm_key: str
    model: str


class PullLLMRequest(BaseModel):
    llm_key: str
    model: str | None = None


class DirectCypherRequest(BaseModel):
    cypher: str
    params: dict[str, Any] = Field(default_factory=dict)


class TriggerIngestRequest(BaseModel):
    extract_pptx: bool = False


def create_chat_api_app(
    cfg: AppConfig | None = None,
    ollama: OllamaClusterClient | None = None,
    service_transport: httpx.BaseTransport | None = None,
) -> FastAPI:
    app_cfg = cfg or load_config()
    ollama_cluster = ollama or OllamaClusterClient(app_cfg)
    require_auth = build_basic_auth_dependency(app_cfg.credentials["chat_service"])
    sessions: OrderedDict[str, list[dict[str, str]]] = OrderedDict()
    sessions_lock = threading.Lock()

    cypher_cred = app_cfg.credentials["cypher_service"]
    ingest_cred = app_cfg.credentials["ingestion_service"]

    def _svc_client() -> httpx.Client:
        return httpx.Client(timeout=300.0, transport=service_transport)

    def _upstream_call(
        method: str, url: str, auth: tuple[str, str], payload: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        try:
            with _svc_client() as client:
                if method == "GET":
                    r = client.get(url, auth=auth)
                else:
                    r = client.post(url, json=payload, auth=auth)
        except httpx.HTTPError as exc:
            raise HTTPException(
                status_code=503, detail=f"Upstream microservice unavailable: {exc}"
            ) from exc
        if r.status_code >= 400:
            raise HTTPException(status_code=r.status_code, detail=r.text)
        try:
            return r.json()
        except ValueError as exc:
            raise HTTPException(status_code=502, detail="Invalid JSON from upstream microservice") from exc

    app = FastAPI(title="KG Conversational Chat Microservice", version="2.0.0")

    @app.get("/health")
    def health() -> dict[str, Any]:
        return {
            "service": app_cfg.services["chat"].service_name,
            "port": app_cfg.services["chat"].port,
            "llms": ollama_cluster.get_all_statuses(),
        }

    @app.get("/api/llms")
    def list_llms(_user: str = Depends(require_auth)) -> dict[str, Any]:
        return {
            "hardware": app_cfg.hardware.model_dump(),
            "llms": ollama_cluster.get_all_statuses(),
        }

    @app.post("/api/llms/select")
    def select_llm(req: SelectLLMRequest, _user: str = Depends(require_auth)) -> dict[str, Any]:
        try:
            return ollama_cluster.set_runtime_model(req.llm_key, req.model)
        except (KeyError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/llms/pull")
    def pull_llm(req: PullLLMRequest, _user: str = Depends(require_auth)) -> dict[str, Any]:
        try:
            return ollama_cluster.pull_model(req.llm_key, req.model)
        except (KeyError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc

    @app.get("/api/graph/overview")
    def graph_overview(_user: str = Depends(require_auth)) -> dict[str, Any]:
        url = f"{app_cfg.services['cypher'].base_url()}/api/ontology"
        return _upstream_call("GET", url, (cypher_cred.username, cypher_cred.password))

    @app.post("/api/graph/cypher")
    def graph_cypher(req: DirectCypherRequest, _user: str = Depends(require_auth)) -> dict[str, Any]:
        url = f"{app_cfg.services['cypher'].base_url()}/api/cypher/execute"
        return _upstream_call("POST", url, (cypher_cred.username, cypher_cred.password), req.model_dump())

    @app.post("/api/graph/ingest")
    def graph_ingest(req: TriggerIngestRequest, _user: str = Depends(require_auth)) -> dict[str, Any]:
        url = f"{app_cfg.services['ingestion'].base_url()}/api/ingest"
        return _upstream_call("POST", url, (ingest_cred.username, ingest_cred.password), req.model_dump())

    @app.post("/api/chat")
    def chat(req: ChatRequest, _user: str = Depends(require_auth)) -> dict[str, Any]:
        try:
            cypher_spec = ollama_cluster.get_llm_spec(req.cypher_llm_key)
            chat_spec = ollama_cluster.get_llm_spec(req.chat_llm_key)
            effective_cypher_model = (
                validate_model_name(req.cypher_model_override)
                if req.cypher_model_override
                else ollama_cluster.active_model_for(req.cypher_llm_key)
            )
            effective_chat_model = (
                validate_model_name(req.chat_model_override)
                if req.chat_model_override
                else ollama_cluster.active_model_for(req.chat_llm_key)
            )
        except (KeyError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        sid = req.session_id or str(uuid.uuid4())
        with sessions_lock:
            history = list(sessions.get(sid, []))

        cypher_url = f"{app_cfg.services['cypher'].base_url()}/api/cypher/generate-and-query"
        cypher_data = _upstream_call(
            "POST",
            cypher_url,
            (cypher_cred.username, cypher_cred.password),
            {
                "question": req.message,
                "history": history,
                "cypher_llm_key": req.cypher_llm_key,
                "model_override": effective_cypher_model,
            },
        )

        evidence_payload = {
            "executed_cypher": cypher_data["cypher"],
            "record_count": len(cypher_data.get("records", [])),
            "records": cypher_data.get("records", [])[:50],
        }
        if cypher_data.get("supplementary_records"):
            evidence_payload["supplementary_records"] = cypher_data["supplementary_records"][:20]

        synth_messages: list[dict[str, str]] = [
            {
                "role": "system",
                "content": (
                    "You are the Knowledge Graph Liaison Assistant. Answer the user's question accurately "
                    "and concisely using ONLY the retrieved Neo4j Knowledge Graph records below.\n"
                    "Cite exact presentation filenames, slide numbers, authors, and topics where present.\n"
                    "Never invent facts absent from the retrieved graph records."
                ),
            },
            *history[-6:],
            {
                "role": "user",
                "content": (
                    f"User Question:\n{req.message}\n\n"
                    f"Retrieved Neo4j Evidence:\n{json.dumps(evidence_payload, indent=2, default=str)}"
                ),
            },
        ]

        try:
            answer = ollama_cluster.chat(
                req.chat_llm_key,
                messages=synth_messages,
                model_override=effective_chat_model,
            )
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"Chat LLM error: {exc}") from exc

        with sessions_lock:
            turns = sessions.setdefault(sid, [])
            sessions.move_to_end(sid)
            turns.append({"role": "user", "content": req.message})
            turns.append({"role": "assistant", "content": answer})
            if len(turns) > MAX_TURNS_PER_SESSION:
                del turns[:-MAX_TURNS_PER_SESSION]
            while len(sessions) > MAX_SESSIONS:
                sessions.popitem(last=False)

        return {
            "session_id": sid,
            "answer": answer,
            "cypher": cypher_data["cypher"],
            "records": cypher_data.get("records", []),
            "supplementary_records": cypher_data.get("supplementary_records", []),
            "attempts": cypher_data.get("attempts", 1),
            "llms_used": {
                "cypher": {
                    "llm_key": req.cypher_llm_key,
                    "model": cypher_data.get("model") or effective_cypher_model,
                    "port": cypher_spec.port,
                },
                "chat": {
                    "llm_key": req.chat_llm_key,
                    "model": effective_chat_model,
                    "port": chat_spec.port,
                },
            },
        }

    return app


def create_web_ui_app(
    cfg: AppConfig | None = None,
    chat_transport: httpx.AsyncBaseTransport | None = None,
) -> FastAPI:
    app_cfg = cfg or load_config()
    require_auth = build_basic_auth_dependency(app_cfg.credentials["web_ui"])
    chat_cred = app_cfg.credentials["chat_service"]
    chat_base = app_cfg.services["chat"].base_url()

    app = FastAPI(title="KG Web Studio Gateway", version="2.0.0")

    @app.get("/health")
    def health() -> dict[str, Any]:
        return {
            "service": app_cfg.services["web_ui"].service_name,
            "port": app_cfg.services["web_ui"].port,
            "chat_backend": chat_base,
        }

    @app.get("/", response_class=HTMLResponse)
    def index(_user: str = Depends(require_auth)) -> HTMLResponse:
        html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
        return HTMLResponse(content=html)

    @app.api_route("/api/{subpath:path}", methods=["GET", "POST"])
    async def proxy_api(
        subpath: str,
        request: Request,
        _user: str = Depends(require_auth),
    ) -> Response:
        raw_path = unquote(request.url.path)
        decoded_sub = unquote(subpath).strip("/")
        segments = [seg for seg in raw_path.split("/") if seg] + [
            seg for seg in decoded_sub.split("/") if seg
        ]
        if not decoded_sub or ".." in segments or not re.fullmatch(r"[A-Za-z0-9/_-]+", decoded_sub):
            raise HTTPException(status_code=400, detail="Invalid API subpath")

        body = await request.body()
        url = f"{chat_base}/api/{decoded_sub}"
        try:
            async with httpx.AsyncClient(timeout=300.0, transport=chat_transport) as client:
                upstream = await client.request(
                    request.method,
                    url,
                    content=body,
                    headers={"Content-Type": request.headers.get("content-type", "application/json")},
                    auth=(chat_cred.username, chat_cred.password),
                )
        except httpx.HTTPError as exc:
            return JSONResponse(
                status_code=503,
                content={"detail": f"Chat microservice unavailable: {exc}"},
            )
        return Response(
            content=upstream.content,
            status_code=upstream.status_code,
            media_type=upstream.headers.get("content-type", "application/json"),
        )

    return app
