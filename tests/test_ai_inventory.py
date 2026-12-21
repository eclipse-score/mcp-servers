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

import base64
import datetime as dt
from pathlib import Path

import inventory

NOW = dt.datetime(2026, 6, 1, tzinfo=dt.UTC)


def test_skill_metadata_is_read_from_frontmatter() -> None:
    text = "---\nname: demo\ndescription: Use when asked.\n---\nBody.\n"
    metadata = inventory.parse_manifest_metadata("skill", "demo/SKILL.md", text)
    assert metadata == {"name": "demo", "description": "Use when asked."}


def test_skill_without_frontmatter_has_no_metadata() -> None:
    assert inventory.parse_manifest_metadata("skill", "x/SKILL.md", "# Title\n") == {}


def test_mcp_yml_metadata_is_read() -> None:
    text = "name: demo-mcp\ndescription: Serves demo.\ntools: []\n"
    metadata = inventory.parse_manifest_metadata("mcp", "mcp.yml", text)
    assert metadata["name"] == "demo-mcp"


def test_mcp_json_has_no_metadata() -> None:
    assert inventory.parse_manifest_metadata("mcp", "mcp.json", "{}") == {}


def test_package_dir_only_for_packages_layout() -> None:
    assert inventory.package_dir("packages/apm-setup/mcp.yml") == "packages/apm-setup"
    assert inventory.package_dir("docs/SKILL.md") is None


def test_local_artifact_listed_by_package_source() -> None:
    manifests = ["  source: ./packages/apm-setup\n"]
    assert inventory.is_listed("mcp-servers", "packages/apm-setup/mcp.yml", manifests)
    assert not inventory.is_listed("mcp-servers", "packages/unknown/mcp.yml", manifests)


def test_external_artifact_listed_by_repository_reference() -> None:
    manifests = ["source: git+https://github.com/eclipse-score/other-repo@abc\n"]
    assert inventory.is_listed("other-repo", ".apm/skills/x/SKILL.md", manifests)
    assert not inventory.is_listed("third-repo", "SKILL.md", manifests)


def test_unlisted_recent_artifact_is_unreviewed_not_stale() -> None:
    unreviewed, stale = inventory.classify("2026-05-20T10:00:00Z", False, NOW)
    assert unreviewed is True
    assert stale is False


def test_listed_old_artifact_is_stale_not_unreviewed() -> None:
    unreviewed, stale = inventory.classify("2026-01-01T00:00:00Z", True, NOW)
    assert unreviewed is False
    assert stale is True


def test_artifact_without_commit_date_is_stale() -> None:
    unreviewed, stale = inventory.classify(None, True, NOW)
    assert unreviewed is False
    assert stale is True


def test_exactly_stale_threshold_is_not_stale() -> None:
    boundary = NOW - dt.timedelta(days=inventory.STALE_AFTER_DAYS)
    stamp = boundary.strftime("%Y-%m-%dT%H:%M:%SZ")
    _, stale = inventory.classify(stamp, True, NOW)
    assert stale is False


def test_artifacts_found_in_tree_by_file_name() -> None:
    entries = [
        {"path": "README.md", "type": "blob"},
        {"path": "packages/demo/.apm/skills/x/SKILL.md", "type": "blob"},
        {"path": "packages/demo/mcp.yml", "type": "blob"},
        {"path": "tools/mcp.json", "type": "blob"},
        {"path": "packages", "type": "tree"},
    ]
    assert inventory.artifacts_in_tree(entries) == [
        ("packages/demo/.apm/skills/x/SKILL.md", "skill"),
        ("packages/demo/mcp.yml", "mcp"),
        ("tools/mcp.json", "mcp"),
    ]


def test_evals_fixtures_are_not_inventoried() -> None:
    entries = [{"path": "evals/fixtures/a/SKILL.md", "type": "blob"}]
    assert inventory.artifacts_in_tree(entries) == []


def test_markdown_summary_counts_and_truncation_warning() -> None:
    artifacts = [
        inventory.Artifact(
            kind="skill",
            repo="other-repo",
            path="SKILL.md",
            name="demo",
            description="",
            last_commit_sha="a" * 40,
            last_commit_date="2026-05-20T10:00:00Z",
            listed=False,
            unreviewed=True,
            stale=False,
        )
    ]
    markdown = inventory.render_markdown(artifacts, 12, ["big-repo"])
    assert "- Repositories scanned: 12" in markdown
    assert "- Artifacts: 1" in markdown
    assert "- Unreviewed (not listed in apm.yml or apm-policy.yml): 1" in markdown
    assert "- Stale (no commit in 90 days or more): 0" in markdown
    assert (
        "Warning: file trees were too large to list fully for: `big-repo`" in markdown
    )
    assert (
        "| skill | other-repo | `SKILL.md` | demo | - | none | - "
        "| 2026-05-20 | no | yes | no |" in markdown
    )


class FakeGitHub:
    def __init__(self, text: str | None) -> None:
        self.text = text

    def get(self, path: str, params=None):
        if "/commits" in path:
            return [
                {
                    "sha": "a" * 40,
                    "commit": {"committer": {"date": "2026-05-01T00:00:00Z"}},
                }
            ]
        if self.text is None:
            return None
        encoded = base64.b64encode(self.text.encode("utf-8")).decode("ascii")
        return {"encoding": "base64", "content": encoded}


def build(text: str | None, path: str, kind: str) -> inventory.Artifact:
    return inventory.build_artifact(
        FakeGitHub(text), "other-repo", "main", path, kind, [], NOW
    )


def test_latest_release_tag_picks_highest_semver() -> None:
    tags = [
        {"name": "v0.2.8", "commit": {"sha": "a" * 40}},
        {"name": "v0.10.0", "commit": {"sha": "b" * 40}},
        {"name": "v0.9.9", "commit": {"sha": "c" * 40}},
    ]
    release = inventory.latest_release_tag(tags)
    assert release is not None
    assert release["name"] == "v0.10.0"


def test_latest_release_tag_ignores_prereleases_and_other_names() -> None:
    tags = [
        {"name": "v1.0.0-rc1", "commit": {"sha": "a" * 40}},
        {"name": "on-pr/v0.0.0", "commit": {"sha": "b" * 40}},
        {"name": "v0.1", "commit": {"sha": "c" * 40}},
        {"name": "v0.2.8", "commit": {"sha": "d" * 40}},
    ]
    release = inventory.latest_release_tag(tags)
    assert release is not None
    assert release["name"] == "v0.2.8"


def test_latest_release_tag_is_none_without_release_tags() -> None:
    assert inventory.latest_release_tag([{"name": "nightly"}]) is None
    assert inventory.latest_release_tag([]) is None


def test_skill_owners_and_version_are_recorded() -> None:
    text = (
        "---\n"
        "name: demo\n"
        "description: Use it.\n"
        "version: 0.2.8\n"
        "owner: [FScholPer, odra]\n"
        "last_reviewed: 2026-12-21\n"
        "---\n"
    )
    artifact = build(text, "demo/SKILL.md", "skill")
    assert artifact.version == "0.2.8"
    assert artifact.owner == ["FScholPer", "odra"]
    assert artifact.last_reviewed == "2026-12-21"
    assert artifact.warnings == []


def test_skill_missing_owner_and_version_is_flagged() -> None:
    artifact = build(
        "---\nname: demo\ndescription: Use it.\n---\n", "demo/SKILL.md", "skill"
    )
    assert artifact.owner == []
    assert "no 'owner' in metadata" in artifact.warnings
    assert "no 'version' in metadata" in artifact.warnings
    assert "no 'last_reviewed' in metadata" in artifact.warnings


def test_clean_skill_has_no_warnings() -> None:
    text = (
        "---\n"
        "name: demo\n"
        "description: Use it.\n"
        "version: 1.0.0\n"
        "owner: [odra]\n"
        "last_reviewed: 2026-12-21\n"
        "---\nBody.\n"
    )
    artifact = build(text, "demo/SKILL.md", "skill")
    assert artifact.name == "demo"
    assert artifact.warnings == []


def test_skill_without_frontmatter_is_flagged() -> None:
    artifact = build("# Title\n", "demo/SKILL.md", "skill")
    assert artifact.name == "demo"
    assert "no 'name' in metadata; using the folder or repository name" in (
        artifact.warnings
    )
    assert "no 'description' in metadata" in artifact.warnings


def test_unparseable_manifest_is_flagged_not_silent() -> None:
    artifact = build("name: [unclosed\n", "mcp.yml", "mcp")
    assert artifact.name == "other-repo"
    assert any(
        warning.startswith("metadata did not parse") for warning in artifact.warnings
    )


def test_unreadable_file_is_flagged() -> None:
    artifact = build(None, "mcp.json", "mcp")
    assert "file content could not be read" in artifact.warnings


def test_markdown_lists_warnings_section() -> None:
    artifact = inventory.Artifact(
        kind="mcp",
        repo="other-repo",
        path="mcp.yml",
        name="other-repo",
        description="",
        last_commit_sha=None,
        last_commit_date=None,
        listed=False,
        unreviewed=True,
        stale=True,
        warnings=["metadata did not parse: boom"],
    )
    markdown = inventory.render_markdown([artifact], 1, [])
    assert "- Artifacts with warnings: 1" in markdown
    assert "## Warnings" in markdown
    assert "other-repo `mcp.yml`: metadata did not parse: boom" in markdown


def test_main_requires_token(monkeypatch, tmp_path: Path, capsys) -> None:
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    assert inventory.main(["--out-dir", str(tmp_path)]) == 2
    assert "GITHUB_TOKEN is required" in capsys.readouterr().err
