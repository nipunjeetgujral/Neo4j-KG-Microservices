import json
import networkx as nx
import os
import sys

def analyze_graph(json_path):
    if not os.path.exists(json_path):
        print(f"Error: {json_path} not found.")
        return

    with open(json_path, 'r') as f:
        data = json.load(f)

    G = nx.DiGraph()

    for node in data['nodes']:
        node_id = node['id']
        properties = {k: v for k, v in node.items() if k != 'id'}
        G.add_node(node_id, **properties)

    for edge in data['edges']:
        G.add_edge(edge['source'], edge['target'], predicate=edge['predicate'])

    num_nodes = G.number_of_nodes()
    num_edges = G.number_of_edges()
    
    if num_nodes == 0:
        print("Graph is empty.")
        return

    density = nx.density(G)
    strongly_connected = nx.number_strongly_connected_components(G)
    weakly_connected = nx.number_weakly_connected_components(G)
    avg_clustering = nx.average_clustering(G.to_undirected())

    in_degrees = dict(G.in_degree())
    out_degrees = dict(G.out_degree())
    avg_in_degree = sum(in_degrees.values()) / num_nodes
    avg_out_degree = sum(out_degrees.values()) / num_nodes

    types = {}
    for n, d in G.nodes(data=True):
        t = d.get('type', 'Unknown')
        types[t] = types.get(t, 0) + 1

    predicates = {}
    for u, v, d in G.edges(data=True):
        p = d.get('predicate', 'Unknown')
        predicates[p] = predicates.get(p, 0) + 1

    print(f"--- Graph Statistics ---")
    print(f"Nodes: {num_nodes}")
    print(f"Edges: {num_edges}")
    print(f"Density: {density:.6f}")
    print(f"Strongly Connected Components: {strongly_connected}")
    print(f"Weakly Connected Components: {weakly_connected}")
    print(f"Avg Clustering (undirected): {avg_clustering:.4f}")
    print(f"Avg In-Degree: {avg_in_degree:.4f}")
    print(f"Avg Out-Degree: {avg_out_degree:.4f}")
    print(f"Types Distribution: {types}")
    print(f"Predicates Distribution: {predicates}")

if __name__ == "__main__":
    path = sys.argv[1]
    analyze_graph(path)
