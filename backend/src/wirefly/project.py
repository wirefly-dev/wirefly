"""Project folder persistence — human-readable and git-friendly.

my-project/
  wirefly.yaml          project settings + flow tab order
  dashboard.yaml         dashboard pages and widget placement
  subflows/
    thermostat.yaml      one file per subflow (+ thermostat/<node>.py for its code)
  flows/
    living.yaml          one file per flow tab
    living/
      t-fn.py            code fields (e.g. Function nodes) as real .py files
  secrets.yaml           passwords of server nodes, kept out of the flows (git-ignored)
"""

from __future__ import annotations

import contextlib
import functools
import logging
import os
import re
import threading
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

import yaml

from .legacy import adopt_project_file
from .registry import Registry
from .runtime import FlowDef, GroupDef, NodeDef
from .subflows import SubflowDef, SubflowParam

log = logging.getLogger("wirefly.project")

FILE_REF = "$file"
SECRETS_FILE = "secrets.yaml"
ENV_TYPE = "env"  # its secret rows are stored one by one, as `vars.<NAME>`
ROW_SECRET = "vars."
_PURE_ENV_REF = re.compile(
    r"^\$\{[A-Za-z_][A-Za-z0-9_]*(:-[^}]*)?\}$"
)  # "${VAR}": not a secret itself
ID_PATTERN = (
    r"^[A-Za-z0-9][A-Za-z0-9_-]*$"  # ids become file names: no dots, no slashes
)
_ID_RE = re.compile(ID_PATTERN)


def safe_id(value: str) -> str:
    """Defence in depth: refuse an id that could escape the project folder."""
    if not _ID_RE.match(value) or len(value) > 80:
        raise ValueError(f"invalid id {value!r}: letters, digits, '-' and '_' only")
    return value


class _Dumper(yaml.SafeDumper):
    pass


def _str_presenter(dumper: yaml.SafeDumper, data: str) -> yaml.Node:
    style = "|" if "\n" in data else None
    return dumper.represent_scalar("tag:yaml.org,2002:str", data, style=style)


_Dumper.add_representer(str, _str_presenter)


class _Inline(list):  # type: ignore[type-arg]
    """A list dumped in flow style: wires: [[a, b], [c]]"""


_Dumper.add_representer(
    _Inline,
    lambda d, data: d.represent_sequence(
        "tag:yaml.org,2002:seq", data, flow_style=True
    ),
)


def write_file(path: Path, text: str, mode: int | None = None) -> None:
    """Write a file atomically: readers (and a power cut) see the old content or the new, never half of it."""
    # a name of its own: two writers of the same file never share (and clobber) one temporary file
    tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex[:12]}.tmp")
    try:
        with open(tmp, "x", encoding="utf-8") as f:
            if mode is not None:
                os.chmod(
                    tmp, mode
                )  # before the content: a secret is never readable by others, not even briefly
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            tmp.unlink()
        raise


def _locked[F: Callable[..., Any]](method: F) -> F:
    """Run a Project method under the project's lock (saves run in worker threads, see server.py)."""

    @functools.wraps(method)
    def wrapper(self: Project, *args: Any, **kwargs: Any) -> Any:
        with self._lock:
            return method(self, *args, **kwargs)

    return wrapper  # type: ignore[return-value]


def _dump(data: Any) -> str:
    return yaml.dump(
        data, Dumper=_Dumper, sort_keys=False, allow_unicode=True, width=100
    )


class Project:
    def __init__(self, root: Path, registry: Registry) -> None:
        self.root = root
        self.registry = registry
        adopt_project_file(root)  # a project written by BlueNode
        self.flows_dir = root / "flows"
        self.subflows_dir = root / "subflows"
        self._pending_secrets: dict[str, dict[str, str]] | None = (
            None  # collected while saving
        )
        self._dumped: set[str] = set()  # nodes written by the current save
        # one writer at a time: a deploy and a settings change both rewrite wirefly.yaml, and a save
        # collects secrets in the fields above; reentrant because save_flows calls save_subflows
        self._lock = threading.RLock()

    # ------------------------------------------------------------------ flows

    def _settings(self) -> dict[str, Any]:
        f = self.root / "wirefly.yaml"
        return (
            (yaml.safe_load(f.read_text(encoding="utf-8")) or {}) if f.exists() else {}
        )

    def settings(self) -> dict[str, Any]:
        """The `settings:` mapping of wirefly.yaml (the Settings dialog's project part), as written."""
        data = self._settings().get("settings")
        return data if isinstance(data, dict) else {}

    @_locked
    def save_settings(self, values: dict[str, Any]) -> None:
        """Write the `settings:` mapping of wirefly.yaml; the rest of the file is kept."""
        data = self._settings()
        data["settings"] = values
        write_file(self.root / "wirefly.yaml", _dump(data))

    @property
    def name(self) -> str:
        return str(self._settings().get("name") or self.root.name)

    def load_flows(self) -> list[FlowDef]:
        order: list[str] = self._settings().get("flows") or []
        files = {p.stem: p for p in sorted(self.flows_dir.glob("*.yaml"))}
        ids = [i for i in order if i in files] + [i for i in files if i not in order]
        return [self._load_flow(files[i]) for i in ids]

    def _load_flow(self, path: Path) -> FlowDef:
        return self.parse_flow(
            yaml.safe_load(path.read_text(encoding="utf-8")) or {},
            path.stem,
            self.flows_dir,
        )

    def parse_flow(
        self, data: dict[str, Any], default_id: str, base: Path, *, secrets: bool = True
    ) -> FlowDef:
        """A flow file's content; its `$file` references are read in `base`. A flow from elsewhere (a pack's
        example, an imported file) takes no secrets: the project's are keyed by its own node ids."""
        owner = "ai" if data.get("owner") == "ai" else ""
        flow = FlowDef(
            id=str(data.get("id", default_id)),
            label=str(data.get("label", default_id)),
            owner=owner,
            disabled=data.get("disabled") is True,
        )
        flow.nodes = self._load_nodes(data, flow.id, base, secrets=secrets)
        flow.groups = _load_groups(data.get("groups"), {n.id for n in flow.nodes})
        return flow

    def _load_nodes(
        self, data: dict[str, Any], graph_id: str, base: Path, *, secrets: bool = True
    ) -> list[NodeDef]:
        rows = self.load_secrets() if secrets else {}
        return [
            NodeDef(
                id=str(n["id"]),
                type=str(n["type"]),
                flow_id=graph_id,
                config=_with_row_secrets(
                    {
                        k: self._resolve(v, base)
                        for k, v in (n.get("config") or {}).items()
                    },
                    rows.get(str(n["id"]), {}),
                ),
                position=(float(n.get("x", 0)), float(n.get("y", 0))),
                wires=[[str(t) for t in out] for out in (n.get("wires") or [])],
                uses={str(k): str(v) for k, v in (n.get("uses") or {}).items()},
                env_from=[str(x) for x in (n.get("env_from") or [])],
                disabled=n.get("disabled") is True,
                wires_off=[[str(t) for t in out] for out in (n.get("wires_off") or [])],
            )
            for n in data.get("nodes") or []
        ]

    @staticmethod
    def _resolve(value: Any, base: Path) -> Any:
        if isinstance(value, dict) and set(value) == {FILE_REF}:
            f = (base / str(value[FILE_REF])).resolve()
            if not f.is_relative_to(base.resolve()):
                log.warning(
                    "ignored a code file outside the project: %s", value[FILE_REF]
                )
                return ""
            return f.read_text(encoding="utf-8") if f.is_file() else ""
        return value

    @_locked
    def save_flows(
        self, flows: list[FlowDef], subflows: list[SubflowDef] | None = None
    ) -> None:
        outer = self._pending_secrets is None
        if outer:
            self._pending_secrets = {}
        try:
            keep: set[Path] = set()
            self.flows_dir.mkdir(parents=True, exist_ok=True)
            for flow in flows:
                safe_id(flow.id)
                nodes = self._dump_nodes(flow.id, flow.nodes, self.flows_dir, keep)
                path = self.flows_dir / f"{flow.id}.yaml"
                head = {
                    "id": flow.id,
                    "label": flow.label,
                    **({"owner": flow.owner} if flow.owner else {}),
                    **({"disabled": True} if flow.disabled else {}),
                }
                groups = _dump_groups(flow.groups, {n.id for n in flow.nodes})
                write_file(
                    path,
                    _dump(
                        {
                            **head,
                            **({"groups": groups} if groups else {}),
                            "nodes": nodes,
                        }
                    ),
                )
                keep.add(path)
            self._prune(self.flows_dir, keep)
            if subflows is not None:
                self.save_subflows(subflows)
        except BaseException:
            if outer:
                self._pending_secrets = (
                    None  # nothing written: secrets.yaml stays as it was
                )
            raise
        if outer:
            graphs = [
                *flows,
                *(subflows if subflows is not None else self._saved_subflows()),
            ]
            self._commit_secrets({n.id for g in graphs for n in g.nodes})

        settings = self._settings()
        settings["flows"] = [f.id for f in flows]
        write_file(self.root / "wirefly.yaml", _dump(settings))

    @_locked
    def export_flow(self, flow: FlowDef) -> str:
        """One tab as a flow file to share: its code inline, its passwords and secret Env rows left out."""
        nodes = self._dump_nodes(
            flow.id, flow.nodes, self.flows_dir, set(), export=True
        )
        groups = _dump_groups(flow.groups, {n.id for n in flow.nodes})
        return _dump(
            {
                "id": flow.id,
                "label": flow.label,
                **({"groups": groups} if groups else {}),
                "nodes": nodes,
            }
        )

    def _dump_nodes(
        self,
        graph_id: str,
        defs: list[NodeDef],
        base: Path,
        keep: set[Path],
        *,
        export: bool = False,
    ) -> list[dict[str, Any]]:
        """`export`: nothing written nor collected (under the lock no save is under way: no secrets pending)."""
        nodes = []
        for n in defs:
            safe_id(n.id)
            if not export:
                self._dumped.add(n.id)
            config = {}
            defaults = self._defaults(n.type)
            items = n.config
            if n.type == ENV_TYPE and isinstance(n.config.get("vars"), list):
                items = {
                    **n.config,
                    "vars": self._take_row_secrets(n.id, n.config["vars"]),
                }
            for key, value in items.items():
                if (
                    self._is_secret(n.type, key, n.id)
                    and isinstance(value, str)
                    and value
                    and not _PURE_ENV_REF.match(value)
                ):
                    if self._pending_secrets is not None:
                        self._pending_secrets.setdefault(n.id, {})[key] = value
                    continue  # passwords live in secrets.yaml, not in files shared through git
                if (
                    key in defaults
                    and defaults[key] == value
                    and not self._is_code(n.type, key)
                ):
                    continue  # keep files small: defaults are implied
                if self._is_code(n.type, key) and isinstance(value, str) and not export:
                    rel = (
                        f"{graph_id}/{n.id}.py"
                        if key == "code"
                        else f"{graph_id}/{n.id}.{key}.py"
                    )
                    target = base / rel
                    target.parent.mkdir(parents=True, exist_ok=True)
                    if (
                        not target.exists()
                        or target.read_text(encoding="utf-8") != value
                    ):
                        write_file(target, value)
                    keep.add(target)
                    config[key] = {FILE_REF: rel}
                else:
                    config[key] = value
            entry: dict[str, Any] = {
                "id": n.id,
                "type": n.type,
                **({"disabled": True} if n.disabled else {}),
                "x": round(n.position[0]),
                "y": round(n.position[1]),
                "config": config,
                "wires": _Inline(n.wires),
            }
            if any(n.wires_off):
                entry["wires_off"] = _Inline(
                    n.wires_off
                )  # cut wires, also listed in wires
            if n.uses:
                entry["uses"] = dict(n.uses)  # service wires: slot -> server node
            if n.env_from:
                entry["env_from"] = list(n.env_from)  # Env nodes linked to it
            nodes.append(entry)
        return nodes

    @staticmethod
    def _prune(base: Path, keep: set[Path]) -> None:
        """Remove files of deleted graphs / nodes (only the kinds we manage)."""
        if not base.exists():
            return
        for p in list(base.glob("*.yaml")) + list(base.glob("*/*.py")):
            if p not in keep:
                p.unlink()
        for p in list(base.glob(".*.tmp")) + list(base.glob("*/.*.tmp")):
            p.unlink(missing_ok=True)  # left by a save interrupted before its rename
        for d in base.iterdir():
            if d.is_dir() and not any(d.iterdir()):
                d.rmdir()

    # --------------------------------------------------------------- subflows

    def load_subflows(self) -> list[SubflowDef]:
        out = []
        for path in sorted(self.subflows_dir.glob("*.yaml")):
            data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
            sid = str(data.get("id", path.stem))
            out.append(
                SubflowDef(
                    id=sid,
                    label=str(data.get("label", sid)),
                    description=str(data.get("description") or ""),
                    icon=str(data.get("icon") or "boxes"),
                    params=[
                        SubflowParam(
                            name=str(p["name"]),
                            label=str(p.get("label") or ""),
                            type=p.get("type", "str"),
                            default=p.get("default", ""),
                        )
                        for p in data.get("params") or []
                    ],
                    nodes=self._load_nodes(data, sid, self.subflows_dir),
                )
            )
            out[-1].groups = _load_groups(
                data.get("groups"), {n.id for n in out[-1].nodes}
            )
        return out

    @_locked
    def save_subflows(self, subflows: list[SubflowDef]) -> None:
        outer = self._pending_secrets is None
        if outer:
            self._pending_secrets = {}
        try:
            self._save_subflows(subflows)
        finally:
            if outer:
                graphs = [*subflows, *self._saved_flows()]
                self._commit_secrets({n.id for g in graphs for n in g.nodes})

    def _save_subflows(self, subflows: list[SubflowDef]) -> None:
        keep: set[Path] = set()
        if subflows:
            self.subflows_dir.mkdir(parents=True, exist_ok=True)
        for sf in subflows:
            safe_id(sf.id)
            data: dict[str, Any] = {"id": sf.id, "label": sf.label, "icon": sf.icon}
            if sf.description:
                data["description"] = sf.description
            data["params"] = [
                {"name": p.name, "label": p.label, "type": p.type, "default": p.default}
                for p in sf.params
            ]
            groups = _dump_groups(sf.groups, {n.id for n in sf.nodes})
            if groups:
                data["groups"] = groups
            data["nodes"] = self._dump_nodes(sf.id, sf.nodes, self.subflows_dir, keep)
            path = self.subflows_dir / f"{sf.id}.yaml"
            write_file(path, _dump(data))
            keep.add(path)
        self._prune(self.subflows_dir, keep)

    def _defaults(self, type_: str) -> dict[str, Any]:
        cls = self.registry.get(type_)
        if cls is None:
            return {}
        return {
            k: f.default
            for k, f in cls.Config.model_fields.items()
            if not f.is_required()
        }

    def _take_row_secrets(self, node_id: str, rows: list[Any]) -> list[Any]:
        """An Env node's rows with secret values blanked; the values go to secrets.yaml as `vars.<NAME>`."""
        out = []
        for row in rows:
            value = row.get("value") if isinstance(row, dict) else None
            if (
                isinstance(row, dict)
                and row.get("secret")
                and isinstance(value, str)
                and value
                and not _PURE_ENV_REF.match(value)
            ):
                if self._pending_secrets is not None:
                    self._pending_secrets.setdefault(node_id, {})[
                        f"{ROW_SECRET}{row.get('name')}"
                    ] = value
                row = {**row, "value": ""}
            out.append(row)
        return out

    def _is_secret(self, type_: str, key: str, node_id: str = "") -> bool:
        cls = self.registry.get(type_)
        if cls is None:
            # type not loaded (a pack still installing its dependencies, or failed): what secrets.yaml
            # holds for this node stays there, never written into a flow file shared through git
            return key in self.load_secrets().get(node_id, {})
        prop = cls.Config.model_json_schema().get("properties", {}).get(key, {})
        return prop.get("format") == "password"

    # --------------------------------------------------------------- secrets

    def load_secrets(self) -> dict[str, dict[str, str]]:
        f = self.root / SECRETS_FILE
        try:
            data = (
                (yaml.safe_load(f.read_text(encoding="utf-8")) or {})
                if f.exists()
                else {}
            )
        except (OSError, yaml.YAMLError) as e:
            log.warning("cannot read %s: %s", f, e)
            return {}
        if not isinstance(data, dict):
            return {}
        return {
            str(k): {str(a): str(b) for a, b in v.items()}
            for k, v in data.items()
            if isinstance(v, dict)
        }

    def _saved_flows(self) -> list[FlowDef]:
        """The flows as on disk (their secrets are kept when only the subflows are saved)."""
        try:
            return self.load_flows()
        except Exception:  # noqa: BLE001 - unreadable: then nothing of theirs is known
            return []

    def _saved_subflows(self) -> list[SubflowDef]:
        try:
            return self.load_subflows()
        except Exception:  # noqa: BLE001
            return []

    def _commit_secrets(self, existing_ids: set[str]) -> None:
        """Write the secrets collected while saving, plus those of nodes saved elsewhere that still exist.

        `existing_ids`: every node of the project after this save. The secrets of other nodes
        (deleted) are dropped.
        """
        pending, self._pending_secrets = self._pending_secrets or {}, None
        current = self.load_secrets()
        dumped, self._dumped = self._dumped, set()
        # nodes just saved: their secrets are what was collected; others keep theirs if they still exist
        merged = {
            k: v for k, v in current.items() if k in existing_ids and k not in dumped
        } | pending
        f = self.root / SECRETS_FILE
        if not merged:
            if f.exists():
                f.unlink()
            return
        if merged == current and f.exists():
            _restrict(
                f
            )  # unchanged, but it may come from a copy or a clone readable by others
            return
        write_file(
            f,
            "# Passwords of server nodes, kept out of the flow files. Do not share or commit.\n"
            + _dump(merged),
            0o600,
        )
        self._ignore_in_git(SECRETS_FILE)

    def _ignore_in_git(self, name: str) -> None:
        ignore_in_git(self.root, name)

    def _is_code(self, type_: str, key: str) -> bool:
        cls = self.registry.get(type_)
        if cls is None:
            return False
        prop = cls.Config.model_json_schema().get("properties", {}).get(key, {})
        return prop.get("format") == "code"

    # -------------------------------------------------------------- dashboard

    def load_dashboard(self) -> dict[str, Any]:
        f = self.root / "dashboard.yaml"
        data = (
            (yaml.safe_load(f.read_text(encoding="utf-8")) or {}) if f.exists() else {}
        )
        return {
            "pages": data.get("pages") or ["Home"],
            "layouts": data.get("layouts") or {},
        }

    @_locked
    def save_dashboard(self, data: dict[str, Any]) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        write_file(
            self.root / "dashboard.yaml",
            _dump({"pages": data.get("pages", []), "layouts": data.get("layouts", {})}),
        )


def _restrict(path: Path) -> None:
    """Make a secrets file readable by its owner only (POSIX; Windows has no such mode bits)."""
    if os.name != "posix":
        return
    try:
        if path.stat().st_mode & 0o077:
            os.chmod(path, 0o600)
    except OSError as exc:
        log.warning("cannot restrict the permissions of %s: %s", path, exc)


def ignore_in_git(root: Path, name: str) -> None:
    """Add `name`, a path from the project's root, to the project's .gitignore (once).

    The entry is anchored (`/charts/`): a bare `charts/` would also hide `flows/charts/`, the code files of a
    flow tab named charts. A bare entry written by an earlier Wirefly is anchored where it is.
    """
    gitignore = root / ".gitignore"
    lines = (
        gitignore.read_text(encoding="utf-8").splitlines() if gitignore.exists() else []
    )
    bare = name.strip("/") + ("/" if name.endswith("/") else "")
    entry = "/" + bare
    stripped = [line.strip() for line in lines]
    if entry in stripped:
        return
    if bare in stripped:
        lines = [entry if line.strip() == bare else line for line in lines]
    else:
        lines.append(entry)
    write_file(gitignore, "\n".join(lines) + "\n")


DATA_NAME_RE = re.compile(r"^[a-z][a-z0-9_-]{0,63}$")
RESERVED_DATA_NAMES = {"nodes", "flows", "subflows"}


def data_dir(root: Path, name: str) -> Path:
    """`<root>/<name>/`, created and kept out of git: a folder for nodes' own files (Node.data_dir)."""
    if not DATA_NAME_RE.match(name) or name in RESERVED_DATA_NAMES:
        raise ValueError(
            f"data folder {name!r}: lowercase letters, digits, - and _, starting with a letter, not one of the project's own folders"
        )
    folder = root / name
    folder.mkdir(parents=True, exist_ok=True)
    ignore_in_git(root, f"{name}/")
    return folder


def _with_row_secrets(
    config: dict[str, Any], node_secrets: dict[str, str]
) -> dict[str, Any]:
    """A node's config with its secrets put back: fields as they are, Env rows (`vars.<NAME>`) into their row."""
    rows = {
        k[len(ROW_SECRET) :]: v
        for k, v in node_secrets.items()
        if k.startswith(ROW_SECRET)
    }
    out = {
        **config,
        **{k: v for k, v in node_secrets.items() if not k.startswith(ROW_SECRET)},
    }
    if rows and isinstance(out.get("vars"), list):
        out["vars"] = [
            {**r, "value": rows[r["name"]]}
            if isinstance(r, dict) and r.get("name") in rows
            else r
            for r in out["vars"]
        ]
    return out


def _load_groups(raw: Any, ids: set[str]) -> list[GroupDef]:
    """The groups of a flow file; a node that is not in the flow is left out, an empty group too."""
    out = []
    for g in raw if isinstance(raw, list) else []:
        if not isinstance(g, dict) or not g.get("id"):
            continue
        nodes = [str(n) for n in g.get("nodes") or [] if str(n) in ids]
        color = str(g.get("color") or "")
        if nodes:
            out.append(
                GroupDef(
                    id=str(g["id"]),
                    label=str(g.get("label") or ""),
                    color=color if _COLOR.match(color) else "",
                    nodes=nodes,
                )
            )
    return out


def _dump_groups(groups: list[GroupDef], ids: set[str]) -> list[dict[str, Any]]:
    out = []
    for g in groups:
        nodes = [n for n in dict.fromkeys(g.nodes) if n in ids]
        if nodes:
            out.append(
                {
                    "id": g.id,
                    "label": g.label,
                    **({"color": g.color} if g.color else {}),
                    "nodes": _Inline(nodes),
                }
            )
    return out


_COLOR = re.compile(r"^#[0-9a-fA-F]{6}$")
