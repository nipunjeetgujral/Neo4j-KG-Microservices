import os
import json
import yaml
import hashlib

def load_ontology(path):
    with open(path, 'r') as f:
        return yaml.safe_load(f)

# -- deterministic identity helpers -----------------------------------------

def _unique_id(base, used):
    """Return a collision-free id. If ``base`` is already taken (e.g. extraction
    reused a ``shape_idx`` so two shapes share a shape_id), append an incrementing
    ``_2``/``_3`` suffix. Deterministic given a fixed iteration order, and never
    clobbers a real id.
    """
    if base not in used:
        used.add(base)
        return base
    i = 2
    while f"{base}_{i}" in used:
        i += 1
    nid = f"{base}_{i}"
    used.add(nid)
    return nid

def _author_id(author_name, show_id):
    """Stable, deterministic per-show author identity (sha256, not the salted
    built-in hash). Real author names now come from the v2 IR resolution cascade.
    """
    return "author_" + hashlib.sha256(f"{author_name}|{show_id}".encode("utf-8")).hexdigest()[:16]

def _shape_text(shape):
    """Best-effort text of a shape: its top-level text plus every run in its
    paragraph hierarchy."""
    parts = []
    if shape.get('text'):
        parts.append(shape['text'])
    for para in shape.get('paragraphs', []) or []:
        for run in para.get('runs', []) or []:
            if run.get('text'):
                parts.append(run['text'])
    return " ".join(parts).strip()

def _slide_content(slide):
    """V2: assemble slide content from its shapes' texts. V1 fallback: read the
    legacy ``elements`` array so the mapper still works on un-upgraded IR.
    """
    if slide.get('shapes'):
        parts = [_shape_text(sh) for sh in slide['shapes']]
    else:
        parts = []
        for elem in slide.get('elements', []) or []:
            if elem.get('type') == 'text':
                parts.append(elem.get('content', ''))
            elif elem.get('type') == 'table':
                for row in elem.get('content', []) or []:
                    parts.append(" ".join(str(c) for c in row))
    return " ".join(p for p in parts if p).strip()

# -- mapping -----------------------------------------------------------------

_TOPIC_KEYWORDS = {
    "technology": ["tech", "software", "hardware", "digital", "automation", "computing"],
    "internship": ["intern", "briefing", "project", "assignment"],
    "academic": ["final", "midterm", "exam", "study"],
}

def _add_relation(triplets, sub_id, pred, obj_type, obj, obj_props):
    triplets.append({
        "subject": {"type": "Slide", "id": sub_id},
        "predicate": pred,
        "object": {"type": obj_type, "id": obj, "properties": obj_props},
    })

def _materialize_text_hierarchy(triplets, base_id, shape, used_ids):
    """Materialize a text-bearing Shape's paragraph/run hierarchy as TextBlock
    and Run nodes (Cycle-3 ontology). For a text-only shape (has `text` but no
    `paragraphs`), synthesize a single level-0 paragraph so the hierarchy stays
    uniform and zero-loss. Non-text shapes (line, empty placeholder) carry
    nothing and are skipped.
    """
    paragraphs = shape.get('paragraphs') or []
    if not paragraphs and shape.get('text'):
        paragraphs = [{
            "level": 0,
            "bullet": None,
            "runs": [{"text": shape.get("text"),
                      "bold": None, "italic": None, "font_size": None}],
        }]
    if not paragraphs:
        return

    for i, para in enumerate(paragraphs):
        tb_id = _unique_id(f"{base_id}_p{i}", used_ids)
        triplets.append({
            "subject": {"type": "Shape", "id": base_id},
            "predicate": "CONTAINS_TEXTBLOCK",
            "object": {"type": "TextBlock", "id": tb_id,
                       "properties": {"level": para.get("level"),
                                      "bullet": para.get("bullet")}},
        })
        for j, run in enumerate(para.get("runs", []) or []):
            run_id = _unique_id(f"{base_id}_p{i}_r{j}", used_ids)
            triplets.append({
                "subject": {"type": "TextBlock", "id": tb_id},
                "predicate": "CONTAINS_RUN",
                "object": {"type": "Run", "id": run_id,
                           "properties": {"text": run.get("text"),
                                          "bold": run.get("bold"),
                                          "italic": run.get("italic"),
                                          "font_size": run.get("font_size")}},
            })

def map_to_triplets(ir_data, ontology, used_ids):
    triplets = []

    meta = ir_data['metadata']
    filename = meta['filename']
    author_name = meta.get('author', '')
    author_source = meta.get('author_source')

    # SlideShow root node (carries title/filename; the builder materializes it
    # with these properties now that it no longer skips the NONE-triplet).
    triplets.append({
        "subject": {"type": "SlideShow", "id": filename,
                    "properties": {"title": meta.get('title'), "filename": filename}},
        "predicate": "NONE",
        "object": {"type": "ROOT", "id": "START"},
    })

    def slide_id_of(slide):
        if 'slide_id' in slide:
            return slide['slide_id']
        return f"{filename}_slide_{slide.get('slide_index')}"

    for slide in ir_data['slides']:
        sid = slide_id_of(slide)
        idx = slide.get('slide_index')
        content = _slide_content(slide)

        # Slide node (CONTAINS from the SlideShow)
        slide_props = {"slide_number": idx, "slide_id": sid, "content": content}
        if 'layout_name' in slide:
            slide_props['layout_name'] = slide['layout_name']
        if 'notes' in slide:
            slide_props['notes'] = slide['notes']
        triplets.append({
            "subject": {"type": "SlideShow", "id": filename},
            "predicate": "CONTAINS",
            "object": {"type": "Slide", "id": sid, "properties": slide_props},
        })

        # AUTHORED_BY -> Author (per-show, with author_source for audit)
        author_id = _author_id(author_name, filename)
        author_props = {"name": author_name, "unique_id": author_id}
        if author_source is not None:
            author_props['author_source'] = author_source
        triplets.append({
            "subject": {"type": "Slide", "id": sid},
            "predicate": "AUTHORED_BY",
            "object": {"type": "Author", "id": author_id, "properties": author_props},
        })

        # DISCUSSES -> Topic (keyword heuristic over reconstructed content)
        blob = content.lower()
        for topic, kws in _TOPIC_KEYWORDS.items():
            if any(k in blob for k in kws):
                triplets.append({
                    "subject": {"type": "Slide", "id": sid},
                    "predicate": "DISCUSSES",
                    "object": {"type": "Topic", "id": topic, "properties": {"name": topic}},
                })

        # Structural/media entities: classify each shape into exactly one node.
        # Precedence: picture -> Image ; table payload -> Table ; chart -> Chart ;
        # else -> generic Shape.
        for shape in slide.get('shapes', []) or []:
            shape_id = shape.get('shape_id') or f"{sid}_shape_default"
            shape_type = shape.get('shape_type')
            geo = {}
            for k in ("left", "top", "width", "height", "z_order", "placeholder_type"):
                if k in shape:
                    geo[k] = shape[k]

            if shape_type == 'picture' or 'image_id' in shape:
                eid = _unique_id(shape.get('image_id') or shape_id, used_ids)
                props = {"shape_type": shape_type, "alt_text": shape.get('alt_text')}
                props.update(geo)
                _add_relation(triplets, sid, "CONTAINS_IMAGE", "Image", eid, props)
            elif 'table' in shape:
                tbl = shape['table']
                eid = _unique_id(shape_id, used_ids)
                props = {
                    "has_header": tbl.get('has_header'),
                    "rows": tbl.get('rows', []),
                    "merged_cells": tbl.get('merged_cells', []),
                    "row_count": len(tbl.get('rows', [])),
                }
                props.update(geo)
                _add_relation(triplets, sid, "CONTAINS_TABLE", "Table", eid, props)
            elif 'chart_type' in shape or 'data_table' in shape:
                eid = _unique_id(shape_id, used_ids)
                props = {"chart_type": shape.get('chart_type'),
                         "data_table": shape.get('data_table')}
                props.update(geo)
                _add_relation(triplets, sid, "CONTAINS_CHART", "Chart", eid, props)
            else:
                eid = _unique_id(shape_id, used_ids)
                props = {"shape_type": shape_type, "text": _shape_text(shape)}
                props.update(geo)
                _add_relation(triplets, sid, "CONTAINS_SHAPE", "Shape", eid, props)
                _materialize_text_hierarchy(triplets, eid, shape, used_ids)

    # FOLLOWS: consecutive slides within a show (ordered by slide_index)
    ordered = sorted(ir_data['slides'], key=lambda s: s.get('slide_index', 0))
    for prev, nxt in zip(ordered, ordered[1:]):
        triplets.append({
            "subject": {"type": "Slide", "id": slide_id_of(prev)},
            "predicate": "FOLLOWS",
            "object": {"type": "Slide", "id": slide_id_of(nxt)},
        })

    return triplets

def main():
    base_dir = "/home/mediumboi/Desktop/Agent Factory/KG"
    ir_dir = os.path.join(base_dir, "structured_ir")
    output_dir = os.path.join(base_dir, "semantic_triplets")
    ontology_path = os.path.join(base_dir, "ontology.yaml")

    if not os.path.exists(output_dir):
        os.makedirs(output_dir)

    ontology = load_ontology(ontology_path)

    all_triplets = []
    used_ids = set()          # shared across files -> global collision-safe ids
    skipped = 0

    ir_files = [f for f in os.listdir(ir_dir) if f.endswith('.json')]
    print(f"Found {len(ir_files)} IR files. Mapping to triplets...")

    for filename in ir_files:
        path = os.path.join(ir_dir, filename)
        with open(path, 'r') as f:
            ir_data = json.load(f)

        # Guard against malformed IR records: without a `filename` the builder
        # cannot derive a stable SlideShow id, so skip it loudly.
        if not ir_data.get('metadata', {}).get('filename'):
            print(f"SKIP (no metadata.filename): {filename}")
            skipped += 1
            continue

        print(f"Mapping: {filename} (schema_version={ir_data.get('schema_version')})")
        triplets = map_to_triplets(ir_data, ontology, used_ids)
        all_triplets.extend(triplets)

    output_file = os.path.join(output_dir, "all_triplets.json")
    with open(output_file, 'w') as f:
        json.dump(all_triplets, f, indent=4)

    print(f"\nMapping complete. {len(all_triplets)} triplets saved to {output_file} "
          f"({skipped} malformed file(s) skipped).")

if __name__ == "__main__":
    main()
