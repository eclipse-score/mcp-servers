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

"""Index separate graph artifacts and select them by kind, repository or group.

Every artifact stays its own graph: a code graph per repository, the process
graph, and the requirements graph. The index names them, groups them, and holds
explicit cross-artifact links. Artifacts are merged only when a view is exported.
"""

import argparse
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

SCHEMA = 1
KINDS = ("code", "process", "requirements")
DEFAULT_INDEX = Path(".score-local") / "graph_index.json"
ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
NODE_LIMIT = 5000
MATCH_LIMIT = 15
EDGE_LIMIT = 10


class GraphIndexError(Exception):
    """A user-facing error in the index or a selection."""


def empty_index() -> dict[str, Any]:
    return {"schema": SCHEMA, "artifacts": {}, "groups": {}}


def load_index(path: Path) -> dict[str, Any]:
    if not path.exists():
        return empty_index()
    index = json.loads(path.read_text(encoding="utf-8"))
    if index.get("schema") != SCHEMA:
        raise GraphIndexError(f"{path}: unsupported schema {index.get('schema')!r}")
    return index


def save_index(path: Path, index: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(index, indent=2) + "\n", encoding="utf-8")


def artifact_file(root: Path, entry: dict[str, Any]) -> Path:
    path = Path(entry["path"])
    return path if path.is_absolute() else root / path


def read_graph(
    root: Path, entry: dict[str, Any]
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Return the artifact's nodes and edges after its filter and view are applied."""
    nodes, edges = read_source(root, entry)
    prefix = entry.get("path_prefix")
    if prefix:
        nodes = [node for node in nodes if node["source_file"].startswith(prefix)]
    types = entry.get("node_types")
    if types:
        nodes = [node for node in nodes if node["type"] in types]
    kept = {node["id"] for node in nodes}
    dropped = set(entry.get("exclude_relations", []))
    edges = [
        e
        for e in edges
        if e["source"] in kept and e["target"] in kept and e["relation"] not in dropped
    ]
    if entry["kind"] == "code":
        nodes, edges = drop_external_stubs(nodes, edges)
        edges.extend(folder_links(nodes, edges))
    view = entry.get("view", "instances")
    if view == "schema":
        return schema_view(nodes, edges)
    if view == "modules":
        return module_view(nodes, edges, entry.get("module_depth", 2))
    return nodes, edges


DEFINING_RELATIONS = {"contains", "defines", "method"}


def drop_external_stubs(
    nodes: list[dict[str, Any]], edges: list[dict[str, Any]]
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Remove code nodes that only get referenced and are never defined in the
    scanned repository (std/third-party types, test-framework bases). They have
    no source file and no defining edge, and they glue unrelated code together."""
    defined = {e["target"] for e in edges if e["relation"] in DEFINING_RELATIONS}
    stubs = {
        node["id"]
        for node in nodes
        if node["type"] == "code"
        and not node["source_file"]
        and node["id"] not in defined
    }
    kept = [node for node in nodes if node["id"] not in stubs]
    kept_edges = [
        e for e in edges if e["source"] not in stubs and e["target"] not in stubs
    ]
    return kept, kept_edges


def folder_links(
    nodes: list[dict[str, Any]], edges: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Attach nodes without edges (package manifests, ``__init__.py``) to the
    connected nodes in their own folder, so they anchor their package."""
    connected = {e["source"] for e in edges} | {e["target"] for e in edges}
    members: dict[str, list[str]] = {}
    for node in nodes:
        if node["id"] in connected and node["source_file"]:
            folder = node["source_file"].rpartition("/")[0]
            members.setdefault(folder, []).append(node["id"])
    links: list[dict[str, Any]] = []
    for node in nodes:
        if node["id"] in connected or not node["source_file"]:
            continue
        folder = node["source_file"].rpartition("/")[0]
        for member in members.get(folder, []):
            links.append(
                {
                    "source": node["id"],
                    "target": member,
                    "relation": "in_folder",
                    "confidence": "DERIVED",
                }
            )
    return links


def module_view(
    nodes: list[dict[str, Any]], edges: list[dict[str, Any]], depth: int
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Collapse code nodes into directories ``depth`` levels deep, with counts."""
    module_of: dict[str, str] = {}
    for node in nodes:
        directory = node["source_file"].rpartition("/")[0]
        if directory:
            module_of[node["id"]] = "/".join(directory.split("/")[:depth])
    counts: dict[str, int] = {}
    for module in module_of.values():
        counts[module] = counts.get(module, 0) + 1
    module_nodes = [
        {
            "id": module,
            "label": f"{module} ({count})",
            "type": "module",
            "source_file": "",
            "community": module,
        }
        for module, count in sorted(counts.items())
    ]
    pairs: dict[tuple[str, str], int] = {}
    for edge in edges:
        source, target = module_of.get(edge["source"]), module_of.get(edge["target"])
        if source and target and source != target:
            pairs[(source, target)] = pairs.get((source, target), 0) + 1
    module_edges = [
        {
            "source": source,
            "relation": f"depends x{count}",
            "target": target,
            "confidence": "DERIVED",
        }
        for (source, target), count in sorted(pairs.items())
    ]
    return module_nodes, module_edges


def schema_view(
    nodes: list[dict[str, Any]], edges: list[dict[str, Any]]
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Collapse instances to one node per type, with counts on nodes and edges."""
    type_of = {node["id"]: node["type"] for node in nodes}
    counts: dict[str, int] = {}
    for node in nodes:
        counts[node["type"]] = counts.get(node["type"], 0) + 1
    type_nodes = [
        {
            "id": node_type,
            "label": f"{node_type} ({count})",
            "type": node_type,
            "source_file": "",
            "community": node_type,
        }
        for node_type, count in sorted(counts.items())
    ]
    pairs: dict[tuple[str, str, str], int] = {}
    for edge in edges:
        source_type, target_type = type_of[edge["source"]], type_of[edge["target"]]
        key = (source_type, edge["relation"], target_type)
        pairs[key] = pairs.get(key, 0) + 1
    type_edges = [
        {
            "source": source_type,
            "relation": f"{relation} x{count}",
            "target": target_type,
            "confidence": "DERIVED",
        }
        for (source_type, relation, target_type), count in sorted(pairs.items())
    ]
    return type_nodes, type_edges


def read_source(
    root: Path, entry: dict[str, Any]
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Return nodes and edges normalised across code and metamodel artifacts."""
    file = artifact_file(root, entry)
    if not file.is_file():
        raise GraphIndexError(f"artifact file not found: {file}")
    data: dict[str, Any] = json.loads(file.read_text(encoding="utf-8"))
    nodes: list[dict[str, Any]]
    if entry["kind"] == "code":
        nodes = [
            {
                "id": node["id"],
                "label": node.get("label", node["id"]),
                "type": node.get("file_type", "code"),
                "source_file": node.get("source_file") or "",
                "community": node.get("community_name")
                or str(node.get("community", "")),
            }
            for node in data.get("nodes", [])
        ]
        raw_edges = data.get("links", data.get("edges", []))
    else:
        nodes = [
            {
                "id": node["id"],
                "label": node.get("title") or node["id"],
                "type": node.get("type", entry["kind"]),
                "source_file": "",
                "community": node.get("type", entry["kind"]),
                "attributes": node.get("attributes") or {},
            }
            for node in data.get("nodes", [])
        ]
        raw_edges = data.get("edges", [])
    default_confidence = "EXTRACTED" if entry["kind"] == "code" else "DECLARED"
    edges = [
        {
            "source": edge["source"],
            "relation": edge.get("relation", ""),
            "target": edge["target"],
            "confidence": edge.get("confidence", default_confidence),
        }
        for edge in raw_edges
    ]
    return nodes, edges


def add_artifact(
    index: dict[str, Any],
    artifact_id: str,
    kind: str,
    repository: str,
    path: str,
    description: str = "",
    replace: bool = False,
    filters: dict[str, Any] | None = None,
) -> None:
    if not ID_RE.fullmatch(artifact_id):
        raise GraphIndexError(f"invalid artifact id {artifact_id!r}")
    if kind not in KINDS:
        raise GraphIndexError(f"kind must be one of {', '.join(KINDS)}")
    if artifact_id in index["artifacts"] and not replace:
        raise GraphIndexError(
            f"artifact {artifact_id!r} exists; pass --replace to overwrite"
        )
    index["artifacts"][artifact_id] = {
        "kind": kind,
        "repository": repository,
        "path": path,
        "description": description,
        **(filters or {}),
    }


def add_group(
    index: dict[str, Any],
    root: Path,
    name: str,
    members: list[str],
    links: list[tuple[str, str, str]],
) -> None:
    if not ID_RE.fullmatch(name):
        raise GraphIndexError(f"invalid group name {name!r}")
    unknown = [member for member in members if member not in index["artifacts"]]
    if unknown:
        raise GraphIndexError(f"unknown artifact(s): {', '.join(unknown)}")
    if not members:
        raise GraphIndexError("a group needs at least one member")
    cross: list[dict[str, str]] = []
    for source, relation, target in links:
        for ref in (source, target):
            artifact_id, node_id = split_ref(ref)
            if artifact_id not in members:
                raise GraphIndexError(f"link endpoint {ref!r} is outside the group")
            nodes, _ = read_graph(root, index["artifacts"][artifact_id])
            if node_id not in {node["id"] for node in nodes}:
                raise GraphIndexError(f"node {node_id!r} not found in {artifact_id!r}")
        cross.append({"source": source, "relation": relation, "target": target})
    index["groups"][name] = {"members": members, "links": cross}


def split_ref(ref: str) -> tuple[str, str]:
    artifact_id, sep, node_id = ref.partition("::")
    if not sep or not node_id:
        raise GraphIndexError(f"node reference must be ARTIFACT::NODE, got {ref!r}")
    return artifact_id, node_id


def select(
    index: dict[str, Any],
    kind: str | None = None,
    repo: str | None = None,
    ids: list[str] | None = None,
    group: str | None = None,
) -> list[str]:
    artifacts = index["artifacts"]
    candidates = list(artifacts)
    if group is not None:
        if group not in index["groups"]:
            raise GraphIndexError(f"unknown group {group!r}")
        candidates = [
            aid for aid in candidates if aid in index["groups"][group]["members"]
        ]
    if ids:
        unknown = [aid for aid in ids if aid not in artifacts]
        if unknown:
            raise GraphIndexError(f"unknown artifact(s): {', '.join(unknown)}")
        candidates = [aid for aid in candidates if aid in ids]
    if kind is not None:
        candidates = [aid for aid in candidates if artifacts[aid]["kind"] == kind]
    if repo is not None:
        candidates = [aid for aid in candidates if artifacts[aid]["repository"] == repo]
    return candidates


def query_artifact(
    root: Path,
    artifact_id: str,
    entry: dict[str, Any],
    question: str,
    budget: int,
    depth: int,
) -> str:
    if entry["kind"] == "code":
        graphify = shutil.which("graphify")
        if graphify is None:
            raise GraphIndexError("graphify CLI not found on PATH")
        result = subprocess.run(
            [
                graphify,
                "query",
                question,
                "--graph",
                str(artifact_file(root, entry)),
                "--budget",
                str(budget),
                "--depth",
                str(depth),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        return result.stdout + result.stderr
    nodes, edges = read_graph(root, entry)
    tokens = {
        token
        for token in re.findall(r"[a-z0-9_]+", question.lower())
        if len(token) >= 3
    }
    scored: list[tuple[int, dict[str, Any]]] = []
    for node in nodes:
        text = f"{node['id']} {node['label']}".lower()
        hits = sum(1 for token in tokens if token in text)
        if hits:
            scored.append((hits, node))
    scored.sort(key=lambda item: (-item[0], str(item[1]["id"])))
    if not scored:
        return f"[{artifact_id}] no nodes match the question\n"
    lines = [f"[{artifact_id}] {len(scored)} matching node(s)"]
    labels = {node["id"]: node["label"] for node in nodes}
    for _, node in scored[:MATCH_LIMIT]:
        lines.append(f"NODE {node['id']} [{node['type']}] {node['label']}")
        outgoing = [edge for edge in edges if edge["source"] == node["id"]][:EDGE_LIMIT]
        incoming = [edge for edge in edges if edge["target"] == node["id"]][:EDGE_LIMIT]
        for edge in outgoing:
            other = labels.get(edge["target"], "?")
            lines.append(f"  -> {edge['relation']} {edge['target']} ({other})")
        for edge in incoming:
            other = labels.get(edge["source"], "?")
            lines.append(f"  <- {edge['relation']} {edge['source']} ({other})")
    return "\n".join(lines) + "\n"


def build_view(
    index: dict[str, Any],
    root: Path,
    ids: list[str],
    group: str | None,
) -> dict[str, Any]:
    """Merge selected artifacts into one graphify-format graph with unique ids."""
    communities: dict[str, int] = {}
    nodes_out: list[dict[str, Any]] = []
    links_out: list[dict[str, Any]] = []
    present: set[str] = set()
    for aid in ids:
        entry = index["artifacts"][aid]
        nodes, edges = read_graph(root, entry)
        for node in nodes:
            key = f"{aid}/{node['community']}"
            community = communities.setdefault(key, len(communities))
            full_id = f"{aid}::{node['id']}"
            present.add(full_id)
            nodes_out.append(
                {
                    "id": full_id,
                    "label": node["label"],
                    "norm_label": node["label"].lower(),
                    "file_type": node["type"],
                    "source_file": node["source_file"],
                    "community": community,
                    "community_name": key,
                    "artifact": aid,
                }
            )
        for edge in edges:
            source, target = f"{aid}::{edge['source']}", f"{aid}::{edge['target']}"
            if source in present and target in present:
                links_out.append(
                    {
                        "source": source,
                        "target": target,
                        "relation": edge["relation"],
                        "confidence": edge["confidence"],
                    }
                )
    if group is not None:
        selected = set(ids)
        for link in index["groups"][group]["links"]:
            source_id, target_id = (
                split_ref(link["source"])[0],
                split_ref(link["target"])[0],
            )
            if source_id in selected and target_id in selected:
                links_out.append(
                    {
                        "source": f"{source_id}::{split_ref(link['source'])[1]}",
                        "target": f"{target_id}::{split_ref(link['target'])[1]}",
                        "relation": link["relation"],
                        "confidence": "DECLARED",
                    }
                )
    links_out = [
        link
        for link in links_out
        if link["source"] in present and link["target"] in present
    ]
    return {
        "directed": True,
        "multigraph": False,
        "graph": {"artifacts": ids},
        "nodes": nodes_out,
        "links": links_out,
        "hyperedges": [],
    }


def export_html(view: dict[str, Any], out_dir: Path, node_limit: int) -> Path:
    if len(view["nodes"]) > node_limit:
        raise GraphIndexError(
            f"{len(view['nodes'])} nodes exceeds --node-limit {node_limit}; "
            "narrow the selection"
        )
    graphify = shutil.which("graphify")
    if graphify is None:
        raise GraphIndexError("graphify CLI not found on PATH")
    out_dir.mkdir(parents=True, exist_ok=True)
    graph_file = out_dir / "graph.json"
    graph_file.write_text(json.dumps(view), encoding="utf-8")
    result = subprocess.run(
        [
            graphify,
            "export",
            "html",
            "--graph",
            graph_file.name,
            "--node-limit",
            str(node_limit),
        ],
        cwd=out_dir,
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        raise GraphIndexError(f"graphify export html failed: {result.stderr.strip()}")
    return out_dir / "graph.html"


def add_selectors(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--kind", choices=KINDS)
    parser.add_argument("--repo")
    parser.add_argument(
        "--id", action="append", default=[], dest="ids", metavar="ARTIFACT"
    )
    parser.add_argument("--group")


def cmd_add(args: argparse.Namespace, index: dict[str, Any], root: Path) -> None:
    add_artifact(
        index,
        args.id,
        args.kind,
        args.repository,
        args.path,
        args.description,
        args.replace,
        filters_from_args(args),
    )
    print(f"added {args.id} ({args.kind}) -> {args.path}")


def filters_from_args(args: argparse.Namespace) -> dict[str, Any]:
    filters: dict[str, Any] = {}
    if args.path_prefix:
        filters["path_prefix"] = args.path_prefix
    if args.node_types:
        filters["node_types"] = args.node_types
    if args.view != "instances":
        filters["view"] = args.view
    if args.view == "modules":
        filters["module_depth"] = args.module_depth
    if args.exclude_relations:
        filters["exclude_relations"] = args.exclude_relations
    if args.central:
        filters["central"] = args.central
    return filters


def cmd_group(args: argparse.Namespace, index: dict[str, Any], root: Path) -> None:
    raw_links: list[list[str]] = args.link or []
    links: list[tuple[str, str, str]] = [
        (link[0], link[1], link[2]) for link in raw_links
    ]
    add_group(index, root, args.name, args.member, links)
    print(f"group {args.name}: {len(args.member)} member(s), {len(links)} link(s)")


def cmd_list(args: argparse.Namespace, index: dict[str, Any], root: Path) -> None:
    for aid in select(index, args.kind, args.repo, args.ids, args.group):
        entry = index["artifacts"][aid]
        file = artifact_file(root, entry)
        status = "ok" if file.exists() else "missing"
        print(
            f"{aid}\t{entry['kind']}\t{entry['repository']}\t{entry['path']}\t{status}"
        )
    if args.group is None:
        for name, group in index["groups"].items():
            print(
                f"group:{name}\tmembers={','.join(group['members'])}\tlinks={len(group['links'])}"
            )


def cmd_query(args: argparse.Namespace, index: dict[str, Any], root: Path) -> None:
    ids = select(index, args.kind, args.repo, args.ids, args.group)
    if not ids:
        raise GraphIndexError("no artifacts match the selection")
    for aid in ids:
        print(
            query_artifact(
                root,
                aid,
                index["artifacts"][aid],
                args.question,
                args.budget,
                args.depth,
            )
        )


def cmd_export(args: argparse.Namespace, index: dict[str, Any], root: Path) -> None:
    ids = select(index, args.kind, args.repo, args.ids, args.group)
    if not ids:
        raise GraphIndexError("no artifacts match the selection")
    view = build_view(index, root, ids, args.group)
    html = export_html(view, args.out, args.node_limit)
    print(f"exported {len(view['nodes'])} nodes, {len(view['links'])} links -> {html}")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--index", type=Path, default=DEFAULT_INDEX)
    commands = parser.add_subparsers(dest="command", required=True)

    add = commands.add_parser("add", help="register an artifact")
    add.add_argument("id")
    add.add_argument("--kind", required=True, choices=KINDS)
    add.add_argument("--repository", required=True)
    add.add_argument("--path", required=True)
    add.add_argument("--description", default="")
    add.add_argument("--replace", action="store_true")
    add.add_argument(
        "--path-prefix", help="code: keep nodes whose source_file starts here"
    )
    add.add_argument(
        "--node-type",
        action="append",
        dest="node_types",
        help="process/requirements: keep only these node types (repeatable)",
    )
    add.add_argument(
        "--view",
        choices=("instances", "schema", "modules"),
        default="instances",
        help="schema: one node per node type; modules: one node per directory",
    )
    add.add_argument(
        "--module-depth",
        type=int,
        default=2,
        help="modules view: directory depth to collapse to (default 2)",
    )
    add.add_argument(
        "--central",
        help="code: module whose central graph (GHCR, tag main) is the source",
    )
    add.add_argument(
        "--exclude-relation",
        action="append",
        dest="exclude_relations",
        help="drop edges with this relation (repeatable), e.g. contains",
    )
    add.set_defaults(handler=cmd_add)

    group = commands.add_parser("group", help="define a named group of artifacts")
    group.add_argument("name")
    group.add_argument("--member", action="append", required=True)
    group.add_argument(
        "--link",
        action="append",
        nargs=3,
        metavar=("SOURCE", "RELATION", "TARGET"),
        help="cross-artifact edge, endpoints as ARTIFACT::NODE",
    )
    group.set_defaults(handler=cmd_group)

    listing = commands.add_parser("list", help="list artifacts and groups")
    add_selectors(listing)
    listing.set_defaults(handler=cmd_list)

    query = commands.add_parser("query", help="ask each selected artifact")
    query.add_argument("question")
    add_selectors(query)
    query.add_argument("--budget", type=int, default=2000)
    query.add_argument("--depth", type=int, default=2)
    query.set_defaults(handler=cmd_query)

    export = commands.add_parser(
        "export", help="render selected artifacts as one HTML view"
    )
    add_selectors(export)
    export.add_argument("--out", type=Path, required=True)
    export.add_argument("--node-limit", type=int, default=NODE_LIMIT)
    export.set_defaults(handler=cmd_export)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    index_path = args.index.resolve()
    root = index_path.parent.parent
    try:
        index = load_index(index_path)
        args.handler(args, index, root)
        if args.command in {"add", "group"}:
            save_index(index_path, index)
    except (GraphIndexError, OSError, json.JSONDecodeError, KeyError) as exc:
        print(f"graph-index: error: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
