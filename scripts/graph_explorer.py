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

"""Local interactive graph explorer layered on top of graphify graph data.

Serves a small web UI over ``docs/graph_index.json`` so you can pick a graph
artifact (by repository or kind), drill into a single repository's subgraph,
filter by community, search, and run BFS queries directly in the browser.

Usage:
    python scripts/graph_explorer.py            # serve on http://localhost:8765
    python scripts/graph_explorer.py --port 9000
"""

import argparse
import json
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

REPO_ROOT = Path(__file__).resolve().parents[1]
GRAPH_SRC = REPO_ROOT / "packages" / "graphify-codegraph" / "src"
INDEX_FILE = REPO_ROOT / "docs" / "graph_index.json"


REPO_GRAPHS = REPO_ROOT / ".score-local" / "repo-graphs"


def repo_graph_entries() -> dict:
    """Index entries for graphs fetched by fetch_repo_graphs.py, one folder each."""
    entries = {}
    if not REPO_GRAPHS.is_dir():
        return entries
    for folder in sorted(p for p in REPO_GRAPHS.iterdir() if p.is_dir()):
        name = folder.name
        if (folder / "graph.json").is_file():
            entries[f"repo-{name}"] = {
                "kind": "code",
                "repository": f"eclipse-score/{name}",
                "path": str(folder / "graph.json"),
                "description": f"{name} code graph",
                "group": "repo",
            }
        if (folder / "interfaces.json").is_file():
            entries[f"interfaces-{name}"] = {
                "kind": "code",
                "repository": f"eclipse-score/{name}",
                "path": str(folder / "interfaces.json"),
                "description": f"{name} module interfaces",
                "group": "interfaces",
            }
    return entries


def load_index() -> dict:
    """Load the graph index via graph_index's own loader, plus fetched repo graphs."""
    if str(GRAPH_SRC) not in sys.path:
        sys.path.insert(0, str(GRAPH_SRC))
    import graph_index

    index = graph_index.load_index(INDEX_FILE)
    index["artifacts"].update(repo_graph_entries())
    return index


def has_graph_data(entry: dict) -> bool:
    """Only list artifacts whose graph file exists on this machine."""
    path = str(entry.get("path") or "").strip()
    if not path:
        return False
    file = Path(path) if Path(path).is_absolute() else REPO_ROOT / path
    return file.is_file()


def artifact_category(entry: dict) -> str:
    """Group artifacts for the sidebar: process, codegraph, module overview, repo."""
    if entry.get("kind") == "process":
        return "Process graph"
    if entry.get("group") == "interfaces":
        return "Module interfaces (eclipse-score)"
    if entry.get("group") == "repo":
        return "Repo code graphs (eclipse-score)"
    if entry.get("repository") == "mcp-servers":
        return "Codegraph (mcp-servers)"
    if entry.get("view") == "modules":
        return "Module overviews (eclipse-score)"
    return "Repo code graphs (eclipse-score)"


SPLIT_THRESHOLD = 2500
COMMUNITY_LIMIT = 150
VIEW_CACHE: dict[tuple[str, str], dict] = {}


def build_views(
    nodes: list[dict], edges: list[dict], threshold: int = SPLIT_THRESHOLD
) -> dict[str, dict]:
    """Split a graph into folder views. Small graphs get one instances view (key '').

    Large graphs get an overview per folder: its sub-folders as nodes with
    ``depends`` edges between them. Folders still above ``threshold`` are split
    again; the others become instance views. Nodes without a source file only
    appear in the unsplit view.
    """
    if len(nodes) <= threshold:
        return {"": {"mode": "instances", "path": "", "nodes": nodes, "edges": edges}}
    views: dict[str, dict] = {}

    def build(path: str, members: list[dict]) -> None:
        depth = len(path.split("/")) if path else 0
        deeper = [n for n in members if len(n["source_file"].split("/")) > depth + 1]
        if len(members) <= threshold or not deeper:
            ids = {n["id"] for n in members}
            views[path] = {
                "mode": "instances",
                "path": path,
                "nodes": members,
                "edges": [
                    e for e in edges if e["source"] in ids and e["target"] in ids
                ],
            }
            return
        groups: dict[str, list[dict]] = {}
        for n in members:
            parts = n["source_file"].split("/")
            if len(parts) > depth + 1:
                child = "/".join(parts[: depth + 1])
            else:
                child = f"{path}/(files)" if path else "(files)"
            groups.setdefault(child, []).append(n)
        node_child = {n["id"]: child for child, group in groups.items() for n in group}
        overview_nodes = []
        for child in sorted(groups):
            build(child, groups[child])
            overview_nodes.append(
                {
                    "id": child,
                    "label": f"{child} ({len(groups[child])})",
                    "type": "module",
                    "source_file": "",
                    "community": child,
                    "expandable": True,
                    "count": len(groups[child]),
                }
            )
        pairs: dict[tuple[str, str], int] = {}
        for e in edges:
            a, b = node_child.get(e["source"]), node_child.get(e["target"])
            if a and b and a != b:
                pairs[(a, b)] = pairs.get((a, b), 0) + 1
        views[path] = {
            "mode": "overview",
            "path": path,
            "nodes": overview_nodes,
            "edges": [
                {"source": a, "target": b, "relation": f"depends x{c}"}
                for (a, b), c in sorted(pairs.items())
            ],
        }

    build("", [n for n in nodes if n.get("source_file")])
    return views


def label_for(key: str) -> str:
    return "other communities" if key == "_other" else key


def build_community_views(nodes: list[dict], edges: list[dict]) -> dict[str, dict]:
    """Overview of graphify's communities (the ``community`` field), one view each."""
    groups: dict[str, list[dict]] = {}
    for n in nodes:
        groups.setdefault(str(n.get("community") or "none"), []).append(n)
    if len(groups) > COMMUNITY_LIMIT:
        ranked = sorted(groups, key=lambda k: -len(groups[k]))
        rest = [n for key in ranked[COMMUNITY_LIMIT - 1 :] for n in groups.pop(key)]
        groups["_other"] = rest
    node_group = {str(n["id"]): key for key, members in groups.items() for n in members}
    views: dict[str, dict] = {}
    overview_nodes = []
    for key in sorted(groups, key=lambda k: -len(groups[k])):
        members = groups[key]
        ids = {str(n["id"]) for n in members}
        views[key] = {
            "mode": "instances",
            "path": key,
            "nodes": members,
            "edges": [
                e for e in edges if str(e["source"]) in ids and str(e["target"]) in ids
            ],
        }
        overview_nodes.append(
            {
                "id": key,
                "label": f"{label_for(key)} ({len(members)})",
                "type": "community",
                "source_file": "",
                "community": key,
                "expandable": True,
                "count": len(members),
            }
        )
    pairs: dict[tuple[str, str], int] = {}
    for e in edges:
        a, b = node_group.get(str(e["source"])), node_group.get(str(e["target"]))
        if a and b and a != b:
            pairs[(a, b)] = pairs.get((a, b), 0) + 1
    views[""] = {
        "mode": "overview",
        "path": "",
        "nodes": overview_nodes,
        "edges": [
            {"source": a, "target": b, "relation": f"depends x{c}"}
            for (a, b), c in sorted(pairs.items())
        ],
    }
    return views


def artifact_views(artifact_id: str, group: str = "folder") -> dict | None:
    cache_key = (artifact_id, group)
    if cache_key not in VIEW_CACHE:
        index = load_index()
        nodes, edges = read_subgraph(index, artifact_id)
        if nodes is None:
            return None
        builder = build_community_views if group == "community" else build_views
        VIEW_CACHE[cache_key] = builder(nodes, edges)
    return VIEW_CACHE[cache_key]


def view_key(path: str) -> str:
    """File name of a view in the static site."""
    return "_root" if path == "" else path.replace("/", "__")


def load_observations() -> list[dict]:
    """Read local learning observations written by context-discipline."""
    path = REPO_ROOT / ".score-local" / "observations.jsonl"
    if not path.is_file():
        return []
    records = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            try:
                records.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    return records


def read_subgraph(index: dict, artifact_id: str):
    """Return (nodes, edges) for one artifact, applying its filters/view."""
    if str(GRAPH_SRC) not in sys.path:
        sys.path.insert(0, str(GRAPH_SRC))
    import graph_index

    entry = index["artifacts"].get(artifact_id)
    if entry is None or not str(entry.get("path") or "").strip():
        return None, None
    nodes, edges = graph_index.read_graph(REPO_ROOT, entry)
    return nodes, edges


class ExplorerHandler(BaseHTTPRequestHandler):
    server_version = "GraphExplorer/1.0"

    def log_message(self, fmt, *args):  # keep stdout quiet
        pass

    def _send(self, code: int, body: bytes, ctype: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _json(self, obj, code: int = 200) -> None:
        self._send(code, json.dumps(obj).encode("utf-8"), "application/json")

    def _html(self, html: str, code: int = 200) -> None:
        self._send(code, html.encode("utf-8"), "text/html; charset=utf-8")

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        if path in ("/", "/index.html"):
            self._html(EXPLORER_HTML)
        elif path == "/favicon.ico":
            self._send(204, b"", "image/x-icon")
        elif path == "/vendor/vis-network.min.js":
            vendor = Path(__file__).resolve().parent / "vendor" / "vis-network.min.js"
            self._send(200, vendor.read_bytes(), "application/javascript")
        elif path == "/api/artifacts":
            index = load_index()
            arts = [
                {
                    "id": aid,
                    "kind": entry.get("kind"),
                    "repository": entry.get("repository"),
                    "description": entry.get("description"),
                    "category": artifact_category(entry),
                }
                for aid, entry in index["artifacts"].items()
                if has_graph_data(entry)
            ]
            self._json(arts)
        elif path == "/api/learning":
            records = load_observations()
            self._json({"records": records[-500:], "total": len(records)})
        elif path == "/api/view":
            qs = parse_qs(parsed.query)
            artifact_id = qs.get("artifact", [""])[0]
            group = qs.get("group", ["folder"])[0]
            views = artifact_views(artifact_id, group)
            if views is None:
                self._json({"error": f"unknown artifact {artifact_id!r}"}, 404)
                return
            view = views.get(qs.get("path", [""])[0])
            if view is None:
                self._json({"error": "unknown view"}, 404)
                return
            self._json(view)
        elif path == "/api/subgraph":
            qs = parse_qs(parsed.query)
            artifact_id = qs.get("artifact", [""])[0]
            index = load_index()
            nodes, edges = read_subgraph(index, artifact_id)
            if nodes is None:
                self._json({"error": f"unknown artifact {artifact_id!r}"}, 404)
                return
            self._json({"nodes": nodes, "edges": edges})
        else:
            self._json({"error": "not found"}, 404)

    def do_POST(self) -> None:
        if self.path == "/api/query":
            length = int(self.headers.get("Content-Length", 0))
            body = self.rfile.read(length).decode("utf-8")
            data = json.loads(body)
            result = self._bfs(data)
            self._json(result)
        else:
            self._json({"error": "not found"}, 404)

    def _bfs(self, data: dict) -> dict:
        """BFS traversal over the selected artifact's subgraph.

        Mirrors graphify's query semantics: seed on keyword-matched nodes,
        then walk outward to a bounded depth, returning reachable nodes and
        the edges traversed.
        """
        term = str(data.get("term", "")).strip().lower()
        artifact_id = str(data.get("artifact", ""))
        depth = int(data.get("depth", 2))
        depth = max(1, min(depth, 4))

        index = load_index()
        nodes, edges = read_subgraph(index, artifact_id)
        if nodes is None:
            return {"error": "unknown artifact", "nodes": [], "edges": []}

        label_by_id = {n["id"]: n.get("label", n["id"]) for n in nodes}

        # Seed on nodes whose label matches the query term.
        seeds = [
            n["id"] for n in nodes if term and term in str(n.get("label", "")).lower()
        ]
        if not seeds:
            return {"seeds": [], "visited": [], "edges": []}

        adjacency: dict[str, list[str]] = {n["id"]: [] for n in nodes}
        for e in edges:
            s, t = str(e["source"]), str(e["target"])
            if s in adjacency and t in adjacency:
                adjacency[s].append(t)
                adjacency[t].append(s)

        visited = set(seeds)
        frontier = list(seeds)
        traversed = []
        for _ in range(depth):
            nxt = []
            for node_id in frontier:
                for neighbor in adjacency.get(node_id, []):
                    if neighbor not in visited:
                        visited.add(neighbor)
                        nxt.append(neighbor)
                        traversed.append(
                            {
                                "from": node_id,
                                "to": neighbor,
                                "label": label_by_id.get(node_id, node_id),
                            }
                        )
            frontier = nxt

        return {
            "seeds": [{"id": i, "label": label_by_id.get(i, i)} for i in seeds],
            "visited": [
                {"id": i, "label": label_by_id.get(i, i)}
                for i in visited
                if i not in set(seeds)
            ],
            "edges": traversed,
            "count": len(visited),
        }


EXPLORER_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<title>Graph Explorer</title>
<script src="vendor/vis-network.min.js"></script>
<style>
  :root { --bg:#0f0f1a; --panel:#1a1a2e; --border:#2a2a4e;
          --text:#e0e0e0; --text2:#aaa; --accent:#4e79a7; }
  * { box-sizing:border-box; margin:0; padding:0; }
  body { background:var(--bg); color:var(--text);
         font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif;
         display:flex; height:100vh; overflow:hidden; }
  #sidebar { width:300px; background:var(--panel);
             border-right:1px solid var(--border); overflow-y:auto;
             padding:14px; flex-shrink:0; }
  #main { flex:1; display:flex; flex-direction:column; position:relative; }
  #loading { position:absolute; inset:0; display:none; align-items:center;
    justify-content:center; gap:10px; background:rgba(15,15,26,0.7);
    color:var(--text); font-size:13px; z-index:10; }
  .spinner { width:22px; height:22px; border:3px solid #3a3a5e;
    border-top-color:#4e79a7; border-radius:50%;
    animation:spin 0.8s linear infinite; }
  @keyframes spin { to { transform:rotate(360deg); } }
  h1 { font-size:16px; margin-bottom:4px; }
  h2 { font-size:12px; text-transform:uppercase; letter-spacing:0.06em;
       color:var(--text); margin:18px 0 8px; font-weight:600; }
  .analysis label { display:flex; gap:6px; align-items:center; margin:6px 0;
    font-size:12px; color:var(--text2); }
  .analysis button.toggle { display:block; width:100%; text-align:left;
    margin:6px 0; font-size:12px; background:var(--panel); color:var(--text);
    border:1px solid #3a3a5e; border-radius:6px; padding:6px 9px; cursor:pointer; }
  .analysis button.toggle.active { background:#4e79a7; border-color:#4e79a7; }
  #legend { position:absolute; right:14px; bottom:76px; z-index:5;
    background:rgba(26,26,46,0.92); border:1px solid var(--border);
    border-radius:6px; padding:10px 12px; font-size:11px; color:var(--text2);
    max-width:260px; line-height:1.6; }
  #legend b { color:var(--text); display:block; margin-bottom:4px; }
  #legend .swatch { display:inline-block; width:10px; height:10px;
    border-radius:50%; margin-right:6px; vertical-align:middle; }
  .artifact { padding:7px 9px; margin:4px 0; border-radius:5px;
              cursor:pointer; font-size:12px; background:#22223a;
              border-left:3px solid var(--accent); }
  .artifact:hover { filter:brightness(1.3); }
  .artifact.active { background:#2a3a5a; border-left-color:#7fb3ff; }
  .artifact .kind { color:var(--text2); font-size:11px; }
  #filter-bar { padding:10px 14px; border-bottom:1px solid var(--border);
                display:flex; gap:10px; align-items:center;
                background:var(--panel); flex-wrap:wrap; }
  #filter-bar label { font-size:12px; color:var(--text2); }
  #filter-bar button.toggle {
    font-size:12px; background:var(--panel); color:var(--text);
    border:1px solid #3a3a5e; border-radius:6px; padding:5px 9px; cursor:pointer; }
  #filter-bar button.toggle.active { background:#4e79a7; border-color:#4e79a7; }
  select, input[type=text] { background:var(--bg); color:var(--text);
    border:1px solid #3a3a5e; padding:6px 9px; border-radius:6px;
    font-size:13px; outline:none; }
  select:focus, input[type=text]:focus { border-color:var(--accent); }
  /* min-height:0 breaks the ResizeObserver feedback loop: without it,
     #graph's content-derived minimum height grows with the canvas,
     which grows #graph, retriggering vis-network's resize observer. */
  #graph { flex:1; min-height:0; overflow:hidden; }
  #query-wrap { padding:10px 14px; border-top:1px solid var(--border);
                background:var(--panel); display:flex; gap:8px; }
  #query { flex:1; }
  button { background:var(--accent); color:#fff; border:0;
           padding:7px 14px; border-radius:6px; cursor:pointer;
           font-size:13px; }
  button:hover { filter:brightness(1.15); }
  #query-results { max-height:150px; overflow-y:auto; padding:0 14px 10px;
                   font-size:12px; color:var(--text2); display:none; }
  .hit { padding:2px 6px; cursor:pointer; border-radius:4px; }
  .hit:hover { background:var(--border); }
  #info { position:absolute; bottom:70px; left:314px; max-width:320px;
          background:#22223a; border-radius:6px; padding:9px;
          font-size:12px; display:none; z-index:10; }
</style>
</head>
<body>
<div id="sidebar">
  <h1>Graph Explorer</h1>
  <div style="font-size:12px;color:var(--text2);margin-bottom:8px;">
    Pick a graph artifact to explore
  </div>
  <div id="artifact-list"></div>
  <div class="analysis">
    <h2>Analyse</h2>
    <button id="unconnected-btn" class="toggle">Nur unverbundene Knoten</button>
    <button id="problems-btn" class="toggle">Probleme hervorheben</button>
    <label><input type="checkbox" id="learning-toggle" /> Lokales Lernen</label>
    <span id="learning-status" style="font-size:12px;color:var(--text2);"></span>
  </div>
</div>
<div id="main">
  <div id="filter-bar">
    <label>Filter by community</label>
    <select id="community-filter"><option value="">All</option></select>
    <label>Group by</label>
    <select id="group-select">
      <option value="folder">Folder</option>
      <option value="community">Community</option>
    </select>
    <label>Type</label>
    <select id="type-filter"><option value="">All</option></select>
    <label>Search</label>
    <input type="text" id="node-search" placeholder="node label..." />
    <button id="back-btn" class="toggle" style="display:none">Back</button>
    <span id="status" style="font-size:12px;color:var(--text2);"></span>
  </div>
  <div id="loading"><div class="spinner"></div><span id="loading-text"></span></div>
  <div id="graph"></div>
  <div id="legend">
    <b>Legende</b>
    <span class="swatch" style="background:#ffd166"></span>Suchtreffer (Start)<br>
    <span class="swatch" style="background:#06d6a0"></span>Route aus der Suche<br>
    <span class="swatch" style="background:#ff6b6b"></span>unverbunden<br>
    <span class="swatch" style="background:#c77dff"></span>Selbstbezug<br>
    <span class="swatch" style="background:#f28e2b"></span>Zyklus<br>
    <span class="swatch" style="background:#59a14f"></span>Lernen: gefunden<br>
    <span class="swatch" style="background:#e15759"></span>Lernen: fehlt<br>
    Farben sonst: Community bzw. Ordner.<br>
    Klick auf Ordner oder Community öffnet sie. Größe = Anzahl Verbindungen.
  </div>
  <div id="query-wrap">
    <input type="text" id="query"
      placeholder="Query the graph (e.g. OverlayStore)..." />
    <button id="query-btn">Query</button>
  </div>
  <div id="query-results"></div>
  <div id="info"></div>
</div>
<script>
let network = null;
let currentNodes = [];
let currentEdges = [];
let currentArtifact = null;
let routeState = null;
let learningState = null;
const STATIC_MODE = false;
let viewStack = [];
let groupMode = "folder";
const artifactKinds = {};
const backBtn = document.getElementById("back-btn");
const groupSelect = document.getElementById("group-select");
groupSelect.addEventListener("change", () => {
  groupMode = groupSelect.value;
  if (currentArtifact) {
    viewStack = [];
    loadView("", true);
  }
});
let isolatedIds = new Set();
let selfLoopIds = new Set();
let cycleIds = new Set();
let cycleCount = 0;
let duplicateCount = 0;
let onlyUnconnected = false;
let highlightProblems = false;

const sidebar = document.getElementById("artifact-list");
const graphDiv = document.getElementById("graph");
const communityFilter = document.getElementById("community-filter");
const typeFilter = document.getElementById("type-filter");
const nodeSearch = document.getElementById("node-search");
const statusEl = document.getElementById("status");
const infoEl = document.getElementById("info");

async function fetchArtifacts() {
  const res = await fetch(STATIC_MODE ? "data/artifacts.json" : "/api/artifacts");
  const arts = await res.json();
  arts.forEach(a => { artifactKinds[a.id] = a.kind; });
  sidebar.innerHTML = "";
  const groups = {};
  arts.forEach(a => {
    (groups[a.category] = groups[a.category] || []).push(a);
  });
  Object.keys(groups).sort().forEach(category => {
    const heading = document.createElement("h2");
    heading.textContent = category + " (" + groups[category].length + ")";
    sidebar.appendChild(heading);
    groups[category].forEach(a => {
      const div = document.createElement("div");
      div.className = "artifact";
      div.innerHTML = "<b>" + escapeHtml(a.id) + "</b><br>" +
        "<span class='kind'>" + (a.kind || "") + " · " +
        (a.repository || "") + "</span>";
      div.addEventListener("click", () => selectArtifact(a.id, div));
      sidebar.appendChild(div);
    });
  });
  const first = sidebar.querySelector(".artifact");
  if (first) first.click();
}

function escapeHtml(s) {
  return String(s).replace(/[&<>"']/g, c => ({
    "&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"
  }[c]));
}

async function selectArtifact(artifactId, el) {
  document.querySelectorAll(".artifact").forEach(x => x.classList.remove("active"));
  if (el) el.classList.add("active");
  currentArtifact = artifactId;
  routeState = null;
  viewStack = [];
  // Each graph starts in the grouping that fits it, so switching back to a
  // code graph never keeps the community view of a process graph.
  const noFiles = artifactKinds[artifactId] === "process";
  groupSelect.querySelector('option[value="folder"]').disabled = noFiles;
  groupMode = noFiles ? "community" : "folder";
  groupSelect.value = groupMode;
  await loadView("", true);
}

function viewUrl(path) {
  const key = path === "" ? "_root" : path.replace(/\\//g, "__");
  if (STATIC_MODE) {
    const folder = groupMode === "community" ? "communities" : "folders";
    return "data/" + encodeURIComponent(currentArtifact) + "/" + folder + "/" +
      key + ".json";
  }
  return "/api/view?artifact=" + encodeURIComponent(currentArtifact) +
    "&group=" + encodeURIComponent(groupMode) +
    "&path=" + encodeURIComponent(path);
}

const loadingEl = document.getElementById("loading");
const loadingText = document.getElementById("loading-text");

function showLoading(text) {
  loadingText.textContent = text;
  loadingEl.style.display = "flex";
}

function hideLoading() {
  loadingEl.style.display = "none";
}

async function loadView(path, push) {
  const label = path || currentArtifact;
  statusEl.textContent = "Loading " + label + "...";
  showLoading("Loading " + label + "…");
  let res;
  try {
    res = await fetch(viewUrl(path));
  } catch (err) {
    hideLoading();
    statusEl.textContent = "Error loading " + label;
    return;
  }
  if (!res.ok) {
    hideLoading();
    const err = await res.json().catch(() => ({}));
    statusEl.textContent = err.error || ("Error loading " + path);
    return;
  }
  if (push) viewStack.push(path);
  const data = await res.json();
  currentNodes = data.nodes || [];
  currentEdges = data.edges || [];
  routeState = null;
  computeProblems();
  buildFilter();
  applyFilters();
  backBtn.style.display = viewStack.length > 1 ? "" : "none";
}

backBtn.addEventListener("click", () => {
  if (viewStack.length > 1) {
    viewStack.pop();
    loadView(viewStack[viewStack.length - 1], false);
  }
});

function computeProblems() {
  const connected = new Set();
  selfLoopIds = new Set();
  const pairCounts = {};
  currentEdges.forEach(e => {
    const s = String(e.source), t = String(e.target);
    connected.add(s);
    connected.add(t);
    if (s === t) selfLoopIds.add(s);
    else {
      const key = [s, t].sort().join("\u0001");
      pairCounts[key] = (pairCounts[key] || 0) + 1;
    }
  });
  duplicateCount = Object.values(pairCounts)
    .reduce((sum, c) => sum + (c > 1 ? c - 1 : 0), 0);
  isolatedIds = new Set(
    currentNodes.map(n => String(n.id)).filter(id => !connected.has(id))
  );
  const cycles = findCycles(currentNodes.map(n => String(n.id)), currentEdges);
  cycleIds = cycles.inCycle;
  cycleCount = cycles.groups;
}

function findCycles(nodeIds, edges) {
  const adj = {};
  nodeIds.forEach(id => { adj[id] = []; });
  edges.forEach(e => {
    const s = String(e.source), t = String(e.target);
    if (s !== t && adj[s] && adj[t]) adj[s].push(t);
  });
  const idx = {}, low = {}, onStack = new Set(), stack = [];
  const inCycle = new Set();
  let counter = 0, groups = 0;
  nodeIds.forEach(root => {
    if (idx[root] !== undefined) return;
    const work = [[root, 0]];
    idx[root] = low[root] = counter++;
    stack.push(root); onStack.add(root);
    while (work.length) {
      const frame = work[work.length - 1];
      const v = frame[0];
      if (frame[1] < adj[v].length) {
        const w = adj[v][frame[1]++];
        if (idx[w] === undefined) {
          idx[w] = low[w] = counter++;
          stack.push(w); onStack.add(w);
          work.push([w, 0]);
        } else if (onStack.has(w)) {
          low[v] = Math.min(low[v], idx[w]);
        }
      } else {
        work.pop();
        if (work.length) {
          const p = work[work.length - 1][0];
          low[p] = Math.min(low[p], low[v]);
        }
        if (low[v] === idx[v]) {
          const comp = [];
          let w;
          do {
            w = stack.pop();
            onStack.delete(w);
            comp.push(w);
          } while (w !== v);
          if (comp.length > 1) {
            groups++;
            comp.forEach(c => inCycle.add(c));
          }
        }
      }
    }
  });
  return { inCycle, groups };
}

function toggleButton(id, flagName) {
  const btn = document.getElementById(id);
  btn.addEventListener("click", () => {
    if (flagName === "onlyUnconnected") onlyUnconnected = !onlyUnconnected;
    else highlightProblems = !highlightProblems;
    btn.classList.toggle("active");
    applyFilters();
  });
}
toggleButton("unconnected-btn", "onlyUnconnected");
toggleButton("problems-btn", "highlightProblems");

function buildFilter() {
  const communities = [...new Set(currentNodes.map(n => n.community)
    .filter(c => c))].sort();
  communityFilter.innerHTML = "<option value=''>All</option>";
  communities.forEach(c => {
    const opt = document.createElement("option");
    opt.value = c; opt.textContent = c;
    communityFilter.appendChild(opt);
  });
  const types = [...new Set(currentNodes.map(n => n.type).filter(t => t))].sort();
  typeFilter.innerHTML = "<option value=''>All</option>";
  types.forEach(t => {
    const count = currentNodes.filter(n => n.type === t).length;
    const opt = document.createElement("option");
    opt.value = t; opt.textContent = t + " (" + count + ")";
    typeFilter.appendChild(opt);
  });
}

function renderGraph(filteredNodes, filteredEdges) {
  const nodes = filteredNodes || currentNodes;
  const edges = filteredEdges || currentEdges;
  const nodeSet = new Set(nodes.map(n => n.id));
  const seedIds = new Set(routeState ? routeState.seeds.map(s => s.id) : []);
  const routeIds = new Set(routeState
    ? routeState.visited.map(v => v.id).concat([...seedIds]) : []);
  const surfaced = new Set(learningState ? learningState.surfaced : []);
  const missing = new Set(learningState ? learningState.missing : []);
  const pairKey = (a, b) => [String(a), String(b)].sort().join("\\u0001");
  const routeEdges = new Set(routeState
    ? routeState.edges.map(e => pairKey(e.from, e.to)) : []);
  const degree = {};
  edges.forEach(e => {
    degree[e.source] = (degree[e.source] || 0) + 1;
    degree[e.target] = (degree[e.target] || 0) + 1;
  });
  const seeds = seedPositions(nodes);
  const visNodes = nodes.map(n => {
    let color = colorFor(n.community);
    let size = 5 + Math.min(20, (degree[n.id] || 0) * 2);
    if (n.expandable) size = Math.min(40, 8 + Math.log2(n.count || 1) * 3);
    if (highlightProblems && cycleIds.has(String(n.id))) color = "#f28e2b";
    if (highlightProblems && selfLoopIds.has(String(n.id))) color = "#c77dff";
    if (highlightProblems && isolatedIds.has(String(n.id))) color = "#ff6b6b";
    if (surfaced.has(n.id) || surfaced.has(n.label)) color = "#59a14f";
    if (missing.has(n.id) || missing.has(n.label)) color = "#e15759";
    if (routeIds.has(n.id)) color = "#06d6a0";
    if (seedIds.has(n.id)) { color = "#ffd166"; size = 18; }
    const important = n.expandable || seedIds.has(n.id) || (degree[n.id] || 0) >= 4;
    const showLabel = nodes.length <= 300 || important;
    const seed = seeds.get(String(n.id));
    return {
      id: n.id, label: n.label, value: size,
      ...(seed ? { x: seed.x, y: seed.y } : {}),
      title: nodeDetails(n),
      color: { background: color },
      font: { size: showLabel ? 12 : 0, color: "#e0e0e0" }
    };
  });
  const visEdges = edges.filter(e =>
    nodeSet.has(String(e.source)) && nodeSet.has(String(e.target))
  ).map(e => {
    const onRoute = routeEdges.has(pairKey(e.source, e.target));
    return {
      from: e.source, to: e.target,
      label: edges.length <= 400 ? (e.relation || "") : "",
      width: onRoute ? 3 : 1,
      color: onRoute ? { color: "#ffd166", opacity: 1 } : undefined
    };
  });
  if (network) network.destroy();
  network = new vis.Network(graphDiv, {
    nodes: new vis.DataSet(visNodes),
    edges: new vis.DataSet(visEdges)
  }, {
    nodes: { shape: "dot", borderWidth: 0 },
    edges: {
      color: { color: "#555", opacity: 0.4 },
      font: { size: 9, color: "#999", strokeWidth: 0 },
      smooth: visEdges.length > 1000 ? false : { enabled: true, type: "continuous" }
    },
    physics: visNodes.length > 60
      ? {
          solver: "forceAtlas2Based",
          forceAtlas2Based: {
            gravitationalConstant: -60, centralGravity: 0.005,
            springLength: 90, springConstant: 0.08, avoidOverlap: 0.2
          },
          stabilization: { iterations: 300 }
        }
      : { stabilization: { iterations: 150 } }
  });
  if (visNodes.length > 0) {
    showLoading("Laying out " + visNodes.length + " nodes…");
    const laidOut = network;
    const freeze = () => {
      laidOut.setOptions({ physics: false });
      hideLoading();
    };
    laidOut.once("stabilizationIterationsDone", freeze);
    setTimeout(() => { if (laidOut === network) freeze(); }, 4000);
  } else {
    hideLoading();
  }
  network.on("click", p => {
    if (p.nodes.length) {
      const id = p.nodes[0];
      const n = currentNodes.find(x => x.id === id);
      if (n && n.expandable) {
        loadView(n.id, true);
        return;
      }
      infoEl.style.display = "block";
      infoEl.textContent = n ? nodeDetails(n) : id;
    }
  });
}

function nodeDetails(n) {
  const lines = [n.label, "id: " + n.id, "type: " + (n.type || n.community || "")];
  if (n.file) lines.push("file: " + n.file);
  Object.entries(n.attributes || {}).forEach(([k, v]) => lines.push(k + ": " + v));
  return lines.join("\\n");
}

function seedPositions(nodes) {
  // Start each folder (or community) on its own island, so the layout begins
  // with visible groups instead of one random cloud.
  const seeds = new Map();
  if (nodes.length <= 60) return seeds;
  const keyOf = n => {
    const parts = String(n.source_file || "").split("/").filter(Boolean);
    return parts.length > 1 ? parts.slice(0, 3).join("/") : String(n.community || "");
  };
  const groups = new Map();
  nodes.forEach(n => {
    const key = keyOf(n);
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(n);
  });
  const ring = Math.max(300, 160 * Math.sqrt(groups.size));
  let g = 0;
  let seed = 7;
  const rnd = () => ((seed = (seed * 16807) % 2147483647) / 2147483647);
  groups.forEach(members => {
    const angle = (2 * Math.PI * g++) / groups.size;
    const cx = ring * Math.cos(angle);
    const cy = ring * Math.sin(angle);
    const radius = 40 + 10 * Math.sqrt(members.length);
    members.forEach(n => {
      const r = radius * Math.sqrt(rnd());
      const a = 2 * Math.PI * rnd();
      seeds.set(String(n.id), { x: cx + r * Math.cos(a), y: cy + r * Math.sin(a) });
    });
  });
  return seeds;
}

function colorFor(community) {
  const palette = ["#4e79a7","#f28e2b","#e15759","#76b7b2","#59a14f",
                   "#edc948","#b07aa1","#ff9da7","#9c755f","#bab0ac"];
  const all = [...new Set(currentNodes.map(n => n.community).filter(c => c))];
  const idx = all.indexOf(community);
  return idx >= 0 ? palette[idx % palette.length] : "#4e79a7";
}

function applyFilters() {
  const community = communityFilter.value;
  const term = nodeSearch.value.toLowerCase().trim();
  let nodes = currentNodes;
  if (community) nodes = nodes.filter(n => n.community === community);
  const type = typeFilter.value;
  if (type) nodes = nodes.filter(n => n.type === type);
  if (onlyUnconnected) nodes = nodes.filter(n => isolatedIds.has(String(n.id)));
  if (term) nodes = nodes.filter(n =>
    String(n.label).toLowerCase().includes(term));
  const ids = new Set(nodes.map(n => n.id));
  const edges = currentEdges.filter(e =>
    ids.has(String(e.source)) && ids.has(String(e.target)));
  renderGraph(nodes, edges);
  const problems = isolatedIds.size + " unconnected, " + selfLoopIds.size +
    " self-loops, " + cycleCount + " cycles, " + duplicateCount + " duplicate edges";
  const where = viewStack.length > 1 ? viewStack[viewStack.length - 1] + " · " : "";
  statusEl.textContent = where + nodes.length + " nodes, " +
    edges.length + " edges · " + problems;
}

communityFilter.addEventListener("change", applyFilters);
typeFilter.addEventListener("change", applyFilters);
nodeSearch.addEventListener("input", applyFilters);

document.getElementById("query-btn").addEventListener("click", runQuery);
document.getElementById("query").addEventListener("keydown", e => {
  if (e.key === "Enter") runQuery();
});

document.getElementById("learning-toggle").addEventListener("change", toggleLearning);
if (STATIC_MODE) {
  document.getElementById("learning-toggle").parentElement.style.display = "none";
  document.getElementById("learning-status").style.display = "none";
}

async function toggleLearning() {
  const statusLearn = document.getElementById("learning-status");
  if (!document.getElementById("learning-toggle").checked) {
    learningState = null;
    statusLearn.textContent = "";
    applyFilters();
    return;
  }
  const res = await fetch("/api/learning");
  const data = await res.json();
  const surfaced = new Set();
  const missing = new Set();
  data.records.forEach(r => {
    (r.surfaced_nodes || []).forEach(x => surfaced.add(String(x)));
    (r.missing_nodes || []).forEach(x => missing.add(String(x)));
  });
  learningState = { surfaced: [...surfaced], missing: [...missing] };
  statusLearn.textContent = data.total
    ? data.total + " observation(s): green surfaced, red missing"
    : "No observations in .score-local/observations.jsonl yet";
  applyFilters();
}

function localQuery(term, depth) {
  const t = term.toLowerCase();
  const labels = {};
  const adj = {};
  currentNodes.forEach(n => {
    labels[String(n.id)] = n.label || String(n.id);
    adj[String(n.id)] = [];
  });
  currentEdges.forEach(e => {
    const s = String(e.source), t2 = String(e.target);
    if (adj[s] && adj[t2]) { adj[s].push(t2); adj[t2].push(s); }
  });
  const seeds = Object.keys(labels)
    .filter(id => t && labels[id].toLowerCase().includes(t));
  if (!seeds.length) return { seeds: [], visited: [], edges: [] };
  const visited = new Set(seeds);
  let frontier = seeds.slice();
  const traversed = [];
  for (let d = 0; d < depth; d++) {
    const next = [];
    frontier.forEach(id => adj[id].forEach(nb => {
      if (!visited.has(nb)) {
        visited.add(nb);
        next.push(nb);
        traversed.push({ from: id, to: nb, label: labels[id] });
      }
    }));
    frontier = next;
  }
  const seedSet = new Set(seeds);
  return {
    seeds: seeds.map(id => ({ id, label: labels[id] })),
    visited: [...visited].filter(id => !seedSet.has(id))
      .map(id => ({ id, label: labels[id] })),
    edges: traversed,
    count: visited.size
  };
}

async function runQuery() {
  const term = document.getElementById("query").value.trim();
  const resultsDiv = document.getElementById("query-results");
  if (!term || !currentArtifact) {
    resultsDiv.style.display = "none";
    routeState = null;
    applyFilters();
    return;
  }
  let data;
  if (STATIC_MODE) {
    data = localQuery(term, 2);
  } else {
    const res = await fetch("/api/query", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ term, artifact: currentArtifact, depth: 2 })
    });
    data = await res.json();
  }
  resultsDiv.style.display = "block";
  if (data.error) { resultsDiv.textContent = data.error; return; }
  routeState = data.seeds.length ? data : null;
  applyFilters();
  let html = "<b>" + data.count + " reachable</b> from " +
    data.seeds.length + " seed(s):<br>";
  data.seeds.forEach(s => { html += "<span class='hit'>seed: " +
    escapeHtml(s.label) + "</span><br>"; });
  data.visited.slice(0, 30).forEach(v => {
    html += "<span class='hit' data-id='" + escapeHtml(v.id) + "'>" +
      escapeHtml(v.label) + "</span><br>";
  });
  resultsDiv.innerHTML = html;
  resultsDiv.querySelectorAll(".hit").forEach(el => {
    el.addEventListener("click", () => {
      if (network && el.dataset.id) {
        network.selectNodes([el.dataset.id]);
        network.focus(el.dataset.id, { scale: 1.2, animation: true });
      }
    });
  });
}

fetchArtifacts();
</script>
</body>
</html>"""


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--port", type=int, default=8765, help="Port to serve on (default 8765)"
    )
    parser.add_argument(
        "--host", default="127.0.0.1", help="Bind address (default localhost only)"
    )
    args = parser.parse_args()

    server = ThreadingHTTPServer((args.host, args.port), ExplorerHandler)
    print(f"Graph explorer serving on http://{args.host}:{args.port}")
    print("Press Ctrl+C to stop.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down.")
        server.shutdown()
    return 0


if __name__ == "__main__":
    sys.exit(main())
