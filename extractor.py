import os
import json
from pptx import Presentation

def extract_pptx_data(pptx_path):
    prs = Presentation(pptx_path)
    file_name = os.path.basename(pptx_path)
    
    # Metadata Extraction
    metadata = {
        "filename": file_name,
        "author": prs.core_properties.author or "Unknown",
        "title": prs.core_properties.title or "Untitled",
        "created": str(prs.core_properties.created)
    }
    
    slides_data = []
    
    for i, slide in enumerate(prs.slides):
        slide_index = i + 1
        slide_content = []
        
        for shape in slide.shapes:
            # Text Extraction
            if shape.has_text_frame:
                for paragraph in shape.text_frame.paragraphs:
                    text = paragraph.text.strip()
                    if text:
                        slide_content.append({
                            "type": "text",
                            "content": text,
                            "role": "paragraph"
                        })
            
            # Table Extraction
            elif shape.has_table:
                table_data = []
                for row in shape.table.rows:
                    row_cells = []
                    for cell in row.cells:
                        row_cells.append(cell.text.strip())
                    table_data.append(row_cells)
                
                slide_content.append({
                    "type": "table",
                    "content": table_data
                })
                
        slides_data.append({
            "slide_index": slide_index,
            "elements": slide_content
        })
        
    return {
        "metadata": metadata,
        "slides": slides_data
    }

def main():
    from kg_core.config import load_config

    cfg = load_config()
    source_dir = cfg.volumes["pptx_source_dir"]
    output_dir = cfg.volumes["structured_ir_dir"]
    
    if not os.path.exists(output_dir):
        os.makedirs(output_dir)
        print(f"Created directory: {output_dir}")

    files = [f for f in os.listdir(source_dir) if f.endswith('.pptx')]
    print(f"Found {len(files)} .pptx files. Starting extraction...")

    results = []
    for filename in files:
        path = os.path.join(source_dir, filename)
        print(f"Processing: {filename}")
        try:
            data = extract_pptx_data(path)
            out_filename = filename.replace('.pptx', '.json')
            out_path = os.path.join(output_dir, out_filename)
            
            with open(out_path, 'w') as f:
                json.dump(data, f, indent=4)
            
            results.append({"file": filename, "status": "success", "output": out_path})
        except Exception as e:
            print(f"Error processing {filename}: {e}")
            results.append({"file": filename, "status": "error", "error": str(e)})

    print("\n--- Extraction Summary ---")
    for res in results:
        print(f"{res['file']}: {res['status']} {'(' + res['error'] + ')' if res['status'] == 'error' else ''}")

if __name__ == "__main__":
    main()
