---
name: repository-graph-navigation
description: Guidelines for navigating code repositories as queryable graphs
applyTo: "**"
---

<!--
*******************************************************************************
Copyright (c) 2026 Contributors to the Eclipse Foundation

See the NOTICE file(s) distributed with this work for additional
information regarding copyright ownership.

This program and the accompanying materials are made available under the
terms of the Apache License Version 2.0 which is available at
https://www.apache.org/licenses/LICENSE-2.0

SPDX-License-Identifier: Apache-2.0
*******************************************************************************
-->

# Repository Graph Navigation Guidelines

## Setup (One-Time)

The agent-context feature prepares graphs automatically in a user cache outside the consumer repository.
Absence of `graphify-out/graph.json` in the checkout does not mean a cached graph is unavailable; inspect the paths reported by `verify_setup`.
When setup is needed, call the
`apm-setup` MCP tools for the target repository:

```bash
verify_setup(repo_path)
setup_graphify(repo_path)
```

The setup MCP installs Graphify when requested and generates the graph. Check
the current state without changing anything:

```bash
verify_setup(repo_path)
```

Call `setup_graphify(repo_path, install_graphify=true)` through the setup MCP.

Run setup when the reported graph is missing.
Run it again after major refactoring or when the graph no longer
reflects the repository. Installing or compiling the APM package does not run
the setup command automatically.

As a manual fallback, install and run the external tool directly:

```bash
uv tool install 'graphifyy[mcp]==0.9.124'
cd /path/to/repo
graphify extract /path/to/repo --code-only --out /absolute/user-cache/repo
```

Graphify's `--out DIR` creates `DIR/graphify-out/graph.json`; choose an external user-cache directory, not the consumer checkout.
See the [Graphify CLI reference](https://docs.graphify.com/open-source/configuration/cli).

**When to regenerate:**
- After major code changes or refactoring
- If you suspect the graph is stale
- Regularly during active development

Keep setup and regeneration enabled; place generated output in the user cache rather than changing the consumer's `.gitignore`.

## Runtime (Agent Usage)

Once the graph exists, treat your repository as a queryable knowledge graph. Query the graph structure before loading individual files.

### Exploration strategy

Start narrow and widen only when needed. A compact answer is more useful than the whole neighborhood.

1. **Pick a subsystem.** Use the folder that owns the task (for example `score/mw/com`), not the whole repository.
2. **Start from a known node.** Prefer `--seed <path>::<Symbol>` over plain words. A plain word that matches several nodes exits with code `3` and lists the candidates; retry with one of those paths.
3. **Start shallow.** Use `--depth 1` first. The default depth 2 can return dozens of nodes and roughly 4000 tokens. Keep the default budget (2000 tokens) and widen only when the answer is missing.
4. **Narrow by edge type only when the question matches it.** `--context call` answers "who calls this". `--context parameter_type`, `generic_arg` or `return_type` answer "where is this type used". A context that does not match the question can return almost nothing, so check the result before concluding that there is no relation.
5. **Check the confidence.** `EXTRACTED` edges were read from source; `INFERRED` edges come from resolution and need confirmation in the source.

In graphs built by the nightly and publish pipelines, external standard-library and third-party types are removed (`scripts/prepare_graph.py`). Their absence does not mean a dependency is missing. Locally extracted graphs still contain them.

```bash
graphify query "subscription" --seed score/mw/com/rust/score_com_concept/concept.rs::Subscription --depth 1
graphify query "subscription" --seed score/mw/com/rust/score_com_concept/concept.rs::Subscription --context call
```

## Decision Flow

1. **Query the graph** — What symbols, files, and relationships exist?
2. **Identify relevant nodes** — Which files/symbols are related to the task?
3. **Trace dependencies** — How do these nodes connect?
4. **Plan file reads** — Only load source code you've determined is relevant
5. **Execute targeted reads** — Open specific files, specific line ranges

## Do NOT:

- Open files randomly hoping to find things
- Read entire large files when you only need one function
- Use grep without understanding what you're looking for first
- Assume you know where something is without checking the graph

## Examples

### ✅ Good: Query graph first
- "Show me all files that import `utils.auth_handler`"
- "What are the dependency relationships in the `api/` directory?"
- "Where is the `UserService` class defined and what calls it?"
- "Map all functions that modify the `database` global state"

### ❌ Bad: Blind exploration
- Opening `src/main.py` to "understand the codebase"
- Grepping for "auth" without understanding what you're looking for
- Reading all files in a directory to find one function
- Assuming file structure based on naming patterns

## Graph Query Layers

1. **Structure** — Files, directories, modules
2. **Symbols** — Functions, classes, interfaces, variables
3. **Dependencies** — Import relationships, function calls, inheritance
4. **Ownership** — CODEOWNERS, responsibility matrices, author history
5. **Metrics** — Size, complexity, change frequency (if available)

Query from top down. Stop when you have enough information.

## Pattern: "Before I Read"

Always ask the graph before reading source:

> "Before reading `handlers.py`, show me:
> - All functions it exports
> - What it imports from other modules
> - What calls functions from this file"

Then read only the functions you determined are relevant.
