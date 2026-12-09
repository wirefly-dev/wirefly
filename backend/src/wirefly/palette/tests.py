"""A pack's test flows ([tests] of its manifest): listed tab by tab, and imported into the project one at a time.

The test flows are a Wirefly project inside the pack (`examples/tests`: wirefly.yaml, flows/, dashboard.yaml).
Each of its tabs can be imported on its own: the tab, its code files, the tabs it uses (a node of another tab
named in its settings: a server node, a Catch's scope…) and its widgets' places on the dashboard pages.

A tab is imported under its own id: one that a tab of the project already has, and that was not imported from
this pack, is refused rather than renamed, as are node ids that the project uses elsewhere. The tabs imported
from a pack are noted in its record (nodes/packs/packs.yaml, `tests`): importing one again replaces it.
"""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path
from typing import Any, Protocol

from ..project import Project
from ..registry import Registry
from ..runtime import FlowDef
from ..studio.service import Studio
from .git import _records, _save_records
from .manifest import ManifestError


class TestsError(ValueError):
    """The pack has no test flows (404), or this tab cannot be imported (409): the message says why."""

    def __init__(self, message: str, status: int = 409) -> None:
        super().__init__(message)
        self.status = status


def tests_dir(studio: Studio, pack: str) -> Path:
    """The pack's test project. TestsError when it has none."""
    try:
        manifest = studio.pack_manifest(pack)
    except ManifestError as exc:
        raise TestsError(f"the pack {pack!r} has no manifest: no test flows", 404) from exc
    if manifest.tests is None:
        raise TestsError(f"the pack {pack!r} ships no test flows", 404)
    folder = studio.pack_path(pack) / manifest.tests.flows
    if not (folder / "wirefly.yaml").is_file():
        raise TestsError(f"{manifest.tests.flows}/wirefly.yaml is missing in the pack {pack!r}", 404)
    return folder


def read_tests(studio: Studio, pack: str, registry: Registry) -> tuple[list[FlowDef], dict[str, Any]]:
    """The pack's test tabs (in their order, code included) and their dashboard."""
    project = Project(tests_dir(studio, pack), registry)
    return project.load_flows(), project.load_dashboard()


def imported(studio: Studio, pack: str) -> list[str]:
    """The tabs imported from the pack's test flows."""
    return list(_records(studio).get(pack, {}).get("tests") or [])


def note_imported(studio: Studio, pack: str, tabs: Iterable[str]) -> None:
    """Remember that these tabs came from the pack's test flows (importing them again replaces them)."""
    records = _records(studio)
    record = records.setdefault(pack, {})
    record["tests"] = sorted({*(record.get("tests") or []), *tabs})
    _save_records(studio, records)


def _strings(value: Any) -> Iterable[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for v in value.values():
            yield from _strings(v)
    elif isinstance(value, list):
        for v in value:
            yield from _strings(v)


def uses(tabs: list[FlowDef]) -> dict[str, list[str]]:
    """For each tab, the other tabs it uses: one of their nodes is named in the settings of one of its nodes."""
    owner = {node.id: tab.id for tab in tabs for node in tab.nodes}
    out: dict[str, list[str]] = {}
    for tab in tabs:
        found = {owner[s] for node in tab.nodes for s in _strings(node.config) if s in owner and owner[s] != tab.id}
        out[tab.id] = [t.id for t in tabs if t.id in found]  # in the tabs' order
    return out


def _with_uses(tab: str, used: dict[str, list[str]]) -> list[str]:
    """`tab` and every tab it uses, directly or not: the ones used first."""
    order: list[str] = []

    def visit(t: str, path: tuple[str, ...]) -> None:
        if t in order or t in path:
            return
        for u in used.get(t, []):
            visit(u, (*path, t))
        order.append(t)

    visit(tab, ())
    return order


def describe_tab(tab: FlowDef) -> dict[str, Any]:
    """What the list shows of a tab: its label, the text of its first comment, what it holds."""
    comments = sorted((n for n in tab.nodes if n.type == "comment"), key=lambda n: (n.position[1], n.position[0]))
    about = ""
    if comments:
        about = str(comments[0].config.get("text") or comments[0].config.get("name") or "").strip()
    return {
        "id": tab.id,
        "label": tab.label or tab.id,
        "description": " ".join(about.split()),
        "nodes": len(tab.nodes),
        "checks": sum(1 for n in tab.nodes if n.type == "ui-light"),
    }


def list_tests(studio: Studio, pack: str, registry: Registry, current: list[FlowDef]) -> list[dict[str, Any]]:
    """The pack's test tabs, each with what it uses and whether it is in the project (`state`):
    *new*, *imported* (from this pack: importing it again replaces it) or *taken* (a tab of the project
    has its id; `detail` says which)."""
    tabs, _ = read_tests(studio, pack, registry)
    used = uses(tabs)
    labels = {t.id: t.label or t.id for t in tabs}
    mine = set(imported(studio, pack))
    in_project = {t.id: t for t in current}
    out = []
    for tab in tabs:
        item = describe_tab(tab)
        item["uses"] = [{"id": u, "label": labels[u]} for u in used[tab.id]]
        if tab.id not in in_project:
            item["state"], item["detail"] = "new", ""
        elif tab.id in mine:
            item["state"], item["detail"] = "imported", ""
        else:
            item["state"] = "taken"
            item["detail"] = f"the project has a tab {tab.id!r} of its own ({in_project[tab.id].label or tab.id})"
        out.append(item)
    return out


def plan_import(
    studio: Studio, pack: str, registry: Registry, tab_id: str, current: list[FlowDef], dashboard: dict[str, Any]
) -> tuple[list[FlowDef], dict[str, Any], list[str]]:
    """The project's tabs and dashboard once `tab_id` (and the tabs it uses) are imported, and the ids imported.

    A tab already imported from this pack is replaced where it is; a new one goes after the others. A tab it
    uses that is already imported is left as it is. TestsError when a tab or node id is the project's own.
    """
    tabs, their_dashboard = read_tests(studio, pack, registry)
    by_id = {t.id: t for t in tabs}
    if tab_id not in by_id:
        raise TestsError(f"the test flows of {pack!r} have no tab {tab_id!r}", 404)
    mine = set(imported(studio, pack))
    in_project = {t.id for t in current}
    # a used tab imported from this pack already is left as it is; one of the project's own is refused below
    wanted = [t for t in _with_uses(tab_id, uses(tabs)) if t == tab_id or not (t in in_project and t in mine)]

    for t in wanted:
        if t in in_project and t not in mine:
            raise TestsError(f"the project has a tab {t!r} of its own: rename it to import the test tab {by_id[t].label!r}")
    replaced = set(wanted)
    elsewhere = {n.id: t.id for t in current if t.id not in replaced for n in t.nodes}
    clashes = sorted(n.id for t in wanted for n in by_id[t].nodes if n.id in elsewhere)
    if clashes:
        shown = ", ".join(clashes[:5]) + (f" and {len(clashes) - 5} more" if len(clashes) > 5 else "")
        raise TestsError(f"node ids of the test tab are used in the project already: {shown}")

    new = {t: by_id[t] for t in wanted}
    flows = [new.pop(t.id) if t.id in new else t for t in current]  # replaced where they are
    flows += [new[t] for t in wanted if t in new]  # the others after them, the used ones first
    return flows, _merge_dashboard(dashboard, their_dashboard, [by_id[t] for t in wanted]), wanted


def _merge_dashboard(ours: dict[str, Any], theirs: dict[str, Any], tabs: list[FlowDef]) -> dict[str, Any]:
    """Our dashboard with the pages and places of the imported tabs' widgets.

    A widget keeps its place on its page when the page holds nothing else; otherwise the imported widgets go
    below what is there, in the same arrangement. Their old places (an import again) are dropped first.
    """
    ids = {n.id for t in tabs for n in t.nodes}
    pages = list(ours.get("pages") or [])
    layouts = {page: [dict(item) for item in items] for page, items in (ours.get("layouts") or {}).items()}
    for page, items in layouts.items():
        layouts[page] = [item for item in items if item.get("id") not in ids]
    for page in theirs.get("pages") or []:
        items = [dict(item) for item in (theirs.get("layouts") or {}).get(page, []) if item.get("id") in ids]
        if not items:
            continue
        if page not in pages:
            pages.append(page)
        there = layouts.setdefault(page, [])
        if there:
            shift = max(int(i.get("y", 0)) + int(i.get("h", 1)) for i in there) - min(int(i.get("y", 0)) for i in items)
            for item in items:
                item["y"] = int(item.get("y", 0)) + shift
        there.extend(items)
    return {"pages": pages, "layouts": layouts}



class Workspace(Protocol):
    """The running project, as the server gives it to the palette: its tabs, and a change applied to them."""

    def flows(self) -> list[FlowDef]: ...

    async def apply(self, change: Any) -> tuple[dict[str, Any], Any]:
        """Under the deploy lock: `change(flows, dashboard)` gives (flows, dashboard, result); they are deployed and
        saved. Returns ({rev, errors}, result)."""
        ...
