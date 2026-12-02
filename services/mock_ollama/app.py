"""Deterministic Ollama-compatible stub server for CPU-only CI integration testing."""

from __future__ import annotations

import json
import os
from typing import Any

from fastapi import FastAPI
from pydantic import BaseModel

app = FastAPI(title="CI Ollama Stub")
ROLE = os.environ.get("MOCK_LLM_ROLE", "generic")
MODEL_NAME = os.environ.get("MOCK_MODEL_NAME", "ci-local-llm:latest")


class ChatBody(BaseModel):
    model: str
    messages: list[dict[str, str]]
    stream: bool = False
    options: dict[str, Any] | None = None


@app.get("/api/tags")
def tags() -> dict[str, Any]:
    return {"models": [{"name": MODEL_NAME}]}


@app.post("/api/pull")
def pull() -> dict[str, Any]:
    return {"status": "success"}


@app.post("/api/chat")
def chat(body: ChatBody) -> dict[str, Any]:
    user_msg = "\n".join(m.get("content", "") for m in body.messages if m.get("role") == "user").lower()
    sys_msg = "\n".join(m.get("content", "") for m in body.messages if m.get("role") == "system")

    if "cypher query generator" in sys_msg.lower() or ROLE == "cypher":
        if "technology" in user_msg:
            cypher = (
                "MATCH (ss:SlideShow)-[:CONTAINS]->(s:Slide)-[:DISCUSSES]->(t:Topic) "
                "WHERE toLower(t.name) CONTAINS 'technology' "
                "RETURN DISTINCT ss.filename AS filename, t.name AS topic ORDER BY filename"
            )
        elif "author" in user_msg or "who" in user_msg:
            cypher = (
                "MATCH (ss:SlideShow)-[:CONTAINS]->(s:Slide)-[:AUTHORED_BY]->(a:Author) "
                "RETURN DISTINCT ss.filename AS filename, a.name AS author ORDER BY filename"
            )
        elif "how many" in user_msg or "count" in user_msg:
            cypher = "MATCH (ss:SlideShow) RETURN count(ss) AS slide_show_count"
        else:
            cypher = (
                "MATCH (ss:SlideShow)-[:CONTAINS]->(s:Slide) "
                "RETURN ss.filename AS filename, count(s) AS slides ORDER BY filename LIMIT 25"
            )
        return {"model": body.model, "message": {"role": "assistant", "content": cypher}}

    # Chat synthesis role: summarize actual Neo4j evidence passed in prompt
    raw_last = body.messages[-1].get("content", "") if body.messages else ""
    summary = f"Grounded response from {body.model}: "
    if "Retrieved Neo4j Evidence:" in raw_last:
        evidence_part = raw_last.split("Retrieved Neo4j Evidence:", 1)[1].strip()
        try:
            ev = json.loads(evidence_part)
            summary += f"executed `{ev.get('executed_cypher')}` returning {ev.get('record_count')} records: {json.dumps(ev.get('records', [])[:5])}"
        except Exception:
            summary += evidence_part[:300]
    else:
        summary += raw_last[:200]
    return {"model": body.model, "message": {"role": "assistant", "content": summary}}
