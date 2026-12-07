"""A pack's HTML widgets: shown and checked in the install preview, copied by duplicate, carried by export."""

from __future__ import annotations

import io
import os
import zipfile
from pathlib import Path

from fastapi.testclient import TestClient

from wirefly.widgets import MAX_BYTES

from .test_git import PREVIEW, author, client, git, node, publish, upstream  # noqa: F401 (fixtures)

METER = node("pack-meter", "Meter").replace("label = 'Meter'", "label = 'Meter'\n    widget = 'html:meter'")
assert "widget = 'html:meter'" in METER


def preview(client: TestClient, tmp_path: Path, bare: Path, files: dict[str, str]) -> dict:
    work = author(tmp_path, bare)
    publish(work, files)
    return client.post(PREVIEW, json={"url": str(bare)}).json()


def test_preview_lists_widgets(client: TestClient, tmp_path: Path, upstream: Path) -> None:
    p = preview(client, tmp_path, upstream, {"meter.py": METER, "widgets/meter.html": "<m>"})
    assert p["widgets"] == [{"name": "meter", "size": 3}]
    assert p["ok"] is True


def test_oversize_widget_is_a_problem(client: TestClient, tmp_path: Path, upstream: Path) -> None:
    p = preview(client, tmp_path, upstream, {"meter.py": METER, "widgets/meter.html": "x" * (MAX_BYTES + 1)})
    assert p["ok"] is False
    assert any(f["file"] == "widgets/meter.html" and not f["ok"] for f in p["files"])


def test_badly_named_widget_is_a_problem(client: TestClient, tmp_path: Path, upstream: Path) -> None:
    p = preview(client, tmp_path, upstream, {"meter.py": METER, "widgets/Bad Name.html": "<m>"})
    assert p["ok"] is False
    assert any(f["file"] == "widgets/Bad Name.html" for f in p["files"])


def test_symlinked_widget_is_a_problem(client: TestClient, tmp_path: Path, upstream: Path) -> None:
    work = author(tmp_path, upstream)
    (work / "widgets").mkdir()
    os.symlink("/etc/passwd", work / "widgets" / "meter.html")
    publish(work, {"meter.py": METER})
    p = client.post(PREVIEW, json={"url": str(upstream)}).json()
    assert p["ok"] is False
    assert any(f["file"] == "widgets/meter.html" for f in p["files"])


def test_duplicate_copies_widget_when_free(tmp_path: Path) -> None:
    from wirefly.registry import default_registry
    from wirefly.server import create_app

    pack = tmp_path / "nodes" / "packs" / "meters"
    (pack / "widgets").mkdir(parents=True)
    (pack / "widgets" / "meter.html").write_text("<m>")
    (pack / "meter.py").write_text(METER)
    with TestClient(create_app(tmp_path, registry=default_registry())) as c:
        r = c.post("/api/palette/duplicate", json={"type": "pack-meter", "label": "My meter"})
        assert r.status_code == 200, r.text
        assert (tmp_path / "widgets" / "meter.html").read_text() == "<m>"
        assert r.json()["widget"] == "copied"


def test_duplicate_keeps_project_widget_when_taken(tmp_path: Path) -> None:
    from wirefly.registry import default_registry
    from wirefly.server import create_app

    pack = tmp_path / "nodes" / "packs" / "meters"
    (pack / "widgets").mkdir(parents=True)
    (pack / "widgets" / "meter.html").write_text("<m>")
    (pack / "meter.py").write_text(METER)
    (tmp_path / "widgets").mkdir()
    (tmp_path / "widgets" / "meter.html").write_text("<mine>")
    with TestClient(create_app(tmp_path, registry=default_registry())) as c:
        r = c.post("/api/palette/duplicate", json={"type": "pack-meter", "label": "My meter"})
        assert r.status_code == 200, r.text
        assert (tmp_path / "widgets" / "meter.html").read_text() == "<mine>"
        assert r.json()["widget"] == "kept"


def test_export_includes_widget(tmp_path: Path) -> None:
    from wirefly.registry import default_registry
    from wirefly.server import create_app

    (tmp_path / "nodes").mkdir()
    (tmp_path / "nodes" / "meter.py").write_text(METER)
    (tmp_path / "widgets").mkdir()
    (tmp_path / "widgets" / "meter.html").write_text("<m>")
    with TestClient(create_app(tmp_path, registry=default_registry())) as c:
        blob = c.get("/api/studio/nodes/meter/export").content
    z = zipfile.ZipFile(io.BytesIO(blob))
    names = z.namelist()
    assert "wirefly-meter/widgets/meter.html" in names
    assert "widgets/meter.html" in z.read("wirefly-meter/README.md").decode()
