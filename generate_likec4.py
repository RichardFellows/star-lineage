#!/usr/bin/env python3
"""Generate a LikeC4 model from the register CSVs.

The register (register/*.csv) stays the source of truth; this emits
likec4/model.likec4 for the interactive viewer / GitLab Pages site.

Usage:
  python3 generate_likec4.py [--register PATH] [--out likec4/model.likec4]
  python3 generate_likec4.py --check     # exit 1 if the committed model is stale

Mapping:
  component type        -> element kind (styled where known, plain otherwise)
  parent_id containment -> element nesting (the viewer's expand/collapse)
  relationship          -> relationship kind; low/assumed confidence edges use
                           the dotted 'unverified' kind with the real
                           relationship kept in the edge label
  status != active      -> tag on the element
  superseded edges      -> omitted (same rule as the Mermaid views)
"""

import argparse
import re
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from lineage import UNVERIFIED, active_edges, load_register, validate

KIND_STYLES = {
    "feed_file":       ["shape storage", "color sky"],
    "output_file":     ["shape storage", "color sky"],
    "autosys_job":     ["shape queue", "color amber"],
    "batch_execute":   ["color amber"],
    "system_task":     ["color muted"],
    "ssis_package":    ["color green"],
    "stored_proc":     ["color green"],
    "dotnet_app":      ["color indigo"],
    "table_staging":   ["shape cylinder", "color muted"],
    "table_transform": ["shape cylinder", "color gray"],
    "table_reporting": ["shape cylinder", "color secondary"],
    "app":             ["color red"],
    "consumer":        ["shape person", "color amber"],
}


def lid(s):
    """node_id / type -> valid LikeC4 identifier."""
    s = re.sub(r"[^A-Za-z0-9_]", "_", s or "").lower()
    return s if re.match(r"^[a-z_]", s) else "n_" + s


def q(s):
    return '"%s"' % (s or "").replace('"', "'")


def generate(nodes, edges):
    # identifier collisions would silently merge nodes; refuse instead
    by_lid = defaultdict(list)
    for nid in nodes:
        by_lid[lid(nid)].append(nid)
    clashes = {k: v for k, v in by_lid.items() if len(v) > 1}
    if clashes:
        sys.exit(f"node_ids collide after identifier sanitising: {clashes}")

    children = defaultdict(list)
    roots = []
    for n in nodes.values():
        p = n.get("parent_id")
        if p and p in nodes:
            children[p].append(n)
        else:
            roots.append(n)

    def fqn(nid):
        parts, cur = [], nid
        while cur:
            parts.append(lid(cur))
            parent = nodes.get(cur, {}).get("parent_id", "")
            cur = parent if parent in nodes else ""
        return ".".join(reversed(parts))

    es = active_edges(edges)
    elem_kinds = sorted({lid(n.get("type") or "component") for n in nodes.values()})
    rel_kinds = sorted({lid(e.get("relationship") or "relates") for e in es
                        if e.get("confidence", "").lower() not in UNVERIFIED})
    tags = sorted({lid(n["status"]) for n in nodes.values()
                   if n.get("status") and n["status"] != "active"})

    out = ["// GENERATED - do not edit. Source: register/*.csv via generate_likec4.py", ""]

    out.append("specification {")
    for k in elem_kinds:
        style = KIND_STYLES.get(k)
        if style:
            out.append(f"  element {k} {{")
            out.append("    style {")
            out.extend(f"      {s}" for s in style)
            out.append("    }")
            out.append("  }")
        else:
            out.append(f"  element {k}")
    for r in rel_kinds:
        out.append(f"  relationship {r}")
    out.append("  relationship unverified {")
    out.append("    line dotted")
    out.append("    color amber")
    out.append("  }")
    for t in tags:
        out.append(f"  tag {t}")
    out.append("}")
    out.append("")

    def emit(n, indent):
        pad = "  " * indent
        body = []
        if n.get("status") and n["status"] != "active":
            body.append(f"{pad}  #{lid(n['status'])}")
        if n.get("notes"):
            body.append(f"{pad}  description {q(n['notes'])}")
        kids = sorted(children.get(n["node_id"], []), key=lambda x: x["node_id"])
        head = f"{pad}{lid(n['node_id'])} = {lid(n.get('type') or 'component')} {q(n['name'])}"
        if body or kids:
            out.append(head + " {")
            out.extend(body)
            for k in kids:
                emit(k, indent + 1)
            out.append(pad + "}")
        else:
            out.append(head)

    out.append("model {")
    for n in sorted(roots, key=lambda x: x["node_id"]):
        emit(n, 1)
    out.append("")
    for e in sorted(es, key=lambda x: x["edge_id"]):
        rel = e.get("relationship") or "relates"
        if e.get("confidence", "").lower() in UNVERIFIED:
            kind, title = "unverified", f"{rel} ({e.get('confidence', 'assumed')})"
        else:
            kind, title = lid(rel), rel
        out.append(f"  {fqn(e['source_id'])} -[{kind}]-> {fqn(e['target_id'])} {q(title)}")
    out.append("}")
    out.append("")

    out.append("views {")
    out.append("  view index {")
    out.append('    title "STAR estate - context"')
    out.append("    include *")
    out.append("  }")
    for n in sorted(roots, key=lambda x: x["node_id"]):
        if children.get(n["node_id"]):
            vid = lid(n["node_id"])
            out.append(f"  view {vid}_detail of {vid} {{")
            out.append(f"    title {q(n['name'] + ' - detail')}")
            out.append("    include *")
            out.append("  }")
    out.append("}")
    return "\n".join(out) + "\n"


def main():
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--register", default="register")
    ap.add_argument("--out", default="likec4/model.likec4")
    ap.add_argument("--check", action="store_true",
                    help="compare against the existing file; exit 1 if stale")
    args = ap.parse_args()

    nodes, edges = load_register(args.register)
    problems = validate(nodes, edges)
    if problems:
        sys.exit("register has integrity errors - run 'lineage.py validate':\n"
                 + "\n".join(problems))

    text = generate(nodes, edges)
    out = Path(args.out)
    if args.check:
        if not out.exists() or out.read_text(encoding="utf-8") != text:
            sys.exit(f"{out} is stale - rerun: python3 generate_likec4.py")
        print(f"OK: {out} is up to date")
        return
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text, encoding="utf-8")
    print(f"written: {out}")


if __name__ == "__main__":
    main()
