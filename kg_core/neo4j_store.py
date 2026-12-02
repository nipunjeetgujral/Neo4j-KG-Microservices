from __future__ import annotations

import json
import re
import threading
import time
from collections import defaultdict
from datetime import UTC, datetime
from typing import Any

from neo4j import Driver, GraphDatabase
from neo4j.graph import Node, Relationship
from neo4j.graph import Path as Neo4jPath

from kg_core.ontology import OntologySpec

LABEL_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _scalar_kind(v: Any) -> str | None:
    if isinstance(v, bool):
        return "bool"
    if isinstance(v, (int, float)):
        return "num"
    if isinstance(v, str):
        return "str"
    return None


def to_cypher_value(v: Any) -> Any:
    if v is None or isinstance(v, (bool, int, float, str)):
        return v
    if isinstance(v, (list, tuple)):
        if not v:
            return []
        kinds = {_scalar_kind(e) for e in v}
        if None not in kinds and len(kinds) == 1:
            return list(v)
        return json.dumps(v)
    return json.dumps(v)


def _clean_node_props(node: dict[str, Any]) -> dict[str, Any]:
    return {k: to_cypher_value(val) for k, val in node.items() if k != "type"}


def build_idempotent_ingest_queries(
    nodes: list[dict[str, Any]],
    edges: list[dict[str, Any]],
    ontology: OntologySpec,
    ingested_at: str | None = None,
) -> tuple[list[tuple[str, dict[str, Any]]], dict[str, Any]]:
    ts = ingested_at or datetime.now(UTC).isoformat()

    by_type: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for n in nodes:
        ntype = n["type"]
        if ntype not in ontology.entity_map:
            raise ValueError(f"Node label {ntype!r} is not declared in ontology.yaml")
        by_type[ntype].append(_clean_node_props(n))

    by_pred: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for e in edges:
        pred = e["predicate"]
        if pred not in ontology.relation_map:
            raise ValueError(f"Relationship predicate {pred!r} is not declared in ontology.yaml")
        props = {k: to_cypher_value(v) for k, v in e.items() if k not in ("source", "target", "predicate")}
        by_pred[pred].append({"source": e["source"], "target": e["target"], "props": props})

    queries: list[tuple[str, dict[str, Any]]] = []

    # Step 0: Indexes first so Phase 1 and Phase 2 MERGE/MATCH use O(1) index lookups
    for typ in ontology.entity_map:
        if not LABEL_RE.match(typ):
            raise ValueError(f"Invalid Neo4j label: {typ!r}")
        queries.append((f"CREATE INDEX IF NOT EXISTS FOR (n:`{typ}`) ON (n.id)", {}))

    # Phase 1: Idempotent Node MERGE
    for typ, rows in by_type.items():
        q = (
            f"UNWIND $rows AS r "
            f"MERGE (n:`{typ}` {{id: r.id}}) "
            f"ON CREATE SET n += r, n._ingested_at = $ingested_at "
            f"ON MATCH SET n += r, n._ingested_at = $ingested_at"
        )
        queries.append((q, {"rows": rows, "ingested_at": ts}))

    # Phase 2: Idempotent Relationship MERGE with explicit endpoint labels & bound rel var
    for pred, rows in by_pred.items():
        if not LABEL_RE.match(pred):
            raise ValueError(f"Invalid Neo4j relationship type: {pred!r}")
        src_label, tgt_label = ontology.relation_map[pred]
        q = (
            f"UNWIND $edges AS e "
            f"MATCH (a:`{src_label}` {{id: e.source}}) "
            f"MATCH (b:`{tgt_label}` {{id: e.target}}) "
            f"MERGE (a)-[rel:`{pred}`]->(b) "
            f"ON CREATE SET rel += e.props, rel._ingested_at = $ingested_at "
            f"ON MATCH SET rel += e.props, rel._ingested_at = $ingested_at"
        )
        queries.append((q, {"edges": rows, "ingested_at": ts}))

    summary = {
        "nodes": len(nodes),
        "edges": len(edges),
        "node_types": {t: len(r) for t, r in by_type.items()},
        "edge_predicates": {p: len(r) for p, r in by_pred.items()},
        "ingested_at": ts,
    }
    return queries, summary


def serialize_neo4j_value(val: Any) -> Any:
    if isinstance(val, Node):
        return {"_labels": sorted(val.labels), **dict(val)}
    if isinstance(val, Relationship):
        return {"_type": val.type, **dict(val)}
    if isinstance(val, Neo4jPath):
        return {
            "nodes": [serialize_neo4j_value(n) for n in val.nodes],
            "relationships": [serialize_neo4j_value(r) for r in val.relationships],
        }
    if isinstance(val, list):
        return [serialize_neo4j_value(item) for item in val]
    if isinstance(val, dict):
        return {k: serialize_neo4j_value(v) for k, v in val.items()}
    return val


class Neo4jStore:
    def __init__(
        self,
        uri: str,
        username: str,
        password: str,
        database: str,
        ontology: OntologySpec,
        driver: Driver | None = None,
    ) -> None:
        self.uri = uri
        self.username = username
        self.password = password
        self.database = database
        self.ontology = ontology
        self._driver = driver
        self._driver_lock = threading.Lock()

    def _get_driver(self) -> Driver:
        if self._driver is None:
            with self._driver_lock:
                if self._driver is None:
                    self._driver = GraphDatabase.driver(
                        self.uri,
                        auth=(self.username, self.password),
                    )
        return self._driver

    def close(self) -> None:
        with self._driver_lock:
            if self._driver is not None:
                self._driver.close()
                self._driver = None

    def wait_until_ready(self, retries: int = 20, delay_seconds: float = 2.0) -> bool:
        last_err: Exception | None = None
        for _ in range(retries):
            try:
                with self._get_driver().session(database=self.database) as session:
                    session.run("RETURN 1").consume()
                return True
            except Exception as exc:
                last_err = exc
                time.sleep(delay_seconds)
        if last_err:
            raise RuntimeError(f"Neo4j at {self.uri} not reachable: {last_err}") from last_err
        return False

    def check_health(self) -> dict[str, Any]:
        try:
            with self._get_driver().session(database=self.database) as session:
                rec = session.run("MATCH (n) RETURN count(n) AS node_count").single()
                count = int(rec["node_count"]) if rec else 0
            return {"reachable": True, "uri": self.uri, "node_count": count}
        except Exception as exc:
            return {"reachable": False, "uri": self.uri, "error": str(exc)}

    def ingest_graph(self, graph_data: dict[str, Any]) -> dict[str, Any]:
        nodes = graph_data.get("nodes", [])
        edges = graph_data.get("edges", [])
        queries, summary = build_idempotent_ingest_queries(nodes, edges, self.ontology)
        with self._get_driver().session(database=self.database) as session:
            for cypher, params in queries:
                session.run(cypher, params).consume()
        return summary

    def execute_read_cypher(
        self,
        cypher: str,
        params: dict[str, Any] | None = None,
        max_rows: int = 200,
    ) -> list[dict[str, Any]]:
        validated = self.ontology.validate_cypher(cypher)
        query_params = params or {}

        def _work(tx: Any) -> list[dict[str, Any]]:
            result = tx.run(validated, query_params)
            rows: list[dict[str, Any]] = []
            for idx, record in enumerate(result):
                if idx >= max_rows:
                    break
                rows.append({k: serialize_neo4j_value(record[k]) for k in record.keys()})
            return rows

        with self._get_driver().session(database=self.database) as session:
            return session.execute_read(_work)

    def get_graph_overview(self) -> dict[str, Any]:
        label_counts: dict[str, int] = {}
        for label in self.ontology.entity_map:
            rows = self.execute_read_cypher(f"MATCH (n:`{label}`) RETURN count(n) AS cnt")
            label_counts[label] = int(rows[0]["cnt"]) if rows else 0

        rel_counts: dict[str, int] = {}
        for pred in self.ontology.relation_map:
            rows = self.execute_read_cypher(f"MATCH ()-[r:`{pred}`]->() RETURN count(r) AS cnt")
            rel_counts[pred] = int(rows[0]["cnt"]) if rows else 0

        slideshows = self.execute_read_cypher(
            "MATCH (ss:SlideShow) OPTIONAL MATCH (ss)-[:CONTAINS]->(s:Slide)-[:AUTHORED_BY]->(a:Author) "
            "RETURN ss.filename AS filename, ss.title AS title, count(DISTINCT s) AS slides, "
            "collect(DISTINCT a.name) AS authors ORDER BY filename"
        )
        topics = self.execute_read_cypher(
            "MATCH (t:Topic)<-[:DISCUSSES]-(s:Slide) "
            "RETURN t.name AS topic, count(DISTINCT s) AS slide_count ORDER BY slide_count DESC"
        )

        return {
            "total_nodes": sum(label_counts.values()),
            "total_relationships": sum(rel_counts.values()),
            "label_counts": label_counts,
            "relationship_counts": rel_counts,
            "slideshows": slideshows,
            "topics": topics,
            "ontology": {
                "entities": self.ontology.entity_map,
                "relations": {k: {"from": v[0], "to": v[1]} for k, v in self.ontology.relation_map.items()},
            },
        }
