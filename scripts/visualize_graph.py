#!/usr/bin/env python3
# *******************************************************************************
# Copyright (c) 2026 Contributors to the Eclipse Foundation
#
# See the NOTICE file(s) distributed with this work for additional
# information regarding copyright ownership.
#
# This program and the accompanying materials are made available under the
# terms of the Apache License Version 2.0 which is available at
# https://www.apache.org/licenses/LICENSE-2.0
#
# SPDX-License-Identifier: Apache-2.0
# *******************************************************************************

"""Render an interactive HTML graph visualization with flaw detection.

Reads a graph JSON file (either the graphify code graph format with
``nodes``/``links``, or the process graph format with ``nodes``/``edges``),
detects graph flaws (isolated nodes, hub nodes, self-loops, duplicate edges,
circular dependencies via strongly connected components, densest clusters),
and writes a self-contained interactive report using vis-network.

Usage:
    python scripts/visualize_graph.py graphify-out/graph.json
    python scripts/visualize_graph.py --graph graphify-out/graph.json --out report.html
"""

import argparse
import json
import sys
from collections import Counter
from html import escape
from pathlib import Path

VIS_CDN = "https://unpkg.com/vis-network@9.1.6/standalone/umd/vis-network.min.js"
COLORS = [
    "#4e79a7",
    "#f28e2b",
    "#e15759",
    "#76b7b2",
    "#59a14f",
    "#edc948",
    "#b07aa1",
    "#ff9da7",
    "#9c755f",
    "#bab0ac",
    "#8c564b",
    "#e15759",
    "#79706e",
    "#f28e2b",
    "#4e79a7",
]


def load_graph(path: Path) -> tuple[list[dict], list[dict]]:
    """Normalize nodes and edges from graphify or process graph format."""
    data = json.loads(path.read_text(encoding="utf-8"))
    nodes = [
        {
            "id": str(n["id"]),
            "label": str(n.get("label") or n.get("title") or n["id"]),
            "community": str(
                n.get("community_name") or n.get("community") or n.get("type") or ""
            ),
            "file": str(n.get("source_file") or ""),
        }
        for n in data.get("nodes", [])
    ]
    raw = data.get("links") or data.get("edges", [])
    edges = [
        {
            "source": str(e["source"]),
            "target": str(e["target"]),
            "relation": str(e.get("relation", "")),
        }
        for e in raw
    ]
    return nodes, edges


def analyze(nodes: list[dict], edges: list[dict]) -> dict:
    """Compute graph metrics and detect flaws."""
    ids = {n["id"] for n in nodes}
    deg = Counter()
    pairs = Counter()
    self_loops = []

    for e in edges:
        s, t = e["source"], e["target"]
        if s == t and s in ids:
            self_loops.append(s)
            continue
        if s in ids and t in ids:
            deg[s] += 1
            deg[t] += 1
            pairs[tuple(sorted((s, t)))] += 1

    duplicates = [{"nodes": list(k), "count": v} for k, v in pairs.items() if v > 1]

    isolated = [n for n in nodes if deg[n["id"]] == 0]

    # Connected components via union-find
    parent = {n["id"]: n["id"] for n in nodes}

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for e in edges:
        s, t = e["source"], e["target"]
        if s in ids and t in ids:
            rs, rt = find(s), find(t)
            if rs != rt:
                parent[rs] = rt

    sizes = Counter(find(n["id"]) for n in nodes)
    components = list(sizes.values())

    # Tarjan's strongly connected components for cycle detection
    adj = {n["id"]: [] for n in nodes}
    for e in edges:
        s, t = e["source"], e["target"]
        if s in ids and t in ids and s != t:
            adj[s].append(t)

    index_counter = [0]
    indices: dict[str, int] = {}
    lowlinks: dict[str, int] = {}
    on_stack: list[str] = []
    in_stack: set[str] = set()
    sccs = []

    def collect_scc(root: str) -> list[str]:
        comp = []
        while on_stack:
            w = on_stack.pop()
            in_stack.discard(w)
            comp.append(w)
            if w == root:
                break
        return comp

    def visit(root: str) -> None:
        stack: list[tuple[str, object]] = [(root, iter(adj[root]))]
        indices[root] = lowlinks[root] = index_counter[0]
        index_counter[0] += 1
        on_stack.append(root)
        in_stack.add(root)
        while stack:
            node, it = stack[-1]
            advanced = False
            for v in it:
                if v not in indices:
                    indices[v] = lowlinks[v] = index_counter[0]
                    index_counter[0] += 1
                    on_stack.append(v)
                    in_stack.add(v)
                    stack.append((v, iter(adj[v])))
                    advanced = True
                    break
                if v in in_stack:
                    lowlinks[node] = min(lowlinks[node], indices[v])
            if advanced:
                continue
            stack.pop()
            if stack:
                parent_node = stack[-1][0]
                lowlinks[parent_node] = min(lowlinks[parent_node], lowlinks[node])
            if lowlinks[node] == indices[node]:
                sccs.append(collect_scc(node))

    for n in nodes:
        if n["id"] not in indices:
            visit(n["id"])

    cycles = [c for c in sccs if len(c) > 1]

    # Community / cluster density
    communities = Counter(n["community"] for n in nodes if n["community"])
    densest = [
        {"name": name, "count": count} for name, count in communities.most_common(5)
    ]

    top_hubs = [
        {
            "id": nid,
            "label": next(n["label"] for n in nodes if n["id"] == nid),
            "degree": degree,
        }
        for nid, degree in deg.most_common(10)
    ]

    return {
        "node_count": len(nodes),
        "edge_count": len(edges),
        "component_count": len(components),
        "largest_component": max(components) if components else 0,
        "self_loop_count": len(self_loops),
        "duplicate_edge_count": sum(v - 1 for v in pairs.values() if v > 1),
        "duplicate_examples": duplicates[:5],
        "isolated_count": len(isolated),
        "cycle_count": len(cycles),
        "largest_cycle": max((len(c) for c in cycles), default=0),
        "cycle_examples": [
            {
                "nodes": [nodes[i]["label"] for i in range(min(6, len(c)))],
                "size": len(c),
            }
            for c in sorted(cycles, key=len, reverse=True)[:5]
        ],
        "top_hubs": top_hubs,
        "densest_communities": densest,
    }


def render_html(title: str, stats: dict, nodes: list[dict], edges: list[dict]) -> str:
    """Build a self-contained interactive HTML report."""

    # Build vis-network data
    deg_map = {h["id"]: h["degree"] for h in stats["top_hubs"]}
    community_colors = {
        c["name"]: COLORS[i % len(COLORS)]
        for i, c in enumerate(stats["densest_communities"])
    }
    # Assign colors to all communities
    all_communities = {n["community"] for n in nodes}
    for c in sorted(all_communities):
        if c not in community_colors:
            community_colors[c] = COLORS[len(community_colors) % len(COLORS)]

    vis_nodes = []
    for n in nodes:
        vis_nodes.append(
            {
                "id": n["id"],
                "label": n["label"],
                "value": deg_map.get(n["id"], 1),
                "color": community_colors.get(n["community"], "#4e79a7"),
                "title": title,
            }
        )

    vis_edges = [
        {
            "from": e["source"],
            "to": e["target"],
            "label": e["relation"] if e["relation"] != "contains" else "",
        }
        for e in edges
    ]

    hub_rows = "".join(
        f'<div class="flaw hub"><b>{escape(h["label"])}</b> '
        f"— degree {h['degree']}</div>"
        for h in stats["top_hubs"]
    )

    cycle_rows = "".join(
        f'<div class="flaw"><b>Cycle ({c["size"]} nodes)</b>: '
        f"{' → '.join(escape(x) for x in c['nodes'])}</div>"
        for c in stats["cycle_examples"]
    )

    iso_rows = ""
    for n in nodes:
        if stats["isolated_count"] and deg_map.get(n["id"], 0) == 0:
            iso_rows += (
                f'<div class="flaw ok"><b>{escape(n["label"])}</b> '
                f"— isolated (no edges)</div>\n"
            )
            if len(iso_rows) > 2000:
                break

    community_rows = "".join(
        f'<div class="flaw ok"><b>{escape(c["name"])}</b> — {c["count"]} nodes</div>'
        for c in stats["densest_communities"]
    )

    html = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<title>{escape(title)}</title>
<script src="{VIS_CDN}"></script>
<style>
  :root {{ --bg: #0f0f1a; --panel: #1a1a2e; --border: #2a2a4e;
           --text: #e0e0e0; --text2: #aaa; --accent: #4e79a7; }}
  * {{ box-sizing: border-box; margin: 0; padding: 0; }}
  body {{ background: var(--bg); color: var(--text);
          font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
          display: flex; height: 100vh; overflow: hidden; }}
  #graph {{ flex: 1; }}
  #sidebar {{ width: 360px; background: var(--panel);
              border-left: 1px solid var(--border); overflow-y: auto;
              padding: 16px; flex-shrink: 0; }}
  h1 {{ font-size: 15px; margin-bottom: 4px; }}
  h2 {{ font-size: 11px; text-transform: uppercase; letter-spacing: 0.06em;
        color: var(--text2); margin: 16px 0 6px; }}
  #summary {{ font-size: 13px; color: var(--text2); margin-bottom: 8px; }}
  .stat {{ display: flex; justify-content: space-between; font-size: 12px;
           padding: 2px 0; }}
  .flaw {{ padding: 5px 8px; margin: 3px 0; border-radius: 4px;
           font-size: 12px; cursor: pointer; }}
  .flaw.hub {{ background: #2a1f0f; border-left: 3px solid #f28e2b; }}
  .flaw.ok {{ background: #1a2a1f; border-left: 3px solid #59a14f; }}
  .flaw:hover {{ filter: brightness(1.3); }}
  #search {{ width: 100%; background: var(--bg); color: var(--text);
             border: 1px solid #3a3a5e; padding: 7px 10px;
             border-radius: 6px; font-size: 13px; outline: none;
             margin-bottom: 6px; }}
  #search:focus {{ border-color: var(--accent); }}
  #results {{ max-height: 160px; overflow-y: auto; margin-bottom: 6px; }}
  .hit {{ padding: 3px 6px; cursor: pointer; font-size: 12px;
          white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
          border-radius: 4px; }}
  .hit:hover {{ background: var(--border); }}
  #info {{ font-size: 12px; color: #bbb; background: #22223a;
           border-radius: 6px; padding: 8px; margin-top: 8px;
           min-height: 50px; white-space: pre-wrap; display: none; }}
</style>
</head>
<body>
<div id="graph"></div>
<div id="sidebar">
  <h1>{escape(title)}</h1>
  <div id="summary">
    <div class="stat"><span>Nodes</span><span>{stats["node_count"]}</span></div>
    <div class="stat"><span>Edges</span><span>{stats["edge_count"]}</span></div>
    <div class="stat">
      <span>Components</span>
      <span>{stats["component_count"]}</span>
    </div>
    <div class="stat">
      <span>Isolated nodes</span>
      <span>{stats["isolated_count"]}</span>
    </div>
    <div class="stat"><span>Cycles</span><span>{stats["cycle_count"]}</span></div>
    <div class="stat">
      <span>Duplicate edges</span>
      <span>{stats["duplicate_edge_count"]}</span>
    </div>
  </div>
  <input id="search" placeholder="Search nodes..." />
  <div id="results"></div>
  <h2>Top hub nodes</h2>
  {hub_rows}
  <h2>Circular dependencies</h2>
  {
        cycle_rows
        if cycle_rows
        else '<div class="flaw ok">No circular dependencies found</div>'
    }
  <h2>Isolated nodes</h2>
  <div id="iso-list">
    {iso_rows if iso_rows else '<div class="flaw ok">None found</div>'}
  </div>
  <h2>Largest clusters</h2>
  {community_rows}
  <div id="info"></div>
</div>
<script>
const container = document.getElementById("graph");
const network = new vis.Network(container, {{
  nodes: new vis.DataSet({json.dumps(vis_nodes)}),
  edges: new vis.DataSet({json.dumps(vis_edges)})
}}, {{
  nodes: {{ shape: "dot", borderWidth: 0 }},
  edges: {{ color: {{ color: "#555", opacity: 0.4 }},
            smooth: {{ enabled: true, type: "continuous" }} }},
  physics: {{ stabilization: {{ iterations: 200 }},
             barnesHut: {{ gravitationalConstant: -3000,
                           springConstant: 0.005 }} }}
}});

network.on("click", function(params) {{
  if (params.nodes.length > 0) {{
    const id = params.nodes[0];
    const node = network.body.data.nodes.get(id);
    const info = document.getElementById("info");
    info.style.display = "block";
    info.textContent = node.title || id;
    network.selectNodes([id]);
  }}
}});

const searchInput = document.getElementById("search");
const resultsDiv = document.getElementById("results");
searchInput.addEventListener("input", function() {{
  const q = this.value.toLowerCase().trim();
  resultsDiv.innerHTML = "";
  if (q.length < 2) {{ return; }}
  const hits = {json.dumps([{"id": n["id"], "label": n["label"]} for n in nodes])}
    .filter(n => n.label.toLowerCase().includes(q))
    .slice(0, 20);
  hits.forEach(h => {{
    const div = document.createElement("div");
    div.className = "hit";
    div.textContent = h.label;
    div.addEventListener("click", () => {{
      network.selectNodes([h.id]);
      network.focus(h.id, {{ scale: 1.2, animation: true }});
    }});
    resultsDiv.appendChild(div);
  }});
}});

document.querySelectorAll(".flaw").forEach(el => {{
  el.addEventListener("click", () => {{
    const text = el.textContent;
    const allNodes = network.body.data.nodes.getIds();
    const match = allNodes.find(id =>
      network.body.data.nodes.get(id).label === text.split("—")[0].trim()
    );
    if (match) {{
      network.selectNodes([match]);
      network.focus(match, {{ scale: 1.2, animation: true }});
    }}
  }});
}});
</script>
</body>
</html>"""
    return html


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--graph", type=Path, required=True, help="Path to graph JSON file"
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=None,
        help="Output HTML path (default: <graph dir>/graph-viz.html)",
    )
    args = parser.parse_args()

    nodes, edges = load_graph(args.graph)
    stats = analyze(nodes, edges)
    title = f"Graph Visualization — {args.graph.stem}"
    html = render_html(title, stats, nodes, edges)

    out_path = args.out or (args.graph.parent / "graph-viz.html")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(html, encoding="utf-8")

    print(f"Nodes: {stats['node_count']}, Edges: {stats['edge_count']}")
    print(
        f"Components: {stats['component_count']}, "
        f"Isolated: {stats['isolated_count']}, "
        f"Cycles: {stats['cycle_count']}"
    )
    print(f"Wrote: {out_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
