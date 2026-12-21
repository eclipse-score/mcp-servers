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

Lists every non-fork repository in the organization, reads each default-branch
file tree, and records agent skills (SKILL.md) and MCP configs (mcp.yml,
mcp.json). For each artifact it records the latest commit, name and description.
Artifacts are classified without blocking teams:

- unreviewed: not referenced from apm.yml or apm-policy.yml
- stale: last commit is older than STALE_AFTER_DAYS (or unknown)

Writes catalog/inventory.json and catalog/inventory.md. Works with the default
GITHUB_TOKEN of a workflow, because it only reads public repository content.
"""

from __future__ import annotations

import argparse
import base64
import datetime as dt
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Iterable
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from ruamel.yaml import YAML

API = "https://api.github.com"
ORG = "eclipse-score"
STALE_AFTER_DAYS = 90
PAGE_SIZE = 100
MAX_ATTEMPTS = 5
MAX_BACKOFF_SECONDS = 900
THIS_REPO = "mcp-servers"
MANIFEST_FILES = ("apm.yml", "apm-policy.yml")
ARTIFACT_KINDS = {"SKILL.md": "skill", "mcp.yml": "mcp", "mcp.json": "mcp"}
SKIPPED_DIR_NAMES = {"evals", "node_modules", ".git"}
RELEASE_TAG_RE = re.compile(r"^v(\d+)\.(\d+)\.(\d+)$")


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
    warnings: list[str] = field(default_factory=list)
    version: str | None = None
    owner: list[str] = field(default_factory=list)
    last_reviewed: str | None = None
    release_tag: str | None = None
    release_commit_sha: str | None = None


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
                # 409 means an empty repository, which has no tree or commits.
                if error.code in (404, 409):
                    return None
                if error.code not in (403, 429) or not _is_rate_limited(error):
                    raise
                if attempt == MAX_ATTEMPTS:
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


def list_org_repos(gh: GitHub) -> list[dict[str, Any]]:
    repos: list[dict[str, Any]] = []
    page = 1
    while True:
        batch = gh.get(
            f"/orgs/{ORG}/repos",
            {"type": "public", "per_page": PAGE_SIZE, "page": page},
        )
        repos.extend(batch)
        if len(batch) < PAGE_SIZE:
            break
        page += 1
    return [repo for repo in repos if not repo.get("fork")]


def artifacts_in_tree(entries: Iterable[dict[str, Any]]) -> list[tuple[str, str]]:
    """Return (path, kind) for every artifact file in a recursive git tree."""
    found: list[tuple[str, str]] = []
    for entry in entries:
        if entry.get("type") != "blob":
            continue
        path = str(entry["path"])
        parts = path.split("/")
        if any(part in SKIPPED_DIR_NAMES for part in parts[:-1]):
            continue
        kind = ARTIFACT_KINDS.get(parts[-1])
        if kind is not None:
            found.append((path, kind))
    return sorted(found)


def latest_commit(
    gh: GitHub, repo: str, branch: str, path: str
) -> tuple[str | None, str | None]:
    commits = gh.get(
        f"/repos/{ORG}/{repo}/commits",
        {"sha": branch, "path": path, "per_page": 1},
    )
    if not commits:
        return None, None
    head = commits[0]
    return head["sha"], head["commit"]["committer"]["date"]


def fetch_tags(gh: GitHub, repo: str) -> list[dict[str, Any]]:
    tags: list[dict[str, Any]] = []
    page = 1
    while True:
        batch = gh.get(
            f"/repos/{ORG}/{repo}/tags",
            {"per_page": PAGE_SIZE, "page": page},
        )
        if not batch:
            break
        tags.extend(batch)
        if len(batch) < PAGE_SIZE:
            break
        page += 1
    return tags


def latest_release_tag(tags: Iterable[dict[str, Any]]) -> dict[str, Any] | None:
    """Return the highest vX.Y.Z tag. Pre-releases and other names are ignored."""
    best: dict[str, Any] | None = None
    best_key: tuple[int, int, int] | None = None
    for tag in tags:
        match = RELEASE_TAG_RE.match(str(tag.get("name", "")))
        if match is None:
            continue
        key = (int(match[1]), int(match[2]), int(match[3]))
        if best_key is None or key > best_key:
            best, best_key = tag, key
    return best


def read_text_file(gh: GitHub, repo: str, branch: str, path: str) -> str | None:
    content = gh.get(
        f"/repos/{ORG}/{repo}/contents/{urllib.parse.quote(path)}",
        {"ref": branch},
    )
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
    branch: str,
    path: str,
    kind: str,
    manifest_texts: list[str],
    now: dt.datetime,
) -> Artifact:
    sha, date = latest_commit(gh, repo, branch, path)
    text = read_text_file(gh, repo, branch, path)
    warnings: list[str] = []
    if text is None:
        warnings.append("file content could not be read")
        text = ""
    try:
        metadata = parse_manifest_metadata(kind, path, text)
    except Exception as error:
        metadata = {}
        detail = " ".join(str(error).split())
        warnings.append(f"metadata did not parse: {detail}")
    if not metadata.get("name"):
        warnings.append("no 'name' in metadata; using the folder or repository name")
    if not metadata.get("description"):
        warnings.append("no 'description' in metadata")
    version = _text(_metadata_value(metadata, "version"))
    owner = _owner_list(_metadata_value(metadata, "owner"))
    last_reviewed = _text(_metadata_value(metadata, "last_reviewed"))
    if kind == "skill":
        for key, present in (
            ("version", version),
            ("owner", owner),
            ("last_reviewed", last_reviewed),
        ):
            if not present:
                warnings.append(f"no '{key}' in metadata")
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
        warnings=warnings,
        version=version,
        owner=owner,
        last_reviewed=last_reviewed,
    )


def _metadata_value(metadata: dict[str, Any], key: str) -> Any:
    if key in metadata:
        return metadata[key]
    nested = metadata.get("metadata")
    if isinstance(nested, dict):
        return nested.get(key)
    return None


def _text(value: Any) -> str | None:
    if value is None or not str(value).strip():
        return None
    return str(value)


def _owner_list(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, list):
        return [str(item) for item in value if str(item).strip()]
    text = _text(value)
    return [text] if text else []


def render_markdown(
    artifacts: list[Artifact],
    scanned_repos: int,
    truncated_trees: list[str],
) -> str:
    unreviewed = sum(1 for item in artifacts if item.unreviewed)
    stale = sum(1 for item in artifacts if item.stale)
    lines = [
        "# AI artifact inventory",
        "",
        f"Organization `{ORG}`.",
        "",
        f"- Repositories scanned: {scanned_repos}",
        f"- Artifacts: {len(artifacts)}",
        f"- Unreviewed (not listed in apm.yml or apm-policy.yml): {unreviewed}",
        f"- Stale (no commit in {STALE_AFTER_DAYS} days or more): {stale}",
        f"- Artifacts with warnings: {_count_with_warnings(artifacts)}",
    ]
    if truncated_trees:
        lines.append(
            "- Warning: file trees were too large to list fully for: "
            + ", ".join(f"`{repo}`" for repo in truncated_trees)
        )
    lines += [
        "",
        "| Kind | Repository | Path | Name | Version | Release | Owner "
        "| Last commit | Listed | Unreviewed | Stale |",
        "| ---- | ---------- | ---- | ---- | ------- | ------- | ----- "
        "| ----------- | ------ | ---------- | ----- |",
    ]
    for item in artifacts:
        last = (item.last_commit_date or "unknown")[:10]
        owners = ", ".join(item.owner) or "-"
        lines.append(
            f"| {item.kind} | {item.repo} | `{item.path}` | {item.name} "
            f"| {item.version or '-'} | {item.release_tag or 'none'} "
            f"| {owners} | {last} | "
            f"{_mark(item.listed)} | {_mark(item.unreviewed)} | {_mark(item.stale)} |"
        )
    flagged = [item for item in artifacts if item.warnings]
    if flagged:
        lines += ["", "## Warnings", ""]
        for item in flagged:
            lines.append(f"- {item.repo} `{item.path}`: " + "; ".join(item.warnings))
    return "\n".join(lines) + "\n"


def _count_with_warnings(artifacts: list[Artifact]) -> int:
    return sum(1 for item in artifacts if item.warnings)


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
    repos = list_org_repos(gh)

    artifacts: list[Artifact] = []
    truncated_trees: list[str] = []
    for repo_info in repos:
        repo = str(repo_info["name"])
        branch = str(repo_info["default_branch"])
        tree = gh.get(f"/repos/{ORG}/{repo}/git/trees/{branch}", {"recursive": 1})
        if tree is None:
            continue
        if tree.get("truncated"):
            truncated_trees.append(repo)
        found = artifacts_in_tree(tree.get("tree", []))
        if not found:
            continue
        release = latest_release_tag(fetch_tags(gh, repo))
        for path, kind in found:
            artifact = build_artifact(gh, repo, branch, path, kind, manifest_texts, now)
            if release is not None:
                artifact.release_tag = str(release["name"])
                artifact.release_commit_sha = str(release["commit"]["sha"])
            artifacts.append(artifact)

    catalog = {
        "organization": ORG,
        "stale_after_days": STALE_AFTER_DAYS,
        "scanned_repositories": len(repos),
        "truncated_trees": truncated_trees,
        "artifacts": [asdict(item) for item in artifacts],
    }
    args.out_dir.mkdir(parents=True, exist_ok=True)
    (args.out_dir / "inventory.json").write_text(
        json.dumps(catalog, indent=2) + "\n", encoding="utf-8"
    )
    (args.out_dir / "inventory.md").write_text(
        render_markdown(artifacts, len(repos), truncated_trees),
        encoding="utf-8",
    )
    unreviewed = sum(1 for item in artifacts if item.unreviewed)
    stale = sum(1 for item in artifacts if item.stale)
    print(
        f"Scanned {len(repos)} repositor(ies); inventoried {len(artifacts)} "
        f"artifact(s): {unreviewed} unreviewed, {stale} stale, "
        f"{_count_with_warnings(artifacts)} with warnings."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
