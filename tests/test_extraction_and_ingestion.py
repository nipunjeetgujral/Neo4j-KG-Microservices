from pathlib import Path
from unittest.mock import MagicMock

import pytest
from pptx import Presentation

from kg_core.extraction import (
    compute_graph_statistics,
    extract_pptx_to_ir,
    map_ir_to_validated_triplets,
    materialize_graph_dict,
)
from kg_core.neo4j_store import Neo4jStore, build_idempotent_ingest_queries, to_cypher_value
from kg_core.ontology import CypherValidationError, load_ontology_spec

ROOT_DIR = Path(__file__).resolve().parent.parent


def _make_sample_pptx(path: Path) -> Path:
    prs = Presentation()
    slide1 = prs.slides.add_slide(prs.slide_layouts[0])
    slide1.shapes.title.text = "Autonomous Robotics Platform"
    slide1.placeholders[1].text = "Presented by Ada Lovelace | August 2026"

    slide2 = prs.slides.add_slide(prs.slide_layouts[1])
    slide2.shapes.title.text = "Software & Computing Architecture"
    body = slide2.placeholders[1].text_frame
    body.text = "Core digital automation pipeline"
    p = body.add_paragraph()
    p.level = 1
    run = p.add_run()
    run.text = "Critical Bold Finding"
    run.font.bold = True

    tbl_shape = slide2.shapes.add_table(2, 2, 100, 100, 300, 150)
    tbl_shape.table.cell(0, 0).text = "Metric"
    tbl_shape.table.cell(0, 1).text = "Value"
    tbl_shape.table.cell(1, 0).text = "Latency"
    tbl_shape.table.cell(1, 1).text = "12ms"

    prs.save(str(path))
    return path


def test_end_to_end_pptx_to_ontology_validated_graph(tmp_path):
    onto = load_ontology_spec(ROOT_DIR / "ontology.yaml")
    pptx_file = _make_sample_pptx(tmp_path / "Ada_Final.pptx")

    ir = extract_pptx_to_ir(pptx_file)
    assert ir["schema_version"] == "ir.v2"
    assert ir["metadata"]["author"] == "Ada Lovelace"
    assert ir["metadata"]["author_source"] == "slide_presenter"
    assert len(ir["slides"]) == 2

    triplets, dead_letters = map_ir_to_validated_triplets(ir, onto)
    assert dead_letters == []
    assert len(triplets) > 0

    graph = materialize_graph_dict(triplets, onto)
    stats = compute_graph_statistics(graph)
    assert stats["nodes"] > 0
    assert stats["types"]["SlideShow"] == 1
    assert stats["types"]["Slide"] == 2
    assert stats["types"]["Author"] == 1
    assert stats["types"]["Table"] == 1
    assert stats["predicates"]["CONTAINS"] == 2
    assert stats["predicates"]["FOLLOWS"] == 1


def test_idempotent_ingest_queries_use_labeled_match_and_bound_rel_var(tmp_path):
    onto = load_ontology_spec(ROOT_DIR / "ontology.yaml")
    pptx_file = _make_sample_pptx(tmp_path / "Deck.pptx")
    ir = extract_pptx_to_ir(pptx_file)
    triplets, _ = map_ir_to_validated_triplets(ir, onto)
    graph = materialize_graph_dict(triplets, onto)

    assert isinstance(to_cypher_value([["Metric", "Value"], ["Latency", "12ms"]]), str)

    queries, summary = build_idempotent_ingest_queries(
        graph["nodes"], graph["edges"], onto, ingested_at="2026-12-02T00:00:00Z"
    )
    assert summary["nodes"] == len(graph["nodes"])
    assert summary["edges"] == len(graph["edges"])

    cypher_texts = [q for q, _ in queries]
    assert any("CREATE INDEX IF NOT EXISTS FOR (n:`SlideShow`) ON (n.id)" in q for q in cypher_texts)
    assert any(
        "MATCH (a:`SlideShow` {id: e.source}) MATCH (b:`Slide` {id: e.target}) "
        "MERGE (a)-[rel:`CONTAINS`]->(b)" in q
        for q in cypher_texts
    )


def test_neo4j_store_blocks_unsafe_cypher_before_driver_execution():
    onto = load_ontology_spec(ROOT_DIR / "ontology.yaml")
    mock_driver = MagicMock()
    store = Neo4jStore(
        uri="bolt://localhost:7690",
        username="canope",
        password="rainmaker",
        database="neo4j",
        ontology=onto,
        driver=mock_driver,
    )

    with pytest.raises(CypherValidationError):
        store.execute_read_cypher("MATCH (n:Slide) DETACH DELETE n")

    mock_driver.session.assert_not_called()


def test_to_cypher_value_serializes_maps_nullable_lists_and_mixed_arrays():
    assert to_cypher_value(["a", "b"]) == ["a", "b"]
    assert to_cypher_value([1, 2, 3]) == [1, 2, 3]
    assert to_cypher_value([True, False]) == [True, False]
    assert isinstance(to_cypher_value({"left": 100, "top": 200}), str)
    assert isinstance(to_cypher_value([None, "a"]), str)
    assert isinstance(to_cypher_value([1, "a"]), str)
    assert isinstance(to_cypher_value([True, 1]), str)


def test_neo4j_store_driver_lazy_init_is_thread_safe(monkeypatch):
    import concurrent.futures
    import time

    import kg_core.neo4j_store as ns_mod

    onto = load_ontology_spec(ROOT_DIR / "ontology.yaml")
    created = 0

    def slow_driver(*_args, **_kwargs):
        nonlocal created
        time.sleep(0.05)
        created += 1
        return MagicMock()

    monkeypatch.setattr(ns_mod.GraphDatabase, "driver", slow_driver)
    store = Neo4jStore(
        uri="bolt://localhost:7690",
        username="canope",
        password="rainmaker",
        database="neo4j",
        ontology=onto,
    )
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(lambda _: store._get_driver(), range(4)))
    assert created == 1
