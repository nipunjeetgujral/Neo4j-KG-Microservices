from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from kg_core.config import load_config


class CypherValidationError(ValueError):
    """Raised when a Cypher query is mutating, unsafe, or violates ontology.yaml."""


_UNICODE_ESCAPE_RE = re.compile(r"(?<!\\)(?:\\\\)*\\[uU]")
_LEXER_RE = re.compile(
    r"(?P<comment>//[^\r\n]*|/\*[\s\S]*?\*/)"
    r"|(?P<string>'(?:\\.|[^'\\])*'|\"(?:\\.|[^\"\\])*\")"
    r"|(?P<backtick>`(?:``|[^`])*`)"
)
_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_CODE_FENCE_RE = re.compile(r"```(?:cypher)?\s*(.*?)```", re.IGNORECASE | re.DOTALL)
_MUTATING_CLAUSE_RE = re.compile(
    r"\b("
    r"CREATE|MERGE|DELETE|DETACH|SET|REMOVE|DROP|FOREACH|"
    r"ALTER|GRANT|REVOKE|DENY|SHOW|TERMINATE|"
    r"LOAD\s+CSV|"
    r"CALL\b(?!\s+db\.(?:labels|relationshipTypes|propertyKeys|schema)\b)"
    r")",
    re.IGNORECASE,
)
_READ_START_RE = re.compile(
    r"^\s*(MATCH|OPTIONAL\s+MATCH|WITH|UNWIND|RETURN|CALL\s+db\.)",
    re.IGNORECASE,
)
_REL_PATTERN_RE = re.compile(r"\[([^\[\]]*)\]")
_LABEL_EXPR_RE = re.compile(r":\s*[A-Za-z_][A-Za-z0-9_]*(?:\s*[|&:]\s*[A-Za-z_][A-Za-z0-9_]*)*")
_REL_TOKEN_RE = re.compile(r"(?:[:|&])\s*([A-Za-z_][A-Za-z0-9_]*)")


def _strip_literals_and_comments(cypher: str) -> str:
    def _repl(match: re.Match[str]) -> str:
        if match.group("comment") is not None:
            return " "
        if match.group("backtick") is not None:
            inner = match.group("backtick")[1:-1].replace("``", "`")
            if not _IDENT_RE.match(inner):
                raise CypherValidationError(f"Invalid backtick-quoted identifier '{inner}'")
            return inner
        return "''"

    stripped = _LEXER_RE.sub(_repl, cypher)
    if "/*" in stripped:
        raise CypherValidationError("Unterminated block comment in Cypher query")
    if "`" in stripped:
        raise CypherValidationError("Unterminated backtick identifier in Cypher query")
    check_unquoted = stripped.replace("''", "")
    if "'" in check_unquoted or '"' in check_unquoted:
        raise CypherValidationError("Unterminated string literal in Cypher query")
    return stripped


def _strip_property_maps(text: str) -> str:
    prev = None
    cur = text
    while prev != cur:
        prev = cur
        cur = re.sub(r"\{[^{}]*\}", "{}", cur)
    return cur


def extract_cypher_from_text(raw_text: str) -> str:
    text = raw_text.replace("\r\n", "\n").replace("\r", "\n").strip()
    fence = _CODE_FENCE_RE.search(text)
    if fence:
        text = fence.group(1).strip()
    else:
        lines = []
        started = False
        for line in text.splitlines():
            if not started and _READ_START_RE.match(line):
                started = True
            if started:
                lines.append(line)
        if lines:
            text = "\n".join(lines).strip()
    if text.endswith(";"):
        text = text[:-1].strip()
    return text


@dataclass(frozen=True)
class OntologySpec:
    entity_map: dict[str, list[str]]
    relation_map: dict[str, tuple[str, str]]

    def validate_triplet(self, triplet: dict[str, Any]) -> str | None:
        pred = triplet.get("predicate")
        sub = triplet.get("subject") or {}
        obj = triplet.get("object") or {}
        sub_type = sub.get("type")
        obj_type = obj.get("type")

        if pred == "NONE":
            if sub_type not in self.entity_map:
                return f"Unknown subject entity type {sub_type!r} on root triplet"
            return None

        if pred not in self.relation_map:
            return f"Unknown predicate {pred!r}; allowed: {sorted(self.relation_map)}"

        expected_src, expected_tgt = self.relation_map[pred]
        if sub_type != expected_src or obj_type != expected_tgt:
            return (
                f"Direction/type violation for {pred}: got {sub_type} -> {obj_type}, "
                f"expected {expected_src} -> {expected_tgt}"
            )
        return None

    def validate_cypher(self, raw_cypher: str) -> str:
        if _UNICODE_ESCAPE_RE.search(raw_cypher):
            raise CypherValidationError(
                "Unicode escape sequences (\\uXXXX) are prohibited in Cypher queries"
            )

        cypher = extract_cypher_from_text(raw_cypher)
        if not cypher:
            raise CypherValidationError("Empty Cypher query")

        sanitized = _strip_literals_and_comments(cypher).strip()
        if sanitized.endswith(";"):
            sanitized = sanitized[:-1].strip()
        if ";" in sanitized:
            raise CypherValidationError("Multiple Cypher statements are prohibited")

        mut = _MUTATING_CLAUSE_RE.search(sanitized)
        if mut:
            raise CypherValidationError(
                f"Mutating or administrative Cypher clause '{mut.group(1)}' is prohibited"
            )

        if not _READ_START_RE.match(sanitized):
            raise CypherValidationError(
                "Cypher query must start with a read-only clause (MATCH, OPTIONAL MATCH, WITH, UNWIND, RETURN)"
            )

        map_stripped = _strip_property_maps(sanitized)

        rel_checked = map_stripped
        prev_rel = None
        while prev_rel != rel_checked:
            prev_rel = rel_checked
            for rel_inner in _REL_PATTERN_RE.findall(rel_checked):
                if "!" in rel_inner or "%" in rel_inner:
                    raise CypherValidationError(
                        "Negated or wildcard relationship type expressions are prohibited"
                    )
                for rel_type in _REL_TOKEN_RE.findall(rel_inner):
                    if rel_type not in self.relation_map:
                        raise CypherValidationError(
                            f"Unknown relationship type '{rel_type}'. "
                            f"Allowed ontology relations: {sorted(self.relation_map)}"
                        )
            rel_checked = _REL_PATTERN_RE.sub("[]", rel_checked)

        if re.search(r"[:|&]\s*[!%]", rel_checked):
            raise CypherValidationError("Negated or wildcard node label expressions are prohibited")

        for expr_match in _LABEL_EXPR_RE.finditer(rel_checked):
            expr = expr_match.group(0)
            for label in [tok.strip() for tok in re.split(r"[:|&]", expr) if tok.strip()]:
                if label not in self.entity_map:
                    raise CypherValidationError(
                        f"Unknown node label '{label}'. Allowed ontology labels: {sorted(self.entity_map)}"
                    )

        leftover = _LABEL_EXPR_RE.sub("", rel_checked)
        if ":" in leftover:
            raise CypherValidationError("Unsupported colon or label expression in Cypher query")

        return cypher

    def to_prompt_schema(self) -> str:
        lines = [
            "=== DESIGNATED NEO4J KNOWLEDGE GRAPH ONTOLOGY ===",
            "Every node also carries a unique string property `id`.",
            "",
            "Node Labels & Properties:",
        ]
        for entity, props in self.entity_map.items():
            prop_list = ["id"] + [p for p in props if p != "id"]
            lines.append(f"  - (:{entity} {{{', '.join(prop_list)}}})")
        lines.append("")
        lines.append("Directed Relationship Types (STRICT directionality):")
        for rel, (src, tgt) in self.relation_map.items():
            lines.append(f"  - (:{src})-[:{rel}]->(:{tgt})")
        lines.extend(
            [
                "",
                "Domain Notes & Few-Shot Examples:",
                "  1. Count slide shows:",
                "     MATCH (ss:SlideShow) RETURN count(ss) AS slide_show_count",
                "  2. List slide shows & their authors:",
                "     MATCH (ss:SlideShow)-[:CONTAINS]->(s:Slide)-[:AUTHORED_BY]->(a:Author)",
                "     RETURN DISTINCT ss.filename AS filename, ss.title AS title, a.name AS author ORDER BY filename",
                "  3. Find slide shows discussing a topic (e.g. 'technology', 'internship', 'academic'):",
                "     MATCH (ss:SlideShow)-[:CONTAINS]->(s:Slide)-[:DISCUSSES]->(t:Topic)",
                "     WHERE toLower(t.name) CONTAINS toLower('technology')",
                "     RETURN DISTINCT ss.filename AS filename, t.name AS topic",
                "  4. Search slide content or speaker notes case-insensitively:",
                "     MATCH (ss:SlideShow)-[:CONTAINS]->(s:Slide)",
                "     WHERE toLower(coalesce(s.content, '')) CONTAINS toLower('intern')",
                "     RETURN ss.filename AS filename, s.slide_number AS slide_number, s.content AS content LIMIT 25",
                "  5. Ordered slide agenda for a slide show:",
                "     MATCH (ss:SlideShow)-[:CONTAINS]->(s:Slide)",
                "     WHERE toLower(ss.filename) CONTAINS toLower('Promyse')",
                "     RETURN ss.filename AS filename, s.slide_number AS slide_number, s.layout_name AS layout, s.content AS content",
                "     ORDER BY s.slide_number ASC",
                "  6. Traverse nested formatting (Slide -> Shape -> TextBlock -> Run):",
                "     MATCH (ss:SlideShow)-[:CONTAINS]->(s:Slide)-[:CONTAINS_SHAPE]->(sh:Shape)-[:CONTAINS_TEXTBLOCK]->(tb:TextBlock)-[:CONTAINS_RUN]->(r:Run)",
                "     WHERE r.bold = true AND toLower(coalesce(r.text, '')) CONTAINS toLower('project')",
                "     RETURN ss.filename AS filename, s.slide_number AS slide_number, r.text AS bold_text LIMIT 25",
            ]
        )
        return "\n".join(lines)


def default_ontology_path() -> Path:
    env_path = os.environ.get("KG_ONTOLOGY_PATH")
    if env_path:
        return Path(env_path)
    try:
        cfg = load_config()
        vol_path = Path(cfg.volumes["ontology_file"])
        if vol_path.exists():
            return vol_path
    except Exception:
        pass
    return Path(__file__).resolve().parent.parent / "ontology.yaml"


def load_ontology_spec(path: str | Path | None = None) -> OntologySpec:
    target = Path(path) if path is not None else default_ontology_path()
    with target.open("r", encoding="utf-8") as fh:
        raw = yaml.safe_load(fh)

    entity_map: dict[str, list[str]] = {}
    for ent in raw.get("entities", []):
        entity_map[ent["name"]] = list(ent.get("properties", []))

    relation_map: dict[str, tuple[str, str]] = {}
    for rel in raw.get("relations", []):
        relation_map[rel["name"]] = (rel["from"], rel["to"])

    return OntologySpec(entity_map=entity_map, relation_map=relation_map)
