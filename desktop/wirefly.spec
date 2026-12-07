# PyInstaller spec of the Wirefly desktop app.
# Build (from the repo root, UI built first):
#   cd frontend && npm run build && cd ..
#   uv run --project backend --extra desktop --with pyinstaller --with uv pyinstaller desktop/wirefly.spec
#   (macOS: add `--with pillow` so the PNG icon can be converted)
# Output: dist/Wirefly/ (one folder; start dist/Wirefly/Wirefly), plus dist/Wirefly.app on macOS

import importlib.util
import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_submodules

ROOT = Path(SPECPATH).parent
UI = ROOT / "frontend" / "dist"
if not (UI / "index.html").exists():
    raise SystemExit("build the UI first: cd frontend && npm run build")

hidden = [
    *collect_submodules("wirefly"),  # nodes, studio worker, importers: imported dynamically
    *collect_submodules("uvicorn"),
]
if sys.platform == "darwin":
    hidden += ["webview.platforms.cocoa", *collect_submodules("pynput")]  # pynput picks its backend at runtime
elif sys.platform == "win32":
    hidden += ["webview.platforms.edgechromium", "webview.platforms.winforms", *collect_submodules("pynput"), "pystray._win32"]
else:
    hidden += ["webview.platforms.qt", *collect_submodules("dbus_fast")]

# The whole standard library, not only what Wirefly imports: packs' nodes and their dependencies may use
# any of it (`wave`, `email`, `xml`…), and nothing can install it afterwards.
STDLIB_LEFT_OUT = {"tkinter", "_tkinter", "turtle", "turtledemo", "idlelib", "test", "ensurepip", "lib2to3", "antigravity", "this"}
for name in sorted(sys.stdlib_module_names - STDLIB_LEFT_OUT):
    if name.startswith("__") or importlib.util.find_spec(name) is None:  # another platform's module
        continue
    hidden += collect_submodules(name, filter=lambda m: ".test" not in m) if importlib.util.find_spec(name).submodule_search_locations else [name]


a = Analysis(
    [str(ROOT / "desktop" / "launcher.py")],
    pathex=[str(ROOT / "backend" / "src")],
    datas=[
        (str(UI), "ui"),
        (str(ROOT / "backend" / "src" / "wirefly" / "assets"), "assets"),
    ],
    hiddenimports=hidden,
    excludes=["tkinter", "pytest", "hypothesis", "gi", "PyQt6.QtQuick", "PyQt6.QtQml", "PyQt6.QtDesigner"]
    + (["PyQt6", "qtpy"] if sys.platform != "linux" else []),
)


# Linux: the libraries every desktop provides (glibc, GL, X11/xcb, Wayland, ALSA, fontconfig…) come from the
# user's system, not from the build machine: bundling the build machine's would require its glibc.
EXCLUDED_SONAMES: set[str] = set()
if sys.platform == "linux":
    for line in (ROOT / "desktop" / "linux" / "excludelist.txt").read_text().splitlines():
        name = line.split("#", 1)[0].strip()
        if name:
            EXCLUDED_SONAMES.add(name)


def wanted(dest: str) -> bool:
    """Drop the parts of Qt the app never uses (about 150 MB), and on Linux the system's own libraries."""
    d = dest.replace("\\", "/")
    if d.rsplit("/", 1)[-1] in EXCLUDED_SONAMES:
        return False
    if d.startswith("PyQt6/Qt6/translations/"):
        return d.endswith("/en-US.pak")  # WebEngine needs its default locale; Qt UI strings are unused
    if d.startswith("PyQt6/Qt6/qml/"):
        return False  # the window is QtWidgets, not QML
    if "platformthemes/libqgtk3" in d:
        return False  # would drag GTK in; Qt falls back to its own theme
    name = d.rsplit("/", 1)[-1]
    return not name.startswith(("libgtk-3", "libgdk-3", "libgdk_pixbuf"))


a.datas = [x for x in a.datas if wanted(x[0])]
a.binaries = [x for x in a.binaries if wanted(x[0])]

# The app installs packs' dependencies with a uv of its own (palette/deps.py), resolved against the
# packages it bundles: the distributions owning a module PyInstaller collected, not the build tools.
try:
    from uv import find_uv_bin
except ImportError:
    raise SystemExit("add --with uv to the build command: the app ships uv to install packs' dependencies")
from wirefly.palette.deps import BUNDLED_FILE, bundled_pins

a.binaries += [("uv/uv.exe" if sys.platform == "win32" else "uv/uv", find_uv_bin(), "BINARY")]
collected = [name for name, _src, _kind in a.pure] + [
    dest.replace("\\", "/").split("/", 1)[0].split(".", 1)[0] for dest, _src, kind in a.binaries if kind == "EXTENSION"
]
pins_file = Path(workpath) / BUNDLED_FILE
pins_file.write_text(bundled_pins(collected))
a.datas += [(BUNDLED_FILE, str(pins_file), "DATA")]
print(f"bundled packages: {len(pins_file.read_text().splitlines())} listed in {BUNDLED_FILE}")
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="Wirefly",
    console=False,
    # Python's UTF-8 mode: files and pipes are UTF-8 by default, as on Linux and macOS (Windows: cp1252),
    # for packs' code that opens files without an encoding
    options=[("X utf8_mode=1", None, "OPTION")],
    icon=str(ROOT / "backend" / "src" / "wirefly" / "assets" / "icon.png"),
)
coll = COLLECT(exe, a.binaries, a.datas, name="Wirefly")

if sys.platform == "darwin":
    from wirefly import __version__

    app = BUNDLE(
        coll,
        name="Wirefly.app",
        icon=str(ROOT / "backend" / "src" / "wirefly" / "assets" / "icon.png"),
        bundle_identifier="dev.wirefly.desktop",
        version=__version__,
        info_plist={
            "CFBundleDisplayName": "Wirefly",
            "NSHighResolutionCapable": True,
            "LSMinimumSystemVersion": "11.0",
            "NSRequiresAquaSystemAppearance": False,  # follow the system dark mode
        },
    )
