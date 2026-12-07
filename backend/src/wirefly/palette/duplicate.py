"""Duplicate a palette node into a project node, to customise it.

`duplicate_source` builds the file of the new node. The caller saves it through the Studio, which
validates it in its worker before anything is registered.

- A built-in or plugin class is copied from its module's source, with `type` and `label` replaced and
  the imports it needs (the module's own imports, and the module-level names it uses).
- A project node is copied from its file, with the other node classes of that file left out.
"""

from __future__ import annotations

import ast
import importlib.util
import inspect
import json
import re
import sys
import textwrap
from types import ModuleType
from typing import Any

from ..registry import Registry
from ..studio.service import NAME_RE, Studio

# a replacement of the source bytes [start, stop) by `new`
Edit = tuple[int, int, bytes]


def duplicate_source(registry: Registry, studio: Studio, type_: str, label: str) -> tuple[str, str, str]:
    """(file name, new type, code) of a copy of the node `type_`, labelled `label`.

    Raises ValueError for an empty label, an unknown type, a subflow, or a copy that cannot be named
    or that would lose a node it depends on. The code is not validated here.
    """
    label = label.strip()
    if not label:
        raise ValueError("the new node needs a label")
    cls = registry.get(type_)
    if cls is None:
        raise ValueError(f"no node of type {type_!r}")
    source = registry.source(type_)
    if source == "subflow":
        raise ValueError("a subflow cannot be duplicated: copy the nodes inside it instead")
    new_type = _new_type(registry, label)
    file_name = _new_file_name(studio, new_type, label)
    if source in ("project", "pack"):
        code = _project_code(studio, cls, new_type, label)
    elif source in ("builtin", "plugin"):
        code = _module_code(cls, source, new_type, label)
    else:
        raise ValueError(f"a {source} node cannot be duplicated")
    return file_name, new_type, code


# ------------------------------------------------------------- names


def _new_type(registry: Registry, label: str) -> str:
    """The label's slug (`my-csv`), prefixed my- when taken, then -2, -3… until free."""
    slug = re.sub("[^a-z0-9]+", "-", label.lower()).strip("-")
    if not slug:
        raise ValueError(f"the label {label!r} needs a letter or a digit")
    base = slug if registry.get(slug) is None else f"my-{slug}"
    candidate, n = base, 2
    while registry.get(candidate) is not None:
        candidate = f"{base}-{n}"
        n += 1
    return candidate


def _new_file_name(studio: Studio, type_: str, label: str) -> str:
    """The type with _ for -, unique in nodes/ (a broken file counts too)."""
    base = type_.replace("-", "_")
    name, n = base, 2
    while (studio.dir / f"{name}.py").exists():
        name = f"{base}_{n}"
        n += 1
    if not NAME_RE.match(name):
        raise ValueError(f"the label {label!r} gives the file name {name!r}: start the label with a letter (41 characters at most)")
    return name


# ------------------------------------------------------------- built-in and plugin classes


def _module_code(cls: type, source: str, new_type: str, label: str) -> str:
    module = sys.modules[cls.__module__]
    class_text = _retarget(textwrap.dedent(inspect.getsource(cls)), cls.__name__, {"type": new_type, "label": label})
    used = {n.id for n in ast.walk(ast.parse(class_text)) if isinstance(n, ast.Name)} - {cls.__name__}
    kind = "built-in" if source == "builtin" else "plugin"
    doc = _doc(f"Duplicated from the {kind} {cls.label or cls.type} node ({cls.__module__}), to customise.")
    head = [f'"""{doc}"""', "", "from __future__ import annotations", ""]
    imports = _imports(module, used, cls.__name__)
    if imports:
        head += imports + ["", ""]  # two blank lines before the class (PEP 8)
    return "\n".join(head) + "\n" + class_text.rstrip("\n") + "\n"


def _imports(module: ModuleType, used: set[str], own: str) -> list[str]:
    """Import lines for the names `used` by a copied class.

    The module's own top-level imports of those names (relative ones made absolute), the names it
    defines at top level, imported from the module, and the ones imported under TYPE_CHECKING.
    """
    tree = ast.parse(inspect.getsource(module))
    package = module.__package__ or module.__name__
    lines: list[str] = []
    type_checking: list[str] = []
    imported: set[str] = set()
    defined: set[str] = set()
    for stmt in tree.body:
        if isinstance(stmt, ast.ImportFrom) and stmt.module == "__future__":
            continue
        if isinstance(stmt, (ast.Import, ast.ImportFrom)):
            imported |= {_bound(a) for a in stmt.names}
            lines += _import_lines(stmt, package, used)
        elif isinstance(stmt, ast.If) and _is_type_checking(stmt.test):
            for sub in stmt.body:
                if isinstance(sub, (ast.Import, ast.ImportFrom)):
                    imported |= {_bound(a) for a in sub.names}
                    type_checking += _import_lines(sub, package, used)
        else:
            defined |= _defined_by(stmt)
    out = list(lines)
    names = sorted((used & defined) - imported - {own})
    if names:
        out.append(f"from {module.__name__} import {', '.join(names)}")
    if type_checking:
        out += ["from typing import TYPE_CHECKING", "", "if TYPE_CHECKING:"] + [f"    {line}" for line in type_checking]
    return out


def _import_lines(stmt: ast.Import | ast.ImportFrom, package: str, used: set[str]) -> list[str]:
    if isinstance(stmt, ast.Import):
        return [f"import {a.name}" + (f" as {a.asname}" if a.asname else "") for a in stmt.names if _bound(a) in used]
    module = importlib.util.resolve_name("." * stmt.level + (stmt.module or ""), package) if stmt.level else stmt.module
    names = [f"{a.name} as {a.asname}" if a.asname else a.name for a in stmt.names if a.name != "*" and _bound(a) in used]
    return [f"from {module} import {', '.join(names)}"] if names else []


def _defined_by(stmt: ast.stmt) -> set[str]:
    """The names a top-level statement binds in the module (not the names inside functions or classes)."""
    if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return {stmt.name}
    if isinstance(stmt, ast.Assign):
        return {n.id for t in stmt.targets for n in ast.walk(t) if isinstance(n, ast.Name)}
    if isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
        return {stmt.target.id}
    if isinstance(stmt, (ast.Import, ast.ImportFrom)):
        return {_bound(a) for a in stmt.names}
    bound: set[str] = set()
    for block in (getattr(stmt, "body", []), getattr(stmt, "orelse", []), getattr(stmt, "finalbody", [])):
        for sub in block:
            bound |= _defined_by(sub)
    for handler in getattr(stmt, "handlers", []):
        for sub in handler.body:
            bound |= _defined_by(sub)
    return bound


def _bound(alias: ast.alias) -> str:
    return alias.asname or alias.name.split(".")[0]


def _is_type_checking(test: ast.expr) -> bool:
    return isinstance(test, ast.Name) and test.id == "TYPE_CHECKING"


def _doc(text: str) -> str:
    return text.replace("\\", "\\\\").replace('"', '\\"')


# ------------------------------------------------------------- project nodes


def _project_code(studio: Studio, cls: type, new_type: str, label: str) -> str:
    """The file of a project node, with the other node classes of that file left out."""
    owner = next((name for name, types in studio.loaded.items() if cls.type in types), None)
    if owner is None:
        raise ValueError(f"the file of {cls.type!r} is not loaded")
    if owner.startswith("packs/"):  # a pack file: "packs/<pack>/<file>"
        _, pack, file = owner.split("/", 2)
        data = (studio.pack_path(pack) / f"{file}.py").read_bytes()
    else:
        data = studio.read(owner).encode()
    tree = ast.parse(data)
    starts = _line_starts(data)
    classes = [n for n in tree.body if isinstance(n, ast.ClassDef)]
    if not any(c.name == cls.__name__ for c in classes):
        raise ValueError(f"{cls.__name__} is not a class of nodes/{owner}.py")
    nodes = _node_classes(classes)
    dropped = {c.name for c in classes if c.name in nodes and c.name != cls.__name__}
    edits: list[Edit] = []
    kept: list[ast.stmt] = []
    for stmt in tree.body:
        if (isinstance(stmt, ast.ClassDef) and stmt.name in dropped) or _is_assign_to(stmt, "NODES"):
            edits.append(_cut(data, starts, _first_line(stmt), stmt.end_lineno or stmt.lineno))
        else:
            kept.append(stmt)
    needed = {n.id for stmt in kept for n in ast.walk(stmt) if isinstance(n, ast.Name)} & dropped
    if needed:
        raise ValueError(
            f"{cls.__name__} uses {', '.join(sorted(needed))} from nodes/{owner}.py, which the copy would not keep: "
            "copy that node's file by hand instead"
        )
    target = next(c for c in classes if c.name == cls.__name__)
    edits += _attribute_edits(data, target, {"type": new_type, "label": label})
    return _apply(data, edits).decode()


def _node_classes(classes: list[ast.ClassDef]) -> set[str]:
    """The classes that are nodes: those with a `type`, and those inheriting from one of them."""
    names = {c.name for c in classes if any(_is_assign_to(s, "type") for s in c.body)}
    grew = True
    while grew:
        grew = False
        for c in classes:
            if c.name not in names and any(isinstance(b, ast.Name) and b.id in names for b in c.bases):
                names.add(c.name)
                grew = True
    return names


# ------------------------------------------------------------- source edits (byte offsets)


def _retarget(text: str, class_name: str, values: dict[str, str]) -> str:
    data = text.encode()
    tree = ast.parse(data)
    cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == class_name)
    return _apply(data, _attribute_edits(data, cls, values)).decode()


def _attribute_edits(data: bytes, cls: ast.ClassDef, values: dict[str, str]) -> list[Edit]:
    """Set the class attributes `values`: an existing one gets the new value, a missing one is added after the docstring."""
    starts = _line_starts(data)
    edits: list[Edit] = []
    found: set[str] = set()
    for stmt in cls.body:
        hit = _assigned_name(stmt)
        if hit is None or hit[0] not in values or hit[0] in found:
            continue
        name, value = hit
        found.add(name)
        start = starts[value.lineno - 1] + value.col_offset
        stop = starts[(value.end_lineno or value.lineno) - 1] + (value.end_col_offset or value.col_offset)
        edits.append((start, stop, _literal(values[name]).encode()))
    missing = [name for name in values if name not in found]
    if not missing:
        return edits
    body = cls.body
    after_doc = 1 if _is_docstring(body[0]) else 0
    if after_doc < len(body):
        anchor = body[after_doc]
        pos, indent, prefix = starts[_first_line(anchor) - 1], " " * anchor.col_offset, ""
    else:
        doc = body[0]
        indent = " " * doc.col_offset
        if doc.end_lineno is not None and doc.end_lineno < len(starts):
            pos, prefix = starts[doc.end_lineno], ""
        else:  # the class ends the file without a newline
            pos, prefix = len(data), "\n"
    text = prefix + "".join(f"{indent}{name} = {_literal(values[name])}\n" for name in missing)
    edits.append((pos, pos, text.encode()))
    return edits


def _cut(data: bytes, starts: list[int], first: int, last: int) -> Edit:
    """Remove the lines first..last (1-based, inclusive) and the blank lines right after them."""
    lines = data.split(b"\n")
    end = last + 1
    while end <= len(lines) and not lines[end - 1].strip():
        end += 1
    stop = starts[end - 1] if end <= len(starts) else len(data)
    return starts[first - 1], stop, b""


def _apply(data: bytes, edits: list[Edit]) -> bytes:
    for start, stop, new in sorted(edits, key=lambda e: e[0], reverse=True):
        data = data[:start] + new + data[stop:]
    return data


def _line_starts(data: bytes) -> list[int]:
    starts, i = [0], data.find(b"\n")
    while i != -1:
        starts.append(i + 1)
        i = data.find(b"\n", i + 1)
    return starts


def _first_line(stmt: ast.stmt) -> int:
    """The first line of a statement, its decorators included."""
    return min([stmt.lineno] + [d.lineno for d in getattr(stmt, "decorator_list", [])])


def _assigned_name(stmt: ast.stmt) -> tuple[str, ast.expr] | None:
    if isinstance(stmt, ast.Assign) and len(stmt.targets) == 1 and isinstance(stmt.targets[0], ast.Name):
        return stmt.targets[0].id, stmt.value
    if isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name) and stmt.value is not None:
        return stmt.target.id, stmt.value
    return None


def _is_assign_to(stmt: ast.stmt, name: str) -> bool:
    hit = _assigned_name(stmt)
    return hit is not None and hit[0] == name


def _is_docstring(stmt: ast.stmt) -> bool:
    return isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Constant) and isinstance(stmt.value.value, str)


def _literal(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False)


def copy_widget(registry: Registry, studio: Studio, type_: str) -> str | None:
    """A pack node's own HTML widget goes with its copy: into the project's widgets/ when that name is free
    ("copied"); otherwise the project's widget of that name is the one used ("kept"). None: no such widget."""
    from ..widgets import WidgetStore

    cls = registry.get(type_)
    kind = getattr(cls, "widget", None) if cls else None
    pack = registry.pack(type_)
    if not (isinstance(kind, str) and kind.startswith("html:") and pack):
        return None
    name = kind[5:]
    store = WidgetStore(studio.root, studio.packs_dir)
    if not store.exists(f"{pack}/{name}"):
        return None
    if store.exists(name):
        return "kept"
    store.write(name, store.read(f"{pack}/{name}"))
    return "copied"
