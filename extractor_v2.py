import os
import json
import re
from pptx import Presentation
from pptx.enum.shapes import MSO_SHAPE_TYPE
from pptx.enum.shapes import PP_PLACEHOLDER

def resolve_author(prs, filename):
    # 1. slide-presenter heuristic
    if prs.slides:
        first_slide_text = []
        for shape in prs.slides[0].shapes:
            if shape.has_text_frame:
                first_slide_text.append(shape.text_frame.text)
        first_text = "\n".join(first_slide_text)
        m = re.search(r'Presented by\s+([^\|\n]+)', first_text, re.I)
        if m:
            name = m.group(1).strip()
            return name, "slide_presenter"
    # 2. filename heuristic
    name_match = re.match(r'^([A-Za-z]+(?:\s+[A-Za-z]+)?)', os.path.splitext(filename)[0])
    if name_match:
        name = name_match.group(1).strip()
        if len(name) > 2:
            return name, "filename_heuristic"
    # 3. core properties fallback
    author = prs.core_properties.author or "Unknown"
    return author, "core_properties"

def extract_shape(shape, slide_id, idx):
    shape_id = f"{slide_id}_shape_{idx}"
    shape_type = str(shape.shape_type)
    # map shape_type to simple string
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
    placeholder_type = None
    if shape.is_placeholder:
        placeholder_type = str(shape.placeholder_format.type)
    left = float(shape.left) if shape.left else 0
    top = float(shape.top) if shape.top else 0
    width = float(shape.width) if shape.width else 0
    height = float(shape.height) if shape.height else 0
    z_order = int(shape.z_order_position) if hasattr(shape, "z_order_position") else idx

    result = {
        "shape_id": shape_id,
        "shape_type": shape_type_str,
        "placeholder_type": placeholder_type,
        "left": left,
        "top": top,
        "width": width,
        "height": height,
        "z_order": z_order,
    }

    text = None
    paragraphs = []
    if shape.has_text_frame:
        text = shape.text_frame.text.strip()
        for p in shape.text_frame.paragraphs:
            runs = []
            for run in p.runs:
                runs.append({
                    "text": run.text,
                    "bold": run.font.bold,
                    "italic": run.font.italic,
                    "font_size": run.font.size.pt if run.font.size else None
                })
            paragraphs.append({
                "level": p.level,
                "bullet": p.level > 0 and p.text[:1] or None,
                "runs": runs
            })
        result["text"] = text
        result["paragraphs"] = paragraphs

    # Image
    if shape.shape_type == MSO_SHAPE_TYPE.PICTURE:
        try:
            if shape.image:
                result["image_id"] = f"{shape_id}_img"
                result["alt_text"] = None
        except Exception:
            pass

    # Table
    if shape.has_table:
        table_data = []
        has_header = False
        for row_idx, row in enumerate(shape.table.rows):
            row_cells = []
            for cell in row.cells:
                row_cells.append(cell.text.strip())
            table_data.append(row_cells)
            if row_idx == 0:
                has_header = True
        result["table"] = {
            "has_header": has_header,
            "rows": table_data,
            "merged_cells": []
        }

    # Chart
    if shape.has_chart:
        result["chart_type"] = shape.chart.chart_type.name if shape.chart.chart_type else None
        # data table extraction simplified
        data_table = []
        if shape.chart.has_data:
            for row in shape.chart.chart_data.category_labels:
                pass
        result["chart_data"] = []

    return result

def extract_pptx_v2(pptx_path):
    prs = Presentation(pptx_path)
    filename = os.path.basename(pptx_path)
    author_name, author_source = resolve_author(prs, filename)

    metadata = {
        "filename": filename,
        "title": prs.core_properties.title or "Untitled",
        "author": author_name,
        "author_source": author_source,
        "created": str(prs.core_properties.created) if prs.core_properties.created else None,
        "modified": str(prs.core_properties.modified) if prs.core_properties.modified else None,
        "slide_count": len(prs.slides)
    }

    slides = []
    for i, slide in enumerate(prs.slides):
        slide_index = i + 1
        slide_id = f"{filename}_slide_{slide_index}"
        layout_name = slide.slide_layout.name if slide.slide_layout else None
        notes_text = ""
        if slide.has_notes_slide:
            try:
                notes_slide = slide.notes_slide
                notes_frame = notes_slide.notes_frame
                notes_text = notes_frame.text_frame.text.strip() if notes_frame and notes_frame.has_text_frame else ""
            except Exception:
                notes_text = ""

        shapes = []
        for idx, shape in enumerate(slide.shapes):
            shapes.append(extract_shape(shape, slide_id, idx))

        slides.append({
            "slide_id": slide_id,
            "slide_index": slide_index,
            "layout_name": layout_name,
            "notes": notes_text,
            "shapes": shapes
        })

    return {
        "schema_version": "ir.v2",
        "metadata": metadata,
        "slides": slides
    }

def main():
    from kg_core.config import load_config

    cfg = load_config()
    source_dir = cfg.volumes["pptx_source_dir"]
    output_dir = cfg.volumes["structured_ir_dir"]
    os.makedirs(output_dir, exist_ok=True)
    files = [f for f in os.listdir(source_dir) if f.endswith('.pptx')]
    for filename in files:
        path = os.path.join(source_dir, filename)
        data = extract_pptx_v2(path)
        out_path = os.path.join(output_dir, filename.replace('.pptx', '.json'))
        with open(out_path, 'w') as f:
            json.dump(data, f, indent=2)
        print(f"Wrote {out_path} author={data['metadata']['author']} source={data['metadata']['author_source']}")

if __name__ == "__main__":
    main()
