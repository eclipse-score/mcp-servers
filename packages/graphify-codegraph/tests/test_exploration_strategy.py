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

"""Deterministic checks for the exploration strategy in the navigation guide.

Each case runs ``graphify query`` on a fixed graph and asserts exactly which
nodes come back. Output size is checked separately, against the token budget.
"""

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

GRAPHIFY_VERSION = "0.9.124"


def graphify_command() -> list[str]:
    """Run the pinned graphify CLI from PATH, or through uvx when it is absent."""
    installed = shutil.which("graphify")
    if installed:
        return [installed]
    return ["uvx", "--from", f"graphifyy[mcp]=={GRAPHIFY_VERSION}", "graphify"]


GRAPHIFY = graphify_command()

NODES = [
    {
        "id": "pkg_a_alpha",
        "label": "alpha",
        "file_type": "code",
        "source_file": "pkg/a.py",
    },
    {
        "id": "pkg_b_beta",
        "label": "beta",
        "file_type": "code",
        "source_file": "pkg/b.py",
    },
    {
        "id": "pkg_c_gamma",
        "label": "gamma",
        "file_type": "code",
        "source_file": "pkg/c.py",
    },
    {
        "id": "pkg_d_delta",
        "label": "delta",
        "file_type": "code",
        "source_file": "pkg/d.py",
    },
    {
        "id": "pkg_e_epsilon",
        "label": "epsilon",
        "file_type": "code",
        "source_file": "pkg/e.py",
    },
    {
        "id": "dup_one",
        "label": "Ambig",
        "file_type": "code",
        "source_file": "pkg/one.py",
    },
    {
        "id": "dup_two",
        "label": "Ambig",
        "file_type": "code",
        "source_file": "pkg/two.py",
    },
]
LINKS = [
    {
        "source": "pkg_a_alpha",
        "target": "pkg_b_beta",
        "relation": "calls",
        "context": "call",
        "confidence": "EXTRACTED",
    },
    {
        "source": "pkg_a_alpha",
        "target": "pkg_c_gamma",
        "relation": "references",
        "context": "parameter_type",
        "confidence": "EXTRACTED",
    },
    {
        "source": "pkg_b_beta",
        "target": "pkg_d_delta",
        "relation": "calls",
        "context": "call",
        "confidence": "EXTRACTED",
    },
    {
        "source": "pkg_c_gamma",
        "target": "pkg_e_epsilon",
        "relation": "calls",
        "context": "call",
        "confidence": "INFERRED",
    },
]


@pytest.fixture
def graph(tmp_path: Path) -> Path:
    path = tmp_path / "graph.json"
    path.write_text(json.dumps({"nodes": NODES, "links": LINKS}), encoding="utf-8")
    return path


def query(graph: Path, question: str, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [*GRAPHIFY, "query", question, "--graph", str(graph), *args],
        capture_output=True,
        text=True,
        check=False,
    )


def found_labels(output: str) -> set[str]:
    return set(re.findall(r"^NODE (\S+)", output, flags=re.MULTILINE))


def test_seed_depth_one_returns_direct_neighbors_only(graph: Path) -> None:
    result = query(graph, "alpha", "--seed", "pkg/a.py::alpha", "--depth", "1")

    assert result.returncode == 0
    assert found_labels(result.stdout) == {"alpha", "beta", "gamma"}


def test_seed_depth_two_adds_second_hop(graph: Path) -> None:
    result = query(graph, "alpha", "--seed", "pkg/a.py::alpha", "--depth", "2")

    assert found_labels(result.stdout) == {"alpha", "beta", "gamma", "delta", "epsilon"}


def test_context_call_follows_only_call_edges(graph: Path) -> None:
    result = query(
        graph, "alpha", "--seed", "pkg/a.py::alpha", "--depth", "2", "--context", "call"
    )

    assert found_labels(result.stdout) == {"alpha", "beta", "delta"}


def test_context_that_does_not_match_returns_only_the_seed(graph: Path) -> None:
    result = query(
        graph,
        "alpha",
        "--seed",
        "pkg/a.py::alpha",
        "--depth",
        "2",
        "--context",
        "return_type",
    )

    assert found_labels(result.stdout) == {"alpha"}


def test_ambiguous_word_exits_three_and_lists_paths(graph: Path) -> None:
    result = query(graph, "Ambig")

    assert result.returncode == 3
    assert "pkg/one.py" in result.stdout and "pkg/two.py" in result.stdout


def test_path_symbol_seed_resolves_an_ambiguous_label(graph: Path) -> None:
    result = query(graph, "Ambig", "--seed", "pkg/two.py::Ambig", "--depth", "1")

    assert result.returncode == 0
    assert found_labels(result.stdout) == {"Ambig"}


def test_small_budget_truncates_and_says_how_much_is_missing(graph: Path) -> None:
    result = query(
        graph, "alpha", "--seed", "pkg/a.py::alpha", "--depth", "2", "--budget", "40"
    )

    report = re.search(r"TRUNCATED: showing (\d+) of (\d+) nodes", result.stdout)

    assert report is not None
    shown, total = int(report.group(1)), int(report.group(2))
    assert total == 5
    assert shown == len(found_labels(result.stdout)) < total
    assert "raise the token budget to" in result.stdout


REAL_GRAPH = (
    Path(__file__).resolve().parents[3]
    / ".score-local"
    / "repo-graphs"
    / "communication"
    / "graph.json"
)
REAL_SEED = "score/mw/com/rust/score_com_concept/concept.rs::Subscription"


@pytest.mark.skipif(not REAL_GRAPH.is_file(), reason="fetched repo graph not present")
def test_depth_one_on_a_real_graph_matches_the_edge_list(tmp_path: Path) -> None:
    data = json.loads(REAL_GRAPH.read_text(encoding="utf-8"))
    by_id = {node["id"]: node for node in data["nodes"]}
    seed = next(
        node
        for node in data["nodes"]
        if f"{node.get('source_file')}::{node['label']}" == REAL_SEED
    )
    neighbors = {
        by_id[link["target"] if link["source"] == seed["id"] else link["source"]][
            "label"
        ]
        for link in data["links"]
        if seed["id"] in (link["source"], link["target"])
    }
    graph = tmp_path / "graph.json"
    graph.write_text(json.dumps(data), encoding="utf-8")

    result = query(graph, seed["label"], "--seed", REAL_SEED, "--depth", "1")

    assert result.returncode == 0
    assert "TRUNCATED" not in result.stdout
    assert found_labels(result.stdout) == neighbors | {seed["label"]}
