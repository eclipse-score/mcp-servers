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

import json
import shutil
from pathlib import Path
from typing import Any

import graph_index
import pytest

REPO = Path(__file__).resolve().parents[3]


def write_graphs(root: Path) -> None:
    code = {
        "nodes": [
            {
                "id": "a_func",
                "label": "a_func()",
                "file_type": "code",
                "source_file": "src/a.py",
                "community": 0,
                "community_name": "a.py",
            },
            {
                "id": "b_func",
                "label": "b_func()",
                "file_type": "code",
                "source_file": "src/b.py",
                "community": 1,
                "community_name": "b.py",
            },
        ],
        "links": [{"source": "a_func", "target": "b_func", "relation": "calls"}],
    }
    process: dict[str, Any] = {
        "schema_version": 1,
        "source": {},
        "nodes": [
            {
                "id": "wf__review",
                "type": "workflow",
                "title": "Architecture Review",
                "attributes": {},
            },
            {
                "id": "rl__reviewer",
                "type": "role",
                "title": "Reviewer",
                "attributes": {},
            },
        ],
        "edges": [
            {
                "source": "wf__review",
                "relation": "responsible",
                "target": "rl__reviewer",
            }
        ],
    }
    (root / "graphify-out").mkdir(parents=True)
    (root / "graphify-out" / "graph.json").write_text(
        json.dumps(code), encoding="utf-8"
    )
    (root / "model").mkdir()
    (root / "model" / "process.json").write_text(json.dumps(process), encoding="utf-8")


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    write_graphs(tmp_path)
    return tmp_path


@pytest.fixture
def index(repo: Path) -> dict[str, Any]:
    idx = graph_index.empty_index()
    graph_index.add_artifact(
        idx, "code-main", "code", "mcp-servers", "graphify-out/graph.json"
    )
    graph_index.add_artifact(
        idx, "process", "process", "process_description", "model/process.json"
    )
    return idx


def test_add_rejects_duplicates_and_bad_input(index: dict[str, Any]) -> None:
    with pytest.raises(graph_index.GraphIndexError, match="exists"):
        graph_index.add_artifact(index, "code-main", "code", "x", "y")
    with pytest.raises(graph_index.GraphIndexError, match="kind"):
        graph_index.add_artifact(index, "other", "docs", "x", "y")
    with pytest.raises(graph_index.GraphIndexError, match="invalid"):
        graph_index.add_artifact(index, "bad id", "code", "x", "y")


def test_select_by_kind_repo_and_group(repo: Path, index: dict[str, Any]) -> None:
    graph_index.add_group(index, repo, "all", ["code-main", "process"], [])
    assert graph_index.select(index, kind="process") == ["process"]
    assert graph_index.select(index, repo="mcp-servers") == ["code-main"]
    assert graph_index.select(index, group="all") == ["code-main", "process"]
    assert graph_index.select(index, ids=["code-main"], kind="process") == []
    with pytest.raises(graph_index.GraphIndexError, match="unknown group"):
        graph_index.select(index, group="missing")


def test_read_graph_normalises_both_formats(repo: Path, index: dict[str, Any]) -> None:
    code_nodes, code_edges = graph_index.read_graph(
        repo, index["artifacts"]["code-main"]
    )
    assert {node["id"] for node in code_nodes} == {"a_func", "b_func"}
    assert code_edges == [
        {
            "source": "a_func",
            "relation": "calls",
            "target": "b_func",
            "confidence": "EXTRACTED",
        }
    ]
    process_nodes, process_edges = graph_index.read_graph(
        repo, index["artifacts"]["process"]
    )
    assert {node["label"] for node in process_nodes} == {
        "Architecture Review",
        "Reviewer",
    }
    assert process_edges[0]["relation"] == "responsible"


def test_group_rejects_links_to_unknown_nodes(
    repo: Path, index: dict[str, Any]
) -> None:
    with pytest.raises(graph_index.GraphIndexError, match="not found"):
        graph_index.add_group(
            index,
            repo,
            "linked",
            ["code-main", "process"],
            [("code-main::a_func", "implements", "process::missing")],
        )
    with pytest.raises(graph_index.GraphIndexError, match="ARTIFACT::NODE"):
        graph_index.add_group(
            index, repo, "linked", ["code-main"], [("a_func", "x", "b_func")]
        )


def test_build_view_prefixes_ids_and_adds_group_links(
    repo: Path, index: dict[str, Any]
) -> None:
    graph_index.add_group(
        index,
        repo,
        "linked",
        ["code-main", "process"],
        [("code-main::a_func", "implements", "process::wf__review")],
    )
    view = graph_index.build_view(index, repo, ["code-main", "process"], "linked")
    ids = {node["id"] for node in view["nodes"]}
    assert "code-main::a_func" in ids and "process::wf__review" in ids
    relations = {
        (link["source"], link["relation"], link["target"]) for link in view["links"]
    }
    assert ("code-main::a_func", "calls", "code-main::b_func") in relations
    assert ("code-main::a_func", "implements", "process::wf__review") in relations


def test_export_refuses_views_over_node_limit(
    repo: Path, index: dict[str, Any], tmp_path: Path
) -> None:
    view = graph_index.build_view(index, repo, ["code-main"], None)
    with pytest.raises(graph_index.GraphIndexError, match="node-limit"):
        graph_index.export_html(view, tmp_path / "out", node_limit=1)


def test_query_process_artifact_matches_titles(
    repo: Path, index: dict[str, Any]
) -> None:
    answer = graph_index.query_artifact(
        repo, "process", index["artifacts"]["process"], "architecture review", 2000, 2
    )
    assert "NODE wf__review" in answer
    assert "-> responsible rl__reviewer" in answer


def test_main_persists_index_at_repo_root(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    index_path = repo / ".score-local" / "graph_index.json"
    assert (
        graph_index.main(
            [
                "--index",
                str(index_path),
                "add",
                "code-main",
                "--kind",
                "code",
                "--repository",
                "r",
                "--path",
                "graphify-out/graph.json",
            ]
        )
        == 0
    )
    assert graph_index.main(["--index", str(index_path), "list"]) == 0
    assert "code-main\tcode\tr\tgraphify-out/graph.json\tok" in capsys.readouterr().out
    assert (
        graph_index.main(
            ["--index", str(index_path), "query", "x", "--kind", "process"]
        )
        == 2
    )


def test_path_prefix_keeps_only_matching_code_nodes(
    repo: Path, index: dict[str, Any]
) -> None:
    graph_index.add_artifact(
        index,
        "code-a",
        "code",
        "mcp-servers",
        "graphify-out/graph.json",
        filters={"path_prefix": "src/a"},
    )
    nodes, edges = graph_index.read_graph(repo, index["artifacts"]["code-a"])
    assert [node["id"] for node in nodes] == ["a_func"]
    assert edges == []


def test_exclude_relations_drops_matching_edges(
    repo: Path, index: dict[str, Any]
) -> None:
    graph_index.add_artifact(
        index,
        "code-nocalls",
        "code",
        "mcp-servers",
        "graphify-out/graph.json",
        filters={"exclude_relations": ["calls"]},
    )
    nodes, edges = graph_index.read_graph(repo, index["artifacts"]["code-nocalls"])
    assert len(nodes) == 2
    assert edges == []


def test_node_types_filter_process_instances(repo: Path, index: dict[str, Any]) -> None:
    graph_index.add_artifact(
        index,
        "process-roles",
        "process",
        "pd",
        "model/process.json",
        filters={"node_types": ["role"]},
    )
    nodes, edges = graph_index.read_graph(repo, index["artifacts"]["process-roles"])
    assert [node["id"] for node in nodes] == ["rl__reviewer"]
    assert edges == []


def test_schema_view_collapses_to_types_with_counts(
    repo: Path, index: dict[str, Any]
) -> None:
    graph_index.add_artifact(
        index,
        "process-schema",
        "process",
        "pd",
        "model/process.json",
        filters={"view": "schema"},
    )
    nodes, edges = graph_index.read_graph(repo, index["artifacts"]["process-schema"])
    assert {node["id"]: node["label"] for node in nodes} == {
        "role": "role (1)",
        "workflow": "workflow (1)",
    }
    assert edges == [
        {
            "source": "workflow",
            "relation": "responsible x1",
            "target": "role",
            "confidence": "DERIVED",
        }
    ]


def test_process_edges_are_declared_not_extracted(
    repo: Path, index: dict[str, Any]
) -> None:
    _, edges = graph_index.read_graph(repo, index["artifacts"]["process"])
    assert {edge["confidence"] for edge in edges} == {"DECLARED"}


def test_build_view_keeps_edge_confidence(repo: Path, index: dict[str, Any]) -> None:
    view = graph_index.build_view(index, repo, ["code-main"], None)
    assert {link["confidence"] for link in view["links"]} == {"EXTRACTED"}


def test_committed_docs_index_is_valid() -> None:
    index_file = Path(__file__).resolve().parents[3] / "docs" / "graph_index.json"
    index = graph_index.load_index(index_file)
    allowed = {
        "kind",
        "repository",
        "path",
        "description",
        "path_prefix",
        "node_types",
        "view",
        "exclude_relations",
        "central",
        "module_depth",
    }
    assert index["artifacts"], "docs index has no artifacts"
    for artifact_id, entry in index["artifacts"].items():
        assert graph_index.ID_RE.fullmatch(artifact_id), artifact_id
        assert entry["kind"] in graph_index.KINDS, artifact_id
        assert set(entry) <= allowed, (
            f"{artifact_id}: unknown keys {set(entry) - allowed}"
        )
        assert not Path(entry["path"]).is_absolute(), artifact_id
        if "view" in entry:
            assert entry["view"] in ("instances", "schema", "modules"), artifact_id


@pytest.mark.skipif(
    shutil.which("graphify") is None
    or not (REPO / "graphify-out" / "graph.json").exists(),
    reason="needs graphify CLI and a local graphify-out/graph.json",
)
def test_docs_views_export_with_expected_shape(tmp_path: Path) -> None:
    index = graph_index.load_index(REPO / "docs" / "graph_index.json")
    for artifact_id, entry in index["artifacts"].items():
        if entry.get("central") or not graph_index.artifact_file(REPO, entry).is_file():
            continue
        view = graph_index.build_view(index, REPO, [artifact_id], None)
        out = graph_index.export_html(
            view, tmp_path / artifact_id, graph_index.NODE_LIMIT
        )
        assert out.exists() and out.stat().st_size > 0, artifact_id
        if entry.get("view") == "schema":
            assert len(view["nodes"]) == 10 and len(view["links"]) == 17, artifact_id
        if entry["kind"] == "code":
            assert not any(link["relation"] == "contains" for link in view["links"]), (
                artifact_id
            )


def test_module_view_collapses_directories_with_counts(
    repo: Path, index: dict[str, Any]
) -> None:
    graph_index.add_artifact(
        index,
        "code-modules",
        "code",
        "mcp-servers",
        "graphify-out/graph.json",
        filters={"view": "modules", "module_depth": 1},
    )
    nodes, edges = graph_index.read_graph(repo, index["artifacts"]["code-modules"])
    assert {node["id"]: node["label"] for node in nodes} == {
        "src": "src (2)",
    }
    assert edges == []


def test_module_view_draws_edges_between_directories(
    repo: Path, index: dict[str, Any]
) -> None:
    nodes = [
        {"id": "a", "source_file": "pkg/one/a.py"},
        {"id": "b", "source_file": "pkg/two/b.py"},
        {"id": "c", "source_file": "pkg/two/c.py"},
    ]
    edges = [
        {"source": "a", "relation": "calls", "target": "b", "confidence": "EXTRACTED"},
        {"source": "a", "relation": "calls", "target": "c", "confidence": "EXTRACTED"},
        {"source": "b", "relation": "calls", "target": "c", "confidence": "EXTRACTED"},
    ]
    module_nodes, module_edges = graph_index.module_view(
        [
            {**node, "type": "code", "community": "", "label": node["id"]}
            for node in nodes
        ],
        edges,
        depth=2,
    )
    assert {node["id"]: node["label"] for node in module_nodes} == {
        "pkg/one": "pkg/one (1)",
        "pkg/two": "pkg/two (2)",
    }
    assert module_edges == [
        {
            "source": "pkg/one",
            "relation": "depends x2",
            "target": "pkg/two",
            "confidence": "DERIVED",
        }
    ]
