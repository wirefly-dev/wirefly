"""A pack may bring a palette category of its own (e.g. "docker"); its id must stay a plain lowercase word."""

from __future__ import annotations

import pytest

from wirefly.node import Node
from wirefly.registry import default_registry
from wirefly.studio.worker import describe as studio_describe


def node_with(category: object) -> type[Node]:
    return type("Probe", (Node,), {"type": "probe", "category": category})


@pytest.mark.parametrize("category", ["docker", "home-lab", "zigbee2", "a", "x" * 32])
def test_a_pack_category_is_accepted(category: str) -> None:
    assert node_with(category).describe()["category"] == category


@pytest.mark.parametrize("category", ["Docker", "my stuff", "", "-docker", "docker-", "home--lab", "2fa", "x" * 33, "dock_er", None, 3])
def test_an_unusable_category_is_refused(category: object) -> None:
    with pytest.raises(ValueError, match="lowercase words joined by '-'"):
        node_with(category).describe()


def test_every_built_in_category_is_still_valid() -> None:
    assert len(default_registry().describe()) > 0  # describe() checks each one


def test_the_node_studio_reports_a_bad_category() -> None:
    code = "from wirefly.node import Node\n\nclass Bad(Node):\n    type = 'bad-cat'\n    category = 'My Nodes'\n"
    report = studio_describe(code, "bad_cat.py")
    assert report["ok"] is False
    assert any("lowercase words joined by '-'" in p["message"] for p in report["problems"])


def test_the_node_studio_accepts_a_category_of_its_own() -> None:
    code = "from wirefly.node import Node\n\nclass Good(Node):\n    type = 'good-cat'\n    category = 'docker'\n"
    report = studio_describe(code, "good_cat.py")
    assert report["ok"] is True, report["problems"]
    assert report["nodes"][0]["category"] == "docker"
