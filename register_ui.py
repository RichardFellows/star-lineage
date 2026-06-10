#!/usr/bin/env python3
"""Local web UI for maintaining the STAR register CSVs.

Stdlib only, like lineage.py:

    python3 register_ui.py [--register PATH] [--port 8765]

Open http://127.0.0.1:8765. Forms only offer valid choices (existing node IDs,
known types, relationship/confidence vocabularies), and every save re-runs the
same integrity checks as `lineage.py validate` against the would-be register,
refusing to write anything that introduces a new problem (broken reference,
duplicate active edge, self-loop, parent cycle, dangling superseded_by).
Renaming a node or edge ID cascades to everything that references it.
"""

import argparse
import csv
import re
import sys
from html import escape as esc
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote_plus, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))
import lineage
from lineage import EDGE_FIELDS, NODE_FIELDS, load_register, validate

LAYERS = ["", "ingest", "staging", "transform", "reporting", "distribution"]
STATUSES = ["active", "planned", "decommissioned"]
RELATIONSHIPS = ["triggers", "executes", "reads", "read_by", "writes",
                 "produces", "consumed_by"]
CONFIDENCES = ["high", "medium", "low", "assumed"]
KNOWN_TYPES = sorted(set(lineage.CLASS_DEFS) | set(lineage.SHAPES))

REG_DIR = "register"

CSS = """
body { font-family: system-ui, sans-serif; margin: 1.5rem auto; max-width: 72rem;
       padding: 0 1rem; color: #222; }
nav a { margin-right: 1.2rem; }
table { border-collapse: collapse; width: 100%; margin: 1rem 0; font-size: 0.9rem; }
th, td { border: 1px solid #ccc; padding: 0.3rem 0.5rem; text-align: left; }
th { background: #f0f2f5; }
tr.superseded td { color: #999; }
form.grid { display: grid; grid-template-columns: 9rem 1fr; gap: 0.5rem 0.8rem;
            max-width: 46rem; align-items: start; }
form.grid label { font-weight: 600; padding-top: 0.3rem; }
form.grid input, form.grid select { width: 100%; box-sizing: border-box; }
input, select { padding: 0.3rem; font: inherit; }
small { color: #666; }
button { padding: 0.35rem 1.2rem; font: inherit; cursor: pointer; }
.errors { background: #fdecea; border: 1px solid #c0392b; padding: 0.5rem 1rem; margin: 1rem 0; }
.flash  { background: #e6f4ea; border: 1px solid #2ca02c; padding: 0.5rem 1rem; margin: 1rem 0; }
.warn   { background: #fff3cd; border: 1px solid #b8860b; padding: 0.5rem 1rem; margin: 1rem 0; }
textarea { width: 100%; font-family: monospace; font-size: 0.85rem; }
"""


# ---------------------------------------------------------------- html helpers

def page(title, body, flash="", errors=()):
    err = ""
    if errors:
        items = "".join(f"<li>{esc(p)}</li>" for p in errors)
        err = f'<div class="errors"><b>Not saved:</b><ul>{items}</ul></div>'
    fl = f'<div class="flash">{esc(flash)}</div>' if flash else ""
    return f"""<!doctype html>
<html><head><meta charset="utf-8"><title>{esc(title)}</title><style>{CSS}</style></head>
<body>
<nav><a href="/">Dashboard</a><a href="/components">Components</a><a href="/edges">Edges</a><a href="/diagram">Diagrams</a></nav>
<h1>{esc(title)}</h1>
{fl}{err}
{body}
</body></html>"""


def tin(name, value="", required=False, listid=""):
    attrs = f' list="{listid}"' if listid else ""
    if required:
        attrs += " required"
    return f'<input name="{name}" value="{esc(value)}"{attrs}>'


def sel(name, options, value="", required=False, labels=None):
    options = list(options)
    if value and value not in options:
        options.append(value)
    out = ['<select name="%s"%s>' % (name, " required" if required else "")]
    if required and value == "":
        out.append('<option value="" selected disabled>-- choose --</option>')
    for o in options:
        lab = labels[o] if labels and o in labels else (o or "(none)")
        s = " selected" if o == value else ""
        out.append(f'<option value="{esc(o)}"{s}>{esc(lab)}</option>')
    out.append("</select>")
    return "".join(out)


def datalist(listid, options):
    opts = "".join(f'<option value="{esc(o)}">' for o in options)
    return f'<datalist id="{listid}">{opts}</datalist>'


def node_labels(nodes):
    return {nid: f"{nid} — {n.get('name', '')}" for nid, n in nodes.items()}


def form_rows(fields):
    out = []
    for label, control, hint in fields:
        h = f"<br><small>{esc(hint)}</small>" if hint else ""
        out.append(f"<label>{label}</label><span>{control}{h}</span>")
    return "".join(out)


# ---------------------------------------------------------------- persistence

def write_csv(path, fields, rows):
    tmp = Path(str(path) + ".tmp")
    with open(tmp, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields, lineterminator="\n")
        w.writeheader()
        for r in rows:
            w.writerow({k: r.get(k, "") for k in fields})
    tmp.replace(path)


def save_register(nodes, edges):
    reg = Path(REG_DIR)
    write_csv(reg / "components.csv", NODE_FIELDS, nodes.values())
    write_csv(reg / "lineage.csv", EDGE_FIELDS, edges.values())


def next_edge_id(edges):
    mx = 0
    for eid in edges:
        m = re.fullmatch(r"E(\d+)", eid)
        if m:
            mx = max(mx, int(m.group(1)))
    return f"E{mx + 1:03d}"


def new_problems(before, nodes, edges):
    """Validation problems not already present before the change."""
    return [p for p in validate(nodes, edges) if p not in before]


# ---------------------------------------------------------------- components

def component_form(nodes, v=None, orig=""):
    vals = {f: "" for f in NODE_FIELDS}
    vals["status"] = "active"
    if v:
        vals.update({k: v.get(k, "") for k in NODE_FIELDS})
    labels = node_labels(nodes)
    parents = [""] + sorted(nid for nid in nodes if nid != orig)
    apps = sorted({n.get("app", "") for n in nodes.values() if n.get("app")})
    fields = [
        ("node_id", tin("node_id", vals["node_id"], required=True),
         "stable unique ID, never reused (e.g. SLS-SP-LIMITS)"),
        ("name", tin("name", vals["name"], required=True), ""),
        ("type", tin("type", vals["type"], required=True, listid="types"),
         "known types get shapes/colours; free text allowed"),
        ("parent_id", sel("parent_id", parents, vals["parent_id"], labels=labels),
         "containment - children roll up to this node in the context view"),
        ("app", tin("app", vals["app"], listid="apps"),
         "diagram cluster; use EXTERNAL for feeds/consumers outside the estate"),
        ("layer", sel("layer", LAYERS, vals["layer"]), ""),
        ("status", sel("status", STATUSES, vals["status"]), ""),
        ("notes", tin("notes", vals["notes"]), ""),
    ]
    out = ['<form class="grid" method="post" action="/components/save">']
    if orig:
        out.append(f'<input type="hidden" name="orig_id" value="{esc(orig)}">')
    out.append(form_rows(fields))
    out.append("<span></span><span><button>Save component</button></span></form>")
    out.append(datalist("types", KNOWN_TYPES))
    out.append(datalist("apps", apps))
    if orig:
        out.append('<form method="post" action="/components/delete" '
                   "onsubmit=\"return confirm('Delete this component?')\" "
                   'style="margin-top:1rem">'
                   f'<input type="hidden" name="orig_id" value="{esc(orig)}">'
                   "<button>Delete component</button></form>")
    return "".join(out)


def components_body(nodes):
    head = "<tr>" + "".join(f"<th>{f}</th>" for f in NODE_FIELDS) + "</tr>"
    rows = []
    for n in sorted(nodes.values(), key=lambda x: x["node_id"]):
        cells = [f'<td><a href="/components/edit?id={quote_plus(n["node_id"])}">'
                 f'{esc(n["node_id"])}</a></td>']
        cells += [f"<td>{esc(n.get(f, ''))}</td>" for f in NODE_FIELDS[1:]]
        rows.append("<tr>" + "".join(cells) + "</tr>")
    return (f"<table>{head}{''.join(rows)}</table>"
            "<h2>Add component</h2>" + component_form(nodes))


def edges_table(edge_list, nodes, heading=""):
    if not edge_list:
        return ""
    rows = []
    for e in edge_list:
        cls = ' class="superseded"' if e.get("superseded_by") else ""
        rows.append(
            f"<tr{cls}>"
            f'<td><a href="/edges/edit?id={quote_plus(e["edge_id"])}">{esc(e["edge_id"])}</a></td>'
            f'<td>{esc(e.get("source_id", ""))}</td>'
            f'<td>{esc(e.get("relationship", ""))}</td>'
            f'<td>{esc(e.get("target_id", ""))}</td>'
            f'<td>{esc(e.get("evidence", ""))}</td>'
            f'<td>{esc(e.get("confidence", ""))}</td>'
            f'<td>{esc(e.get("superseded_by", ""))}</td></tr>')
    head = ("<tr><th>edge_id</th><th>source</th><th>relationship</th><th>target</th>"
            "<th>evidence</th><th>confidence</th><th>superseded_by</th></tr>")
    h = f"<h2>{esc(heading)}</h2>" if heading else ""
    return f"{h}<table>{head}{''.join(rows)}</table>"


def edit_component_body(nodes, edges, nid):
    related = [e for e in edges.values()
               if nid in (e.get("source_id"), e.get("target_id"))]
    return (component_form(nodes, nodes[nid], orig=nid)
            + edges_table(sorted(related, key=lambda x: x["edge_id"]),
                          nodes, "Edges touching this component"))


def save_component(form):
    nodes, edges = load_register(REG_DIR)
    before = set(validate(nodes, edges))
    v = {f: form.get(f, "").strip() for f in NODE_FIELDS}
    orig = form.get("orig_id", "").strip()
    title = f"Edit {orig}" if orig else "Components"

    errors = [f"{f} is required" for f in ("node_id", "name", "type") if not v[f]]
    if orig and orig not in nodes:
        errors.append(f"original node '{orig}' no longer exists - reload and retry")
    if v["node_id"] and v["node_id"] != orig and v["node_id"] in nodes:
        errors.append(f"node_id '{v['node_id']}' already exists")
    if errors:
        return "page", page(title, component_form(nodes, v, orig), errors=errors)

    renamed = bool(orig) and v["node_id"] != orig
    new_nodes = {}
    for k, n in nodes.items():
        if k == orig:
            new_nodes[v["node_id"]] = v
        else:
            n = dict(n)
            if renamed and n.get("parent_id") == orig:
                n["parent_id"] = v["node_id"]
            new_nodes[k] = n
    if not orig:
        new_nodes[v["node_id"]] = v
    new_edges = {k: dict(e) for k, e in edges.items()}
    if renamed:
        for e in new_edges.values():
            for end in ("source_id", "target_id"):
                if e.get(end) == orig:
                    e[end] = v["node_id"]

    problems = new_problems(before, new_nodes, new_edges)
    if problems:
        return "page", page(title, component_form(nodes, v, orig), errors=problems)
    save_register(new_nodes, new_edges)
    return "redirect", "/components?msg=" + quote_plus(f"saved {v['node_id']}")


def delete_component(form):
    nodes, edges = load_register(REG_DIR)
    before = set(validate(nodes, edges))
    nid = form.get("orig_id", "").strip()
    if nid not in nodes:
        return "redirect", "/components?msg=" + quote_plus(f"{nid} not found")
    new_nodes = {k: n for k, n in nodes.items() if k != nid}
    problems = new_problems(before, new_nodes, edges)
    if problems:
        return "page", page(f"Edit {nid}", edit_component_body(nodes, edges, nid),
                            errors=["still referenced - remove these first:"] + problems)
    save_register(new_nodes, edges)
    return "redirect", "/components?msg=" + quote_plus(f"deleted {nid}")


# ---------------------------------------------------------------- edges

def edge_form(nodes, edges, v=None, orig=""):
    vals = {f: "" for f in EDGE_FIELDS}
    if not orig:
        vals["edge_id"] = next_edge_id(edges)
    if v:
        vals.update({k: v.get(k, "") for k in EDGE_FIELDS})
    labels = node_labels(nodes)
    nids = sorted(nodes)
    eids = [""] + sorted(eid for eid in edges if eid != orig)
    fields = [
        ("edge_id", tin("edge_id", vals["edge_id"], required=True), ""),
        ("source_id", sel("source_id", nids, vals["source_id"], required=True,
                          labels=labels), ""),
        ("target_id", sel("target_id", nids, vals["target_id"], required=True,
                          labels=labels), ""),
        ("relationship", sel("relationship", RELATIONSHIPS, vals["relationship"],
                             required=True), "direction is source -> target"),
        ("evidence", tin("evidence", vals["evidence"], required=True),
         "e.g. Autosys JIL, sysdepends extract, dtsx source, interface catalogue, assumed"),
        ("confidence", sel("confidence", CONFIDENCES, vals["confidence"], required=True),
         "low/assumed render dashed and appear in the todo list"),
        ("superseded_by", sel("superseded_by", eids, vals["superseded_by"]),
         "set on the OLD coarse edge, pointing at the refined edge that replaces it"),
        ("notes", tin("notes", vals["notes"]), ""),
    ]
    out = ['<form class="grid" method="post" action="/edges/save">']
    if orig:
        out.append(f'<input type="hidden" name="orig_id" value="{esc(orig)}">')
    out.append(form_rows(fields))
    out.append("<span></span><span><button>Save edge</button></span></form>")
    if orig:
        out.append('<form method="post" action="/edges/delete" '
                   "onsubmit=\"return confirm('Delete this edge?')\" "
                   'style="margin-top:1rem">'
                   f'<input type="hidden" name="orig_id" value="{esc(orig)}">'
                   "<button>Delete edge</button></form>")
    return "".join(out)


def edges_body(nodes, edges):
    ordered = sorted(edges.values(), key=lambda x: x["edge_id"])
    return (edges_table(ordered, nodes)
            + "<p><small>Greyed rows are superseded (kept for audit, excluded from diagrams).</small></p>"
            + "<h2>Add edge</h2>" + edge_form(nodes, edges))


def save_edge(form):
    nodes, edges = load_register(REG_DIR)
    before = set(validate(nodes, edges))
    v = {f: form.get(f, "").strip() for f in EDGE_FIELDS}
    orig = form.get("orig_id", "").strip()
    title = f"Edit {orig}" if orig else "Edges"

    required = ("edge_id", "source_id", "target_id", "relationship",
                "evidence", "confidence")
    errors = [f"{f} is required" for f in required if not v[f]]
    if orig and orig not in edges:
        errors.append(f"original edge '{orig}' no longer exists - reload and retry")
    if v["edge_id"] and v["edge_id"] != orig and v["edge_id"] in edges:
        errors.append(f"edge_id '{v['edge_id']}' already exists")
    if errors:
        return "page", page(title, edge_form(nodes, edges, v, orig), errors=errors)

    renamed = bool(orig) and v["edge_id"] != orig
    new_edges = {}
    for k, e in edges.items():
        if k == orig:
            new_edges[v["edge_id"]] = v
        else:
            e = dict(e)
            if renamed and e.get("superseded_by") == orig:
                e["superseded_by"] = v["edge_id"]
            new_edges[k] = e
    if not orig:
        new_edges[v["edge_id"]] = v

    problems = new_problems(before, nodes, new_edges)
    if problems:
        return "page", page(title, edge_form(nodes, edges, v, orig), errors=problems)
    save_register(nodes, new_edges)
    return "redirect", "/edges?msg=" + quote_plus(f"saved {v['edge_id']}")


def delete_edge(form):
    nodes, edges = load_register(REG_DIR)
    before = set(validate(nodes, edges))
    eid = form.get("orig_id", "").strip()
    if eid not in edges:
        return "redirect", "/edges?msg=" + quote_plus(f"{eid} not found")
    new_edges = {k: e for k, e in edges.items() if k != eid}
    problems = new_problems(before, nodes, new_edges)
    if problems:
        return "page", page(f"Edit {eid}", edge_form(nodes, edges, edges[eid], eid),
                            errors=["still referenced - fix these first:"] + problems)
    save_register(nodes, new_edges)
    return "redirect", "/edges?msg=" + quote_plus(f"deleted {eid}")


# ---------------------------------------------------------------- dashboard / diagrams

def dashboard_body(nodes, edges):
    problems = validate(nodes, edges)
    active = lineage.active_edges(edges)
    unverified = [e for e in active
                  if e.get("confidence", "").lower() in lineage.UNVERIFIED]
    if problems:
        items = "".join(f"<li>{esc(p)}</li>" for p in problems)
        status = f'<div class="errors"><b>Validation problems:</b><ul>{items}</ul></div>'
    else:
        status = '<div class="flash">Register valid.</div>'
    body = (status
            + f"<p>{len(nodes)} components, {len(edges)} edges "
              f"({len(active)} active, {len(edges) - len(active)} superseded, "
              f"{len(unverified)} unverified).</p>")
    body += edges_table(sorted(unverified, key=lambda x: x["edge_id"]), nodes,
                        "Unverified edges (todo)")
    return body


def diagram_body(nodes, edges, q):
    view = q.get("view", "context")
    target = q.get("target", "")
    direction = q.get("direction", "both")
    depth = q.get("depth", "")
    labels = node_labels(nodes)
    controls = (
        '<form method="get" action="/diagram">'
        f' view {sel("view", ["context", "full", "app", "blast"], view)}'
        f' target {sel("target", [""] + sorted(nodes), target, labels=labels)}'
        f' direction {sel("direction", ["both", "up", "down"], direction)}'
        f' depth <input name="depth" value="{esc(depth)}" size="3" style="width:3rem">'
        " <button>Render</button></form>"
        "<p><small>target applies to app/blast views; direction/depth to blast only.</small></p>")
    if validate(nodes, edges):
        return controls + '<div class="warn">Fix validation problems first (see Dashboard).</div>'
    text = ""
    if view == "context":
        text = lineage.view_context(nodes, edges)
    elif view == "full":
        text = lineage.view_full(nodes, edges)
    elif view in ("app", "blast"):
        if target not in nodes:
            return controls + f'<div class="warn">pick a target node for the {esc(view)} view</div>'
        if view == "app":
            text = lineage.view_app(nodes, edges, target)
        else:
            d = int(depth) if depth.strip().isdigit() else None
            text = lineage.view_blast(nodes, edges, target, direction, d)
    return (controls
            + f'<pre class="mermaid">{esc(text)}</pre>'
            + f'<h2>Mermaid source</h2><textarea rows="14" readonly>{esc(text)}</textarea>'
            + '<script type="module">'
              'import mermaid from "https://cdn.jsdelivr.net/npm/mermaid@10/dist/mermaid.esm.min.mjs";'
              "mermaid.initialize({ startOnLoad: true });"
              "</script>")


# ---------------------------------------------------------------- http server

class Handler(BaseHTTPRequestHandler):

    def _send(self, content, status=200):
        data = content.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _redirect(self, url):
        self.send_response(303)
        self.send_header("Location", url)
        self.end_headers()

    def do_GET(self):
        sp = urlsplit(self.path)
        q = {k: v[0] for k, v in parse_qs(sp.query).items()}
        msg = q.get("msg", "")
        try:
            nodes, edges = load_register(REG_DIR)
            if sp.path == "/":
                self._send(page("STAR register", dashboard_body(nodes, edges), flash=msg))
            elif sp.path == "/components":
                self._send(page("Components", components_body(nodes), flash=msg))
            elif sp.path == "/components/edit":
                nid = q.get("id", "")
                if nid in nodes:
                    self._send(page(f"Edit {nid}", edit_component_body(nodes, edges, nid)))
                else:
                    self._send(page("Not found", f"<p>unknown node_id '{esc(nid)}'</p>"), 404)
            elif sp.path == "/edges":
                self._send(page("Edges", edges_body(nodes, edges), flash=msg))
            elif sp.path == "/edges/edit":
                eid = q.get("id", "")
                if eid in edges:
                    self._send(page(f"Edit {eid}", edge_form(nodes, edges, edges[eid], eid)))
                else:
                    self._send(page("Not found", f"<p>unknown edge_id '{esc(eid)}'</p>"), 404)
            elif sp.path == "/diagram":
                self._send(page("Diagrams", diagram_body(nodes, edges, q)))
            else:
                self._send(page("Not found", "<p>no such page</p>"), 404)
        except Exception as e:  # surface rather than a hung connection
            self._send(page("Error", f"<pre>{esc(repr(e))}</pre>"), 500)

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        form = {k: v[0] for k, v in
                parse_qs(self.rfile.read(length).decode("utf-8")).items()}
        routes = {
            "/components/save": save_component,
            "/components/delete": delete_component,
            "/edges/save": save_edge,
            "/edges/delete": delete_edge,
        }
        path = urlsplit(self.path).path
        if path not in routes:
            self._send(page("Not found", "<p>no such action</p>"), 404)
            return
        try:
            kind, payload = routes[path](form)
        except Exception as e:
            self._send(page("Error", f"<pre>{esc(repr(e))}</pre>"), 500)
            return
        if kind == "redirect":
            self._redirect(payload)
        else:
            self._send(payload)

    def log_message(self, fmt, *args):
        pass  # keep the terminal quiet


def main():
    global REG_DIR
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--register", default="register")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8765)
    args = ap.parse_args()
    REG_DIR = args.register
    load_register(REG_DIR)  # fail fast if the CSVs aren't there
    srv = ThreadingHTTPServer((args.host, args.port), Handler)
    print(f"register UI: http://{args.host}:{args.port}  (register: {REG_DIR})")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
