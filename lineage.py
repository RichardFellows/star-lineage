#!/usr/bin/env python3
"""STAR component dependency register: validation and Mermaid diagram generation.

Usage:
  python lineage.py validate
  python lineage.py full                    # everything, clustered by app
  python lineage.py context                 # estate-level rollup (apps + boundary objects)
  python lineage.py app STAR-SLS            # internals of one app + external neighbours
  python lineage.py blast SLS-TBL-RPT-DAILY [--direction up|down|both] [--depth N]
  python lineage.py todo                    # edges needing analysis (assumed/low confidence)

Add --out diagrams/name.mmd to write to a file instead of stdout.
Register location defaults to ./register; override with --register PATH.
"""

import argparse
import csv
import re
import sys
from collections import defaultdict
from pathlib import Path

# ---------------------------------------------------------------- model

NODE_FIELDS = ["node_id", "name", "type", "parent_id", "app", "layer", "status", "notes"]
EDGE_FIELDS = ["edge_id", "source_id", "target_id", "relationship",
               "evidence", "confidence", "superseded_by", "notes"]

# Mermaid shape per component type: (open, close)
SHAPES = {
    "feed_file":       ("[/", "/]"),
    "output_file":     ("[/", "/]"),
    "table_staging":   ("[(", ")]"),
    "table_transform": ("[(", ")]"),
    "table_reporting": ("[(", ")]"),
    "app":             ("([", "])"),
    "consumer":        (">", "]"),
}
DEFAULT_SHAPE = ("[", "]")

CLASS_DEFS = {
    "feed_file":       "fill:#e8f4fd,stroke:#1f77b4",
    "output_file":     "fill:#e8f4fd,stroke:#1f77b4,stroke-width:2px",
    "autosys_job":     "fill:#fff3cd,stroke:#b8860b",
    "batch_execute":   "fill:#fff3cd,stroke:#b8860b",
    "system_task":     "fill:#fffbe6,stroke:#b8860b,stroke-dasharray:2",
    "ssis_package":    "fill:#e6ffe6,stroke:#2ca02c",
    "stored_proc":     "fill:#e6ffe6,stroke:#2ca02c",
    "dotnet_app":      "fill:#f3e6ff,stroke:#7b2cbf",
    "table_staging":   "fill:#f8f9fa,stroke:#6c757d",
    "table_transform": "fill:#eef1f4,stroke:#6c757d",
    "table_reporting": "fill:#dee5ec,stroke:#495057",
    "app":             "fill:#ffe6e6,stroke:#c0392b,stroke-width:2px",
    "consumer":        "fill:#fde8f0,stroke:#c2185b",
}

UNVERIFIED = {"assumed", "low"}


def load_register(reg_dir):
    nodes, edges = {}, {}
    with open(Path(reg_dir) / "components.csv", newline="", encoding="utf-8-sig") as f:
        for row in csv.DictReader(f):
            row = {k: (v or "").strip() for k, v in row.items() if k}
            if row.get("node_id"):
                nodes[row["node_id"]] = row
    with open(Path(reg_dir) / "lineage.csv", newline="", encoding="utf-8-sig") as f:
        for row in csv.DictReader(f):
            row = {k: (v or "").strip() for k, v in row.items() if k}
            if row.get("edge_id"):
                edges[row["edge_id"]] = row
    return nodes, edges


def active_edges(edges):
    """Edges not superseded by a refined edge."""
    return [e for e in edges.values() if not e.get("superseded_by")]


def root_of(node_id, nodes, _cache={}):
    """Walk parent_id chain to the top-level ancestor (the rollup target)."""
    seen, cur = set(), node_id
    while True:
        if cur in seen:  # cycle guard; validation reports it properly
            return cur
        seen.add(cur)
        parent = nodes.get(cur, {}).get("parent_id", "")
        if not parent or parent not in nodes:
            return cur
        cur = parent


# ---------------------------------------------------------------- validate

def validate(nodes, edges):
    problems = []
    ids = set(nodes)
    for n in nodes.values():
        if n.get("parent_id") and n["parent_id"] not in ids:
            problems.append(f"node {n['node_id']}: parent_id '{n['parent_id']}' not in components.csv")
    for e in edges.values():
        for end in ("source_id", "target_id"):
            if e.get(end) not in ids:
                problems.append(f"edge {e['edge_id']}: {end} '{e.get(end)}' not in components.csv")
        if e.get("source_id") == e.get("target_id"):
            problems.append(f"edge {e['edge_id']}: self-loop on {e['source_id']}")
        sb = e.get("superseded_by")
        if sb and sb not in edges:
            problems.append(f"edge {e['edge_id']}: superseded_by '{sb}' not in lineage.csv")
    # parent cycles
    for nid in nodes:
        seen, cur = set(), nid
        while cur:
            if cur in seen:
                problems.append(f"node {nid}: cycle in parent_id chain at '{cur}'")
                break
            seen.add(cur)
            cur = nodes.get(cur, {}).get("parent_id", "")
    # duplicate active edges
    pairs = defaultdict(list)
    for e in active_edges(edges):
        pairs[(e["source_id"], e["target_id"], e["relationship"])].append(e["edge_id"])
    for key, eids in pairs.items():
        if len(eids) > 1:
            problems.append(f"duplicate active edges {eids} for {key}")
    return problems


# ---------------------------------------------------------------- mermaid

def mid(node_id):
    return re.sub(r"[^A-Za-z0-9_]", "_", node_id)


def node_line(n):
    o, c = SHAPES.get(n["type"], DEFAULT_SHAPE)
    label = n["name"].replace('"', "'")
    return f'{mid(n["node_id"])}{o}"{label}"{c}'


def edge_line(e):
    arrow = "-.->" if e.get("confidence", "").lower() in UNVERIFIED else "-->"
    label = e.get("relationship", "")
    return f'{mid(e["source_id"])} {arrow}|{label}| {mid(e["target_id"])}'


def render(nodes_to_draw, edges_to_draw, nodes, cluster_by_app=True, title=None):
    lines = ["flowchart LR"]
    if title:
        safe = title.replace('"', "'")
        lines.insert(0, f'---\ntitle: "{safe}"\n---')
    drawn = {nid: nodes[nid] for nid in nodes_to_draw}
    if cluster_by_app:
        groups = defaultdict(list)
        for n in drawn.values():
            groups[n.get("app") or "OTHER"].append(n)
        for app, members in sorted(groups.items()):
            if app in ("EXTERNAL", "OTHER") or len(members) == 1:
                for n in sorted(members, key=lambda x: x["node_id"]):
                    lines.append(f"    {node_line(n)}")
            else:
                lines.append(f"    subgraph cluster_{mid(app)}[{app}]")
                for n in sorted(members, key=lambda x: x["node_id"]):
                    lines.append(f"        {node_line(n)}")
                lines.append("    end")
    else:
        for n in sorted(drawn.values(), key=lambda x: x["node_id"]):
            lines.append(f"    {node_line(n)}")
    lines.append("")
    for e in edges_to_draw:
        lines.append(f"    {edge_line(e)}")
    # styling
    lines.append("")
    used_types = {drawn[nid]["type"] for nid in drawn}
    for t in sorted(used_types & set(CLASS_DEFS)):
        lines.append(f"    classDef {t} {CLASS_DEFS[t]}")
        members = ",".join(mid(nid) for nid in sorted(drawn) if drawn[nid]["type"] == t)
        lines.append(f"    class {members} {t}")
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------- views

def view_full(nodes, edges):
    es = active_edges(edges)
    nids = set(nodes)
    return render(nids, es, nodes, title="STAR estate - full lineage")


def view_context(nodes, edges):
    """Roll every edge up to top-level ancestors; estate-level map."""
    es = active_edges(edges)
    rolled, seen = [], set()
    for e in es:
        s, t = root_of(e["source_id"], nodes), root_of(e["target_id"], nodes)
        if s == t:
            continue  # internal edge, invisible at this level
        key = (s, t)
        if key in seen:
            continue
        seen.add(key)
        rolled.append({**e, "source_id": s, "target_id": t,
                       "relationship": "depends_on" if (e["source_id"], e["target_id"]) != (s, t) else e["relationship"]})
    nids = {e["source_id"] for e in rolled} | {e["target_id"] for e in rolled}
    return render(nids, rolled, nodes, cluster_by_app=False, title="STAR estate - context (rolled up)")


def view_app(nodes, edges, app_id):
    if app_id not in nodes:
        sys.exit(f"unknown node_id: {app_id}")
    es = active_edges(edges)
    internal = {nid for nid in nodes if root_of(nid, nodes) == app_id}
    keep_nodes, keep_edges = set(), []
    for e in es:
        s_in, t_in = e["source_id"] in internal, e["target_id"] in internal
        if not (s_in or t_in):
            continue
        # roll external endpoints up to their root so neighbours appear coarse
        s = e["source_id"] if s_in else root_of(e["source_id"], nodes)
        t = e["target_id"] if t_in else root_of(e["target_id"], nodes)
        keep_edges.append({**e, "source_id": s, "target_id": t})
        keep_nodes.update((s, t))
    keep_nodes.discard(app_id)  # don't draw the container as a node inside itself
    keep_nodes |= internal - {app_id}
    keep_edges = [e for e in keep_edges if e["source_id"] != app_id and e["target_id"] != app_id]
    return render(keep_nodes, keep_edges, nodes, title=f"{nodes[app_id]['name']} - detail")


def view_blast(nodes, edges, start, direction="both", depth=None):
    if start not in nodes:
        sys.exit(f"unknown node_id: {start}")
    es = active_edges(edges)
    fwd, bwd = defaultdict(list), defaultdict(list)
    for e in es:
        fwd[e["source_id"]].append(e)
        bwd[e["target_id"]].append(e)

    keep_nodes, keep_edges = {start}, []
    seen_edges = set()

    def bfs(adj, take):
        frontier, d = {start}, 0
        while frontier and (depth is None or d < depth):
            nxt = set()
            for nid in frontier:
                for e in adj[nid]:
                    if e["edge_id"] in seen_edges:
                        continue
                    seen_edges.add(e["edge_id"])
                    keep_edges.append(e)
                    other = take(e)
                    if other not in keep_nodes:
                        keep_nodes.add(other)
                        nxt.add(other)
            frontier, d = nxt, d + 1

    if direction in ("down", "both"):
        bfs(fwd, lambda e: e["target_id"])
    if direction in ("up", "both"):
        bfs(bwd, lambda e: e["source_id"])
    return render(keep_nodes, keep_edges, nodes,
                  title=f"Blast radius: {nodes[start]['name']} ({direction})")


def view_todo(edges, nodes):
    rows = [e for e in active_edges(edges)
            if e.get("confidence", "").lower() in UNVERIFIED]
    if not rows:
        return "No unverified edges. Register fully evidenced.\n"
    out = ["edge_id  confidence  source -> target  (evidence)"]
    for e in sorted(rows, key=lambda x: x["edge_id"]):
        s = nodes.get(e["source_id"], {}).get("name", e["source_id"])
        t = nodes.get(e["target_id"], {}).get("name", e["target_id"])
        out.append(f"{e['edge_id']}  {e['confidence']:<10}  {s} -[{e['relationship']}]-> {t}  ({e['evidence']})")
    return "\n".join(out) + "\n"


# ---------------------------------------------------------------- cli

def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("command", choices=["validate", "full", "context", "app", "blast", "todo"])
    p.add_argument("target", nargs="?", help="node_id for 'app' and 'blast'")
    p.add_argument("--register", default="register")
    p.add_argument("--direction", choices=["up", "down", "both"], default="both")
    p.add_argument("--depth", type=int, default=None)
    p.add_argument("--out", default=None)
    args = p.parse_args()

    nodes, edges = load_register(args.register)
    problems = validate(nodes, edges)

    if args.command == "validate":
        if problems:
            print("\n".join(problems))
            sys.exit(1)
        print(f"OK: {len(nodes)} nodes, {len(edges)} edges "
              f"({len(active_edges(edges))} active, "
              f"{len(edges) - len(active_edges(edges))} superseded)")
        return

    if problems:
        sys.exit("register has integrity errors - run 'validate':\n" + "\n".join(problems))

    if args.command == "full":
        out = view_full(nodes, edges)
    elif args.command == "context":
        out = view_context(nodes, edges)
    elif args.command == "app":
        if not args.target:
            sys.exit("usage: lineage.py app <APP_NODE_ID>")
        out = view_app(nodes, edges, args.target)
    elif args.command == "blast":
        if not args.target:
            sys.exit("usage: lineage.py blast <NODE_ID>")
        out = view_blast(nodes, edges, args.target, args.direction, args.depth)
    elif args.command == "todo":
        out = view_todo(edges, nodes)

    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(out, encoding="utf-8")
        print(f"written: {args.out}")
    else:
        print(out)


if __name__ == "__main__":
    main()
