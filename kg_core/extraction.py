from __future__ import annotations

import hashlib
import json
import os
import re
from collections import defaultdict
from pathlib import Path
from typing import Any

from pptx import Presentation
from pptx.enum.shapes import MSO_SHAPE_TYPE

from kg_core.ontology import OntologySpec

_TOPIC_KEYWORDS: dict[str, list[str]] = {
    "technology": ["tech", "software", "hardware", "digital", "automation", "computing"],
    "internship": ["intern", "briefing", "project", "assignment"],
    "academic": ["final", "midterm", "exam", "study"],
}


def normalize_text(value: str | None) -> str:
    if not value:
        return ""
    return value.replace("\u00a0", " ").replace("\u000b", "\n").strip()


def resolve_author(prs: Presentation, filename: str) -> tuple[str, str]:
    if prs.slides:
        first_slide_text = []
        for shape in prs.slides[0].shapes:
            if shape.has_text_frame:
                first_slide_text.append(normalize_text(shape.text_frame.text))
        first_text = "\n".join(first_slide_text)
        match = re.search(r"Presented by\s+([^\|\n]+)", first_text, re.IGNORECASE)
        if match:
            return match.group(1).strip(), "slide_presenter"

    stem = os.path.splitext(filename)[0]
    name_match = re.match(r"^([A-Za-z]+(?:\s+[A-Za-z]+)?)", stem)
    if name_match:
        candidate = name_match.group(1).strip()
        if len(candidate) > 2:
            return candidate, "filename_heuristic"

    author = prs.core_properties.author or "Unknown"
    return author, "core_properties"


def extract_shape(shape: Any, slide_id: str, idx: int) -> dict[str, Any]:
    shape_id = f"{slide_id}_shape_{idx}"
    type_map = {
        MSO_SHAPE_TYPE.PICTURE: "picture",
        MSO_SHAPE_TYPE.TABLE: "table",
        MSO_SHAPE_TYPE.CHART: "chart",
        MSO_SHAPE_TYPE.PLACEHOLDER: "placeholder",
        MSO_SHAPE_TYPE.AUTO_SHAPE: "auto_shape",
        MSO_SHAPE_TYPE.GROUP: "group",
        MSO_SHAPE_TYPE.LINE: "line",
        MSO_SHAPE_TYPE.FREEFORM: "freeform",
    }
    shape_type_str = type_map.get(shape.shape_type, "unknown")
    placeholder_type = str(shape.placeholder_format.type) if shape.is_placeholder else None

    result: dict[str, Any] = {
        "shape_id": shape_id,
        "shape_type": shape_type_str,
        "placeholder_type": placeholder_type,
        "left": float(shape.left) if shape.left else 0.0,
        "top": float(shape.top) if shape.top else 0.0,
        "width": float(shape.width) if shape.width else 0.0,
        "height": float(shape.height) if shape.height else 0.0,
        "z_order": int(shape.z_order_position) if hasattr(shape, "z_order_position") else idx,
    }

    if shape.has_text_frame:
        paragraphs = []
        for para in shape.text_frame.paragraphs:
            runs = [
                {
                    "text": normalize_text(run.text),
                    "bold": run.font.bold,
                    "italic": run.font.italic,
                    "font_size": run.font.size.pt if run.font.size else None,
                }
                for run in para.runs
            ]
            para_text = normalize_text(para.text)
            paragraphs.append(
                {
                    "level": para.level,
                    "bullet": para_text[:1] if (para.level > 0 and para_text) else None,
                    "runs": runs,
                }
            )
        result["text"] = normalize_text(shape.text_frame.text)
        result["paragraphs"] = paragraphs

    if shape.shape_type == MSO_SHAPE_TYPE.PICTURE:
        try:
            if shape.image:
                img_hash = hashlib.sha256(shape.image.blob).hexdigest()[:12]
                result["image_id"] = f"{shape_id}_img_{img_hash}"
                result["alt_text"] = getattr(shape, "name", None)
        except Exception:
            result["image_id"] = f"{shape_id}_img"
            result["alt_text"] = None

    if shape.has_table:
        rows = []
        for row in shape.table.rows:
            rows.append([normalize_text(cell.text) for cell in row.cells])
        result["table"] = {
            "has_header": len(rows) > 0,
            "rows": rows,
            "merged_cells": [],
        }

    if shape.has_chart:
        chart = shape.chart
        chart_type = chart.chart_type.name if chart.chart_type else "UNKNOWN"
        data_table: list[list[str]] = []
        try:
            series_rows = []
            for series in chart.series:
                vals = [str(v) for v in (series.values or [])]
                series_rows.append([str(series.name or "series"), *vals])
            data_table = series_rows
        except Exception:
            data_table = []
        result["chart_type"] = chart_type
        result["data_table"] = data_table

    return result


def extract_pptx_to_ir(pptx_path: str | Path) -> dict[str, Any]:
    target = Path(pptx_path)
    prs = Presentation(str(target))
    filename = target.name
    author_name, author_source = resolve_author(prs, filename)

    derived_title = prs.core_properties.title or "Untitled"
    if prs.slides and prs.slides[0].shapes.title:
        first_title = normalize_text(prs.slides[0].shapes.title.text)
        if first_title and derived_title in ("Untitled", "KBR - 16x9 Presentation Template"):
            derived_title = first_title

    metadata = {
        "filename": filename,
        "title": derived_title,
        "author": author_name,
        "author_source": author_source,
        "created": prs.core_properties.created.isoformat() if prs.core_properties.created else None,
        "modified": prs.core_properties.modified.isoformat() if prs.core_properties.modified else None,
        "slide_count": len(prs.slides),
    }

    slides = []
    for i, slide in enumerate(prs.slides):
        slide_index = i + 1
        slide_id = f"{filename}_slide_{slide_index}"
        layout_name = slide.slide_layout.name if slide.slide_layout else None
        notes_text = ""
        if slide.has_notes_slide:
            try:
                notes_frame = slide.notes_slide.notes_frame
                if notes_frame and notes_frame.has_text_frame:
                    notes_text = normalize_text(notes_frame.text_frame.text)
            except Exception:
                notes_text = ""

        shapes = [extract_shape(sh, slide_id, idx) for idx, sh in enumerate(slide.shapes)]
        slides.append(
            {
                "slide_id": slide_id,
                "slide_index": slide_index,
                "layout_name": layout_name,
                "notes": notes_text,
                "shapes": shapes,
            }
        )

    return {
        "schema_version": "ir.v2",
        "metadata": metadata,
        "slides": slides,
    }


def _unique_id(base: str, used: set[str]) -> str:
    if base not in used:
        used.add(base)
        return base
    i = 2
    while f"{base}_{i}" in used:
        i += 1
    nid = f"{base}_{i}"
    used.add(nid)
    return nid


def _author_id(author_name: str, show_id: str) -> str:
    digest = hashlib.sha256(f"{author_name}|{show_id}".encode("utf-8")).hexdigest()[:16]
    return f"author_{digest}"


def _shape_text(shape: dict[str, Any]) -> str:
    raw_text = (shape.get("text") or "").strip()
    run_parts = [
        run["text"]
        for para in (shape.get("paragraphs") or [])
        for run in (para.get("runs") or [])
        if run.get("text")
    ]
    joined_runs = " ".join(run_parts).strip()
    if raw_text and joined_runs:
        if " ".join(raw_text.split()) == " ".join(joined_runs.split()):
            return raw_text
        return f"{raw_text} {joined_runs}".strip()
    return raw_text or joined_runs


def _slide_content(slide: dict[str, Any]) -> str:
    if slide.get("shapes"):
        parts = [_shape_text(sh) for sh in slide["shapes"]]
    else:
        parts = []
        for elem in slide.get("elements") or []:
            if elem.get("type") == "text":
                parts.append(elem.get("content", ""))
            elif elem.get("type") == "table":
                for row in elem.get("content") or []:
                    parts.append(" ".join(str(c) for c in row))
    return " ".join(p for p in parts if p).strip()


def _materialize_text_hierarchy(
    triplets: list[dict[str, Any]],
    base_id: str,
    shape: dict[str, Any],
    used_ids: set[str],
) -> None:
    paragraphs = shape.get("paragraphs") or []
    if not paragraphs and shape.get("text"):
        paragraphs = [
            {
                "level": 0,
                "bullet": None,
                "runs": [
                    {
                        "text": shape.get("text"),
                        "bold": None,
                        "italic": None,
                        "font_size": None,
                    }
                ],
            }
        ]
    for i, para in enumerate(paragraphs):
        tb_id = _unique_id(f"{base_id}_p{i}", used_ids)
        triplets.append(
            {
                "subject": {"type": "Shape", "id": base_id},
                "predicate": "CONTAINS_TEXTBLOCK",
                "object": {
                    "type": "TextBlock",
                    "id": tb_id,
                    "properties": {"level": para.get("level"), "bullet": para.get("bullet")},
                },
            }
        )
        for j, run in enumerate(para.get("runs") or []):
            run_id = _unique_id(f"{base_id}_p{i}_r{j}", used_ids)
            triplets.append(
                {
                    "subject": {"type": "TextBlock", "id": tb_id},
                    "predicate": "CONTAINS_RUN",
                    "object": {
                        "type": "Run",
                        "id": run_id,
                        "properties": {
                            "text": run.get("text"),
                            "bold": run.get("bold"),
                            "italic": run.get("italic"),
                            "font_size": run.get("font_size"),
                        },
                    },
                }
            )


def map_ir_to_validated_triplets(
    ir_data: dict[str, Any],
    ontology: OntologySpec,
    used_ids: set[str] | None = None,
    extra_slide_topics: dict[str, list[str]] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    ids = used_ids if used_ids is not None else set()
    raw_triplets: list[dict[str, Any]] = []

    meta = ir_data["metadata"]
    filename = meta["filename"]
    author_name = meta.get("author", "Unknown")
    author_source = meta.get("author_source")

    raw_triplets.append(
        {
            "subject": {
                "type": "SlideShow",
                "id": filename,
                "properties": {"title": meta.get("title"), "filename": filename},
            },
            "predicate": "NONE",
            "object": {"type": "ROOT", "id": "START"},
        }
    )

    def slide_id_of(sl: dict[str, Any]) -> str:
        return sl.get("slide_id") or f"{filename}_slide_{sl.get('slide_index')}"

    for slide in ir_data.get("slides", []):
        sid = slide_id_of(slide)
        idx = slide.get("slide_index")
        content = _slide_content(slide)

        slide_props: dict[str, Any] = {"slide_number": idx, "slide_id": sid, "content": content}
        if "layout_name" in slide:
            slide_props["layout_name"] = slide["layout_name"]
        if "notes" in slide:
            slide_props["notes"] = slide["notes"]

        raw_triplets.append(
            {
                "subject": {"type": "SlideShow", "id": filename},
                "predicate": "CONTAINS",
                "object": {"type": "Slide", "id": sid, "properties": slide_props},
            }
        )

        aid = _author_id(author_name, filename)
        author_props: dict[str, Any] = {"name": author_name, "unique_id": aid}
        if author_source is not None:
            author_props["author_source"] = author_source
        raw_triplets.append(
            {
                "subject": {"type": "Slide", "id": sid},
                "predicate": "AUTHORED_BY",
                "object": {"type": "Author", "id": aid, "properties": author_props},
            }
        )

        blob = content.lower()
        matched_topics = {topic for topic, kws in _TOPIC_KEYWORDS.items() if any(kw in blob for kw in kws)}
        if extra_slide_topics and sid in extra_slide_topics:
            matched_topics.update(t.strip().lower() for t in extra_slide_topics[sid] if t.strip())

        for topic in sorted(matched_topics):
            raw_triplets.append(
                {
                    "subject": {"type": "Slide", "id": sid},
                    "predicate": "DISCUSSES",
                    "object": {"type": "Topic", "id": topic, "properties": {"name": topic}},
                }
            )

        for shape in slide.get("shapes") or []:
            shape_id = shape.get("shape_id") or f"{sid}_shape_default"
            shape_type = shape.get("shape_type")
            geo = {
                k: shape[k]
                for k in ("left", "top", "width", "height", "z_order", "placeholder_type")
                if k in shape
            }

            if shape_type == "picture" or "image_id" in shape:
                eid = _unique_id(shape.get("image_id") or shape_id, ids)
                props = {
                    "image_id": eid,
                    "shape_type": shape_type,
                    "alt_text": shape.get("alt_text"),
                    **geo,
                }
                raw_triplets.append(
                    {
                        "subject": {"type": "Slide", "id": sid},
                        "predicate": "CONTAINS_IMAGE",
                        "object": {"type": "Image", "id": eid, "properties": props},
                    }
                )
            elif "table" in shape:
                tbl = shape["table"]
                eid = _unique_id(shape_id, ids)
                props = {
                    "has_header": tbl.get("has_header"),
                    "rows": tbl.get("rows", []),
                    "merged_cells": tbl.get("merged_cells", []),
                    "row_count": len(tbl.get("rows", [])),
                    **geo,
                }
                raw_triplets.append(
                    {
                        "subject": {"type": "Slide", "id": sid},
                        "predicate": "CONTAINS_TABLE",
                        "object": {"type": "Table", "id": eid, "properties": props},
                    }
                )
            elif "chart_type" in shape or "data_table" in shape:
                eid = _unique_id(shape_id, ids)
                props = {
                    "chart_type": shape.get("chart_type"),
                    "data_table": shape.get("data_table", []),
                    **geo,
                }
                raw_triplets.append(
                    {
                        "subject": {"type": "Slide", "id": sid},
                        "predicate": "CONTAINS_CHART",
                        "object": {"type": "Chart", "id": eid, "properties": props},
                    }
                )
            else:
                eid = _unique_id(shape_id, ids)
                props = {"shape_id": eid, "shape_type": shape_type, "text": _shape_text(shape), **geo}
                raw_triplets.append(
                    {
                        "subject": {"type": "Slide", "id": sid},
                        "predicate": "CONTAINS_SHAPE",
                        "object": {"type": "Shape", "id": eid, "properties": props},
                    }
                )
                _materialize_text_hierarchy(raw_triplets, eid, shape, ids)

    ordered = sorted(ir_data.get("slides", []), key=lambda s: s.get("slide_index", 0))
    for prev, nxt in zip(ordered, ordered[1:], strict=False):
        raw_triplets.append(
            {
                "subject": {"type": "Slide", "id": slide_id_of(prev)},
                "predicate": "FOLLOWS",
                "object": {"type": "Slide", "id": slide_id_of(nxt)},
            }
        )

    valid_triplets: list[dict[str, Any]] = []
    dead_letters: list[dict[str, Any]] = []
    for t in raw_triplets:
        err = ontology.validate_triplet(t)
        if err is None:
            valid_triplets.append(t)
        else:
            dead_letters.append({"triplet": t, "error": err})

    return valid_triplets, dead_letters


def materialize_graph_dict(
    triplets: list[dict[str, Any]],
    ontology: OntologySpec | None = None,
) -> dict[str, list[dict[str, Any]]]:
    nodes_map: dict[tuple[str, str], dict[str, Any]] = {}
    edges_seen: set[tuple[str, str, str]] = set()
    edges: list[dict[str, Any]] = []

    def upsert_node(spec: dict[str, Any]) -> None:
        key = (spec["type"], spec["id"])
        existing = nodes_map.get(key)
        if existing is None:
            existing = {"id": spec["id"], "type": spec["type"]}
            nodes_map[key] = existing
        for k, v in (spec.get("properties") or {}).items():
            existing[k] = v

    for triplet in triplets:
        if ontology is not None and ontology.validate_triplet(triplet) is not None:
            continue
        sub = triplet["subject"]
        pred = triplet["predicate"]
        obj = triplet["object"]
        if pred == "NONE":
            upsert_node(sub)
            continue
        upsert_node(sub)
        upsert_node(obj)
        edge_key = (sub["id"], obj["id"], pred)
        if edge_key not in edges_seen:
            edges_seen.add(edge_key)
            edges.append({"source": sub["id"], "target": obj["id"], "predicate": pred})

    return {"nodes": list(nodes_map.values()), "edges": edges}


def compute_graph_statistics(graph_data: dict[str, Any]) -> dict[str, Any]:
    nodes = graph_data.get("nodes", [])
    edges = graph_data.get("edges", [])
    num_nodes = len(nodes)
    num_edges = len(edges)
    density = num_edges / (num_nodes * (num_nodes - 1)) if num_nodes > 1 else 0.0

    types: dict[str, int] = defaultdict(int)
    node_ids: set[str] = set()
    for n in nodes:
        node_ids.add(n["id"])
        types[n.get("type", "Unknown")] += 1

    predicates: dict[str, int] = defaultdict(int)
    undirected: dict[str, list[str]] = defaultdict(list)
    for e in edges:
        u, v = e["source"], e["target"]
        predicates[e.get("predicate", "Unknown")] += 1
        undirected[u].append(v)
        undirected[v].append(u)

    visited: set[str] = set()
    weak_components = 0
    for nid in node_ids:
        if nid not in visited:
            weak_components += 1
            stack = [nid]
            visited.add(nid)
            while stack:
                cur = stack.pop()
                for nbr in undirected[cur]:
                    if nbr not in visited:
                        visited.add(nbr)
                        stack.append(nbr)

    return {
        "nodes": num_nodes,
        "edges": num_edges,
        "density": round(density, 6),
        "weakly_connected_components": weak_components,
        "types": dict(types),
        "predicates": dict(predicates),
    }


def load_or_build_graph_from_dirs(
    pptx_dir: str | Path | None,
    ir_dir: str | Path,
    triplets_dir: str | Path,
    graph_json_path: str | Path,
    ontology: OntologySpec,
) -> dict[str, Any]:
    ir_path = Path(ir_dir)
    triplets_path = Path(triplets_dir)
    graph_path = Path(graph_json_path)
    ir_path.mkdir(parents=True, exist_ok=True)
    triplets_path.mkdir(parents=True, exist_ok=True)

    if pptx_dir is not None and Path(pptx_dir).exists():
        for pptx_file in sorted(Path(pptx_dir).glob("*.pptx")):
            if pptx_file.name.startswith("~$"):
                continue
            ir_data = extract_pptx_to_ir(pptx_file)
            out_ir = ir_path / f"{pptx_file.stem}.json"
            out_ir.write_text(json.dumps(ir_data, indent=2), encoding="utf-8")

    all_triplets: list[dict[str, Any]] = []
    dead_letters: list[dict[str, Any]] = []
    used_ids: set[str] = set()

    for ir_file in sorted(ir_path.glob("*.json")):
        if ir_file.name.endswith("_v1.json") or ir_file.name == "manifest.json":
            continue
        ir_data = json.loads(ir_file.read_text(encoding="utf-8"))
        if not ir_data.get("metadata", {}).get("filename"):
            continue
        valid, rejected = map_ir_to_validated_triplets(ir_data, ontology, used_ids=used_ids)
        all_triplets.extend(valid)
        dead_letters.extend(rejected)

    if all_triplets:
        (triplets_path / "all_triplets.json").write_text(
            json.dumps(all_triplets, indent=2), encoding="utf-8"
        )
        graph = materialize_graph_dict(all_triplets, ontology)
        graph_path.parent.mkdir(parents=True, exist_ok=True)
        graph_path.write_text(json.dumps(graph, indent=2), encoding="utf-8")
        return {"graph": graph, "dead_letters": dead_letters}

    if graph_path.exists():
        graph = json.loads(graph_path.read_text(encoding="utf-8"))
        return {"graph": graph, "dead_letters": []}

    return {"graph": {"nodes": [], "edges": []}, "dead_letters": dead_letters}
