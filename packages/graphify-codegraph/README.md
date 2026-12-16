<!-- SPDX-License-Identifier: Apache-2.0 -->
<!-- Copyright (c) 2026 Contributors to the Eclipse Foundation -->

# graphify-codegraph

**Guidance and MCP integration for [Graphify Labs graphify](https://github.com/Graphify-Labs/graphify)** — understand your codebase structure without LLMs, embeddings, or network calls.

## The Problem

When working on unfamiliar code, you need to understand:
- **What classes/functions exist?**
- **How are they connected?**
- **Where should I make changes?**
- **What will break if I change this?**

AI agents typically ask embeddings (slow, cloud) or LLMs (hallucinate). Graphify uses **deterministic AST parsing** instead—100% local, fully accurate.

## What This Package Does

We wrap the external [Graphify Labs graphify](https://github.com/Graphify-Labs/graphify) tool and provide:

1. **MCP Server** — Query interface for agents (reads pre-generated graph)
2. **Behavioral Guidance** — How to use graphs effectively
3. **Skills** — VSCode workflow integrations
4. **Context Integration** — Plugs into context-discipline working memory

## Architecture

Two-phase system:

**Phase 1: Setup (one-time)**
```
You run: `graphify extract . --code-only`
    ↓
External tool parses code with tree-sitter
    ↓
Generates: graphify-out/
  ├── graph.json (your code structure)
  ├── graph.html (visual explorer)
  └── GRAPH_REPORT.md
```

**Phase 2: Queries (during coding)**
```
Agent: context-discipline.query_graph("auth functions")
    ↓
context-discipline MCP
    ↓
Reads existing graphify-out/graph.json
    ↓
Returns: {"query": "...", "matches": [...], "setup": {...}}
```

**Key point:** The MCP queries a **pre-generated graph**. You generate it once per repo, then agents query it repeatedly without re-parsing.

## Quick Start

### Setup (One-time per repo)

```bash
# Step 1: Install Graphify; it brings the setup MCP package with it
apm install graphify-codegraph@eclipse-score-apm-marketplace --target copilot \
    --trust-transitive-mcp
apm compile -t copilot --force-instructions
```

Use `--force-instructions` so APM writes an always-on `AGENTS.md`; without it,
the guidance remains in individual instruction files and is loaded only at the
agent's discretion.

Then call `verify_setup` followed by `setup_graphify` through the `apm-setup`
MCP server, passing the absolute path of your project repository.

The setup tool installs Graphify when needed and generates the local code graph.
You don't regenerate this unless your code changes significantly.

### Usage (During coding)

Now your agent can query the graph:

```python
# From your working memory session
auth_structure = wm.query_graph("Where is authentication logic?")
# ↓ Queries the generated local graph
# ↓ Reads graphify-out/graph.json
# ↓ The matches entry contains files, classes, and functions related to auth
```

Or explore manually:

```bash
graphify explain "User"        # What is the User class?
graphify path "Request" "Auth" # How are they connected?
graphify query "validation"    # Find related code
```

## What You Get

When you run `graphify extract . --code-only` once:

| File | Purpose |
|------|---------|
| **graph.html** | Interactive browser view—search, filter, click nodes |
| **graph.json** | Complete graph structure; reused by MCP without re-parsing |
| **GRAPH_REPORT.md** | Highlights: key classes, communities, suggested queries |

Your agent queries `graph.json` via MCP repeatedly without regenerating it.

## Key Principles

- **100% Local** — No cloud, no LLM, no embeddings. Pure code structure.
- **Deterministic** — Same input always produces same graph.
- **Explains Connections** — Every edge is labeled: "imports", "calls", "extends", etc.
- **No Reimplementation** — Uses proven external tool (Graphify Labs).
- **Works Offline** — Parse your code without network.

## Integration with context-discipline

When you call `query_graph()` in a working memory session, the context server queries the generated local graph:

```python
# Agent session
wm.query_graph("Find all database connections")
```

**Behind the scenes:**
1. `apm-setup` runs Graphify once and writes `graphify-out/graph.json`
2. context-discipline reads that generated graph locally
3. Returns matching nodes without re-parsing the repository

You don't call the CLI repeatedly—that's the whole point of generating the graph once and querying it many times.

**Programmatic access:** The `resolve_graph_path()` function provides the same lookup logic for other integrations:

```python
from graph_cache import resolve_graph_path

# Find graph.json (in-repo or user cache)
graph = resolve_graph_path(Path.cwd())
if graph:
    data = json.loads(graph.read_text())
```

## Selecting Between Graphs

Each source stays its own graph: one code graph per repository, the process
graph, and the requirements graph. `graph-index` registers them in
`.score-local/graph_index.json`, groups them, and queries or exports a selection.
Nothing is merged unless you export a view. The examples use `graph-index`
(installed with the package); without installing, run
`python src/graph_index.py` instead.

```bash
graph-index add code-main --kind code --repository mcp-servers --path graphify-out/graph.json
graph-index add process --kind process --repository eclipse-score/process_description \
  --path packages/metamodel-flow/model/process_graph.json
graph-index group metamodel --member process
graph-index list
graph-index query "architecture review" --kind process
graph-index query "AgentContext" --repo mcp-servers --budget 1500
graph-index export --group metamodel --out .score-local/views/metamodel
```

- `--kind {code,process,requirements}`, `--repo NAME`, `--id ARTIFACT` (repeatable), and `--group NAME` select artifacts. Selectors combine.
- `query` runs `graphify query` for code artifacts and matches titles for process and requirements artifacts.
- `export` writes one `graph.html` with node ids prefixed by artifact. Use `--node-limit` to cap the size.
- `group --link SOURCE RELATION TARGET` adds an explicit cross-artifact edge; endpoints are `ARTIFACT::NODE` and must exist.

## Files in This Package

- [README.md](README.md) — This file
- [apm.yml](apm.yml) — Package metadata, dependencies
- [mcp.yml](mcp.yml) — MCP server configuration
- [src/serve.py](src/serve.py) — MCP server launcher
- [src/graph_index.py](src/graph_index.py) — Artifact index, selectors, and per-view export
- [.apm/instructions/](.apm/instructions/) — How to use graphs in projects
- [.apm/skills/](.apm/skills/) — VSCode workflow integrations

## Troubleshooting

**Q: Command not found: graphify**
```bash
uv tool install 'graphifyy[mcp]==0.9.124'
# Verify: which graphify
```

**Q: graph.json not created**
```bash
cd /path/to/repo
graphify extract . --code-only  # Must run from repo root
ls graphify-out/  # Check output
```

**Q: Graph is outdated after code changes**
```bash
rm -rf graphify-out/
graphify extract . --code-only  # Regenerate
```

**Q: Agent can't find graph (MCP error)**
```
Make sure you:
1. Ran `graphify extract . --code-only` in the repo
2. Installed context-discipline via apm
3. graph.json exists at graphify-out/graph.json
```

## More Information

- **External Tool:** [Graphify Labs graphify](https://github.com/Graphify-Labs/graphify)
- **About Deterministic Graphs:** See [.apm/instructions/repository-graph-navigation.instructions.md](.apm/instructions/repository-graph-navigation.instructions.md)
- **VSCode Integration:** See [.apm/skills/map-repository-graph/SKILL.md](.apm/skills/map-repository-graph/SKILL.md)
- **Context-Discipline:** How working memory uses graphs

## License

This guidance package: Apache License 2.0  
External graphify tool: [Graphify Labs License](https://github.com/Graphify-Labs/graphify/blob/main/LICENSE)

## Where the graph comes from

The server needs no setup in the repository and never writes into the worktree:

1. The graph lives in `~/.local/share/score-agent/<repo>-<hash>/`.
    For eclipse-score repositories the cache preferentially loads from
   `ghcr.io/eclipse-score/mcp-servers/graphs/<repo>` (merge-base commit, then `main`);
   the download is checked against its sha256 digest.
2. A downloaded graph is served directly, even if the nightly commit differs from checkout HEAD.
    Its artifact metadata and `registry.json` retain source revision, tag, and digest provenance.
    The registry is rechecked after 24 hours on a subsequent launch; download failure keeps a usable cached graph.
3. If downloading fails, a cached graph is reused, followed by an existing checkout-local graph.
    A code-only background build runs only when no graph is available.

Use `graphify-codegraph --prepare-only --repo-path <repo>` to wait for graph preparation and print its path, source, and provenance as JSON without starting MCP.
Add `--force-local` to explicitly rebuild from the current checkout; successful local builds clear published provenance rather than claiming to remain a prebuilt artifact.

Set `SCORE_AGENT_OFFLINE=1` to skip the download, `SCORE_AGENT_GRAPH=off` for the
plain graphify behaviour.
