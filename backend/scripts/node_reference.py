"""Write the site's node reference: one Markdown page per built-in node, from the registry.

    uv run python scripts/node_reference.py <out_dir>

`<out_dir>` is deleted and recreated. Run by the site's build, from its own repository (wirefly-dev/wirefly.dev,
`npm run reference`) on a checkout of this one: keep this command line as it is. The pages are not committed. The text comes from each node's help (its docstring or `help`), the
"At a glance" and "Settings" tables from its metadata and config schema.
"""

from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path
from typing import Any

from wirefly.registry import Registry, default_registry

# Where the pages are served (Astro `base` + the docs folder): the site's link checker wants absolute links.
URL_ROOT = "/reference"

CATEGORIES: dict[str, str] = {
    "common": "Common",
    "function": "Function",
    "logic": "Logic",
    "sequence": "Sequence",
    "parser": "Parsers",
    "network": "Network",
    "storage": "Storage",
    "dashboard": "Dashboard",
    "servers": "Servers",
    "subflows": "Subflows",
    "home": "Home",
    "desktop": "Desktop",
    "voice": "Voice",
}


def _category_title(key: str) -> str:
    return CATEGORIES.get(key, key.capitalize())


def _category_rank(key: str) -> int:
    order = list(CATEGORIES)
    return order.index(key) if key in order else len(order)


def reference_entries(registry: Registry) -> list[dict[str, Any]]:
    """The registry's built-in nodes (subflow ports included), in palette order."""
    entries = [e for e in registry.describe() if e.get("source") == "builtin"]
    return sorted(entries, key=lambda e: (_category_rank(e["category"]), e["label"].lower()))


def _type_of(prop: dict[str, Any], defs: dict[str, Any]) -> str:
    if "$ref" in prop:
        target = defs.get(prop["$ref"].rsplit("/", 1)[-1], {})
        return target.get("title", "object")
    if "enum" in prop:
        return "one of " + ", ".join(f"`{v}`" for v in prop["enum"])
    if "anyOf" in prop:
        branches = [b for b in prop["anyOf"] if b.get("type") != "null"]
        return " or ".join(_type_of(b, defs) for b in branches) or "any"
    t = prop.get("type")
    if t == "array":
        items = prop.get("items")
        return f"array of {_type_of(items, defs)}" if items else "array"
    if isinstance(t, list):
        return " or ".join(x for x in t if x != "null")
    return t or "any"


def _cell(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", " ")


def settings_rows(schema: dict[str, Any]) -> list[tuple[str, str, str]]:
    """(title, type, default) per config field, `name` left out."""
    defs = schema.get("$defs", {})
    rows = []
    for key, prop in schema.get("properties", {}).items():
        if key == "name":
            continue
        default = f"`{json.dumps(prop['default'], ensure_ascii=False)}`" if "default" in prop else "—"
        rows.append((prop.get("title", key), _type_of(prop, defs), default))
    return rows


def _demote_titles(markdown: str) -> str:
    """`# Title` lines become `## Title` (the page title is the node's label); code blocks untouched."""
    out, fenced = [], False
    for line in markdown.splitlines():
        if line.lstrip().startswith(("```", "~~~")):
            fenced = not fenced
        elif not fenced and line.startswith("# "):
            line = "#" + line
        out.append(line)
    return "\n".join(out)


def node_page(entry: dict[str, Any]) -> str:
    label = entry["label"]
    lines = [
        "---",
        f"title: {json.dumps(label, ensure_ascii=False)}",
        f"description: {json.dumps(entry.get('description') or '', ensure_ascii=False)}",
        "editUrl: false",  # generated and git-ignored: there is no file to edit on GitHub
        "---",
        "",
        _demote_titles((entry.get("help") or "").strip()),
        "",
        "## At a glance",
        "",
        "| | |",
        "|---|---|",
        f"| Type | `{entry['type']}` |",
        f"| Category | {_category_title(entry['category'])} |",
    ]
    ports = f"{entry['inputs']} / {entry['outputs']}"
    if entry.get("outputLabels"):
        ports += " (" + ", ".join(entry["outputLabels"]) + ")"
    lines.append(f"| Inputs / outputs | {_cell(ports)} |")
    if entry.get("widget"):
        lines.append(f"| Dashboard widget | `{entry['widget']}` |")
    if entry.get("uses"):
        lines.append("| Uses | " + _cell(", ".join(f"{k}: {v}" for k, v in entry["uses"].items())) + " |")
    if entry.get("provides"):
        lines.append(f"| Provides | `{entry['provides']}` |")
    rows = settings_rows(entry.get("config") or {})
    if rows:
        lines += ["", "## Settings", "", "| Setting | Type | Default |", "|---|---|---|"]
        lines += [f"| {_cell(t)} | {_cell(ty)} | {_cell(d)} |" for t, ty, d in rows]
    return "\n".join(lines) + "\n"


def _front(title: str, description: str, sidebar_label: str) -> str:
    """Front matter of an index page: listed first in its sidebar group, under `sidebar_label`."""
    return (
        f"---\ntitle: {json.dumps(title)}\ndescription: {json.dumps(description)}\neditUrl: false\n"
        f"sidebar:\n  label: {json.dumps(sidebar_label)}\n  order: 0\n---\n\n"
    )


def write_reference(registry: Registry, out_dir: Path) -> list[Path]:
    """Recreate `out_dir` with the pages; returns the files written.

    Each category is a folder named after its title ("Parsers"): Starlight names the sidebar group
    after the folder, and serves it at the slugified name (`/reference/parsers/`).
    """
    if out_dir.exists():
        shutil.rmtree(out_dir)
    out_dir.mkdir(parents=True)
    written: list[Path] = []
    by_cat: dict[str, list[dict[str, Any]]] = {}
    for entry in reference_entries(registry):
        by_cat.setdefault(entry["category"], []).append(entry)

    for cat, entries in by_cat.items():
        title = _category_title(cat)
        url = f"{URL_ROOT}/{title.lower()}"
        cat_dir = out_dir / title
        cat_dir.mkdir()
        for entry in entries:
            path = cat_dir / f"{entry['type']}.md"
            path.write_text(node_page(entry), encoding="utf-8")
            written.append(path)
        listing = "\n".join(f"- [{e['label']}]({url}/{e['type']}/) — {e.get('description') or ''}" for e in entries)
        index = cat_dir / "index.md"
        index.write_text(_front(f"{title} nodes", f"The {title} nodes.", "Overview") + listing + "\n", encoding="utf-8")
        written.append(index)

    total = sum(len(v) for v in by_cat.values())
    cats = "\n".join(
        f"- [{_category_title(c)}]({URL_ROOT}/{_category_title(c).lower()}/) — {len(v)} node{'s' if len(v) > 1 else ''}"
        for c, v in by_cat.items()
    )
    top = out_dir / "index.md"
    top.write_text(
        _front("Node reference", "Every node built into Wirefly.", "All nodes")
        + f"Wirefly ships {total} nodes. Each page is generated from the node's own help, the same text "
        "as the editor's Help panel.\n\n"
        + cats
        + "\n",
        encoding="utf-8",
    )
    written.append(top)
    return written


def main(argv: list[str]) -> int:
    if len(argv) != 1:
        print("usage: node_reference.py <out_dir>", file=sys.stderr)
        return 2
    files = write_reference(default_registry(), Path(argv[0]))
    print(f"node reference: {len(files)} pages in {argv[0]}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
