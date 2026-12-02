import json
from pathlib import Path
from unittest.mock import MagicMock

import httpx

from kg_core.config import load_config
from kg_core.cypher_agent import KnowledgeGraphCypherAgent, strip_thinking_blocks
from kg_core.neo4j_store import Neo4jStore
from kg_core.ollama_client import OllamaClusterClient
from kg_core.ontology import load_ontology_spec

ROOT_DIR = Path(__file__).resolve().parent.parent


def test_ollama_cluster_routes_each_llm_to_dedicated_instance_and_strips_think_tags():
    cfg = load_config(ROOT_DIR / "config.yml")
    seen_urls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_urls.append(str(request.url))
        return httpx.Response(
            200,
            json={
                "message": {
                    "role": "assistant",
                    "content": "<think>internal reasoning</think>MATCH (ss:SlideShow) RETURN count(ss) AS cnt",
                }
            },
        )

    transport = httpx.MockTransport(handler)
    cluster = OllamaClusterClient(cfg, transport=transport)

    out_cypher = cluster.chat("cypher", [{"role": "user", "content": "count decks"}])
    out_chat = cluster.chat("chat", [{"role": "user", "content": "hello"}])

    assert strip_thinking_blocks("<think>abc</think> final ") == "final"
    assert out_cypher == "MATCH (ss:SlideShow) RETURN count(ss) AS cnt"
    assert out_chat == "MATCH (ss:SlideShow) RETURN count(ss) AS cnt"
    assert f":{cfg.llms['cypher'].port}/api/chat" in seen_urls[0]
    assert f":{cfg.llms['chat'].port}/api/chat" in seen_urls[1]
    assert seen_urls[0] != seen_urls[1]


def test_cypher_agent_self_repairs_invalid_first_query_and_synthesizes_answer():
    cfg = load_config(ROOT_DIR / "config.yml")
    onto = load_ontology_spec(ROOT_DIR / "ontology.yaml")

    cypher_calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal cypher_calls
        url = str(request.url)
        if f":{cfg.llms['cypher'].port}" in url:
            cypher_calls += 1
            if cypher_calls == 1:
                bad = "MATCH (p:Person) RETURN p.name"
                return httpx.Response(200, json={"message": {"content": bad}})
            fixed = (
                "```cypher\n"
                "MATCH (ss:SlideShow)-[:CONTAINS]->(s:Slide)-[:AUTHORED_BY]->(a:Author) "
                "RETURN DISTINCT a.name AS author, ss.filename AS deck\n```"
            )
            return httpx.Response(200, json={"message": {"content": fixed}})

        body = json.loads(request.content.decode("utf-8"))
        prompt_blob = json.dumps(body["messages"])
        assert "Ada Lovelace" in prompt_blob
        return httpx.Response(
            200,
            json={
                "message": {
                    "content": "Ada Lovelace authored Ada_Final.pptx based on the AUTHORED_BY relation."
                }
            },
        )

    cluster = OllamaClusterClient(cfg, transport=httpx.MockTransport(handler))
    store = MagicMock(spec=Neo4jStore)
    store.ontology = onto
    store.execute_read_cypher.side_effect = lambda q, params=None, max_rows=200: [
        {"author": "Ada Lovelace", "deck": "Ada_Final.pptx"}
    ]

    agent = KnowledgeGraphCypherAgent(ontology=onto, store=store, ollama=cluster)
    result = agent.answer_question("Who authored each presentation?")

    assert cypher_calls == 2
    assert "AUTHORED_BY" in result["cypher"]
    assert result["records"] == [{"author": "Ada Lovelace", "deck": "Ada_Final.pptx"}]
    assert "Ada Lovelace" in result["answer"]
    assert result["attempts"] == 2
