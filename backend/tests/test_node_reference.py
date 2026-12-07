"""The site's node reference, generated from the registry (backend/scripts/node_reference.py)."""

import sys
from pathlib import Path

from wirefly.node import Node
from wirefly.registry import Registry, default_registry

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from node_reference import node_page, reference_entries, settings_rows, write_reference  # noqa: E402


def _entry(type_: str) -> dict:
    return next(e for e in reference_entries(default_registry()) if e["type"] == type_)


def test_entries_cover_builtins_and_subflow_ports():
    reg = default_registry()
    types = [e["type"] for e in reference_entries(reg)]
    for t in ("inject", "ui-chart", "subflow-in", "subflow-out"):
        assert t in types
    assert len(types) == len([e for e in reg.describe() if e["source"] == "builtin"])


def test_plugins_are_skipped():
    class ZzPlugin(Node):
        """A node from a pack installed locally."""

        type = "zz-plugin"

    reg = default_registry()
    reg.register(ZzPlugin, "plugin")
    assert "zz-plugin" not in [e["type"] for e in reference_entries(reg)]


def test_node_page_has_frontmatter_help_and_settings():
    page = node_page(_entry("inject"))
    assert page.startswith('---\ntitle: "Inject"')
    assert "Injects a message manually or on a schedule." in page
    assert "## Settings" in page
    assert "| Interval (s) | number | `60` |" in page
    assert "| Name |" not in page


def test_settings_rows_for_complex_schema():
    schema = {
        "properties": {
            "name": {"type": "string", "title": "Name", "default": ""},
            "opt": {"title": "Opt", "anyOf": [{"type": "string"}, {"type": "null"}]},
            "mode": {"title": "Mode", "enum": ["a", "b"], "type": "string", "default": "a"},
            "ids": {"title": "Ids", "type": "array", "items": {"type": "integer"}, "default": []},
            "where": {"title": "Where", "$ref": "#/$defs/Point"},
        },
        "$defs": {"Point": {"title": "Point", "type": "object"}},
    }
    assert settings_rows(schema) == [
        ("Opt", "string", "—"),
        ("Mode", "one of `a`, `b`", '`"a"`'),
        ("Ids", "array of integer", "`[]`"),
        ("Where", "Point", "—"),
    ]


def test_markup_in_help_survives():
    entry = {
        **_entry("debug"),
        "help": "Tricky help.\n\nUse {{ payload }} here<br>and there.\n\n---\n\na | b\n# Big title",
    }
    page = node_page(entry)
    assert page.startswith("---\n")
    front_end = page.index("\n---\n", 4)
    front, body = page[:front_end], page[front_end + 5 :]
    assert "{{ payload }}" not in front
    for text in ("Use {{ payload }} here<br>and there.", "\n---\n", "a | b", "## Big title"):
        assert text in body
    assert "\n# Big title" not in body


def test_write_reference_layout(tmp_path):
    (tmp_path / "old.md").write_text("stale")
    write_reference(default_registry(), tmp_path)
    write_reference(default_registry(), tmp_path)
    for rel in ("index.md", "Common/index.md", "Common/inject.md", "Subflows/subflow-in.md", "Parsers/json.md"):
        assert (tmp_path / rel).is_file(), rel
    assert not (tmp_path / "old.md").exists()


def test_empty_registry_writes_only_the_index(tmp_path):
    write_reference(Registry(), tmp_path)
    assert [p.name for p in tmp_path.iterdir()] == ["index.md"]


def test_index_links_are_absolute_under_the_site_base(tmp_path):
    write_reference(default_registry(), tmp_path)
    assert "](/wirefly/reference/common/inject/)" in (tmp_path / "Common/index.md").read_text()
    assert "](/wirefly/reference/parsers/)" in (tmp_path / "index.md").read_text()


def test_sidebar_labels(tmp_path):
    """Folders carry the category title (Starlight names sidebar groups after them); index pages come first."""
    write_reference(default_registry(), tmp_path)
    assert "sidebar:\n  label: \"Overview\"\n  order: 0" in (tmp_path / "Common/index.md").read_text()
    assert "sidebar:\n  label: \"All nodes\"\n  order: 0" in (tmp_path / "index.md").read_text()
    assert "order: 0" not in (tmp_path / "Common/inject.md").read_text()


def test_generated_pages_have_no_edit_link(tmp_path):
    """The pages are generated and git-ignored: Starlight's "Edit page" would point to a file GitHub lacks."""
    write_reference(default_registry(), tmp_path)
    for rel in ("index.md", "Common/index.md", "Common/inject.md"):
        front = (tmp_path / rel).read_text().split("\n---\n", 1)[0]
        assert "\neditUrl: false" in front, rel
