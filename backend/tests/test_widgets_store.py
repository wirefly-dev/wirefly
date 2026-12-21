"""The store of HTML widget files: one `widgets/<name>.html` per widget, in the project and in packs."""

from __future__ import annotations

from pathlib import Path

import pytest

from wirefly.widgets import AI_MARKER, BUILTIN, BUILTIN_DIR, MAX_BYTES, WidgetError, WidgetInfo, WidgetNotFound, WidgetStore


def store(root: Path) -> WidgetStore:
    return WidgetStore(root, root / "nodes" / "packs")


def test_write_read_list(tmp_path: Path) -> None:
    s = store(tmp_path)
    s.write("house-plan", "<svg/>")
    assert (tmp_path / "widgets" / "house-plan.html").read_text() == "<svg/>"
    assert s.read("house-plan") == "<svg/>"
    assert s.list() == [WidgetInfo("house-plan", 6, "", None)]


def test_empty_project_lists_nothing(tmp_path: Path) -> None:
    assert store(tmp_path).list() == []


@pytest.mark.parametrize("name", ["../x", "/etc/x", "A", "1a", "p/x", "", "a" * 65, "a.b", "a b"])
def test_bad_names_refused(tmp_path: Path, name: str) -> None:
    with pytest.raises(WidgetError):
        store(tmp_path).write(name, "x")


def test_too_big_refused(tmp_path: Path) -> None:
    with pytest.raises(WidgetError, match="2 MB"):
        store(tmp_path).write("big", "x" * (MAX_BYTES + 1))
    assert not (tmp_path / "widgets" / "big.html").exists()


def test_ai_marker_added_and_ownership(tmp_path: Path) -> None:
    s = store(tmp_path)
    assert s.write("mine", "<p>", as_ai=True).owner == "ai"
    assert s.read("mine").startswith(AI_MARKER + "\n")
    s.write("users", "<p>")
    with pytest.raises(WidgetError):
        s.write("users", "<b>", as_ai=True)
    with pytest.raises(WidgetError):
        s.delete("users", as_ai=True)
    s.write("mine", "<b>", as_ai=True)  # its own: fine, marker kept once
    assert s.read("mine").count(AI_MARKER) == 1
    s.delete("mine", as_ai=True)
    assert [i.name for i in s.list()] == ["users"]


def test_user_takes_over_by_removing_the_marker(tmp_path: Path) -> None:
    s = store(tmp_path)
    s.write("w", "<p>", as_ai=True)
    assert s.write("w", "<p>").owner == ""


def test_pack_widgets_listed_read_only_and_resolved(tmp_path: Path) -> None:
    w = tmp_path / "nodes" / "packs" / "voice" / "widgets"
    w.mkdir(parents=True)
    (w / "meter.html").write_text("<m>")
    s = store(tmp_path)
    assert WidgetInfo("voice/meter", 3, "", "voice") in s.list()
    assert s.read("voice/meter") == "<m>"
    with pytest.raises(WidgetError):
        s.write("voice/meter", "x")
    with pytest.raises(WidgetError):
        s.delete("voice/meter")
    s.write("meter", "<p>")
    assert s.resolve("meter", "voice") == "voice/meter"
    assert s.resolve("meter", None) == "meter"
    assert s.resolve("meter", "other") == "meter"
    assert s.resolve("nope", "voice") is None


def test_symlink_and_missing(tmp_path: Path) -> None:
    s = store(tmp_path)
    (tmp_path / "secret.txt").write_text("secret")
    (tmp_path / "widgets").mkdir()
    (tmp_path / "widgets" / "link.html").symlink_to(tmp_path / "secret.txt")
    assert s.list() == []
    with pytest.raises(WidgetNotFound):
        s.read("link")
    with pytest.raises(WidgetNotFound):
        s.read("nope")
    with pytest.raises(WidgetNotFound):
        s.read("../secret")


def test_rename(tmp_path: Path) -> None:
    s = store(tmp_path)
    s.write("a", "<p>")
    s.rename("a", "b")
    assert [i.name for i in s.list()] == ["b"]
    s.write("c", "<p>")
    with pytest.raises(WidgetError):
        s.rename("b", "c")  # never overwrites
    with pytest.raises(WidgetNotFound):
        s.rename("nope", "d")


# ------------------------------------------------------------------ Wirefly's own widgets


def test_wirefly_widgets_are_read_only_and_not_listed(tmp_path: Path) -> None:
    builtin = tmp_path / "builtin"
    builtin.mkdir()
    (builtin / "clock.html").write_text("<p>tick</p>")
    s = WidgetStore(tmp_path, tmp_path / "nodes" / "packs", builtin)
    assert s.read("wirefly/clock") == "<p>tick</p>" and s.exists("wirefly/clock")
    assert s.resolve("wirefly/clock", None) == "wirefly/clock"
    assert not s.exists("wirefly/other")
    assert s.list() == []
    with pytest.raises(WidgetError, match="belongs to Wirefly"):
        s.write("wirefly/clock", "<p/>")
    with pytest.raises(WidgetError):
        s.delete("wirefly/clock")


def test_a_pack_folder_named_wirefly_does_not_shadow_them(tmp_path: Path) -> None:
    fake = tmp_path / "nodes" / "packs" / BUILTIN / "widgets"
    fake.mkdir(parents=True)
    (fake / "clock.html").write_text("<p>not ours</p>")
    s = WidgetStore(tmp_path, tmp_path / "nodes" / "packs", tmp_path / "none")
    assert not s.exists("wirefly/clock") and s.list() == []


def test_the_package_ships_its_widgets() -> None:
    assert sorted(p.stem for p in BUILTIN_DIR.glob("*.html")) == [
        "alerts", "calendar", "clock", "form", "heatmap", "status", "thermostat", "timer"
    ]
    for p in BUILTIN_DIR.glob("*.html"):
        html = p.read_text()
        assert "wirefly.onValue" in html and AI_MARKER not in html
