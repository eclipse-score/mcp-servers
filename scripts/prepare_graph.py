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

"""Prune external stub nodes from a graphify graph.json, then re-cluster it.

A code node is an external stub when it has no source file and no edge from a
file or class defines it (contains, defines or method). Stubs such as std
headers or test-framework bases only glue unrelated code together, so they are
removed before graphify's clustering runs. The graph is rewritten in place.

Usage:
    python scripts/prepare_graph.py graphify-out/graph.json
"""

import argparse
import json
import shutil
import subprocess
import tempfile
from pathlib import Path

DEFINING_RELATIONS = {"contains", "defines", "method"}


def prune(data: dict) -> dict:
    links = data.get("links", [])
    defined = {
        link["target"] for link in links if link["relation"] in DEFINING_RELATIONS
    }
    stubs = {
        node["id"]
        for node in data["nodes"]
        if node.get("file_type") == "code"
        and not node.get("source_file")
        and node["id"] not in defined
    }
    data["nodes"] = [node for node in data["nodes"] if node["id"] not in stubs]
    data["links"] = [
        link
        for link in links
        if link["source"] not in stubs and link["target"] not in stubs
    ]
    return data


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("graph", type=Path)
    args = parser.parse_args()

    data = json.loads(args.graph.read_text(encoding="utf-8"))
    before = len(data["nodes"])
    data = prune(data)
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        (work / "graph.json").write_text(json.dumps(data), encoding="utf-8")
        subprocess.run(
            [
                "graphify",
                "cluster-only",
                str(work),
                "--graph",
                str(work / "graph.json"),
                "--no-viz",
                "--no-label",
            ],
            check=True,
        )
        clustered = work / "graphify-out"
        shutil.copy(clustered / "graph.json", args.graph)
        report = clustered / "GRAPH_REPORT.md"
        if report.is_file():
            shutil.copy(report, args.graph.parent / "GRAPH_REPORT.md")
    print(
        f"Pruned {before - len(data['nodes'])} stub nodes, {len(data['nodes'])} remain"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
