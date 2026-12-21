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

"""Build the eclipse-score AI artifact catalog.

Searches the organization's repositories for agent skills (SKILL.md) and MCP
configs (mcp.yml, mcp.json), records the latest commit for each artifact, and
classifies each one without blocking teams:

- unreviewed: not referenced from apm.yml or apm-policy.yml
- stale: last commit is older than STALE_AFTER_DAYS (or unknown)

Writes catalog/inventory.json and catalog/inventory.md. Requires GITHUB_TOKEN
with read access to the organization's repositories.
"""

from __future__ import annotations

import argparse
import base64
import datetime as dt
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from ruamel.yaml import YAML

API = "https://api.github.com"
ORG = "eclipse-score"
STALE_AFTER_DAYS = 90
# Code search returns at most 1,000 results per query; 100 is the page size limit.
SEARCH_PAGE_SIZE = 100
SEARCH_RESULT_CAP = 1000
SEARCHES = (
    ("skill", "filename:SKILL.md"),
    ("mcp", "filename:mcp.yml"),
    ("mcp", "filename:mcp.json"),
)
MAX_ATTEMPTS = 5
MAX_BACKOFF_SECONDS = 900
THIS_REPO = "mcp-servers"
MANIFEST_FILES = ("apm.yml", "apm-policy.yml")


@dataclass
class Artifact:
    kind: str
    repo: str
    path: str
    name: str
    description: str
    last_commit_sha: str | None
    last_commit_date: str | None
    listed: bool
    unreviewed: bool
    stale: bool


class GitHub:
    def __init__(self, token: str) -> None:
        self._token = token

    def get(self, path: str, params: dict[str, str | int] | None = None) -> Any:
        query = f"?{urllib.parse.urlencode(params)}" if params else ""
        request = urllib.request.Request(
            f"{API}{path}{query}",
            headers={
                "Accept": "application/vnd.github+json",
                "Authorization": f"Bearer {self._token}",
                "X-GitHub-Api-Version": "2022-11-28",
            },
        )
        for attempt in range(1, MAX_ATTEMPTS + 1):
            try:
                with urllib.request.urlopen(request, timeout=60) as response:
                    return json.load(response)
            except urllib.error.HTTPError as error:
                if error.code == 404:
                    return None
                if error.code not in (403, 429) or attempt == MAX_ATTEMPTS:
                    raise
                if not _is_rate_limited(error):
                    raise
                time.sleep(_backoff_seconds(error, attempt))
        raise RuntimeError("unreachable")


def _is_rate_limited(error: urllib.error.HTTPError) -> bool:
    headers = error.headers
    return (
        headers.get("x-ratelimit-remaining") == "0"
        or headers.get("retry-after") is not None
    )


def _backoff_seconds(error: urllib.error.HTTPError, attempt: int) -> float:
    retry_after = error.headers.get("retry-after")
    if retry_after is not None:
        return min(float(retry_after), MAX_BACKOFF_SECONDS)
    return min(2.0**attempt * 10, MAX_BACKOFF_SECONDS)


def search_artifacts(gh: GitHub) -> tuple[dict[tuple[str, str], str], list[str]]:
    """Return {(repo, path): kind} and the queries whose results were truncated."""
    found: dict[tuple[str, str], str] = {}
    truncated: list[str] = []
    for kind, qualifier in SEARCHES:
        query = f"org:{ORG} {qualifier}"
        page = 1
        fetched = 0
        while True:
            result = gh.get(
                "/search/code",
                {"q": query, "per_page": SEARCH_PAGE_SIZE, "page": page},
            )
            items = result.get("items", [])
            for item in items:
                key = (item["repository"]["name"], item["path"])
                found.setdefault(key, kind)
            fetched += len(items)
            if len(items) < SEARCH_PAGE_SIZE or fetched >= SEARCH_RESULT_CAP:
                break
            page += 1
        if result.get("total_count", 0) > SEARCH_RESULT_CAP:
            truncated.append(query)
    return found, truncated


def latest_commit(gh: GitHub, repo: str, path: str) -> tuple[str | None, str | None]:
    commits = gh.get(
        f"/repos/{ORG}/{repo}/commits",
        {"path": path, "per_page": 1},
    )
    if not commits:
        return None, None
    head = commits[0]
    return head["sha"], head["commit"]["committer"]["date"]


def read_text_file(gh: GitHub, repo: str, path: str) -> str | None:
    content = gh.get(f"/repos/{ORG}/{repo}/contents/{urllib.parse.quote(path)}")
    if not content or content.get("encoding") != "base64":
        return None
    return base64.b64decode(content["content"]).decode("utf-8", errors="replace")


def parse_skill_metadata(text: str) -> dict[str, Any]:
    if not text.startswith("---\n"):
        return {}
    end = text.find("\n---", 3)
    if end == -1:
        return {}
    data = YAML(typ="safe").load(text[4:end])
    return data if isinstance(data, dict) else {}


def parse_manifest_metadata(kind: str, path: str, text: str) -> dict[str, Any]:
    if kind == "skill":
        return parse_skill_metadata(text)
    if path.endswith(".yml"):
        data = YAML(typ="safe").load(text)
        return data if isinstance(data, dict) else {}
    return {}


def package_dir(path: str) -> str | None:
    parts = path.split("/")
    if len(parts) >= 3 and parts[0] == "packages":
        return f"packages/{parts[1]}"
    return None


def is_listed(repo: str, path: str, manifest_texts: list[str]) -> bool:
    """Whether apm.yml or apm-policy.yml references this artifact.

    Artifacts in this repository are listed when their package directory appears
    as a source. Artifacts in other repositories are listed when the manifests
    reference the repository.
    """
    if repo == THIS_REPO:
        directory = package_dir(path)
        return directory is not None and any(
            directory in text for text in manifest_texts
        )
    return any(f"{ORG}/{repo}" in text for text in manifest_texts)


def classify(
    last_commit_date: str | None, listed: bool, now: dt.datetime
) -> tuple[bool, bool]:
    unreviewed = not listed
    if last_commit_date is None:
        return unreviewed, True
    committed = dt.datetime.fromisoformat(last_commit_date.replace("Z", "+00:00"))
    stale = now - committed > dt.timedelta(days=STALE_AFTER_DAYS)
    return unreviewed, stale


def build_artifact(
    gh: GitHub,
    repo: str,
    path: str,
    kind: str,
    manifest_texts: list[str],
    now: dt.datetime,
) -> Artifact:
    sha, date = latest_commit(gh, repo, path)
    text = read_text_file(gh, repo, path) or ""
    try:
        metadata = parse_manifest_metadata(kind, path, text)
    except Exception:
        metadata = {}
    default_name = Path(path).parent.name if kind == "skill" else repo
    name = str(metadata.get("name") or default_name)
    description = str(metadata.get("description") or "")
    listed = is_listed(repo, path, manifest_texts)
    unreviewed, stale = classify(date, listed, now)
    return Artifact(
        kind=kind,
        repo=repo,
        path=path,
        name=name,
        description=description,
        last_commit_sha=sha,
        last_commit_date=date,
        listed=listed,
        unreviewed=unreviewed,
        stale=stale,
    )


def render_markdown(
    artifacts: list[Artifact], generated_at: str, truncated: list[str]
) -> str:
    unreviewed = sum(1 for item in artifacts if item.unreviewed)
    stale = sum(1 for item in artifacts if item.stale)
    lines = [
        "# AI artifact inventory",
        "",
        f"Generated {generated_at} for `{ORG}`.",
        "",
        f"- Artifacts: {len(artifacts)}",
        f"- Unreviewed (not listed in apm.yml or apm-policy.yml): {unreviewed}",
        f"- Stale (no commit in {STALE_AFTER_DAYS} days or more): {stale}",
    ]
    if truncated:
        lines.append(
            "- Warning: search results were truncated for: "
            + ", ".join(f"`{query}`" for query in truncated)
        )
    lines += [
        "",
        "| Kind | Repository | Path | Name | Last commit "
        "| Listed | Unreviewed | Stale |",
        "| ---- | ---------- | ---- | ---- | ----------- "
        "| ------ | ---------- | ----- |",
    ]
    for item in artifacts:
        last = (item.last_commit_date or "unknown")[:10]
        lines.append(
            f"| {item.kind} | {item.repo} | `{item.path}` | {item.name} | {last} | "
            f"{_mark(item.listed)} | {_mark(item.unreviewed)} | {_mark(item.stale)} |"
        )
    return "\n".join(lines) + "\n"


def _mark(value: bool) -> str:
    return "yes" if value else "no"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out-dir", type=Path, default=Path("catalog"))
    parser.add_argument(
        "--manifest",
        type=Path,
        action="append",
        default=None,
        help="APM manifest to check for listings (repeatable)",
    )
    parser.add_argument("--this-repo", default=THIS_REPO)
    args = parser.parse_args(argv)

    token = os.environ.get("GITHUB_TOKEN", "")
    if not token:
        print("GITHUB_TOKEN is required", file=sys.stderr)
        return 2

    manifests = args.manifest or [Path(name) for name in MANIFEST_FILES]
    manifest_texts = [
        path.read_text(encoding="utf-8") for path in manifests if path.exists()
    ]

    gh = GitHub(token)
    now = dt.datetime.now(dt.UTC)
    found, truncated = search_artifacts(gh)

    artifacts: list[Artifact] = []
    for (repo, path), kind in sorted(found.items()):
        artifacts.append(build_artifact(gh, repo, path, kind, manifest_texts, now))

    generated_at = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    catalog = {
        "generated_at": generated_at,
        "organization": ORG,
        "stale_after_days": STALE_AFTER_DAYS,
        "truncated_queries": truncated,
        "artifacts": [asdict(item) for item in artifacts],
    }
    args.out_dir.mkdir(parents=True, exist_ok=True)
    (args.out_dir / "inventory.json").write_text(
        json.dumps(catalog, indent=2) + "\n", encoding="utf-8"
    )
    (args.out_dir / "inventory.md").write_text(
        render_markdown(artifacts, generated_at, truncated), encoding="utf-8"
    )
    unreviewed = sum(1 for item in artifacts if item.unreviewed)
    stale = sum(1 for item in artifacts if item.stale)
    print(
        f"Inventoried {len(artifacts)} artifact(s): "
        f"{unreviewed} unreviewed, {stale} stale."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
