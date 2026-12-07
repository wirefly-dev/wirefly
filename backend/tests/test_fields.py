"""Field rules of node configs: check=, regex=, hint=, and the shared vectors the browser also runs."""

import json
import shutil
from enum import Enum
from pathlib import Path
from typing import Any, Literal

import pytest
from pydantic import ValidationError, create_model, field_validator

from wirefly import fields
from wirefly.events import EventBus
from wirefly.fields import Field, FieldError, FieldRuleError, portability_problem, validate_config
from wirefly.node import Field as NodeField
from wirefly.node import Node
from wirefly.project import Project
from wirefly.registry import default_registry
from wirefly.runtime import expand_env
from wirefly.servers import migrate_defs
from wirefly.studio.service import Studio
from wirefly.subflows import expand, sync_types

VECTORS: list[dict[str, Any]] = json.loads(
    (Path(__file__).parent / "fixtures" / "field_checks.json").read_text(encoding="utf-8")
)


def _case_id(case: dict[str, Any]) -> str:
    return f"{case['kwargs']}={case['value']!r}"


def _model(**kwargs: Any) -> type[Node.Config]:
    return create_model("C", __base__=Node.Config, f=(str, Field("", **kwargs)))  # type: ignore[return-value]


def _error_text(exc: pytest.ExceptionInfo[ValidationError]) -> str:
    return str(exc.value.errors()[0]["ctx"]["error"])


@pytest.mark.parametrize("case", VECTORS, ids=_case_id)
def test_vectors_validate(case: dict[str, Any]) -> None:
    model = _model(**case["kwargs"])
    if case.get("placeholder"):
        # "${HOST}" is checked after expansion at deploy: the raw value is never valid
        with pytest.raises(ValidationError):
            model.model_validate({"f": case["value"]})
    elif case["ok"]:
        assert model.model_validate({"f": case["value"]}).f == case["value"]
    else:
        with pytest.raises(ValidationError):
            model.model_validate({"f": case["value"]})


@pytest.mark.parametrize("case", VECTORS, ids=_case_id)
def test_vectors_schema(case: dict[str, Any]) -> None:
    prop = _model(**case["kwargs"]).model_json_schema()["properties"]["f"]
    assert {k: v for k, v in prop.items() if k not in ("title", "default")} == case["schema"]


def test_unknown_check_lists_names() -> None:
    with pytest.raises(FieldRuleError) as exc:
        Field("", check="nope")
    assert "nope" in str(exc.value)
    assert "lowercase" in str(exc.value)
    assert "slug" in str(exc.value)


@pytest.mark.parametrize(
    "regex",
    [
        r"(?P<a>x)",
        r"(?P=a)",
        r"\Ax",
        r"x\Z",
        r"\s",
        r"\S+",
        r"[\s]",
        r"(?i)x",
        r"(?-i:x)",
        r"(?<=a)b",
        r"(a)\1",
        r"a{,3}",
        r"(?#c)x",
        r"(?>a+)b",
        r"a++",
        r"a*+",
        r"a?+",
        r"a{2}+",
        r"(a)?(?(1)b|c)",
        r"[[:alpha:]]",
        r"[^[:digit:]]",
        r"[]a]",
        r"[^]a]",
        r"\Ux",
        r"\N{DIGIT ONE}",
        r"\z",
    ],
)
def test_non_portable_regex_refused(regex: str) -> None:
    assert portability_problem(regex) is not None
    with pytest.raises(FieldRuleError):
        Field("", regex=regex)


@pytest.mark.parametrize(
    "regex",
    [r"(?=a)a", r"a{2,}", r"\d+\.\d*", r"[^,]+?", r"[(?i)]x", r"[{,]", r"[\]]", r"a+?", r"a*?", r"a{2}?", r"[+*]"],
)
def test_portable_regex_allowed(regex: str) -> None:
    assert portability_problem(regex) is None
    Field("", regex=regex)


def test_invalid_regex_refused() -> None:
    with pytest.raises(FieldRuleError):
        Field("", regex="(")


def test_check_on_int_field_refused() -> None:
    with pytest.raises(FieldRuleError, match="'n'"):

        class C(Node.Config):
            n: int = Field(0, check="digits")


def test_regex_on_int_field_refused() -> None:
    with pytest.raises(FieldRuleError, match="'n'"):

        class C(Node.Config):
            n: int = Field(0, regex="[0-9]+")


def test_hint_alone_allowed_on_any_field() -> None:
    class C(Node.Config):
        n: int = Field(3, hint="a whole number")

    assert C.model_json_schema()["properties"]["n"]["x-hint"] == "a whole number"


def test_pydantic_kwargs_pass_through() -> None:
    class C(Node.Config):
        n: int = Field(3, ge=1, le=5, title="T")

    prop = C.model_json_schema()["properties"]["n"]
    assert prop["minimum"] == 1
    assert prop["maximum"] == 5
    assert prop["title"] == "T"


def test_pydantic_bounds_still_apply_with_a_check() -> None:
    model = _model(check="lowercase", min_length=3)
    for value in ("", "ab"):
        with pytest.raises(ValidationError):
            model.model_validate({"f": value})
    assert model.model_validate({"f": "abc"}).f == "abc"


def test_regex_failure_message_is_the_hint() -> None:
    hint = "Two capitals, a dash, three digits (AB-123)"
    with pytest.raises(ValidationError) as exc:
        _model(regex=r"[A-Z]{2}-\d{3}", hint=hint).model_validate({"f": "ab-123"})
    assert _error_text(exc) == hint


def test_check_failure_message_is_the_shortcut_hint() -> None:
    model = _model(check=["lowercase", "required"])
    with pytest.raises(ValidationError) as exc:
        model.model_validate({"f": "ABC"})
    assert _error_text(exc) == "lowercase letters only"
    with pytest.raises(ValidationError) as exc:
        model.model_validate({"f": ""})
    assert _error_text(exc) == "required"


def test_json_schema_extra_is_kept_next_to_the_rules() -> None:
    class C(Node.Config):
        code: str = Field("ab", check="lowercase", json_schema_extra={"format": "code"})

    prop = C.model_json_schema()["properties"]["code"]
    assert prop["format"] == "code"
    assert prop["pattern"] == "^(?:[a-z]+)?$"


def test_node_exports_the_same_field() -> None:
    assert NodeField is fields.Field


# ------------------------------------------------------------------ validate_config


class Mode(Enum):
    fast = "fast"
    slow = "slow"


def _probe(config: type[Node.Config]) -> type[Node]:
    return type("Probe", (Node,), {"type": "t-probe", "Config": config})


def _node(**fields: Any) -> type[Node]:
    """A node class whose Config has these fields, e.g. n=(int, Field(3, ge=1))."""
    return _probe(create_model("Config", __base__=Node.Config, **fields))


def test_all_errors_returned() -> None:
    node = _node(
        a=(str, Field("", check="lowercase")),
        b=(int, Field(0, ge=1)),
        c=(str, Field("", regex="[0-9]+")),
    )
    errors = validate_config(node, {"a": "AB", "b": 0, "c": "x"})
    assert [e["field"] for e in errors] == ["a", "b", "c"]


@pytest.mark.parametrize(
    ("spec", "value", "message"),
    [
        ((int, Field(3, ge=1)), 0, "must be at least 1"),
        ((int, Field(3, le=5)), 9, "must be at most 5"),
        ((int, Field(3, gt=3)), 3, "must be more than 3"),
        ((int, Field(3, lt=3)), 3, "must be less than 3"),
        ((int, Field(3)), 2.5, "must be a whole number"),
        ((int, Field(3)), "x", "must be a whole number"),
        ((float, Field(0.5)), "x", "must be a number"),
        ((str, Field("", min_length=3)), "ab", "at least 3 characters"),
        ((str, Field("", max_length=2)), "abc", "at most 2 characters"),
        ((Literal["GET", "POST"], Field("GET")), "PUT", "must be one of: GET, POST"),
        ((Mode, Field(Mode.fast)), "medium", "must be one of: fast, slow"),
        ((str, Field("", check="lowercase")), "Ab", "lowercase letters only"),
        ((str, Field("", regex="[A-Z]{2}", hint="Two capitals")), "ab", "Two capitals"),
    ],
)
def test_messages_are_readable(spec: tuple[Any, Any], value: Any, message: str) -> None:
    assert validate_config(_node(f=spec), {"f": value}) == [{"field": "f", "message": message}]


def test_validator_message_has_no_pydantic_prefix() -> None:
    class Config(Node.Config):
        host: str = ""

        @field_validator("host")
        @classmethod
        def _reserved(cls, value: str) -> str:
            raise ValueError("reserved host name")

    assert validate_config(_probe(Config), {"host": "x"}) == [{"field": "host", "message": "reserved host name"}]


def test_placeholders_skipped_only_when_asked() -> None:
    node = _node(host=(str, Field("", check="hostname")), n=(int, Field(0)))
    config = {"host": "${H}", "n": "${N}"}
    assert validate_config(node, config, skip_placeholders=True) == []
    assert [e["field"] for e in validate_config(node, config)] == ["host", "n"]
    # a placeholder hides only its own field's errors
    assert [e["field"] for e in validate_config(node, {"host": "${H}", "n": "x"}, skip_placeholders=True)] == ["n"]


def test_model_level_error_waits_for_the_placeholder() -> None:
    # the websocket client URL is only known once ${WS_URL} is expanded: no error while editing
    from wirefly.nodes.websocket import WebSocketNode

    config = {"mode": "client", "url": "${WS_URL}"}
    assert validate_config(WebSocketNode, config, skip_placeholders=True) == []
    assert validate_config(WebSocketNode, config) == [
        {"field": "", "message": "client URL must start with ws:// or wss://"}
    ]


def test_model_level_error_kept_without_a_placeholder() -> None:
    from wirefly.nodes.websocket import WebSocketNode

    config = {"mode": "client", "url": "http://plain"}
    assert validate_config(WebSocketNode, config, skip_placeholders=True) == [
        {"field": "", "message": "client URL must start with ws:// or wss://"}
    ]


def test_validator_crash_is_a_field_error() -> None:
    class Config(Node.Config):
        host: str = ""

        @field_validator("host")
        @classmethod
        def _boom(cls, value: str) -> str:
            raise KeyError("boom")

    errors = validate_config(_probe(Config), {"host": "x"})
    assert len(errors) == 1
    assert errors == [{"field": "", "message": "KeyError: 'boom'"}]


EXAMPLE_PROJECT = Path(__file__).resolve().parents[2] / "examples" / "home"


def _config_errors(root: Path) -> dict[str, list[FieldError]]:
    """Config errors of every node the deploy of the project at `root` would start. Nothing is started.

    The desktop nodes are registered as the desktop app does: the example has a Desktop tab.
    """
    from wirefly.desktop.nodes import NODES as DESKTOP_NODES

    registry = default_registry()
    for cls in DESKTOP_NODES:
        registry.register(cls, "builtin")
    project = Project(root, registry)
    Studio(root, registry, EventBus()).load_all()  # project nodes exist before the flows that use them
    subflows = project.load_subflows()
    flows = project.load_flows()
    migrate_defs(flows, subflows)
    sync_types(registry, subflows)
    expansion = expand(flows, subflows, registry)  # subflow instances become their concrete nodes, as deploy does
    assert expansion.errors == {}
    found: dict[str, list[FieldError]] = {}
    for flow in expansion.flows:
        for d in flow.nodes:
            cls = registry.get(d.type)
            assert cls is not None, f"{d.id}: unknown node type {d.type!r}"
            if errors := validate_config(cls, expand_env(d.config, d.env)):
                found[d.id] = errors
    return found


def test_example_project_has_no_config_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every node of the example project has a valid config once expanded (guards the adoptions)."""
    monkeypatch.delenv("MQTT_BROKER", raising=False)  # the broker address default is the one checked
    assert _config_errors(EXAMPLE_PROJECT) == {}


def test_a_broken_example_config_is_reported(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The same check fails on a copy of the example with one rule broken, so the guard above can fail."""
    monkeypatch.delenv("MQTT_BROKER", raising=False)
    project = tmp_path / "home"
    shutil.copytree(EXAMPLE_PROJECT, project)
    living = project / "flows" / "living.yaml"
    text = living.read_text(encoding="utf-8")
    broken = text.replace("${MQTT_BROKER:-localhost:1883}", "localhost:notaport")
    assert broken != text
    living.write_text(broken, encoding="utf-8")
    errors = _config_errors(project)
    assert list(errors) == ["broker"]
    assert [e["field"] for e in errors["broker"]] == ["address"]



def test_show_if_any_is_a_list_of_conditions() -> None:
    from wirefly.node import show_if_any

    assert show_if_any({"kind": ["a"], "mode": "x"}, {"kind": "b"}) == {"x-show-if": [{"kind": ["a"], "mode": "x"}, {"kind": "b"}]}
