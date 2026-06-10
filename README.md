# STAR Component Dependency Register

Two CSVs are the source of truth; `lineage.py` (stdlib only, Python 3.8+) validates them and generates Mermaid diagrams.

## Register schema

**register/components.csv** — one row per component (any granularity).

| field | notes |
|---|---|
| node_id | stable unique ID, never reuse |
| name | display label |
| type | feed_file, autosys_job, batch_execute, system_task, ssis_package, table_staging, table_transform, table_reporting, stored_proc, dotnet_app, app, output_file, consumer (free text — unknown types render with a default shape) |
| parent_id | containment: tasks under apps, etc. Enables rollup and progressive decomposition |
| app | grouping key for diagram clusters |
| layer | ingest / staging / transform / reporting / distribution |
| status | active / decommissioned / planned |
| notes | free text |

**register/lineage.csv** — one row per dependency.

| field | notes |
|---|---|
| edge_id | stable unique ID |
| source_id / target_id | must exist in components.csv |
| relationship | triggers, executes, reads/read_by, writes, produces, consumed_by |
| evidence | where this came from: Autosys JIL, sysdepends extract, dtsx source, interface catalogue, assumed... |
| confidence | high / medium / low / assumed — low+assumed render as dashed edges and appear in `todo` |
| superseded_by | edge_id of the refined edge that replaces this coarse one. Superseded edges are kept for audit but excluded from diagrams |

## Workflow: coarse first, enrich later

1. Register each app as a single `app` node plus its feeds, outputs, and consumers. Add boundary edges (`consumed_by` / `produces`). The `context` view is now your estate map.
2. When you analyse an app's internals, add child nodes with `parent_id` set, add precise internal edges, and mark the coarse boundary edge `superseded_by` the new precise one.
3. The `context` view stays stable throughout (everything rolls up to top-level ancestors); the `app` view gets richer as you decompose.
4. Track outstanding analysis with `confidence=assumed` edges and the `todo` command.

## Commands

```bash
python3 lineage.py validate                 # referential integrity, cycles, duplicates
python3 lineage.py context                  # estate-level rollup
python3 lineage.py app STAR-SLS             # one app's internals + external neighbours
python3 lineage.py blast SLS-TBL-RPT-DAILY    # up+downstream impact of any node
python3 lineage.py blast X --direction down --depth 2
python3 lineage.py full                     # the whole graph, clustered by app
python3 lineage.py todo                     # unverified edges needing analysis
```

Add `--out diagrams/foo.mmd` to write a file. Paste `.mmd` content into GitLab markdown, Confluence (Mermaid macro), or mermaid.live — or render locally with `mmdc -i foo.mmd -o foo.svg`.

Run `validate` in CI on every commit to the register so broken references never land.

## Editing UI

```bash
python3 register_ui.py            # http://127.0.0.1:8765, also stdlib only
```

A local web UI for maintaining the CSVs: forms only offer valid choices (existing node IDs, known types, relationship/confidence vocabularies), and every save re-runs the `validate` checks against the would-be register — a broken reference, duplicate active edge, self-loop, or dangling `superseded_by` can never be written. Renaming a node or edge ID cascades to everything that references it; deletes are blocked while anything still points at the row. The Diagrams page renders any view in the browser (Mermaid via CDN). `--register PATH` and `--port N` as you'd expect.

## Interactive viewer (LikeC4 + GitLab Pages)

```bash
python3 generate_likec4.py        # register CSVs -> likec4/model.likec4
npx likec4 start likec4           # local interactive viewer
```

`generate_likec4.py` emits a [LikeC4](https://likec4.dev/) model from the register: component types become element kinds, `parent_id` containment becomes nesting (expand/collapse in the viewer), and low/assumed-confidence edges render dotted amber. The committed model is regenerated on every register change — CI fails if it's stale (`generate_likec4.py --check`).

On push to the default branch, `.gitlab-ci.yml` validates the register and publishes the viewer to GitLab Pages, so anyone with access can explore the estate without installing anything.

## Bulk population

`reads`/`writes` edges between procs and tables can be generated from SQL Server metadata (sys.sql_expression_dependencies) with `evidence=sysdepends`; Autosys JIL exports can generate `triggers`/`executes` edges. Append generated rows to lineage.csv and let `validate` catch anything referencing unregistered nodes — that diff is itself a useful discovery list.
