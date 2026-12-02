from __future__ import annotations

import json
import re
from typing import Any

from kg_core.neo4j_store import Neo4jStore
from kg_core.ollama_client import OllamaClusterClient, strip_thinking_blocks
from kg_core.ontology import OntologySpec

__all__ = ["KnowledgeGraphCypherAgent", "strip_thinking_blocks"]


class KnowledgeGraphCypherAgent:
    """Ontology-grounded Text-to-Cypher & Conversational Retrieval Agent."""

    def __init__(
        self,
        ontology: OntologySpec,
        store: Neo4jStore,
        ollama: OllamaClusterClient,
    ) -> None:
        self.ontology = ontology
        self.store = store
        self.ollama = ollama

    def _cypher_system_prompt(self) -> str:
        return (
            "You are an expert Neo4j Cypher query generator for a rigid Ontology Knowledge Graph.\n"
            "Your ONLY task is to output a single valid, read-only Neo4j Cypher query that retrieves "
            "the best information relevant to the user's question.\n\n"
            f"{self.ontology.to_prompt_schema()}\n\n"
            "STRICT RULES:\n"
            "1. Output ONLY the Cypher query (no prose, no explanations, no markdown commentary).\n"
            "2. Use ONLY node labels and relationship types listed in the ontology above, respecting exact arrow direction.\n"
            "3. Never use mutating clauses (CREATE, MERGE, DELETE, DETACH, SET, REMOVE, DROP).\n"
            "4. Use case-insensitive `toLower(...) CONTAINS toLower(...)` when matching names, filenames, topics, or text.\n"
            "5. Always project meaningful scalar fields in RETURN (e.g., ss.filename, s.slide_number, a.name, s.content) "
            "and add `LIMIT 50` when returning granular slide/shape/run rows.\n"
        )

    def _fallback_broad_search(self, question: str) -> tuple[str, list[dict[str, Any]]]:
        tokens = [
            w.lower()
            for w in re.findall(r"[A-Za-z0-9]{3,}", question)
            if w.lower()
            not in {
                "what",
                "which",
                "where",
                "when",
                "who",
                "how",
                "many",
                "does",
                "are",
                "the",
                "within",
                "knowledge",
                "graph",
                "slide",
                "slides",
                "show",
                "shows",
                "presentation",
                "presentations",
                "about",
                "tell",
                "list",
                "every",
                "each",
                "from",
                "with",
                "have",
                "that",
                "this",
            }
        ]
        if not tokens:
            cypher = (
                "MATCH (ss:SlideShow) "
                "OPTIONAL MATCH (ss)-[:CONTAINS]->(s:Slide)-[:AUTHORED_BY]->(a:Author) "
                "RETURN ss.filename AS filename, ss.title AS title, count(DISTINCT s) AS slide_count, "
                "collect(DISTINCT a.name) AS authors ORDER BY filename LIMIT 25"
            )
            return cypher, self.store.execute_read_cypher(cypher)

        kw = tokens[0]
        cypher = (
            "MATCH (ss:SlideShow)-[:CONTAINS]->(s:Slide) "
            "OPTIONAL MATCH (s)-[:AUTHORED_BY]->(a:Author) "
            "OPTIONAL MATCH (s)-[:DISCUSSES]->(t:Topic) "
            "WHERE toLower(coalesce(ss.filename, '')) CONTAINS $kw "
            "OR toLower(coalesce(s.content, '')) CONTAINS $kw "
            "OR toLower(coalesce(a.name, '')) CONTAINS $kw "
            "OR toLower(coalesce(t.name, '')) CONTAINS $kw "
            "RETURN DISTINCT ss.filename AS filename, s.slide_number AS slide_number, "
            "a.name AS author, collect(DISTINCT t.name) AS topics, s.content AS content "
            "ORDER BY filename, slide_number LIMIT 25"
        )
        return cypher, self.store.execute_read_cypher(cypher, params={"kw": kw})

    def generate_and_execute_cypher(
        self,
        question: str,
        history: list[dict[str, str]] | None = None,
        cypher_llm_key: str = "cypher",
        model_override: str | None = None,
        max_attempts: int = 2,
    ) -> dict[str, Any]:
        messages: list[dict[str, str]] = [{"role": "system", "content": self._cypher_system_prompt()}]
        if history:
            for turn in history[-4:]:
                if turn.get("role") in ("user", "assistant") and turn.get("content"):
                    messages.append({"role": turn["role"], "content": turn["content"]})
        messages.append({"role": "user", "content": f"User question: {question}"})

        last_error: str | None = None
        last_candidate: str = ""

        for attempt in range(1, max_attempts + 1):
            raw_output = self.ollama.chat(
                cypher_llm_key,
                messages=messages,
                model_override=model_override,
                temperature_override=0.0,
            )
            last_candidate = raw_output
            try:
                validated_cypher = self.ontology.validate_cypher(raw_output)
                records = self.store.execute_read_cypher(validated_cypher)
                supplementary_records: list[dict[str, Any]] = []
                if not records:
                    _, supplementary_records = self._fallback_broad_search(question)
                return {
                    "cypher": validated_cypher,
                    "records": records,
                    "supplementary_records": supplementary_records,
                    "attempts": attempt,
                    "llm_key": cypher_llm_key,
                    "model": model_override or self.ollama.active_model_for(cypher_llm_key),
                    "repaired": attempt > 1,
                }
            except Exception as exc:
                last_error = str(exc)
                messages.append({"role": "assistant", "content": raw_output})
                messages.append(
                    {
                        "role": "user",
                        "content": (
                            f"Your Cypher query failed validation/execution with error:\n{last_error}\n"
                            "Fix the query so it strictly uses ONLY the ontology labels and directed relationships, "
                            "and output ONLY the corrected read-only Cypher query."
                        ),
                    }
                )

        fallback_cypher, fallback_records = self._fallback_broad_search(question)
        return {
            "cypher": fallback_cypher,
            "records": fallback_records,
            "supplementary_records": [],
            "attempts": max_attempts,
            "llm_key": cypher_llm_key,
            "model": model_override or self.ollama.active_model_for(cypher_llm_key),
            "repaired": False,
            "fallback_used": True,
            "initial_error": last_error,
            "failed_candidate": last_candidate,
        }

    def synthesize_answer(
        self,
        question: str,
        cypher: str,
        records: list[dict[str, Any]],
        supplementary_records: list[dict[str, Any]] | None = None,
        history: list[dict[str, str]] | None = None,
        chat_llm_key: str = "chat",
        model_override: str | None = None,
    ) -> dict[str, Any]:
        sys_prompt = (
            "You are the Knowledge Graph Liaison Assistant. Answer the user's question accurately and concisely "
            "using ONLY the Neo4j Knowledge Graph query results and ontology provided below.\n"
            "- Cite concrete entity identifiers (e.g., presentation filenames, slide numbers, author names, topics).\n"
            "- If the retrieved records are empty and do not contain the answer, state clearly what was queried and "
            "that no matching entries exist in the Knowledge Graph—never fabricate facts.\n"
        )
        evidence_payload = {
            "executed_cypher": cypher,
            "record_count": len(records),
            "records": records[:50],
        }
        if supplementary_records:
            evidence_payload["supplementary_records"] = supplementary_records[:20]

        messages: list[dict[str, str]] = [{"role": "system", "content": sys_prompt}]
        if history:
            for turn in history[-6:]:
                if turn.get("role") in ("user", "assistant") and turn.get("content"):
                    messages.append({"role": turn["role"], "content": turn["content"]})

        messages.append(
            {
                "role": "user",
                "content": (
                    f"User Question:\n{question}\n\n"
                    f"Retrieved Neo4j Evidence:\n{json.dumps(evidence_payload, indent=2, default=str)}"
                ),
            }
        )

        answer = self.ollama.chat(chat_llm_key, messages=messages, model_override=model_override)
        return {
            "answer": answer,
            "chat_llm_key": chat_llm_key,
            "chat_model": model_override or self.ollama.active_model_for(chat_llm_key),
        }

    def answer_question(
        self,
        question: str,
        history: list[dict[str, str]] | None = None,
        chat_llm_key: str = "chat",
        cypher_llm_key: str = "cypher",
        chat_model_override: str | None = None,
        cypher_model_override: str | None = None,
    ) -> dict[str, Any]:
        cypher_res = self.generate_and_execute_cypher(
            question=question,
            history=history,
            cypher_llm_key=cypher_llm_key,
            model_override=cypher_model_override,
        )
        synth = self.synthesize_answer(
            question=question,
            cypher=cypher_res["cypher"],
            records=cypher_res["records"],
            supplementary_records=cypher_res.get("supplementary_records"),
            history=history,
            chat_llm_key=chat_llm_key,
            model_override=chat_model_override,
        )
        return {
            "answer": synth["answer"],
            "cypher": cypher_res["cypher"],
            "records": cypher_res["records"],
            "supplementary_records": cypher_res.get("supplementary_records", []),
            "attempts": cypher_res["attempts"],
            "fallback_used": cypher_res.get("fallback_used", False),
            "llms_used": {
                "cypher": {
                    "llm_key": cypher_res["llm_key"],
                    "model": cypher_res["model"],
                },
                "chat": {
                    "llm_key": synth["chat_llm_key"],
                    "model": synth["chat_model"],
                },
            },
        }
