# KG Project: Consolidated Agent Review Report

**Date:** 2026-11-29  
**Prepared by:** @project-lead (consolidating input from all agents)  
**Participants:** @retrieval-liaison, @ontological-mapper, @graph-engineer, @extraction-specialist  
**Scope:** `/home/mediumboi/Desktop/Agent Factory/KG` — `liaison.py`, `test_liaison.py`, `ontology.yaml`, `mapper.py`, `engineer.py`, `knowledge_graph.json`, `extractor.py`, `structured_ir/`

---

## 1. Executive Summary

The Knowledge Graph (KG) pipeline is a functional **Proof of Concept (PoC)**: it extracts `.pptx` content, maps it to semantic triplets, materializes a graph, and exposes a query layer. However, it is characterized by **semantic fragility, a critical directionality mismatch, hardcoded environments, quadratic retrieval complexity, and no integrity guards**. The single most important defect is the `CONTAINS` directionality mismatch between `ontology.yaml` and the implementation, which now poisons the query layer. The system must move from PoC to production by fixing the ontology contract, adding validation/indexing, decoupling configuration, and hardening the extraction IR.

---

## 2. Component-Specific Reviews

### 2.1 Extraction & Parsing — `@extraction-specialist`
**Status:** Functional but limited; loses semantic containers.

**Key findings:**
- **Missing slide container.** `extract_pptx_data` returns `slides[].elements[]` with only `type`, `content`, `role`. No `shape_id`, `shape_type`, `parent_slide_id`, `slide_layout`, `position/size`, or `notes_slide`. Text without its shape container is noise for reconstruction.
- **Flattened paragraph hierarchy.** `paragraph.text.strip()` discards level/bullet, run-level formatting, and line-break markers. IR shows `\u00a0`/`\u000b` artefacts (e.g. `"Advancing\u00a0BEAMeR: \u000bLarge-Scale..."`) with no normalization.
- **Minimal slide metadata.** Only `filename`, `author`, `title`, `created`. `prs.core_properties.title` is the template name ("KBR - 16x9 Presentation Template") for most decks, not the deck title. No `last_modified`, `slide_master`, or `slide_id`.
- **Zero-loss violations.** Only `has_text_frame` and `has_table` are handled. Images, charts, SmartArt, OLE, and embedded media are silently dropped — permanent loss of knowledge lineage. Table extraction keeps only `cell.text.strip()` (merged cells, header rows, column names, formatting lost). Speaker notes never extracted.
- **Path inconsistency.** `extractor.py` writes to `/home/mediumboi/Desktop/Agent Factory/structured_ir` (does not exist); the real corpus is at `/home/mediumboi/Desktop/Agent Factory/KG/structured_ir`. Re-runs silently create a new empty tree.
- **No schema versioning / operational hardening.** IR shape is implicit; `mapper.py` assumes `metadata.filename`, `slides.slide_index`, `elements.type`. Errors are print-only with no partial IR, retry, or idempotent guard. Output is rewritten in full each run.

**Recommendations (IR v1):**
1. Preserve the container: `slide_id`, `slide_index`, `slide_layout.name`, `notes.text`, per-shape `shape_id`, `shape_type`, `left/top/width/height`, `z_order`.
2. Text fidelity: keep paragraph level, bullet, run-level formatting; normalize non-breaking spaces and explicit line breaks; store raw + cleaned text.
3. Extend extraction: images → `image_id`/`filename`/`size`/`alt`; charts → type + data table; tables → header flag + merged-cell map.
4. Metadata hygiene: derive deck title from the first-slide title placeholder; store `created`/`modified` as ISO-8601.
5. Configurable source/output dirs (args/env); manifest with file hash, slide count, element counts per slide; validate slide count against `prs.slides.__len__`.
6. Schema version: `"schema_version": "ir.v1"` per JSON plus a separate schema doc.

### 2.2 Ontological Mapping — `@ontological-mapper`
**Status:** Semantically inconsistent.

**Key findings:**
- **[CRITICAL] Directionality mismatch.** `ontology.yaml` defines `CONTAINS` as `SlideShow -> Slide`, but `mapper.py` implements it in reverse (`Slide -> CONTAINS -> SlideShow`). This corrupts graph traversal. @graph-engineer confirmed it now poisons the query layer.
- **No schema validation.** `mapper.py` loads the ontology but never uses it to validate generated triplets; it blindly creates nodes/relations.
- **Heuristic topic extraction.** Hardcoded keyword dictionary (`technology`/`internship`/`academic`) is a scalability/accuracy bottleneck. Should leverage semantic extraction from the IR.
- **Ontology rigidity.** Flat ontology; no hierarchical (sub-topic) relations or granular properties (e.g. `Author`), limiting complex reasoning.
- **Weak entity resolution.** Authors identified by name alone → high risk of identity collisions.

### 2.3 Graph Engineering — `@graph-engineer`
**Status:** Scalability bottleneck; integrity guards absent.

**Key findings:**
- **Directionality poisons the query layer.** `liaison.py` `query_technology_slideshows` and `query_authors_and_slides` traverse `Slide -> CONTAINS -> SlideShow` with `direction="out"` (code even rationalizes it). This only works because the graph was built backwards; all 8 SlideShow nodes are leaf sinks. Once the ontology is corrected, liaison's traversal must flip to `direction="in"`, or those queries silently return empty. This is a **shared contract** between `mapper.py`/`engineer.py` (builder) and `liaison.py` (query layer).
- **No schema validation at the materialization boundary.** `engineer.py` adds every edge with zero checks; it should assert each predicate is declared in the ontology and that `(subject.type, predicate, object.type)` conforms to allowed `from`/`to`.
- **Silent predicate override + id-only dedup.** `nx.DiGraph.add_edge` overwrites the `predicate` attribute if the same `(source, target)` appears twice with different predicates (no warning). Node dedup is by id only (not `(type, id)`), so a same-id/different-type collision merges distinct entities. The current dataset is clean (0 dangling edges, 0 self-loops, 0 duplicate triples), but the guards are absent, not proven.
- **Storage format won't scale.** `liaison.py` does an O(E) linear scan per neighbor lookup and O(V·E) for the two multi-hop queries. The flat nodes/edges JSON carries no adjacency index — fine at 387 edges, painful at 380k. Builder should emit a prebuilt adjacency index, or the liaison should build one in `__init__`.
- **Edge attributes dropped.** Only `predicate` survives serialization; other edge properties in a triplet are discarded.

### 2.4 Retrieval & Liaison — `@retrieval-liaison`
**Status:** Inefficient and rigid; one critical path bug and one contract defect.

**Key findings:**
- **Hardcoded path bug.** `base_dir = "/home/mediumboi/Desktop/Agent Factory"` (parent of KG) in `liaison.py`/`test_liaison.py`, so `test_liaison.py` crashed with `FileNotFoundError` — the graph lives in `KG/knowledge_graph.json`. Fixed: path resolves relative to the script and is overridable via `KG_GRAPH_PATH` env or `--graph`.
- **Quadratic retrieval.** `find_neighbors` scans the full edge list (O(E)) per call; the two multi-hop queries are O(V·E). Fixed: built out/in adjacency indexes in `__init__` → O(degree) lookups.
- **Node collision risk.** Nodes deduped by id only; `self.nodes = {n['id']: n ...}` silently last-write-wins and merges same-id/different-type entities. Fixed: index by `(type, id)`; exact duplicates rejected; same-id/different-type kept distinct.
- **No integrity validation.** The liaison trusts the graph file. Added `validate()` (undeclared predicates, dangling sources/targets).
- **Directionality defect.** `query_technology_slideshows` and `query_authors_and_slides` traverse `CONTAINS` with `direction="out"` — matches the buggy `Slide -> SlideShow` convention, not the ontology. Fixed to `direction="in"` (SlideShow → CONTAINS → Slide), verified on a synthetic ontology-aligned graph. **This must be coordinated with @graph-engineer/@ontological-mapper:** the builder/mapper must emit edges in the ontology direction and the graph rebuilt, otherwise the flipped queries return empty on the current graph (confirmed empirically: Q2 returns empty; Q3 resolves authors but not slide→slideshow).
- **Rigid interface.** `main()` hardcodes question strings and supports only 3 questions; no general traversal or semantic layer. Converted to argparse with graceful errors.
- **Test gaps.** `test_liaison.py` was a smoke script with no assertions and no edge cases. Replaced with a real suite: direction contract, `(type,id)` indexing, integrity validation, real-graph load. All 5 tests pass.

---

## 3. Cross-Cutting Themes

| Theme | Observations |
|---|---|
| **Hardcoding** | Paths (`/home/mediumboi/Desktop/Agent Factory` vs `KG/`), query logic, topic keywords, and the extractor output dir are all hardcoded. |
| **Directionality contract** | `CONTAINS` is inverted across `ontology.yaml` → `mapper.py` → graph → `liaison.py`. Builder and query layer must agree on a single contract. |
| **Scalability** | Entire pipeline is memory-bound (`json.load`, `networkx` in-memory, O(E) scans); no adjacency index; no schema validation. |
| **Semantic integrity** | Disconnect between intended ontology and implementation (directionality, name-based entity resolution, keyword-based extraction, zero-loss violations). |
| **Testing** | `test_liaison.py` was a smoke script; no pytest suite, no edge-case or fault-injection coverage. |

---

## 4. Prioritized Improvement Roadmap

### 🔴 High Priority (Immediate Action)
1. **Fix `CONTAINS` directionality contract.** Align `mapper.py` to emit `SlideShow → CONTAINS → Slide` per `ontology.yaml`; flip `liaison.py` traversals to `direction="in"`; rebuild `knowledge_graph.json`. Owner: @ontological-mapper + @graph-engineer + @retrieval-liaison.
2. **Decouple configuration.** Replace absolute paths with env vars / CLI args in `extractor.py`, `mapper.py`, `engineer.py`, `liaison.py`, `test_liaison.py`.
3. **Add adjacency indexing.** `liaison.py` (done) — build out/in indexes in `__init__`; consider builder-emitted index for scale.
4. **Strengthen entity resolution.** Give `Author` unique IDs (hashes/metadata-based) to prevent name collisions. Owner: @ontological-mapper + @retrieval-liaison.
5. **Fix extractor output path.** Point `extractor.py` at `KG/structured_ir`; make source/output dirs configurable.

### 🟡 Medium Priority (Next Phase)
6. **Ontology-driven validation.** `mapper.py` and `engineer.py` validate triplets against `ontology.yaml` (declared predicates + `from`/`to` conformance) before materializing. Owner: @graph-engineer + @ontological-mapper.
7. **Schema-driven mapping.** Refactor `mapper.py` to dynamically interpret `ontology.yaml` instead of hardcoded logic.
8. **Semantic extraction upgrade.** Replace the keyword dictionary with LLM/semantic extraction fed by the enriched IR (shape role, layout, notes, run-level formatting). Owner: @extraction-specialist + @ontological-mapper.
9. **Formal testing.** Convert `test_liaison.py` to a `pytest` suite with edge cases (malformed graph, dangling edges, duplicate triples, disconnected nodes) and fault injection. Owner: @retrieval-liaison.

### 🟢 Low Priority (Long-Term Scalability)
10. **Visual content integration.** Extend `extractor.py` to capture images, charts, SmartArt, OLE, embedded media, and spatial context (per IR v1).
11. **Database migration.** Move from flat JSON / in-memory `networkx` to a persistent graph database (e.g. Neo4j) and streaming JSON parsers.
12. **Semantic query layer.** Natural-language interface translating user queries into graph traversals.

---

## 5. Verification Summary (retrieval-liaison)

- `liaison.py` rewritten: configurable path, O(degree) adjacency-indexed `find_neighbors`, `(type,id)`-indexed nodes with duplicate rejection, `validate()`, argparse CLI, `CONTAINS` traversal flipped to `direction="in"`.
- `test_liaison.py` rewritten as a 5-test suite. **All pass:** direction contract on an ontology-aligned synthetic graph; `(type,id)` indexing keeps same-id/different-type nodes distinct and rejects exact duplicates; integrity validation flags undeclared predicates; real graph loads cleanly — **165 nodes, 387 edges, 8 slide shows, no integrity problems**.
- Transitional behavior confirmed: on the current (buggy `Slide → SlideShow`) graph, the flipped queries correctly return empty/partial, signaling the mismatch until the builder is aligned.
