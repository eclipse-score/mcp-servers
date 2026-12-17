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

"""Fetch the nightly module graphs published by central-graphs.yml from ghcr.io.

Each module's ``main`` artifact is pulled with ORAS and unpacked into
``<out>/<module>/`` (graph.json, interfaces.json, metadata.json). Modules that
fail to pull are skipped with a warning; the others are still written.

Usage:
    python scripts/fetch_repo_graphs.py modules.json
"""

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from graph_targets import targets

GRAPH_REPOSITORY = "ghcr.io/eclipse-score/mcp-servers/graphs"
REPO_ROOT = Path(__file__).resolve().parents[1]


def fetch_module(name: str, out: Path) -> bool:
    with tempfile.TemporaryDirectory() as tmp:
        pulled = subprocess.run(
            ["oras", "pull", f"{GRAPH_REPOSITORY}/{name}:main", "-o", tmp],
            capture_output=True,
            text=True,
        )
        if pulled.returncode != 0:
            print(f"skipping {name}: {pulled.stderr.strip()}", file=sys.stderr)
            return False
        destination = out / name
        shutil.rmtree(destination, ignore_errors=True)
        destination.mkdir(parents=True)
        subprocess.run(
            ["tar", "-xzf", str(Path(tmp) / "graph.tar.gz"), "-C", str(destination)],
            check=True,
        )
    print(f"fetched {name}")
    return True


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("modules", type=Path)
    parser.add_argument("--group", action="append", default=[])
    parser.add_argument(
        "--out", type=Path, default=REPO_ROOT / ".score-local" / "repo-graphs"
    )
    args = parser.parse_args()

    data = json.loads(args.modules.read_text(encoding="utf-8"))
    selected = targets(data, args.group or ["target_sw"])
    args.out.mkdir(parents=True, exist_ok=True)
    fetched = [m["name"] for m in selected if fetch_module(m["name"], args.out)]
    print(f"Fetched {len(fetched)} of {len(selected)} module graphs into {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
