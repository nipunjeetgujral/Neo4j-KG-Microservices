from pathlib import Path
from unittest.mock import MagicMock

import httpx
from fastapi.testclient import TestClient

from kg_core.config import load_config
from kg_core.neo4j_store import Neo4jStore
from kg_core.ollama_client import OllamaClusterClient
from kg_core.ontology import load_ontology_spec
from services.chat_gateway.app import create_chat_api_app, create_web_ui_app
from services.cypher_service.app import create_cypher_app
from services.ingestion_service.app import create_ingestion_app

ROOT_DIR = Path(__file__).resolve().parent.parent
AUTH = ("canope", "rainmaker")


def _fake_store(onto):
    store = MagicMock(spec=Neo4jStore)
    store.ontology = onto
    store.check_health.return_value = {"reachable": True, "uri": "bolt://kg-neo4j:7687", "node_count": 5600}
    store.ingest_graph.return_value = {"nodes": 5600, "edges": 5959}
    store.get_graph_overview.return_value = {
        "total_nodes": 5600,
        "total_relationships": 5959,
        "label_counts": {"SlideShow": 8, "Slide": 153},
        "relationship_counts": {"CONTAINS": 153},
        "slideshows": [
            {"filename": "Promyse Ferguson Final.pptx", "slides": 18, "authors": ["Promyse Ferguson"]}
        ],
        "topics": [{"topic": "technology", "slide_count": 42}],
        "ontology": {"entities": onto.entity_map, "relations": {}},
    }

    def run_cypher(q, params=None, max_rows=200):
        onto.validate_cypher(q)
        return [{"filename": "Promyse Ferguson Final.pptx", "author": "Promyse Ferguson"}]

    store.execute_read_cypher.side_effect = run_cypher
    return store


def _fake_ollama(cfg):
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/api/tags":
            return httpx.Response(200, json={"models": [{"name": "gemma4:12B"}, {"name": "gemma4:31b"}]})
        if f":{cfg.llms['cypher'].port}" in str(request.url):
            return httpx.Response(
                200,
                json={
                    "message": {
                        "content": (
                            "MATCH (ss:SlideShow)-[:CONTAINS]->(s:Slide)-[:AUTHORED_BY]->(a:Author) "
                            "RETURN DISTINCT ss.filename AS filename, a.name AS author LIMIT 25"
                        )
                    }
                },
            )
        return httpx.Response(
            200,
            json={"message": {"content": "Promyse Ferguson authored 'Promyse Ferguson Final.pptx'."}},
        )

    return OllamaClusterClient(cfg, transport=httpx.MockTransport(handler))


def test_auth_enforced_with_canope_rainmaker_across_services():
    cfg = load_config(ROOT_DIR / "config.yml")
    onto = load_ontology_spec(ROOT_DIR / "ontology.yaml")
    store = _fake_store(onto)
    ollama = _fake_ollama(cfg)

    cypher_client = TestClient(create_cypher_app(cfg=cfg, ontology=onto, store=store, ollama=ollama))
    assert cypher_client.get("/api/ontology").status_code == 401
    assert cypher_client.get("/api/ontology", auth=("wrong", "creds")).status_code == 401
    assert cypher_client.get("/api/ontology", auth=AUTH).status_code == 200


def test_cypher_service_validates_and_generates_queries():
    cfg = load_config(ROOT_DIR / "config.yml")
    onto = load_ontology_spec(ROOT_DIR / "ontology.yaml")
    store = _fake_store(onto)
    ollama = _fake_ollama(cfg)

    client = TestClient(create_cypher_app(cfg=cfg, ontology=onto, store=store, ollama=ollama))

    bad = client.post("/api/cypher/execute", json={"cypher": "MATCH (n:Slide) DELETE n"}, auth=AUTH)
    assert bad.status_code == 400

    ok = client.post(
        "/api/cypher/execute",
        json={"cypher": "MATCH (ss:SlideShow) RETURN ss.filename AS filename"},
        auth=AUTH,
    )
    assert ok.status_code == 200
    assert ok.json()["count"] == 1

    gen = client.post(
        "/api/cypher/generate-and-query",
        json={"question": "Who authored the presentations?"},
        auth=AUTH,
    )
    assert gen.status_code == 200
    assert "AUTHORED_BY" in gen.json()["cypher"]
    assert gen.json()["records"][0]["author"] == "Promyse Ferguson"


def test_ingestion_service_ingests_graph_and_reports_stats(tmp_path, monkeypatch):
    monkeypatch.setenv("KG_TRIPLETS_DIR", str(tmp_path / "triplets"))
    monkeypatch.setenv("KG_GRAPH_JSON_PATH", str(tmp_path / "knowledge_graph.json"))
    cfg = load_config(ROOT_DIR / "config.yml")
    onto = load_ontology_spec(ROOT_DIR / "ontology.yaml")
    store = _fake_store(onto)

    client = TestClient(
        create_ingestion_app(cfg=cfg, ontology=onto, store=store, auto_ingest_on_startup=False)
    )
    resp = client.post("/api/ingest", json={"extract_pptx": False}, auth=AUTH)
    assert resp.status_code == 200
    assert resp.json()["neo4j_summary"]["nodes"] == 5600


def test_ingestion_resolve_paths_falls_back_when_configured_host_root_missing(tmp_path, monkeypatch):
    monkeypatch.delenv("KG_STRUCTURED_IR_DIR", raising=False)
    monkeypatch.delenv("KG_TRIPLETS_DIR", raising=False)
    monkeypatch.delenv("KG_GRAPH_JSON_PATH", raising=False)
    cfg = load_config(ROOT_DIR / "config.yml")
    cfg.volumes["pptx_source_dir"] = "/nonexistent_ci_host_root/pptx"
    cfg.volumes["structured_ir_dir"] = "/nonexistent_ci_host_root/structured_ir"
    cfg.volumes["triplets_dir"] = "/nonexistent_ci_host_root/triplets"
    cfg.volumes["knowledge_graph_json"] = "/nonexistent_ci_host_root/knowledge_graph.json"

    onto = load_ontology_spec(ROOT_DIR / "ontology.yaml")
    store = _fake_store(onto)
    client = TestClient(
        create_ingestion_app(cfg=cfg, ontology=onto, store=store, auto_ingest_on_startup=False)
    )
    resp = client.post("/api/ingest", json={"extract_pptx": False}, auth=AUTH)
    assert resp.status_code == 200, resp.text
    assert resp.json()["neo4j_summary"]["nodes"] == 5600


def test_concurrent_ingest_requests_are_serialized(tmp_path, monkeypatch):
    import concurrent.futures
    import time

    monkeypatch.setenv("KG_TRIPLETS_DIR", str(tmp_path / "triplets"))
    monkeypatch.setenv("KG_GRAPH_JSON_PATH", str(tmp_path / "knowledge_graph.json"))

    cfg = load_config(ROOT_DIR / "config.yml")
    onto = load_ontology_spec(ROOT_DIR / "ontology.yaml")
    store = _fake_store(onto)

    active = 0
    max_concurrent = 0

    def slow_ingest(_graph):
        nonlocal active, max_concurrent
        active += 1
        max_concurrent = max(max_concurrent, active)
        time.sleep(0.08)
        active -= 1
        return {"nodes": 5600, "edges": 5959}

    store.ingest_graph.side_effect = slow_ingest
    client = TestClient(
        create_ingestion_app(cfg=cfg, ontology=onto, store=store, auto_ingest_on_startup=False)
    )

    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(client.post, "/api/ingest", json={"extract_pptx": False}, auth=AUTH)
        f2 = pool.submit(client.post, "/api/ingest", json={"extract_pptx": False}, auth=AUTH)
        assert f1.result().status_code == 200
        assert f2.result().status_code == 200

    assert max_concurrent == 1


def test_chat_service_and_web_ui_end_to_end_flow():
    cfg = load_config(ROOT_DIR / "config.yml")
    onto = load_ontology_spec(ROOT_DIR / "ontology.yaml")
    store = _fake_store(onto)
    ollama = _fake_ollama(cfg)

    cypher_app = create_cypher_app(cfg=cfg, ontology=onto, store=store, ollama=ollama)
    ingest_app = create_ingestion_app(cfg=cfg, ontology=onto, store=store, auto_ingest_on_startup=False)

    cypher_transport = httpx.WSGITransport if hasattr(httpx, "WSGITransport") else None
    _ = cypher_transport  # ASGITransport used via TestClient adapter below
    cypher_tc = TestClient(cypher_app)
    ingest_tc = TestClient(ingest_app)

    def bridge_handler(request: httpx.Request) -> httpx.Response:
        target = cypher_tc if f":{cfg.services['cypher'].port}" in str(request.url) else ingest_tc
        r = target.request(
            request.method,
            request.url.path,
            content=request.content,
            headers=dict(request.headers),
        )
        return httpx.Response(r.status_code, content=r.content, headers=dict(r.headers))

    chat_app = create_chat_api_app(
        cfg=cfg,
        ollama=ollama,
        service_transport=httpx.MockTransport(bridge_handler),
    )
    chat_tc = TestClient(chat_app)

    llms_resp = chat_tc.get("/api/llms", auth=AUTH)
    assert llms_resp.status_code == 200
    assert set(llms_resp.json()["llms"].keys()) == {"cypher", "chat", "semantic"}

    switch_resp = chat_tc.post(
        "/api/llms/select",
        json={"llm_key": "chat", "model": "gemma4:12B"},
        auth=AUTH,
    )
    assert switch_resp.status_code == 200
    assert switch_resp.json()["active_model"] == "gemma4:12B"

    chat_resp = chat_tc.post(
        "/api/chat",
        json={"message": "Who authored Promyse Ferguson Final?", "session_id": "s1"},
        auth=AUTH,
    )
    assert chat_resp.status_code == 200
    payload = chat_resp.json()
    assert "Promyse Ferguson" in payload["answer"]
    assert "AUTHORED_BY" in payload["cypher"]
    assert len(payload["records"]) == 1

    def ui_bridge(request: httpx.Request) -> httpx.Response:
        r = chat_tc.request(
            request.method,
            request.url.path,
            content=request.content,
            headers=dict(request.headers),
        )
        return httpx.Response(r.status_code, content=r.content, headers=dict(r.headers))

    ui_app = create_web_ui_app(cfg=cfg, chat_transport=httpx.MockTransport(ui_bridge))
    ui_tc = TestClient(ui_app)

    assert ui_tc.get("/").status_code == 401
    html_resp = ui_tc.get("/", auth=AUTH)
    assert html_resp.status_code == 200
    assert "Knowledge Graph" in html_resp.text

    proxied_chat = ui_tc.post(
        "/api/chat",
        json={"message": "Who authored Promyse Ferguson Final?", "session_id": "s1"},
        auth=AUTH,
    )
    assert proxied_chat.status_code == 200
    assert "Promyse Ferguson" in proxied_chat.json()["answer"]


def test_web_ui_blocks_xss_model_names_and_proxy_path_traversal():
    cfg = load_config(ROOT_DIR / "config.yml")
    ollama = _fake_ollama(cfg)
    chat_tc = TestClient(create_chat_api_app(cfg=cfg, ollama=ollama))

    xss = chat_tc.post(
        "/api/llms/select",
        json={"llm_key": "chat", "model": "<img src=x onerror=alert(1)>"},
        auth=AUTH,
    )
    assert xss.status_code == 400

    ui_tc = TestClient(create_web_ui_app(cfg=cfg))
    trav = ui_tc.get("/api/%2e%2e/health", auth=AUTH)
    assert trav.status_code == 400

    html = ui_tc.get("/", auth=AUTH).text
    assert "escapeHtml(info.active_model)" in html
    assert "escapeHtml(lbl)" in html


def test_runtime_cypher_model_selection_propagates_to_cypher_service():
    import json as _json

    cfg = load_config(ROOT_DIR / "config.yml")
    ollama = _fake_ollama(cfg)
    captured_payloads = []

    def bridge_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/cypher/generate-and-query":
            body = _json.loads(request.content.decode("utf-8"))
            captured_payloads.append(body)
            return httpx.Response(
                200,
                json={
                    "cypher": "MATCH (ss:SlideShow) RETURN ss.filename AS filename",
                    "records": [{"filename": "Deck.pptx"}],
                    "supplementary_records": [],
                    "attempts": 1,
                    "model": body.get("model_override"),
                },
            )
        return httpx.Response(200, json={})

    chat_tc = TestClient(
        create_chat_api_app(
            cfg=cfg,
            ollama=ollama,
            service_transport=httpx.MockTransport(bridge_handler),
        )
    )
    sel = chat_tc.post(
        "/api/llms/select",
        json={"llm_key": "cypher", "model": "gemma4:12B"},
        auth=AUTH,
    )
    assert sel.status_code == 200

    resp = chat_tc.post("/api/chat", json={"message": "List decks"}, auth=AUTH)
    assert resp.status_code == 200
    assert captured_payloads[-1]["model_override"] == "gemma4:12B"


def test_upstream_and_neo4j_failures_return_structured_errors():
    cfg = load_config(ROOT_DIR / "config.yml")
    onto = load_ontology_spec(ROOT_DIR / "ontology.yaml")
    store = _fake_store(onto)
    store.get_graph_overview.side_effect = RuntimeError("Neo4j unavailable")
    ollama = _fake_ollama(cfg)

    cypher_tc = TestClient(
        create_cypher_app(cfg=cfg, ontology=onto, store=store, ollama=ollama),
        raise_server_exceptions=False,
    )
    onto_resp = cypher_tc.get("/api/ontology", auth=AUTH)
    assert onto_resp.status_code == 503
    assert "Neo4j" in onto_resp.json()["detail"]

    ingest_tc = TestClient(
        create_ingestion_app(cfg=cfg, ontology=onto, store=store, auto_ingest_on_startup=False),
        raise_server_exceptions=False,
    )
    stats_resp = ingest_tc.get("/api/stats", auth=AUTH)
    assert stats_resp.status_code == 503

    def failing_transport(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("upstream booting", request=request)

    chat_tc = TestClient(
        create_chat_api_app(
            cfg=cfg,
            ollama=ollama,
            service_transport=httpx.MockTransport(failing_transport),
        ),
        raise_server_exceptions=False,
    )
    assert chat_tc.get("/api/graph/overview", auth=AUTH).status_code == 503
    assert (
        chat_tc.post("/api/chat", json={"message": "hi", "chat_llm_key": "bad_key"}, auth=AUTH).status_code
        == 400
    )

    async def failing_async(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("chat booting", request=request)

    ui_tc = TestClient(
        create_web_ui_app(cfg=cfg, chat_transport=httpx.MockTransport(failing_async)),
        raise_server_exceptions=False,
    )
    ui_err = ui_tc.get("/api/llms", auth=AUTH)
    assert ui_err.status_code == 503
    assert "detail" in ui_err.json()


def test_cypher_service_and_ollama_chat_validate_model_override_and_llm_keys():
    import pytest

    cfg = load_config(ROOT_DIR / "config.yml")
    onto = load_ontology_spec(ROOT_DIR / "ontology.yaml")
    store = _fake_store(onto)
    ollama = _fake_ollama(cfg)

    with pytest.raises(ValueError, match="Invalid Ollama model"):
        ollama.chat("chat", messages=[{"role": "user", "content": "hi"}], model_override="<bad model>")

    cypher_tc = TestClient(create_cypher_app(cfg=cfg, ontology=onto, store=store, ollama=ollama))
    bad_key = cypher_tc.post(
        "/api/cypher/generate-and-query",
        json={"question": "List decks", "cypher_llm_key": "unknown_key"},
        auth=AUTH,
    )
    assert bad_key.status_code == 400

    bad_model = cypher_tc.post(
        "/api/cypher/generate-and-query",
        json={"question": "List decks", "model_override": "<script>alert(1)</script>"},
        auth=AUTH,
    )
    assert bad_model.status_code == 400
