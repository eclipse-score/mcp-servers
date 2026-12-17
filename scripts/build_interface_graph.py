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

"""Build a module interface graph from a local checkout.

Modules are the top-level directories under ``score/`` (C++, public ``.h``
headers) or the crates under ``src/`` (Rust, ``pub`` items). Each public type
becomes a node contained in its module; module-to-module includes or ``use``
statements become ``depends`` edges. Output uses the codegraph JSON shape read
by ``graph_index.read_source``.

Usage:
    python scripts/build_interface_graph.py --repo ~/baselibs --name baselibs \
        --out .score-local/interfaces/baselibs.json
"""

import argparse
import json
import re
from pathlib import Path

CPP_TYPE = re.compile(
    r"^\s*(?:template\s*<[^>]*>\s*)?(class|struct|enum(?:\s+class)?)\s+(\w+)\s*(?:final\s*)?[{:]"
)
CPP_INCLUDE = re.compile(r'#include\s+"score/([^/"]+)/')
RUST_ITEM = re.compile(r"^pub\s+(?:unsafe\s+)?(struct|enum|trait|fn|type)\s+(\w+)")
RUST_USE = re.compile(r"\buse\s+([a-zA-Z_][\w]*)::")
SKIP_PARTS = {
    "test",
    "tests",
    "mock",
    "mocks",
    "examples",
    "example",
    "benches",
    "detail",
}


def cpp_modules(repo: Path) -> dict[str, dict]:
    modules: dict[str, dict] = {}
    for header in sorted((repo / "score").rglob("*.h")):
        rel = header.relative_to(repo)
        parts = rel.parts
        if SKIP_PARTS & set(parts) or "test" in header.stem or len(parts) < 3:
            continue
        module = parts[1]
        entry = modules.setdefault(module, {"files": [], "types": [], "deps": set()})
        entry["files"].append(str(rel))
        text = header.read_text(encoding="utf-8", errors="replace")
        for line in text.splitlines():
            match = CPP_TYPE.match(line)
            if match:
                kind = match.group(1).split()[0]
                entry["types"].append((kind, match.group(2), str(rel)))
            inc = CPP_INCLUDE.search(line)
            if inc and inc.group(1) != module:
                entry["deps"].add(inc.group(1))
    return modules


def rust_modules(repo: Path) -> dict[str, dict]:
    crates = {}
    for manifest in sorted((repo / "src").glob("*/Cargo.toml")):
        name = manifest.parent.name
        crates[name.replace("-", "_")] = name
    modules: dict[str, dict] = {}
    for crate_key, crate in crates.items():
        entry = {"files": [], "types": [], "deps": set()}
        for source in sorted((repo / "src" / crate).rglob("*.rs")):
            if "tests" in source.parts or "examples" in source.parts:
                continue
            rel = str(source.relative_to(repo))
            entry["files"].append(rel)
            for line in source.read_text(
                encoding="utf-8", errors="replace"
            ).splitlines():
                match = RUST_ITEM.match(line)
                if match:
                    entry["types"].append((match.group(1), match.group(2), rel))
                use = RUST_USE.search(line)
                if use and use.group(1) in crates and use.group(1) != crate_key:
                    entry["deps"].add(crates[use.group(1)])
        modules[crate] = entry
    return modules


def build(repo: Path, name: str) -> dict:
    modules = cpp_modules(repo) if (repo / "score").is_dir() else rust_modules(repo)
    nodes = []
    edges = []
    for module, entry in sorted(modules.items()):
        if not entry["types"] and not entry["deps"]:
            continue
        module_id = f"{name}:{module}"
        nodes.append(
            {
                "id": module_id,
                "label": module,
                "file_type": "module",
                "source_file": "",
                "community_name": module,
            }
        )
        for kind, type_name, source in entry["types"]:
            type_id = f"{module_id}::{type_name}"
            nodes.append(
                {
                    "id": type_id,
                    "label": type_name,
                    "file_type": kind,
                    "source_file": source,
                    "community_name": module,
                }
            )
            edges.append(
                {"source": module_id, "target": type_id, "relation": "contains"}
            )
        for dep in sorted(entry["deps"]):
            if dep in modules:
                edges.append(
                    {
                        "source": module_id,
                        "target": f"{name}:{dep}",
                        "relation": "depends",
                    }
                )
    kept = {n["id"] for n in nodes}
    edges = [e for e in edges if e["source"] in kept and e["target"] in kept]
    return {"nodes": nodes, "links": edges}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, required=True)
    parser.add_argument("--name", required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()

    graph = build(args.repo.expanduser().resolve(), args.name)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(graph, indent=2), encoding="utf-8")
    modules = sum(1 for n in graph["nodes"] if n["file_type"] == "module")
    types = len(graph["nodes"]) - modules
    print(f"Modules: {modules}, types: {types}, edges: {len(graph['links'])}")
    print(f"Wrote: {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
