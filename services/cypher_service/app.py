from __future__ import annotations

from contextlib import asynccontextmanager
from typing import Any

from fastapi import Depends, FastAPI, HTTPException
from pydantic import BaseModel, Field

from kg_core.config import AppConfig, load_config
from kg_core.cypher_agent import KnowledgeGraphCypherAgent
from kg_core.neo4j_store import Neo4jStore
from kg_core.ollama_client import OllamaClusterClient, validate_model_name
from kg_core.ontology import CypherValidationError, OntologySpec, load_ontology_spec
from kg_core.security import build_basic_auth_dependency


class ExecuteCypherRequest(BaseModel):
    cypher: str
    params: dict[str, Any] = Field(default_factory=dict)


class GenerateCypherRequest(BaseModel):
    question: str
    history: list[dict[str, str]] = Field(default_factory=list)
    cypher_llm_key: str = "cypher"
    model_override: str | None = None


def create_cypher_app(
    cfg: AppConfig | None = None,
    ontology: OntologySpec | None = None,
    store: Neo4jStore | None = None,
    ollama: OllamaClusterClient | None = None,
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
    ollama_cluster = ollama or OllamaClusterClient(app_cfg)
    agent = KnowledgeGraphCypherAgent(ontology=onto, store=neo_store, ollama=ollama_cluster)
    require_auth = build_basic_auth_dependency(app_cfg.credentials["cypher_service"])

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        yield
        if store is None:
            neo_store.close()

    app = FastAPI(title="KG Cypher & Ontology Microservice", version="2.0.0", lifespan=lifespan)

    @app.get("/health")
    def health() -> dict[str, Any]:
        return {
            "service": app_cfg.services["cypher"].service_name,
            "port": app_cfg.services["cypher"].port,
            "neo4j": neo_store.check_health(),
            "cypher_llm": ollama_cluster.get_instance_status("cypher"),
        }

    @app.get("/api/ontology")
    def get_ontology(_user: str = Depends(require_auth)) -> dict[str, Any]:
        try:
            overview = neo_store.get_graph_overview()
        except Exception as exc:
            raise HTTPException(status_code=503, detail=f"Neo4j overview unavailable: {exc}") from exc
        return {
            "prompt_schema": onto.to_prompt_schema(),
            "overview": overview,
        }

    @app.post("/api/cypher/execute")
    def execute_cypher(
        req: ExecuteCypherRequest,
        _user: str = Depends(require_auth),
    ) -> dict[str, Any]:
        try:
            cleaned = onto.validate_cypher(req.cypher)
            rows = neo_store.execute_read_cypher(cleaned, params=req.params)
            return {"cypher": cleaned, "count": len(rows), "records": rows}
        except CypherValidationError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"Neo4j execution error: {exc}") from exc

    @app.post("/api/cypher/generate-and-query")
    def generate_and_query(
        req: GenerateCypherRequest,
        _user: str = Depends(require_auth),
    ) -> dict[str, Any]:
        try:
            ollama_cluster.get_llm_spec(req.cypher_llm_key)
            validated_override = validate_model_name(req.model_override) if req.model_override else None
        except (KeyError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        try:
            return agent.generate_and_execute_cypher(
                question=req.question,
                history=req.history,
                cypher_llm_key=req.cypher_llm_key,
                model_override=validated_override,
            )
        except (KeyError, ValueError, CypherValidationError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc

    return app
