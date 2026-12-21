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

"""Smoke-check the stdio MCP servers in packages/.

For each local server this starts the process, performs the MCP initialize
handshake, lists its tools, and compares the tool names with the package's
mcp.yml. The tracked files are then scanned for hardcoded secrets.

Exits 1 on the first failed check group so CI reports every problem at once.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ruamel.yaml import YAML

ROOT = Path(__file__).resolve().parent.parent
PROTOCOL_VERSION = "2024-11-05"
STARTUP_TIMEOUT_SECONDS = 30
MAX_SCANNED_BYTES = 1_000_000
# This file and its test contain the secret patterns themselves.
SCAN_EXCLUDED = {"scripts/mcp_smoke.py", "tests/test_mcp_smoke.py"}

# Packages that cannot be started from this checkout. Each needs a reason, so a
# new package with mcp.yml cannot be skipped silently.
EXTERNAL_SERVERS = {
    "graphify-codegraph": "starts the external graphify CLI through uvx",
}


@dataclass(frozen=True)
class LocalServer:
    package: str
    argv: tuple[str, ...]
    pythonpath: tuple[str, ...]


LOCAL_SERVERS = (
    LocalServer("apm-setup", ("-m", "apm_setup.serve"), ("src",)),
    LocalServer("context-discipline", ("src/context_discipline_mcp.py",), ("src",)),
    LocalServer("sdlc-harness", ("src/serve.py",), ("src",)),
)

SECRET_PATTERNS = {
    "AWS access key id": re.compile(r"AKIA[0-9A-Z]{16}"),
    "GitHub token": re.compile(r"gh[pousr]_[A-Za-z0-9]{36,}"),
    "private key block": re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    "Slack token": re.compile(r"xox[abprs]-[A-Za-z0-9-]{10,}"),
    "hardcoded credential": re.compile(
        r"""(?i)(api[_-]?key|secret|token|password)\s*[:=]\s*"""
        r"""['"][A-Za-z0-9_\-/+=]{16,}['"]"""
    ),
}
# Fake values used by tests to prove the validators reject secrets. Matching
# exact text keeps real secrets in the same files detectable.
ALLOWED_SECRET_TEXT = frozenset({"AKIAFAKEFAKEFAKEFAKE"})


def build_request(
    request_id: int | None, method: str, params: dict[str, Any] | None = None
) -> str:
    message: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
    if request_id is not None:
        message["id"] = request_id
    if params is not None:
        message["params"] = params
    return json.dumps(message) + "\n"


def handshake_payload() -> str:
    return (
        build_request(
            1,
            "initialize",
            {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": "mcp-smoke", "version": "0"},
            },
        )
        + build_request(None, "notifications/initialized")
        + build_request(2, "tools/list", {})
    )


def parse_responses(stdout: str) -> dict[int, dict[str, Any]]:
    responses: dict[int, dict[str, Any]] = {}
    for line in stdout.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            message = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(message.get("id"), int):
            responses[message["id"]] = message
    return responses


def check_initialize(response: dict[str, Any] | None) -> list[str]:
    if response is None:
        return ["no response to initialize"]
    if "error" in response:
        return [f"initialize returned an error: {response['error']}"]
    result = response.get("result")
    if not isinstance(result, dict) or "protocolVersion" not in result:
        return ["initialize result has no protocolVersion"]
    return []


def check_tools(response: dict[str, Any] | None, manifest_tools: set[str]) -> list[str]:
    if response is None:
        return ["no response to tools/list"]
    if "error" in response:
        return [f"tools/list returned an error: {response['error']}"]
    tools = (response.get("result") or {}).get("tools")
    if not isinstance(tools, list) or not tools:
        return ["tools/list returned no tools"]

    errors: list[str] = []
    listed: set[str] = set()
    for tool in tools:
        name = tool.get("name") if isinstance(tool, dict) else None
        if not isinstance(name, str) or not name:
            errors.append("a listed tool has no name")
            continue
        listed.add(name)
        if not str(tool.get("description") or "").strip():
            errors.append(f"tool '{name}' has no description")
        schema = tool.get("inputSchema")
        if not isinstance(schema, dict) or schema.get("type") != "object":
            errors.append(f"tool '{name}' has no object inputSchema")

    for name in sorted(manifest_tools - listed):
        errors.append(f"tool '{name}' is in mcp.yml but not listed by the server")
    for name in sorted(listed - manifest_tools):
        errors.append(f"tool '{name}' is listed by the server but not in mcp.yml")
    return errors


def manifest_tool_names(manifest: Path) -> set[str]:
    data = YAML(typ="safe").load(manifest.read_text(encoding="utf-8")) or {}
    tools = data.get("tools") or []
    return {
        str(tool["name"]) for tool in tools if isinstance(tool, dict) and "name" in tool
    }


def run_server(server: LocalServer, root: Path) -> tuple[list[str], str]:
    package_dir = root / "packages" / server.package
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join(
        str(package_dir / entry) for entry in server.pythonpath
    )
    try:
        completed = subprocess.run(
            [sys.executable, *server.argv],
            cwd=package_dir,
            env=env,
            input=handshake_payload(),
            capture_output=True,
            text=True,
            timeout=STARTUP_TIMEOUT_SECONDS,
            check=False,
        )
    except subprocess.TimeoutExpired as error:
        stdout = error.stdout or ""
        if isinstance(stdout, bytes):
            stdout = stdout.decode("utf-8", errors="replace")
        responses = parse_responses(stdout)
        errors = [f"server did not exit within {STARTUP_TIMEOUT_SECONDS}s"]
        return errors + check_initialize(responses.get(1)), "timeout"

    responses = parse_responses(completed.stdout)
    errors = check_initialize(responses.get(1))
    manifest_tools = manifest_tool_names(package_dir / "mcp.yml")
    errors += check_tools(responses.get(2), manifest_tools)
    detail = completed.stderr.strip().splitlines()[-1:] if errors else []
    return errors, " ".join(detail)


def tracked_files(root: Path) -> list[Path]:
    completed = subprocess.run(
        ["git", "ls-files", "-z"],
        cwd=root,
        capture_output=True,
        check=True,
    )
    names = [name for name in completed.stdout.decode("utf-8").split("\0") if name]
    return [root / name for name in names if name not in SCAN_EXCLUDED]


def scan_text(relative: str, text: str) -> list[str]:
    findings: list[str] = []
    for label, pattern in SECRET_PATTERNS.items():
        for match in pattern.finditer(text):
            if match.group(0) in ALLOWED_SECRET_TEXT:
                continue
            line = text.count("\n", 0, match.start()) + 1
            findings.append(f"{relative}:{line}: possible {label}")
    return findings


def scan_secrets(root: Path) -> list[str]:
    findings: list[str] = []
    for path in tracked_files(root):
        if not path.is_file() or path.stat().st_size > MAX_SCANNED_BYTES:
            continue
        raw = path.read_bytes()
        if b"\0" in raw:
            continue
        relative = path.relative_to(root).as_posix()
        findings += scan_text(relative, raw.decode("utf-8", errors="replace"))
    return findings


def check_coverage(root: Path) -> list[str]:
    """Every package with mcp.yml must be a local server or an explicit exclusion."""
    local = {server.package for server in LOCAL_SERVERS}
    problems: list[str] = []
    for manifest in sorted((root / "packages").glob("*/mcp.yml")):
        package = manifest.parent.name
        if package not in local and package not in EXTERNAL_SERVERS:
            problems.append(
                f"packages/{package}/mcp.yml has no smoke entry; add it to "
                "LOCAL_SERVERS or EXTERNAL_SERVERS"
            )
    return problems


def main() -> int:
    failed = False

    print("Checking coverage of MCP manifests")
    for problem in check_coverage(ROOT):
        print(f"  FAIL {problem}")
        failed = True

    print("Checking local MCP servers")
    for server in LOCAL_SERVERS:
        errors, detail = run_server(server, ROOT)
        if errors:
            failed = True
            print(f"  FAIL {server.package}")
            for error in errors:
                print(f"    - {error}")
            if detail:
                print(f"    stderr: {detail}")
        else:
            print(f"  ok   {server.package}")
    for package, reason in sorted(EXTERNAL_SERVERS.items()):
        print(f"  skip {package}: {reason}")

    print("Scanning tracked files for hardcoded secrets")
    findings = scan_secrets(ROOT)
    for finding in findings:
        print(f"  FAIL {finding}")
    failed = failed or bool(findings)
    if not findings:
        print("  ok   no findings")

    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
