"""The Env node: its variables, scope and pages."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from wirefly.nodes.env import Env
from wirefly.registry import default_registry
from wirefly.testing import NodeHarness


def test_env_defaults() -> None:
    c = Env.Config()
    assert (c.scope, c.vars, c.pages) == ("page", [], [])
    assert (Env.type, Env.provides, Env.category, Env.label) == ("env", "env", "servers", "Env")
    assert default_registry().get("env") is Env


@pytest.mark.parametrize("name", ["1X", "A-B", "", "a b"])
def test_env_name_rules(name: str) -> None:
    with pytest.raises(ValidationError, match="name"):
        Env.Config.model_validate({"vars": [{"name": name, "value": "1"}]})


def test_env_duplicate_names_refused() -> None:
    with pytest.raises(ValidationError, match="KEY"):
        Env.Config.model_validate({"vars": [{"name": "KEY", "value": "1"}, {"name": "KEY", "value": "2"}]})


def test_env_variables() -> None:
    config = {"vars": [{"name": "A", "value": "1"}, {"name": "B", "value": "x", "secret": True}]}
    assert Env.variables(config) == {"A": "1", "B": "x"}
    assert Env.variables({}) == {}


async def test_env_status_counts() -> None:
    h = NodeHarness(Env, {"vars": [{"name": "A", "value": "1"}, {"name": "B", "value": "2"}]})
    await h.start()
    assert h.status["text"] == "2 variables"
    await h.stop()


def test_env_help_explains_scopes() -> None:
    text = Env.help_text()
    for words in ("Wired nodes", "Their flow", "This page", "Pages", "${", "secrets.yaml"):
        assert words in text


def test_env_lists_have_defaults_in_the_schema() -> None:
    """The editor fills a new node from the schema's defaults: without one, a list field became ''."""
    props = Env.Config.model_json_schema()["properties"]
    assert (props["vars"]["default"], props["pages"]["default"]) == ([], [])


def test_env_accepts_an_empty_string_for_its_lists() -> None:
    """Flows saved before the fix hold `pages: ''`."""
    c = Env.Config.model_validate({"vars": "", "pages": "", "scope": "wired"})
    assert (c.vars, c.pages) == ([], [])
