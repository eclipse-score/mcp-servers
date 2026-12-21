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
from pathlib import Path

import mcp_smoke

GOOD_TOOL = {
    "name": "query",
    "description": "Query things.",
    "inputSchema": {"type": "object", "properties": {}},
}


def test_handshake_payload_orders_initialize_before_tools_list() -> None:
    lines = mcp_smoke.handshake_payload().splitlines()
    methods = [json.loads(line)["method"] for line in lines]
    assert methods == ["initialize", "notifications/initialized", "tools/list"]


def test_parse_responses_keeps_only_json_with_ids() -> None:
    stdout = (
        "server log line\n"
        '{"jsonrpc": "2.0", "id": 1, "result": {"protocolVersion": "x"}}\n'
        '{"jsonrpc": "2.0", "method": "notifications/message"}\n'
        "{not json\n"
    )
    responses = mcp_smoke.parse_responses(stdout)
    assert set(responses) == {1}


def test_initialize_without_protocol_version_fails() -> None:
    assert mcp_smoke.check_initialize({"id": 1, "result": {}}) == [
        "initialize result has no protocolVersion"
    ]
    assert mcp_smoke.check_initialize(None) == ["no response to initialize"]


def test_tools_matching_manifest_pass() -> None:
    response = {"id": 2, "result": {"tools": [GOOD_TOOL]}}
    assert mcp_smoke.check_tools(response, {"query"}) == []


def test_tool_schema_and_manifest_drift_are_reported() -> None:
    bad_schema = {
        "name": "query",
        "description": "",
        "inputSchema": {"type": "array"},
    }
    response = {
        "id": 2,
        "result": {
            "tools": [
                bad_schema,
                {
                    "name": "extra",
                    "description": "x",
                    "inputSchema": {"type": "object"},
                },
            ]
        },
    }
    errors = mcp_smoke.check_tools(response, {"query", "missing"})
    assert "tool 'query' has no description" in errors
    assert "tool 'query' has no object inputSchema" in errors
    assert "tool 'missing' is in mcp.yml but not listed by the server" in errors
    assert "tool 'extra' is listed by the server but not in mcp.yml" in errors


def test_manifest_tool_names_are_read_from_mcp_yml(tmp_path: Path) -> None:
    manifest = tmp_path / "mcp.yml"
    manifest.write_text(
        "name: demo\ntools:\n  - name: query\n  - name: write\n", encoding="utf-8"
    )
    assert mcp_smoke.manifest_tool_names(manifest) == {"query", "write"}


def test_secret_scan_reports_real_looking_keys() -> None:
    text = 'key = "AKIA' + "Q7X3M9ZB2D5R8T4W" + '"\n'
    findings = mcp_smoke.scan_text("config.py", text)
    assert findings == ["config.py:1: possible AWS access key id"]


def test_secret_scan_allows_listed_fake_values() -> None:
    fake = 'value = "' + "AKIAFAKEFAKEFAKEFAKE" + '"\n'
    assert mcp_smoke.scan_text("tests/test_x.py", fake) == []


def test_secret_scan_reports_hardcoded_credentials() -> None:
    text = "api_key = 'abcdefghijklmnop1234'\n"
    findings = mcp_smoke.scan_text("app.py", text)
    assert any("hardcoded credential" in finding for finding in findings)


def test_coverage_requires_every_manifest_to_be_listed(tmp_path: Path) -> None:
    listed = mcp_smoke.LOCAL_SERVERS[0].package
    (tmp_path / "packages" / listed).mkdir(parents=True)
    (tmp_path / "packages" / listed / "mcp.yml").write_text("name: x\n")
    (tmp_path / "packages" / "unlisted").mkdir()
    (tmp_path / "packages" / "unlisted" / "mcp.yml").write_text("name: x\n")
    problems = mcp_smoke.check_coverage(tmp_path)
    assert len(problems) == 1
    assert "packages/unlisted/mcp.yml" in problems[0]
