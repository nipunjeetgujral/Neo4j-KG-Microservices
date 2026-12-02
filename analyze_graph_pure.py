import json
import os
import sys
from collections import deque, defaultdict

def analyze_graph(json_path):
    if not os.path.exists(json_path):
        print(f"Error: {json_path} not found.")
        return

    with open(json_path, 'r') as f:
        data = json.load(f)

    nodes = {}
    for node in data['nodes']:
        node_id = node['id']
        properties = {k: v for k, v in node.items() if k != 'id'}
        nodes[node_id] = properties

    adj = defaultdict(list)
    rev_adj = defaultdict(list)
    edges_list = []
    for edge in data['edges']:
        u, v = edge['source'], edge['target']
        adj[u].append(v)
        rev_adj[v].append(u)
        edges_list.append((u, v, edge.get('predicate', 'Unknown')))

    num_nodes = len(nodes)
    num_edges = len(edges_list)
    
    if num_nodes == 0:
        print("Graph is empty.")
        return

    # Density
    density = num_edges / (num_nodes * (num_nodes - 1)) if num_nodes > 1 else 0

    # Connected Components (Undirected)
    undirected_adj = defaultdict(list)
    for u, v, _ in edges_list:
        undirected_adj[u].append(v)
        undirected_adj[v].append(u)

    def get_components(graph_adj):
        visited = set()
        components = 0
        for node in nodes:
            if node not in visited:
                components += 1
                stack = [node]
                visited.add(node)
                while stack:
                    curr = stack.pop()
                    for neighbor in graph_adj[curr]:
                        if neighbor not in visited:
                            visited.add(neighbor)
                            stack.append(neighbor)
        return components

    weakly_connected_components = get_components(undirected_adj)

    # Strongly Connected Components (Tarjan's)
    def get_scc(graph_adj):
        index_counter = [0]
        stack = []
        lowlink = {}
        index = {}
        on_stack = set()
        scc_count = [0]

        def strongconnect(v):
            index[v] = index_counter[0]
            lowlink[v] = index_counter[0]
            index_counter[0] += 1
            stack.append(v)
            on_stack.add(v)

            for w in graph_adj[v]:
                if w not in index:
                    strongconnect(w)
                    lowlink[v] = min(lowlink[v], lowlink[w])
                elif w in on_stack:
                    lowlink[v] = min(lowlink[v], index[w])

            if lowlink[v] == index[v]:
                scc_count[0] += 1
                while True:
                    w = stack.pop()
                    on_stack.remove(w)
                    if w == v:
                        break

        for node in nodes:
            if node not in index:
                strongconnect(node)
        return scc_count[0]

    strongly_connected_components = get_scc(adj)

    # Degree analysis
    in_degrees = defaultdict(int)
    out_degrees = defaultdict(int)
    for u, v, _ in edges_list:
        out_degrees[u] += 1
        in_degrees[v] += 1

    avg_in_degree = sum(in_degrees.values()) / num_nodes
    avg_out_degree = sum(out_degrees.values()) / num_nodes

    # Type distribution
    types = {}
    for n, props in nodes.items():
        t = props.get('type', 'Unknown')
        types[t] = types.get(t, 0) + 1

    # Predicate distribution
    predicates = {}
    for _, _, p in edges_list:
        predicates[p] = predicates.get(p, 0) + 1

    print(f"--- Graph Statistics ---")
    print(f"Nodes: {num_nodes}")
    print(f"Edges: {num_edges}")
    print(f"Density: {density:.6f}")
    print(f"Strongly Connected Components: {strongly_connected_components}")
    print(f"Weakly Connected Components: {weakly_connected_components}")
    print(f"Avg In-Degree: {avg_in_degree:.4f}")
    print(f"Avg Out-Degree: {avg_out_degree:.4f}")
    print(f"Types Distribution: {types}")
    print(f"Predicates Distribution: {predicates}")

if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("Usage: python analyze_graph.py <json_path>")
    else:
        analyze_graph(sys.argv[1])
