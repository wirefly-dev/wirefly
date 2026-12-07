"""HTML widgets: one file per dashboard widget, with its own look.

`widgets/<name>.html` in the project; a pack may ship `widgets/<name>.html` at its root, named
`<pack>/<name>` and read-only. Wirefly's own widgets (those of the built-in Clock, Timer… nodes) are
`wirefly/<name>`, read-only too, in `assets/widgets/` of the package. The dashboard shows a widget in a sandboxed iframe (see the frontend's
`htmlwidget.ts`); here are the files, their names, their size, and who may change them: a widget an AI
wrote through the MCP starts with `AI_MARKER`, and the AI may change only those.
"""

from __future__ import annotations

import re
import sys
from dataclasses import dataclass
from pathlib import Path

from .project import write_file

MAX_BYTES = 2 * 1024 * 1024
WARN_BYTES = 500 * 1024
AI_MARKER = "<!-- wirefly: owner=ai -->"
NAME_RE = re.compile(r"^[a-z][a-z0-9_-]{0,63}$")
PACK_RE = re.compile(r"^[a-z][a-z0-9_-]{0,63}$")  # the palette's pack name rule
DIR = "widgets"
SUFFIX = ".html"
BUILTIN = "wirefly"  # the "pack" name of Wirefly's own widgets: no pack may take it
LEGACY_BUILTIN = "bluenode"  # their name when Wirefly was BlueNode: still theirs
# the frozen desktop app unpacks the package's assets/ at the root of its bundle
BUILTIN_DIR = Path(getattr(sys, "_MEIPASS", Path(__file__).parent)) / "assets" / DIR


class WidgetError(ValueError):
    """A bad name, a file too big, a read-only widget, or one the AI does not own."""


class WidgetNotFound(KeyError):
    """No widget of that name."""


@dataclass(frozen=True)
class WidgetInfo:
    name: str
    size: int
    owner: str  # "ai" or "" (the user's)
    pack: str | None


def owner_of(html: str) -> str:
    return "ai" if html.lstrip().startswith(AI_MARKER) else ""


def check_name(name: str) -> str:
    if not NAME_RE.match(name):
        raise WidgetError(
            f"widget name {name!r}: lowercase letters, digits, - and _, starting with a letter, at most 64 characters"
        )
    return name


class WidgetStore:
    def __init__(self, root: Path, packs_dir: Path, builtin_dir: Path = BUILTIN_DIR) -> None:
        self.dir = root / DIR
        self.packs_dir = packs_dir
        self.builtin_dir = builtin_dir

    # ------------------------------------------------------------------ reading

    def _path(self, name: str) -> tuple[Path, str | None]:
        """The file of `name` (`name` or `pack/name`) and its pack; WidgetNotFound for a name no rule allows."""
        pack, sep, short = name.rpartition("/")
        if sep and pack == LEGACY_BUILTIN:  # saved by BlueNode, Wirefly's former name
            pack = BUILTIN
        if not NAME_RE.match(short) or (sep and not PACK_RE.match(pack)):
            raise WidgetNotFound(name)
        if sep and pack == BUILTIN:
            return self.builtin_dir / f"{short}{SUFFIX}", pack
        if sep:
            return self.packs_dir / pack / DIR / f"{short}{SUFFIX}", pack
        return self.dir / f"{short}{SUFFIX}", None

    @staticmethod
    def _readable(path: Path) -> bool:
        return path.is_file() and not path.is_symlink() and not path.parent.is_symlink()

    def read(self, name: str) -> str:
        path, _pack = self._path(name)
        if not self._readable(path):
            raise WidgetNotFound(name)
        return path.read_text(encoding="utf-8", errors="replace")

    def exists(self, name: str) -> bool:
        try:
            path, _pack = self._path(name)
        except WidgetNotFound:
            return False
        return self._readable(path)

    def _info(self, name: str, path: Path, pack: str | None) -> WidgetInfo:
        head = path.read_text(encoding="utf-8", errors="replace")[:200]
        return WidgetInfo(name, path.stat().st_size, owner_of(head), pack)

    def list(self) -> list[WidgetInfo]:
        """The project's widgets and the packs' (Wirefly's own belong to their nodes: not listed)."""
        out = [self._info(p.stem, p, None) for p in self._files(self.dir)]
        if self.packs_dir.is_dir():
            for pack in sorted(self.packs_dir.iterdir()):
                if pack.is_dir() and not pack.is_symlink() and PACK_RE.match(pack.name) and pack.name not in (BUILTIN, LEGACY_BUILTIN):
                    out += [self._info(f"{pack.name}/{p.stem}", p, pack.name) for p in self._files(pack / DIR)]
        return out

    def _files(self, folder: Path) -> list[Path]:
        if not folder.is_dir() or folder.is_symlink():
            return []
        return sorted(p for p in folder.glob(f"*{SUFFIX}") if NAME_RE.match(p.stem) and self._readable(p))

    def resolve(self, name: str, pack: str | None) -> str | None:
        """The widget a node means by `name`: its own pack's first (a pack's author cannot know the pack
        name chosen at install), then the project's; a full `pack/name` as is. None when there is none."""
        if "/" in name:
            return name if self.exists(name) else None
        if pack and self.exists(f"{pack}/{name}"):
            return f"{pack}/{name}"
        return name if self.exists(name) else None

    # ------------------------------------------------------------------ writing

    def _own(self, name: str) -> Path:
        """The project file of `name`, for a change; pack widgets are read-only."""
        if "/" in name:
            owner = "Wirefly" if name.startswith(f"{BUILTIN}/") else "a pack"
            raise WidgetError(f"widget {name!r} belongs to {owner}: it is read-only")
        return self.dir / f"{check_name(name)}{SUFFIX}"

    def write(self, name: str, html: str, *, as_ai: bool = False) -> WidgetInfo:
        path = self._own(name)
        if as_ai:
            if path.is_file() and owner_of(path.read_text(encoding="utf-8", errors="replace")) != "ai":
                raise WidgetError(f"widget {name!r} is the user's: you may change only the widgets you made")
            if owner_of(html) != "ai":
                html = f"{AI_MARKER}\n{html}"
        size = len(html.encode("utf-8"))
        if size > MAX_BYTES:
            raise WidgetError(f"widget {name!r} is {size / 1024 / 1024:.1f} MB: at most 2 MB (put big images in smaller formats)")
        if path.is_symlink():
            raise WidgetError(f"widget {name!r} is a symbolic link")
        self.dir.mkdir(parents=True, exist_ok=True)
        write_file(path, html)
        return WidgetInfo(name, size, owner_of(html), None)

    def delete(self, name: str, *, as_ai: bool = False) -> None:
        path = self._own(name)
        if not path.is_file() and not path.is_symlink():
            raise WidgetNotFound(name)
        if as_ai and owner_of(path.read_text(encoding="utf-8", errors="replace")) != "ai":
            raise WidgetError(f"widget {name!r} is the user's: you may delete only the widgets you made")
        path.unlink()

    def rename(self, old: str, new: str) -> WidgetInfo:
        src, dst = self._own(old), self._own(new)
        if not self._readable(src):
            raise WidgetNotFound(old)
        if dst.exists() or dst.is_symlink():
            raise WidgetError(f"a widget named {new!r} already exists")
        src.rename(dst)
        return self._info(new, dst, None)


def check_folder(root: Path) -> tuple[list[dict[str, object]], list[tuple[str, str]]]:
    """A pack's `widgets/` before install: its widgets (name, size) and its problems (path, message).

    Symbolic links are refused by the pack checks before this; here, names and sizes.
    """
    folder = root / DIR
    found: list[dict[str, object]] = []
    problems: list[tuple[str, str]] = []
    if not folder.is_dir() or folder.is_symlink():
        return found, problems
    for p in sorted(folder.iterdir()):
        if p.is_symlink() or not p.is_file() or p.suffix != SUFFIX:
            continue
        rel = f"{DIR}/{p.name}"
        size = p.stat().st_size
        if not NAME_RE.match(p.stem):
            problems.append((rel, "widget name: lowercase letters, digits, - and _, starting with a letter, at most 64 characters"))
        elif size > MAX_BYTES:
            problems.append((rel, f"widget of {size / 1024 / 1024:.1f} MB: at most 2 MB"))
        else:
            found.append({"name": p.stem, "size": size})
    return found, problems


def html_widget_of(code: str) -> str | None:
    """The widget a node file names (`widget = "html:<name>"`), for an export."""
    m = re.search(r"""^\s*widget\s*(?::[^=]*)?=\s*["']html:([a-z][a-z0-9_-]{0,63})["']""", code, re.M)
    return m.group(1) if m else None
