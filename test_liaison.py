import json
import os
import tempfile
from liaison import KnowledgeGraphLiaison

GRAPH_PATH = os.environ.get("KG_GRAPH_PATH",
                            os.path.join(os.path.dirname(os.path.abspath(__file__)), "knowledge_graph.json"))


def build_synthetic_graph():
    """Ontology-aligned mini graph:
        SlideShow -> CONTAINS -> Slide
        Slide -> AUTHORED_BY -> Author
        Slide -> DISCUSSES -> Topic
    """
    nodes = [
        {"id": "SS1", "type": "SlideShow", "filename": "deck.pptx", "title": "Deck"},
        {"id": "S1", "type": "Slide", "slide_number": 1},
        {"id": "A1", "type": "Author", "name": "Ada"},
        {"id": "T1", "type": "Topic", "name": "technology"},
    ]
    edges = [
        {"source": "SS1", "target": "S1", "predicate": "CONTAINS"},
        {"source": "S1", "target": "A1", "predicate": "AUTHORED_BY"},
        {"source": "S1", "target": "T1", "predicate": "DISCUSSES"},
    ]
    return {"nodes": nodes, "edges": edges}


def test_direction_contract():
    """CONTAINS runs SlideShow -> Slide (per ontology).
    From a Slide, traverse "in" to reach its SlideShow; "out" must be empty.
    """
    data = build_synthetic_graph()
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
        json.dump(data, f)
        path = f.name
    try:
        g = KnowledgeGraphLiaison(path)
        slides = g.get_nodes_by_type("Slide")
        assert len(slides) == 1
        slide_id = slides[0]["id"]

        # Inbound CONTAINS from the Slide -> the SlideShow that contains it.
        neighbors = g.find_neighbors(slide_id, "CONTAINS", direction="in")
        assert len(neighbors) == 1, neighbors
        assert neighbors[0][0] == "SS1", neighbors

        # Outbound CONTAINS from the Slide must be empty (Slide is the target).
        assert g.find_neighbors(slide_id, "CONTAINS", direction="out") == []

        # From the SlideShow, outbound CONTAINS reaches the Slide.
        assert g.find_neighbors("SS1", "CONTAINS", direction="out") == [("S1", "CONTAINS")]

        # End-to-end query: technology topic -> slide -> slideshow.
        assert g.query_technology_slideshows() == "Slide shows related to technology: deck.pptx"
        print("PASS: direction contract (CONTAINS SlideShow -> Slide)")
    finally:
        os.unlink(path)


def test_node_indexed_by_type_and_id():
    """Same id / different type must remain distinct entities (keyed by (type,id))."""
    data = build_synthetic_graph()
    data["nodes"].append({"id": "S1", "type": "Topic", "name": "dup"})
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
        json.dump(data, f)
        path = f.name
    try:
        g = KnowledgeGraphLiaison(path)
        keys = list(g.nodes.keys())
        assert ("Slide", "S1") in keys, keys
        assert ("Topic", "S1") in keys, keys
        # id-based lookup returns the first occurrence
        assert g.get_node("S1")["type"] == "Slide"
        print("PASS: nodes indexed by (type,id); same-id/different-type kept distinct")
    finally:
        os.unlink(path)


def test_exact_duplicate_node_rejected():
    """Exact (type,id) duplicate must be rejected, not silently merged."""
    data = build_synthetic_graph()
    data["nodes"].append({"id": "SS1", "type": "SlideShow", "filename": "dup.pptx"})
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
        json.dump(data, f)
        path = f.name
    try:
        try:
            KnowledgeGraphLiaison(path)
            assert False, "expected ValueError for duplicate (type,id)"
        except ValueError:
            pass
        print("PASS: exact duplicate (type,id) node rejected")
    finally:
        os.unlink(path)


def test_integrity_validation():
    data = build_synthetic_graph()
    data["edges"].append({"source": "SS1", "target": "S1", "predicate": "UNKNOWN"})
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
        json.dump(data, f)
        path = f.name
    try:
        g = KnowledgeGraphLiaison(path)
        problems = g.validate()
        assert any("UNKNOWN" in p for p in problems), problems
        print("PASS: integrity validation flags undeclared predicate")
    finally:
        os.unlink(path)


def test_real_graph_loads():
    if not os.path.exists(GRAPH_PATH):
        print(f"SKIP: real graph not found at {GRAPH_PATH}")
        return
    g = KnowledgeGraphLiaison(GRAPH_PATH)
    ss = g.get_nodes_by_type("SlideShow")
    assert len(ss) == 8, len(ss)
    print(f"PASS: real graph loads ({len(g.nodes_by_id)} nodes, {len(g.edges)} edges, {len(ss)} slide shows)")
    problems = g.validate()
    print("  integrity problems:", problems if problems else "none")


if __name__ == "__main__":
    test_direction_contract()
    test_node_indexed_by_type_and_id()
    test_exact_duplicate_node_rejected()
    test_integrity_validation()
    test_real_graph_loads()
    print("ALL TESTS PASSED")
