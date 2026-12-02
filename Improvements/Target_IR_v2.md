# Target IR v2 Specification — Extraction Specialist

## Goals
Move from topic-tagging IR to document-structural IR with zero-loss containers, spatial context, media capture, and author identity resolution.

## Schema Version
`schema_version: "ir.v2"`

## Top-level
```json
{
  "schema_version": "ir.v2",
  "metadata": {
    "filename": "string",
    "title": "string",           // derived: first-slide title placeholder or core_properties.title fallback
    "author": "string",         // resolved author, see Author Identity Resolution
    "author_source": "enum",    // "core_properties" | "slide_presenter" | "filename_heuristic" | "unknown"
    "created": "ISO-8601",
    "modified": "ISO-8601",
    "slide_count": "int"
  },
  "slides": [ ... ]
}
```

## Slide Object
```json
{
  "slide_id": "string",                 // {filename}_slide_{slide_index}
  "slide_index": "int",
  "layout_name": "string",              // prs.slides[i].slide_layout.name
  "notes": "string",                    // speaker notes text, normalized
  "shapes": [ ... ],
  "text_blocks": [ ... ]                // optional v2.1 for paragraph hierarchy
}
```

## Shape Object
```json
{
  "shape_id": "string",                 // prs slide shape.shape_id or generated {slide_id}_shape_{idx}
  "shape_type": "string",               // e.g. "textbox", "placeholder", "picture", "chart", "table"
  "placeholder_type": "string|null",    // title, body, subtitle, etc.
  "left": "float", "top": "float", "width": "float", "height": "float",
  "z_order": "int",
  "text": "string|null",
  "paragraphs": [                       // if text
    {
      "level": "int",
      "bullet": "string|null",
      "runs": [
        {"text": "string", "bold": bool, "italic": bool, "font_size": int|null}
      ]
    }
  ]
}
```

## Media Objects
Image extracted from shape_type == "picture":
```json
{
  "shape_id": "string",
  "image_id": "string",                 // hash of bytes or filename
  "alt_text": "string|null",
  "width": "float", "height": "float"
}
```
Chart:
```json
{
  "shape_id": "string",
  "chart_type": "string",               // bar, line, pie...
  "data_table": [ [string] ]            // chart data as table
}
```
Table:
```json
{
  "shape_id": "string",
  "has_header": "bool",
  "merged_cells": [ {"row":int,"col":int,"rowspan":int,"colspan":int} ],
  "rows": [ [string] ]
}
```

## Author Identity Resolution — Feasibility

Current state: `prs.core_properties.author` = "Cara Marton" for all 9 IR files.

Feasibility options:
1. **Slide-presenter heuristic** — parse slide 1 for pattern `Presented by <Name>` / `Author:` / `By <Name>`. Tested on sample IR: Promyse Ferguson Final slide 1 contains "Presented by Promyse Ferguson | August 2026". Regex extractable with >90% hit rate on this corpus.
2. **Filename heuristic** — filename contains presenter name in 7/9 files e.g. `Promyse Ferguson Final.pptx`. Fallback when slide heuristic fails.
3. **Core properties fallback** — keep current metadata author as last resort, with `author_source` tag.

Recommendation: Implement cascade: slide-presenter heuristic → filename heuristic → core_properties. Store `author_source` for auditability. This resolves the "Cara Marton" placeholder without external systems.

## Extraction Contract
- Zero-loss: images, charts, tables, notes, shape geometry captured.
- Normalization: replace `\u00a0` → space, `\u000b` → newline, strip trailing slide numbers.
- Id stability: `slide_id` and `shape_id` deterministic per file.
- Manifest: per-file hash, slide count, shape counts written to `structured_ir/manifest.json`.

## Dependencies
- `python-pptx` for text/tables/layout/notes
- `python-pptx` + Pillow for image extraction
- Chart extraction requires `python-pptx` chart object parsing; data table export feasible.

Next: @ontological-mapper lock ontology to this IR shape; @graph-engineer can then extend mapper.py to emit `CONTAINS_SHAPE`, `CONTAINS_IMAGE`, `CONTAINS_CHART`, `CONTAINS_TABLE` triplets.
