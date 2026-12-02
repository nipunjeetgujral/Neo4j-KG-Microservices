import json
import os
import networkx as nx

def _ensure_node(G, node_spec):
    """Add a node, or merge its properties into an existing one (idempotent).

    Merging (rather than last-write-wins on a fresh node) keeps properties from
    different triplets of the same entity alive.
    """
    node_id = node_spec['id']
    if not G.has_node(node_id):
        G.add_node(node_id, type=node_spec['type'], **node_spec.get('properties', {}))
    else:
        for k, v in node_spec.get('properties', {}).items():
            G.nodes[node_id][k] = v

def build_graph(triplets_path, output_path):
    with open(triplets_path, 'r') as f:
        triplets = json.load(f)

    G = nx.DiGraph()

    for triplet in triplets:
        sub = triplet['subject']
        pred = triplet['predicate']
        obj = triplet['object']

        # Dummy root triplet: materialize the subject (SlideShow) WITH its
        # properties, but do NOT create the ROOT placeholder node nor an edge.
        # (The old code `continue`d before adding the subject node, so every
        # SlideShow silently lost its title/filename properties.)
        if pred == "NONE":
            _ensure_node(G, sub)
            continue

        _ensure_node(G, sub)
        _ensure_node(G, obj)
        G.add_edge(sub['id'], obj['id'], predicate=pred)

    # Convert to serializable format
    graph_data = {
        "nodes": [],
        "edges": []
    }

    for node_id, data in G.nodes(data=True):
        node_dict = {"id": node_id}
        node_dict.update(data)
        graph_data["nodes"].append(node_dict)

    for u, v, data in G.edges(data=True):
        edge_dict = {
            "source": u,
            "target": v,
            "predicate": data['predicate']
        }
        graph_data["edges"].append(edge_dict)

    with open(output_path, 'w') as f:
        json.dump(graph_data, f, indent=4)

    return len(G.nodes), len(G.edges)

def main():
    base_dir = "/home/mediumboi/Desktop/Agent Factory/KG"
    triplets_path = os.path.join(base_dir, "semantic_triplets/all_triplets.json")
    output_path = os.path.join(base_dir, "knowledge_graph.json")

    print("Building Knowledge Graph...")
    nodes, edges = build_graph(triplets_path, output_path)
    print(f"Graph built successfully. Nodes: {nodes}, Edges: {edges}")
    print(f"Saved to: {output_path}")

if __name__ == "__main__":
    main()
