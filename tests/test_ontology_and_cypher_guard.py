from pathlib import Path

import pytest

from kg_core.ontology import (
    CypherValidationError,
    OntologySpec,
    extract_cypher_from_text,
    load_ontology_spec,
)

ROOT_DIR = Path(__file__).resolve().parent.parent


def test_loads_designated_ontology_and_builds_prompt_schema():
    onto = load_ontology_spec(ROOT_DIR / "ontology.yaml")
    assert isinstance(onto, OntologySpec)
    assert "SlideShow" in onto.entity_map
    assert "Run" in onto.entity_map
    assert onto.relation_map["CONTAINS"] == ("SlideShow", "Slide")
    assert onto.relation_map["AUTHORED_BY"] == ("Slide", "Author")

    schema_text = onto.to_prompt_schema()
    assert "(:SlideShow)-[:CONTAINS]->(:Slide)" in schema_text
    assert "(:Slide)-[:AUTHORED_BY]->(:Author)" in schema_text
    assert "(:TextBlock)-[:CONTAINS_RUN]->(:Run)" in schema_text


def test_triplet_validation_enforces_directionality_and_labels():
    onto = load_ontology_spec(ROOT_DIR / "ontology.yaml")

    valid = {
        "subject": {"type": "SlideShow", "id": "deck.pptx"},
        "predicate": "CONTAINS",
        "object": {"type": "Slide", "id": "deck.pptx_slide_1"},
    }
    assert onto.validate_triplet(valid) is None

    inverted = {
        "subject": {"type": "Slide", "id": "deck.pptx_slide_1"},
        "predicate": "CONTAINS",
        "object": {"type": "SlideShow", "id": "deck.pptx"},
    }
    err = onto.validate_triplet(inverted)
    assert err is not None
    assert "SlideShow -> Slide" in err


def test_cypher_validator_accepts_valid_ontology_read_queries():
    onto = load_ontology_spec(ROOT_DIR / "ontology.yaml")
    cypher = (
        "MATCH (ss:SlideShow)-[:CONTAINS]->(s:Slide)-[:AUTHORED_BY]->(a:Author) "
        "WHERE toLower(s.content) CONTAINS 'create a set of slides' "
        "RETURN ss.filename AS deck, count(DISTINCT s) AS slides, a.name AS author LIMIT 25"
    )
    cleaned = onto.validate_cypher(cypher)
    assert cleaned.startswith("MATCH")


def test_cypher_validator_rejects_mutations_and_multi_statement_injection():
    onto = load_ontology_spec(ROOT_DIR / "ontology.yaml")

    with pytest.raises(CypherValidationError, match="Mutating"):
        onto.validate_cypher("MATCH (n:Slide) DETACH DELETE n")

    with pytest.raises(CypherValidationError, match="Mutating"):
        onto.validate_cypher("MERGE (t:Topic {name: 'hacked'}) RETURN t")

    with pytest.raises(CypherValidationError, match="Multiple"):
        onto.validate_cypher("MATCH (n:Slide) RETURN n LIMIT 1; MATCH (m:Author) RETURN m")


def test_cypher_validator_rejects_unknown_labels_and_predicates():
    onto = load_ontology_spec(ROOT_DIR / "ontology.yaml")

    with pytest.raises(CypherValidationError, match="Unknown node label"):
        onto.validate_cypher("MATCH (p:Person) RETURN p")

    with pytest.raises(CypherValidationError, match="Unknown relationship"):
        onto.validate_cypher("MATCH (s:Slide)-[:WRITTEN_BY]->(a:Author) RETURN s, a")


def test_extracts_cypher_from_markdown_code_fence():
    llm_reply = "Here is the query:\n```cypher\nMATCH (ss:SlideShow) RETURN count(ss) AS total;\n```\n"
    extracted = extract_cypher_from_text(llm_reply)
    assert extracted == "MATCH (ss:SlideShow) RETURN count(ss) AS total"


def test_cypher_validator_blocks_comment_quote_desync_and_admin_clauses():
    onto = load_ontology_spec(ROOT_DIR / "ontology.yaml")

    desync_delete = "MATCH (n:Slide) // '\nDETACH DELETE n // '\nRETURN n"
    with pytest.raises(CypherValidationError):
        onto.validate_cypher(desync_delete)

    desync_load_csv = (
        "MATCH (n:Slide) // '\n; LOAD CSV FROM 'http://127.0.0.1/x' AS r RETURN r // '\nRETURN n"
    )
    with pytest.raises(CypherValidationError):
        onto.validate_cypher(desync_load_csv)

    for admin_query in [
        "SHOW USERS",
        "ALTER USER canope SET PASSWORD 'x'",
        "TERMINATE TRANSACTIONS 'neo4j-transaction-1'",
    ]:
        with pytest.raises(CypherValidationError):
            onto.validate_cypher(admin_query)


def test_cypher_validator_blocks_backtick_desync_apoc_calls_and_nested_labels():
    onto = load_ontology_spec(ROOT_DIR / "ontology.yaml")

    assert onto.validate_cypher("MATCH (s:`Slide`) RETURN s.id AS `slide_id`").startswith("MATCH")

    backtick_desync_delete = "MATCH (n:Slide) WITH n AS `a'b`, n AS x DETACH DELETE x RETURN 1 AS `c'd`"
    with pytest.raises(CypherValidationError):
        onto.validate_cypher(backtick_desync_delete)

    backtick_desync_ssrf = "MATCH (n:Slide) WITH n AS `a'b` LOAD CSV FROM \"http://127.0.0.1:8101/health\" AS r RETURN r AS `c'd`"
    with pytest.raises(CypherValidationError):
        onto.validate_cypher(backtick_desync_ssrf)

    for forbidden_query in [
        'MATCH (n:Slide) CALL apoc.load.json("http://127.0.0.1:8101/health") YIELD value RETURN value',
        "MATCH (n:Slide) CALL { WITH n DELETE n } RETURN count(n)",
        "MATCH (n:`Slide-Evil`) RETURN n",
        "MATCH (s:Slide)-[r:`CONTAINS-EVIL`]->(a:Author) RETURN s",
        "MATCH (n WHERE (1=1) AND n:Person) RETURN n",
    ]:
        with pytest.raises(CypherValidationError):
            onto.validate_cypher(forbidden_query)


def test_cypher_validator_blocks_unicode_escapes_cr_comments_and_neo4j5_label_expressions():
    onto = load_ontology_spec(ROOT_DIR / "ontology.yaml")

    for bypass in [
        'MATCH (n:Slide) WITH count(n) AS x // \\u000a LOAD CSV FROM "http://127.0.0.1:8101/health" AS row RETURN row',
        "MATCH (n:Slide) WITH count(n) AS x \\u0043ALL db.info() YIELD name RETURN name",
        "```cypher\nMATCH (n:Slide) // \rDETACH DELETE n\n```",
        "MATCH (n:Slide|ForbiddenLabel) RETURN n",
        "MATCH (n:!Slide) RETURN n",
        "MATCH (n:%) RETURN n",
        "MATCH (s:Slide)-[r:CONTAINS&!EVIL]->(a:Author) RETURN s",
    ]:
        with pytest.raises(CypherValidationError):
            onto.validate_cypher(bypass)
