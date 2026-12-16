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

"""Export the graph explorer as a static site (for GitHub Pages).

Writes ``index.html`` plus ``data/artifacts.json`` and one view file per folder
under ``data/<artifact>/`` for each artifact whose graph file exists. Learning
observations are never exported.

Usage:
    python scripts/build_explorer_site.py --out _site/explorer
"""

import argparse
import json
import shutil
import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))

import graph_explorer as explorer  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()

    out = args.out
    data = out / "data"
    data.mkdir(parents=True, exist_ok=True)

    index = explorer.load_index()
    artifacts = []
    for artifact_id, entry in index["artifacts"].items():
        if not explorer.has_graph_data(entry):
            continue
        nodes, edges = explorer.read_subgraph(index, artifact_id)
        for group, builder in (
            ("folders", explorer.build_views),
            ("communities", explorer.build_community_views),
        ):
            views = builder(nodes, edges)
            folder = data / artifact_id / group
            folder.mkdir(parents=True, exist_ok=True)
            for path, view in views.items():
                (folder / f"{explorer.view_key(path)}.json").write_text(
                    json.dumps(view), encoding="utf-8"
                )
        artifacts.append(
            {
                "id": artifact_id,
                "kind": entry.get("kind"),
                "repository": entry.get("repository"),
                "description": entry.get("description"),
                "category": explorer.artifact_category(entry),
            }
        )
    (data / "artifacts.json").write_text(json.dumps(artifacts), encoding="utf-8")

    html = explorer.EXPLORER_HTML.replace(
        "const STATIC_MODE = false;", "const STATIC_MODE = true;", 1
    )
    (out / "index.html").write_text(html, encoding="utf-8")
    vendor = out / "vendor"
    vendor.mkdir(exist_ok=True)
    shutil.copy(
        SCRIPTS / "vendor" / "vis-network.min.js", vendor / "vis-network.min.js"
    )
    print(f"Exported {len(artifacts)} artifacts to {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
