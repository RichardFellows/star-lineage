# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

A component dependency register for the STAR estate. Two CSVs in `register/` are the source of truth (`components.csv` = nodes, `lineage.csv` = edges); `lineage.py` (single file, stdlib only, Python 3.8+) validates them and generates Mermaid diagrams into `diagrams/` or stdout.

## Commands

```bash
python3 lineage.py validate                 # referential integrity, parent cycles, duplicate edges
python3 lineage.py context                  # estate-level rollup
python3 lineage.py app STAR-SLS             # one app's internals + external neighbours
python3 lineage.py blast <NODE_ID> [--direction up|down|both] [--depth N]
python3 lineage.py full                     # whole graph, clustered by app
python3 lineage.py todo                     # unverified (assumed/low confidence) edges
```

Add `--out diagrams/foo.mmd` to write a file; `--register PATH` overrides the default `./register` location. There are no tests, linters, or dependencies. Always run `validate` after editing the CSVs — every other command hard-fails if the register has integrity errors.

```bash
python3 register_ui.py [--register PATH] [--port 8765]   # local web UI for editing the CSVs
```

`register_ui.py` (also stdlib only) serves forms for adding/editing/deleting components and edges. It imports `lineage.py` and re-runs `validate()` on the candidate register before every save, blocking any change that introduces a *new* problem (pre-existing problems don't block unrelated edits). Renames cascade to referencing rows; CSV writes go through a temp file and preserve row order, so a no-op edit produces no diff.

## Architecture

The whole pipeline is `lineage.py`: load CSVs → validate → select a node/edge subset per view → `render()` to Mermaid `flowchart LR`. Key mechanics that the views share:

- **Supersession**: an edge with `superseded_by` set is kept in the CSV for audit but excluded everywhere (`active_edges()`). This implements the "coarse first, enrich later" workflow: register an app as one node with boundary edges, later add child components and precise edges, and mark the coarse edge superseded by the precise one.
- **Rollup**: `root_of()` walks the `parent_id` chain to a node's top-level ancestor. The `context` view rolls every edge endpoint up to roots (dropping now-internal edges, deduping, relabelling indirect edges `depends_on`); the `app` view keeps internal nodes as-is but rolls external neighbours up to their roots. This is why the context view stays stable as apps are decomposed.
- **Confidence drives rendering and workflow**: `confidence` of `low` or `assumed` (the `UNVERIFIED` set) renders as a dashed Mermaid arrow and surfaces in `todo` as outstanding analysis.
- **Node `type` is free text**: known types get shapes from `SHAPES` and colours from `CLASS_DEFS`; unknown types fall back to a default rectangle, so new types don't break anything.
- Mermaid node IDs are sanitised via `mid()` (non-alphanumerics → `_`); diagrams cluster nodes by the `app` column into subgraphs, except apps `EXTERNAL`/`OTHER` and single-member groups.

## Register conventions

- `node_id`/`edge_id` are stable and never reused.
- `lineage.csv` edge direction is source → target with relationships like `triggers`, `executes`, `reads`, `writes`, `produces`, `consumed_by`; every edge records `evidence` (e.g. Autosys JIL, sysdepends extract, interface catalogue, assumed) and `confidence` (high/medium/low/assumed).
- Bulk-generated edges (from SQL Server `sys.sql_expression_dependencies`, Autosys JIL exports) are appended to `lineage.csv`; `validate` failures on unregistered node references are an intentional discovery list, not just errors.
