import argparse
import json
import os
from collections import defaultdict


class KnowledgeGraphLiaison:
    """Query layer over a materialized knowledge graph.

    The graph is expected to conform to ``ontology.yaml``::

        CONTAINS  : SlideShow -> Slide
        AUTHORED_BY: Slide -> Author
        DISCUSSES : Slide -> Topic

    Edge direction is part of the contract.  For a predicate P whose ontology
    direction is ``from -> to``: traversing from the ``to`` node uses
    ``direction="in"`` to reach the ``from`` node; traversing from the ``from``
    node uses ``direction="out"``.  The liaison therefore assumes the builder
    (``mapper.py``/``engineer.py``) emits edges in the ontology direction.
    """

    def __init__(self, graph_path, ontology_path=None):
        if not os.path.exists(graph_path):
            raise FileNotFoundError(f"Knowledge graph not found: {graph_path}")
        with open(graph_path, 'r') as f:
            self.graph = json.load(f)

        # Node index keyed by (type, id) so a same-id/different-type collision
        # is detected instead of being silently merged (last-write-wins).
        self.nodes = {}          # (type, id) -> node dict
        self.nodes_by_id = {}    # id -> node dict  (first occurrence wins)
        for n in self.graph.get('nodes', []):
            nid = n.get('id')
            ntype = n.get('type')
            key = (ntype, nid)
            if key in self.nodes:
                raise ValueError(
                    f"Duplicate node (type,id)={key}: {ntype!r} already present")
            self.nodes[key] = n
            self.nodes_by_id.setdefault(nid, n)

        # Adjacency indexes for O(degree) neighbor lookups (was O(E) per call,
        # O(V*E) for the two multi-hop queries).
        # out_adj[node_id] -> [(target, predicate)]
        # in_adj[node_id]  -> [(source, predicate)]
        self.out_adj = defaultdict(list)
        self.in_adj = defaultdict(list)
        self.edges = self.graph.get('edges', [])
        for e in self.edges:
            src = e['source']
            tgt = e['target']
            pred = e.get('predicate')
            self.out_adj[src].append((tgt, pred))
            self.in_adj[tgt].append((src, pred))

    # -- accessors -------------------------------------------------------
    def get_nodes_by_type(self, node_type):
        return [n for (t, _), n in self.nodes.items() if t == node_type]

    def get_node(self, node_id):
        return self.nodes_by_id.get(node_id)

    def find_neighbors(self, node_id, predicate=None, direction="out"):
        """
        direction: "out" -> targets of edges starting at node_id
                   "in"  -> sources of edges ending at node_id
        """
        if direction == "out":
            lst = self.out_adj.get(node_id, [])
        elif direction == "in":
            lst = self.in_adj.get(node_id, [])
        else:
            raise ValueError(f"direction must be 'out' or 'in', got {direction!r}")
        if predicate is None:
            return [(tgt, pred) for tgt, pred in lst]
        return [(tgt, pred) for tgt, pred in lst if pred == predicate]

    # -- queries ---------------------------------------------------------
    def query_slide_show_count(self):
        slide_shows = self.get_nodes_by_type("SlideShow")
        return f"There are {len(slide_shows)} slide shows within the Knowledge Graph."

    def query_technology_slideshows(self):
        # Topic <- DISCUSSES - Slide   (DISCUSSES runs Slide -> Topic)
        tech_topics = [n for n in self.get_nodes_by_type("Topic")
                       if n.get("name") == "technology"]

        tech_slides = set()
        for topic in tech_topics:
            for neighbor_id, _pred in self.find_neighbors(topic["id"], "DISCUSSES", direction="in"):
                tech_slides.add(neighbor_id)

        # Slide <- CONTAINS - SlideShow  (CONTAINS runs SlideShow -> Slide per ontology)
        # From a Slide we traverse "in" to reach the SlideShow that contains it.
        tech_ss = set()
        for slide_id in tech_slides:
            for neighbor_id, _pred in self.find_neighbors(slide_id, "CONTAINS", direction="in"):
                ss_node = self.get_node(neighbor_id)
                if ss_node and ss_node.get("type") == "SlideShow":
                    tech_ss.add(ss_node.get("filename", neighbor_id))

        if not tech_ss:
            return "No slide shows found related to technology."
        return f"Slide shows related to technology: {', '.join(sorted(tech_ss))}"

    def query_authors_and_slides(self):
        authors = self.get_nodes_by_type("Author")
        results = []

        for author in authors:
            author_name = author.get("name", author["id"])
            author_id = author["id"]

            # Slide - AUTHORED_BY -> Author  => from Author traverse "in" to slides
            slides_for_author = []
            for neighbor_id, _pred in self.find_neighbors(author_id, "AUTHORED_BY", direction="in"):
                slides_for_author.append(neighbor_id)

            if slides_for_author:
                slide_details = []
                for s_id in slides_for_author:
                    # Slide <- CONTAINS - SlideShow  (traverse "in" from Slide)
                    ss_id = None
                    for neighbor_id, _pred in self.find_neighbors(s_id, "CONTAINS", direction="in"):
                        ss_id = neighbor_id
                        break
                    if ss_id:
                        ss_node = self.get_node(ss_id)
                        filename = ss_node.get("filename", ss_id) if ss_node else ss_id
                        slide_node = self.get_node(s_id)
                        s_num = slide_node.get("slide_number", "?") if slide_node else "?"
                        slide_details.append(f"{filename} (Slide {s_num})")
                    else:
                        slide_node = self.get_node(s_id)
                        s_num = slide_node.get("slide_number", "?") if slide_node else "?"
                        slide_details.append(f"Unknown File (Slide {s_num})")

                if slide_details:
                    results.append(f"Author: {author_name} | Responsible for: {', '.join(slide_details)}")

        if not results:
            return "No author-slide relationships found."
        return "\n".join(results)

    def query_agenda(self, slide_show_id):
        """Reconstruct the ordered agenda of slides in a slide show via FOLLOWS.

        CONTAINS runs SlideShow -> Slide, so we collect the show's slides by
        traversing out from the SlideShow.  FOLLOWS runs Slide -> Slide and
        captures consecutive-slide order; we chain from the slide with no
        inbound FOLLOWS within the show (the first slide) and fall back to
        slide_number ordering if no clear start exists.
        """
        # Collect slides of the show (CONTAINS: SlideShow -> Slide, out from SS).
        slides = {}
        for nbr_id, pred in self.find_neighbors(slide_show_id, "CONTAINS", direction="out"):
            if pred != "CONTAINS":
                continue
            node = self.get_node(nbr_id)
            if node and node.get("type") == "Slide":
                slides[nbr_id] = node
        if not slides:
            return f"No slides found for slide show {slide_show_id}."

        # Follow FOLLOWS chain (Slide -> Slide) restricted to this show.
        follows = {}
        for sid in slides:
            for nbr_id, pred in self.find_neighbors(sid, "FOLLOWS", direction="out"):
                if pred == "FOLLOWS" and nbr_id in slides:
                    follows[sid] = nbr_id

        targets = set(follows.values())
        start = next((sid for sid in slides if sid not in targets), None)
        if start is None:
            start = min(slides, key=lambda s: slides[s].get("slide_number", 0))

        order, seen = [], set()
        cur = start
        while cur is not None and cur not in seen:
            seen.add(cur)
            order.append(cur)
            cur = follows.get(cur)
        for sid in sorted(slides, key=lambda s: slides[s].get("slide_number", 0)):
            if sid not in seen:
                order.append(sid)

        lines = [f"Agenda for slide show {slide_show_id}:"]
        for i, sid in enumerate(order, 1):
            node = slides[sid]
            preview = node.get("content", "")
            lines.append(
                f"  {i}. Slide {node.get('slide_number', sid)}"
                + (f" — {preview[:60]}" if preview else "")
            )
        return "\n".join(lines)

    def query_content(self, phrase):
        """Find slides containing a phrase (case-insensitive substring) and
        report each slide's number and the slide show that contains it.

        CONTAINS runs SlideShow -> Slide, so from a Slide we traverse "in" to
        reach the SlideShow that contains it.
        """
        phrase_l = phrase.lower()
        results = []
        for (ntype, _), n in self.nodes.items():
            if ntype != "Slide":
                continue
            content = n.get("content", "")
            if phrase_l not in content.lower():
                continue
            ss_id = None
            for nbr_id, pred in self.find_neighbors(n["id"], "CONTAINS", direction="in"):
                if pred != "CONTAINS":
                    continue
                ss_node = self.get_node(nbr_id)
                if ss_node and ss_node.get("type") == "SlideShow":
                    ss_id = nbr_id
                    break
            ss_name = self.get_node(ss_id).get("filename", ss_id) if ss_id else "unknown"
            results.append(f"Slide {n.get('slide_number', n['id'])} in '{ss_name}'")
        if not results:
            return f"No slides contain the phrase '{phrase}'."
        return f"Slides containing '{phrase}':\n" + "\n".join(results)

    def _contained(self, slide_id, predicate, entity_type):
        """Nodes of entity_type reached from slide_id via predicate (Slide -> entity)."""
        found = []
        for nbr_id, pred in self.find_neighbors(slide_id, predicate, direction="out"):
            if pred != predicate:
                continue
            node = self.get_node(nbr_id)
            if node and node.get("type") == entity_type:
                found.append((nbr_id, node))
        return found

    def query_shapes_on_slide(self, slide_id):
        """List Shape entities contained in a slide (CONTAINS_SHAPE: Slide -> Shape)."""
        found = self._contained(slide_id, "CONTAINS_SHAPE", "Shape")
        if not found:
            return f"No shapes found on slide {slide_id}."
        lines = [f"Shapes on slide {slide_id}:"]
        for nid, node in found:
            lines.append(
                f"  {nid} — {node.get('shape_type','')} placeholder={node.get('placeholder_type','')!r}"
                + (f" z={node.get('z_order')}" if node.get("z_order") is not None else "")
            )
        return "\n".join(lines)

    def query_images_on_slide(self, slide_id):
        """List Image entities contained in a slide (CONTAINS_IMAGE: Slide -> Image)."""
        found = self._contained(slide_id, "CONTAINS_IMAGE", "Image")
        if not found:
            return f"No images found on slide {slide_id}."
        lines = [f"Images on slide {slide_id}:"]
        for nid, node in found:
            lines.append(f"  {nid} — alt_text={node.get('alt_text','')!r}")
        return "\n".join(lines)

    def query_charts_on_slide(self, slide_id):
        """List Chart entities contained in a slide (CONTAINS_CHART: Slide -> Chart)."""
        found = self._contained(slide_id, "CONTAINS_CHART", "Chart")
        if not found:
            return f"No charts found on slide {slide_id}."
        lines = [f"Charts on slide {slide_id}:"]
        for nid, node in found:
            lines.append(f"  {nid} — chart_type={node.get('chart_type','')}")
        return "\n".join(lines)

    def query_tables_on_slide(self, slide_id):
        """List Table entities contained in a slide (CONTAINS_TABLE: Slide -> Table)."""
        found = self._contained(slide_id, "CONTAINS_TABLE", "Table")
        if not found:
            return f"No tables found on slide {slide_id}."
        lines = [f"Tables on slide {slide_id}:"]
        for nid, node in found:
            lines.append(f"  {nid} — has_header={node.get('has_header')}")
        return "\n".join(lines)

    def _trace_up(self, node_id, steps):
        """Walk up the containment chain from node_id through `steps`.

        Each step is (predicate, expected_entity_type); we traverse
        `direction="in"` (child -> parent) per the ontology contract.
        Returns the final ancestor id or None if a link is missing.
        """
        cur = node_id
        for pred, expect in steps:
            nxt = None
            for nbr_id, p in self.find_neighbors(cur, pred, direction="in"):
                if p != pred:
                    continue
                node = self.get_node(nbr_id)
                if node and node.get("type") == expect:
                    nxt = nbr_id
                    break
            if nxt is None:
                return None
            cur = nxt
        return cur

    def query_bullet_nesting(self, min_level=3):
        """Find slides containing a bulleted TextBlock at nesting level >= min_level."""
        results = {}
        for (ntype, _), node in self.nodes.items():
            if ntype != "TextBlock":
                continue
            if node.get("level", 0) < min_level:
                continue
            if not node.get("bullet"):
                continue
            slide_id = self._trace_up(node["id"], [("CONTAINS_TEXTBLOCK", "Shape"), ("CONTAINS_SHAPE", "Slide")])
            if slide_id:
                results.setdefault(slide_id, []).append(node["id"])
        if not results:
            return f"No slides contain a bullet nested at level >= {min_level}."
        lines = [f"Slides with bullets nested at level >= {min_level}:"]
        for sid, tbs in sorted(results.items()):
            lines.append(f"  Slide {sid} — {len(tbs)} bullet block(s) at level >= {min_level}")
        return "\n".join(lines)

    def query_bold_run_phrase(self, phrase):
        """Find slides containing a bold Run whose text contains phrase (case-insensitive)."""
        phrase_l = phrase.lower()
        results = {}
        for (ntype, _), node in self.nodes.items():
            if ntype != "Run":
                continue
            if not node.get("bold"):
                continue
            text = node.get("text", "")
            if phrase_l not in text.lower():
                continue
            slide_id = self._trace_up(node["id"], [("CONTAINS_RUN", "TextBlock"), ("CONTAINS_TEXTBLOCK", "Shape"), ("CONTAINS_SHAPE", "Slide")])
            if slide_id:
                results.setdefault(slide_id, []).append((node["id"], text))
        if not results:
            return f"No slides contain a bold run with the phrase '{phrase}'."
        lines = [f"Slides with a bold run containing '{phrase}':"]
        for sid, runs in sorted(results.items()):
            lines.append(f"  Slide {sid} — {len(runs)} bold run(s)")
        return "\n".join(lines)

    # -- integrity -------------------------------------------------------
    def validate(self):
        """Basic integrity: every edge predicate is known and endpoints exist."""
        known = {"CONTAINS", "AUTHORED_BY", "DISCUSSES", "FOLLOWS",
                 "CONTAINS_SHAPE", "CONTAINS_IMAGE", "CONTAINS_CHART",
                 "CONTAINS_TABLE", "CONTAINS_TEXTBLOCK", "CONTAINS_RUN", "NONE"}
        problems = []
        for e in self.edges:
            pred = e.get('predicate')
            if pred not in known:
                problems.append(f"undeclared predicate {pred!r} on edge {e['source']}->{e['target']}")
            if e['source'] not in self.nodes_by_id:
                problems.append(f"dangling source {e['source']!r}")
            if e['target'] not in self.nodes_by_id:
                problems.append(f"dangling target {e['target']!r}")
        return problems


def _default_graph_path():
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), "knowledge_graph.json")


def main():
    parser = argparse.ArgumentParser(description="Knowledge Graph Query Interface")
    parser.add_argument("--graph",
                        default=os.environ.get("KG_GRAPH_PATH", _default_graph_path()),
                        help="Path to knowledge_graph.json (env: KG_GRAPH_PATH)")
    parser.add_argument("--chat", action="store_true",
                        help="Chat interactively with the Local LLM + Neo4j microservice")
    args = parser.parse_args()

    if args.chat:
        import httpx
        from kg_core.config import load_config

        cfg = load_config()
        cred = cfg.credentials["chat_service"]
        chat_url = f"{cfg.services['chat'].base_url()}/api/chat"
        session_id = None
        print(f"--- Connected to KG Chat Microservice ({chat_url}) ---")
        while True:
            try:
                q = input("\nAsk KG LLM (or 'exit'): ").strip()
            except EOFError:
                break
            if not q or q.lower() == "exit":
                break
            try:
                resp = httpx.post(
                    chat_url,
                    json={"message": q, "session_id": session_id},
                    auth=(cred.username, cred.password),
                    timeout=300.0,
                )
                resp.raise_for_status()
                body = resp.json()
            except (httpx.HTTPError, ValueError) as exc:
                print(f"[Error]: Chat microservice request failed: {exc}")
                continue
            session_id = body.get("session_id")
            print(f"\n[Cypher]: {body.get('cypher')}")
            print(f"[Answer]: {body.get('answer')}")
        return

    try:
        liaison = KnowledgeGraphLiaison(args.graph)
    except (FileNotFoundError, ValueError, json.JSONDecodeError) as exc:
        print(f"Error loading knowledge graph: {exc}")
        return

    print("--- Knowledge Graph Query Interface ---")
    print("Available Questions:")
    print("1. How many slide shows exist within the Knowledge Graph?")
    print("2. Which slide show(s) have content related to technology?")
    print("3. Name every author that is responsible for making each slides")
    print("4. What is the agenda order of slides in a slide show?")
    print("5. Which slides contain a given phrase?")
    print("6. List shapes on a slide")
    print("7. List images on a slide")
    print("8. List charts on a slide")
    print("9. List tables on a slide")
    print("10. Exit")

    while True:
        try:
            user_input = input("\nEnter your question (or number): ").strip()
        except EOFError:
            break
        if user_input in ['1', 'how many slide shows exist within the knowledge graph?']:
            print(liaison.query_slide_show_count())
        elif user_input in ['2', 'which slide show(s) have content related to technology?']:
            print(liaison.query_technology_slideshows())
        elif user_input in ['3', 'name every author that is responsible for making each slides']:
            print(liaison.query_authors_and_slides())
        elif user_input in ['4', 'what is the agenda order of slides in a slide show?']:
            ss_id = input("  Slide show id: ").strip()
            print(liaison.query_agenda(ss_id))
        elif user_input in ['5', 'which slides contain a given phrase?']:
            phrase = input("  Phrase: ").strip()
            print(liaison.query_content(phrase))
        elif user_input in ['6', 'list shapes on a slide']:
            sid = input("  Slide id: ").strip()
            print(liaison.query_shapes_on_slide(sid))
        elif user_input in ['7', 'list images on a slide']:
            sid = input("  Slide id: ").strip()
            print(liaison.query_images_on_slide(sid))
        elif user_input in ['8', 'list charts on a slide']:
            sid = input("  Slide id: ").strip()
            print(liaison.query_charts_on_slide(sid))
        elif user_input in ['9', 'list tables on a slide']:
            sid = input("  Slide id: ").strip()
            print(liaison.query_tables_on_slide(sid))
        elif user_input in ['10', 'exit']:
            print("Exiting...")
            break
        else:
            print("I'm sorry, I don't recognize that question. Please use the numbers 1-3 or the exact phrases provided.")


if __name__ == "__main__":
    main()
