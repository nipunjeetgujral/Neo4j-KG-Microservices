from __future__ import annotations

import logging
import os
import tempfile
import threading
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, HTTPException
from pydantic import BaseModel

from kg_core.config import AppConfig, load_config
from kg_core.extraction import compute_graph_statistics, load_or_build_graph_from_dirs
from kg_core.neo4j_store import Neo4jStore
from kg_core.ontology import OntologySpec, load_ontology_spec
from kg_core.security import build_basic_auth_dependency


class IngestRequest(BaseModel):
    extract_pptx: bool = False


REPO_ROOT = Path(__file__).resolve().parent.parent.parent


def _is_writable_location(target: Path) -> bool:
    cur = target
    while not cur.exists() and cur != cur.parent:
        cur = cur.parent
    return cur.exists() and os.access(cur, os.W_OK)


def _resolve_paths(cfg: AppConfig) -> tuple[Path, Path, Path, Path]:
    pptx_dir = Path(os.environ.get("KG_PPTX_SOURCE_DIR", cfg.volumes["pptx_source_dir"]))

    if "KG_STRUCTURED_IR_DIR" in os.environ:
        ir_dir = Path(os.environ["KG_STRUCTURED_IR_DIR"])
    else:
        configured_ir = Path(cfg.volumes["structured_ir_dir"])
        ir_dir = configured_ir if configured_ir.exists() else (REPO_ROOT / "structured_ir")

    fallback_root = Path(tempfile.gettempdir()) / "kg_ingestion_runtime"
    if "KG_TRIPLETS_DIR" in os.environ:
        triplets_dir = Path(os.environ["KG_TRIPLETS_DIR"])
    else:
        configured_triplets = Path(cfg.volumes["triplets_dir"])
        triplets_dir = (
            configured_triplets
            if _is_writable_location(configured_triplets)
            else (fallback_root / "semantic_triplets")
        )

    if "KG_GRAPH_JSON_PATH" in os.environ:
        graph_json = Path(os.environ["KG_GRAPH_JSON_PATH"])
    else:
        configured_graph = Path(cfg.volumes["knowledge_graph_json"])
        graph_json = (
            configured_graph
            if _is_writable_location(configured_graph)
            else (fallback_root / "knowledge_graph.json")
        )

    return pptx_dir, ir_dir, triplets_dir, graph_json


def create_ingestion_app(
    cfg: AppConfig | None = None,
    ontology: OntologySpec | None = None,
    store: Neo4jStore | None = None,
    auto_ingest_on_startup: bool = True,
) -> FastAPI:
    app_cfg = cfg or load_config()
    onto = ontology or load_ontology_spec()
    neo_cred = app_cfg.credentials["neo4j"]
    neo_store = store or Neo4jStore(
        uri=app_cfg.neo4j.bolt_uri,
        username=neo_cred.username,
        password=neo_cred.password,
        database=app_cfg.neo4j.database,
        ontology=onto,
    )
    require_auth = build_basic_auth_dependency(app_cfg.credentials["ingestion_service"])
    ingest_lock = threading.Lock()

    def _run_ingest(extract_pptx: bool) -> dict[str, Any]:
        with ingest_lock:
            pptx_dir, ir_dir, triplets_dir, graph_json = _resolve_paths(app_cfg)
            built = load_or_build_graph_from_dirs(
                pptx_dir=pptx_dir if extract_pptx else None,
                ir_dir=ir_dir,
                triplets_dir=triplets_dir,
                graph_json_path=graph_json,
                ontology=onto,
            )
            graph = built["graph"]
            stats = compute_graph_statistics(graph)
            neo_summary = neo_store.ingest_graph(graph)
            return {
                "status": "ingested",
                "graph_stats": stats,
                "neo4j_summary": neo_summary,
                "dead_letter_count": len(built["dead_letters"]),
            }

    def _bootstrap_if_empty() -> None:
        try:
            neo_store.wait_until_ready(retries=30, delay_seconds=3.0)
            health = neo_store.check_health()
            if health.get("reachable") and health.get("node_count", 0) == 0:
                _run_ingest(extract_pptx=False)
        except Exception as exc:
            logging.getLogger(__name__).warning("Startup auto-ingestion skipped: %s", exc)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        if auto_ingest_on_startup:
            t = threading.Thread(target=_bootstrap_if_empty, daemon=True)
            t.start()
        yield
        if store is None:
            neo_store.close()

    app = FastAPI(title="KG Ingestion Microservice", version="2.0.0", lifespan=lifespan)

    @app.get("/health")
    def health() -> dict[str, Any]:
        return {
            "service": app_cfg.services["ingestion"].service_name,
            "port": app_cfg.services["ingestion"].port,
            "neo4j": neo_store.check_health(),
        }

    @app.post("/api/ingest")
    def ingest(req: IngestRequest, _user: str = Depends(require_auth)) -> dict[str, Any]:
        try:
            return _run_ingest(extract_pptx=req.extract_pptx)
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"Ingestion failed: {exc}") from exc

    @app.get("/api/stats")
    def stats(_user: str = Depends(require_auth)) -> dict[str, Any]:
        try:
            return {"neo4j_overview": neo_store.get_graph_overview()}
        except Exception as exc:
            raise HTTPException(status_code=503, detail=f"Neo4j stats unavailable: {exc}") from exc

    return app
