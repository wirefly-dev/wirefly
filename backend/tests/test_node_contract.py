"""Every node class respects the base class: it must not shadow the runtime's private plumbing."""

import pytest

from wirefly.desktop.nodes import NODES as DESKTOP_NODES
from wirefly.fields import validate_config
from wirefly.node import Node
from wirefly.registry import default_registry

REG = default_registry()
REG.register_all(DESKTOP_NODES)
CLASSES = sorted({REG.get(d["type"]) for d in REG.describe()}, key=lambda c: c.type)
PRIVATE = {n for n in vars(Node) if n.startswith("_") and not n.startswith("__")}


@pytest.mark.parametrize("cls", CLASSES, ids=[c.type for c in CLASSES])
def test_node_does_not_shadow_base_internals(cls: type[Node]) -> None:
    for klass in cls.__mro__:
        if klass is Node:
            break
        clash = PRIVATE & set(vars(klass))
        assert not clash, f"{cls.type}: {klass.__name__} redefines Node internals {sorted(clash)} (e.g. _start, _run, _stop)"


@pytest.mark.parametrize("cls", CLASSES, ids=[c.type for c in CLASSES])
def test_builtin_defaults_respect_rules(cls: type[Node]) -> None:
    assert validate_config(cls, cls.Config().model_dump()) == []


def test_home_category_exists() -> None:
    """Packs for home automation (HomeKit, Matter) have their own palette category."""
    import typing

    from wirefly.node import Category

    assert "home" in typing.get_args(Category)


def test_voice_category_exists() -> None:
    """The voice pack (microphone, speech to text, text to speech) has its own palette category."""
    import typing

    from wirefly.node import Category

    assert "voice" in typing.get_args(Category)
