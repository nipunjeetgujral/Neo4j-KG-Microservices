#!/usr/bin/env python3
"""
Import KG/knowledge_graph.json into a Neo4j instance over Bolt.

The knowledge graph is stored as a plain JSON file (the export of the networkx
DiGraph builder), NOT in a database. This script ingests it into *your own*
Neo4j so it can be viewed in Neo4j Browser.

  pip install neo4j
  NEO4J_URL=bolt://localhost:7687 \\
  NEO4J_USER=neo4j \\
  NEO4J_PASSWORD=your_password \\
  python3 import_to_neo4j.py KG/knowledge_graph.json

Dry run (no database, driver not required) to preview what it would create:
  python3 import_to_neo4j.py KG/knowledge_graph.json --dry-run

Each JSON node becomes a Neo4j node whose label is its `type`; its `id` is kept
unique. Each edge becomes a relationship labelled with its `predicate`. The
import is idempotent (MERGE), so re-running is safe.
"""
import json
import os
import re
import sys
from collections import defaultdict

LABEL_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _is_primitive(v):
    return v is None or isinstance(v, (str, bool, int, float))


def to_cypher_value(v):
    """Convert a Python value to one Neo4j can store in a property.

    Neo4j rejects "collections containing collections" (e.g. a table's rows,
    which are a list of lists). Primitives, booleans, None, flat lists of
    primitives, and maps of primitives pass through unchanged; anything nested
    is serialized to a JSON string so no data is lost (it parses back exactly).
    """
    if v is None or isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return v
    if isinstance(v, str):
        return v
    if isinstance(v, (list, tuple)):
        if all(_is_primitive(e) for e in v):
            return [to_cypher_value(e) for e in v]
        return json.dumps(v)
    if isinstance(v, dict):
        transformed = {k: to_cypher_value(val) for k, val in v.items()}
        if any(not _is_primitive(val) for val in transformed.values()):
            return json.dumps(v)
        return transformed
    return json.dumps(v)


def _clean(node):
    """Strip the type field and cast every property to a Neo4j-storable value."""
    return {k: to_cypher_value(val) for k, val in node.items() if k != "type"}


def build_queries(nodes, edges):
    """Return (queries, stats). Nodes grouped by entity type, edges by predicate.

    Node/relationship labels are interpolated only after a regex identity check,
    so they are Neo4j-safe. All values/ids flow through query parameters (never
    string-interpolated), which sidesteps every escaping/injection hazard.
    """
    by_type = defaultdict(list)
    for n in nodes:
        by_type[n["type"]].append(_clean(n))

    by_pred = defaultdict(list)
    for e in edges:
        props = {k: to_cypher_value(v)
                 for k, v in e.items() if k not in ("source", "target", "predicate")}
        by_pred[e["predicate"]].append(
            {"source": e["source"], "target": e["target"], "props": props}
        )

    queries = []
    for typ, rows in by_type.items():
        if not LABEL_RE.match(typ):
            raise ValueError(f"Invalid Neo4j node label: {typ!r}")
        q = ("UNWIND $rows AS r "
             "MERGE (n:`" + typ + "` {id: r.id}) "
             "SET n += r")
        queries.append((q, {"rows": rows}))
    for pred, rows in by_pred.items():
        if not LABEL_RE.match(pred):
            raise ValueError(f"Invalid Neo4j relationship label: {pred!r}")
        q = (
            "UNWIND $edges AS e "
            "MERGE (a {id: e.source}) "
            "MERGE (b {id: e.target}) "
            "MERGE (a)-[rel:`" + pred + "`]->(b) "
        )
        q += "SET rel += e.props"
        queries.append((q, {"edges": rows}))
    for typ in by_type:
        q = ("CREATE INDEX IF NOT EXISTS "
             "FOR (n:`" + typ + "`) ON (n.id)")
        queries.append((q, {}))

    stats = {
        "nodes": len(nodes),
        "edges": len(edges),
        "node_types": {t: len(r) for t, r in by_type.items()},
        "edge_predicates": {p: len(r) for p, r in by_pred.items()},
    }
    return queries, stats


def main():
    argv = [a for a in sys.argv[1:]]
    dry = "--dry-run" in argv
    path = next((a for a in argv if not a.startswith("--")), "knowledge_graph.json")

    with open(path) as f:
        g = json.load(f)
    nodes, edges = g.get("nodes", []), g.get("edges", [])

    queries, stats = build_queries(nodes, edges)

    if dry:
        print(f"[dry-run] would ingest {stats['nodes']} nodes / {stats['edges']} edges")
        print("[dry-run] node types:", stats["node_types"])
        print("[dry-run] edge predicates:", stats["edge_predicates"])
        print("\n[dry-run] example statements (first 4):")
        for q, _ in queries[:4]:
            print("  " + q.replace("\n", " ") + ";")
        return

    try:
        from neo4j import GraphDatabase
    except ImportError:
        sys.exit("The `neo4j` Python driver is required: pip install neo4j")

    from kg_core.config import load_config

    cfg = load_config()
    neo_cred = cfg.credentials["neo4j"]
    url = os.environ.get("NEO4J_URL", cfg.neo4j.bolt_uri)
    user = os.environ.get("NEO4J_USER", neo_cred.username)
    password = os.environ.get("NEO4J_PASSWORD", neo_cred.password)

    driver = GraphDatabase.driver(url, auth=(user, password))
    try:
        with driver.session(database=cfg.neo4j.database) as s:
            for q, params in queries:
                s.run(q, params)
    finally:
        driver.close()

    print(f"Imported {stats['nodes']} nodes / {stats['edges']} edges.")
    print("Node types:", stats["node_types"])
    print("Edge predicates:", stats["edge_predicates"])


if __name__ == "__main__":
    main()
