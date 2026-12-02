import os
import time
from pathlib import Path

import httpx
import pytest
from neo4j import GraphDatabase

from kg_core.config import load_config

ROOT_DIR = Path(__file__).resolve().parent.parent
RUN_E2E = os.environ.get("KG_RUN_E2E", "").lower() in ("1", "true", "yes")


@pytest.mark.e2e
@pytest.mark.skipif(not RUN_E2E, reason="Set KG_RUN_E2E=1 with Docker stack running")
def test_live_docker_microservices_stack_end_to_end():
    cfg = load_config(ROOT_DIR / "config.yml")
    neo_cred = cfg.credentials["neo4j"]
    ui_cred = cfg.credentials["web_ui"]
    chat_cred = cfg.credentials["chat_service"]
    ingest_cred = cfg.credentials["ingestion_service"]

    ui_base = f"http://localhost:{cfg.services['web_ui'].port}"
    chat_base = f"http://localhost:{cfg.services['chat'].port}"
    ingest_base = f"http://localhost:{cfg.services['ingestion'].port}"

    # 1. Wait for Neo4j (authenticating as canope / rainmaker) & services
    deadline = time.time() + 120
    neo4j_ready = False
    while time.time() < deadline:
        try:
            with GraphDatabase.driver(
                f"bolt://localhost:{cfg.neo4j.bolt_port}",
                auth=(neo_cred.username, neo_cred.password),
            ) as drv:
                with drv.session(database=cfg.neo4j.database) as sess:
                    sess.run("RETURN 1").consume()
            r1 = httpx.get(f"{ui_base}/health", timeout=5.0)
            r2 = httpx.get(f"{ingest_base}/health", timeout=5.0)
            if r1.status_code == 200 and r2.status_code == 200:
                neo4j_ready = True
                break
        except Exception:
            pass
        time.sleep(3)

    assert neo4j_ready, "Docker microservice stack did not become ready within timeout"

    # 2. Trigger idempotent ingestion into Neo4j
    ing = httpx.post(
        f"{ingest_base}/api/ingest",
        json={"extract_pptx": False},
        auth=(ingest_cred.username, ingest_cred.password),
        timeout=120.0,
    )
    assert ing.status_code == 200, ing.text
    assert ing.json()["neo4j_summary"]["nodes"] > 0

    # 3. Verify all 3 dedicated Ollama instances are reachable & on distinct ports
    llms = httpx.get(
        f"{chat_base}/api/llms",
        auth=(chat_cred.username, chat_cred.password),
        timeout=15.0,
    )
    assert llms.status_code == 200
    llm_map = llms.json()["llms"]
    ports = [info["port"] for info in llm_map.values()]
    assert len(ports) == len(set(ports)) == 3
    for info in llm_map.values():
        assert info["reachable"] is True

    # 4. Verify natural-language chat -> LLM Cypher generation -> Neo4j retrieval -> answer
    chat_resp = httpx.post(
        f"{ui_base}/api/chat",
        json={"message": "How many slide shows exist within the Knowledge Graph and who authored them?"},
        auth=(ui_cred.username, ui_cred.password),
        timeout=300.0,
    )
    assert chat_resp.status_code == 200, chat_resp.text
    data = chat_resp.json()
    assert "SlideShow" in data["cypher"]
    assert len(data["records"]) >= 1
    assert len(data["answer"].strip()) > 0
