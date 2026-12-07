import json
import math

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from wirefly.jsonutil import MAX_DEPTH, dumps, jsonable


def test_conversions() -> None:
    assert jsonable({1: (b"hi", {b"\xff"}), "f": float("inf")}) == {"1": ["hi", ["/w=="]], "f": None}
    assert jsonable(object.__new__(type("X", (), {"__str__": lambda s: "x"}))) == "x"


def test_circular_and_too_deep_structures_are_a_clear_value_error() -> None:
    loop: list = []
    loop.append(loop)
    with pytest.raises(ValueError, match="nested"):
        dumps(loop)
    deep: list = []
    for _ in range(MAX_DEPTH + 5):
        deep = [deep]
    with pytest.raises(ValueError, match="nested"):
        dumps(deep)


anything = st.recursive(
    st.none() | st.booleans() | st.integers() | st.floats() | st.text() | st.binary(),
    lambda c: st.lists(c) | st.tuples(c, c) | st.dictionaries(st.text() | st.integers(), c) | st.frozensets(st.integers()),
    max_leaves=20,
)


@settings(max_examples=300)
@given(anything)
def test_dumps_always_produces_strict_json(value) -> None:
    text = dumps(value)
    json.loads(text, parse_constant=lambda c: pytest.fail(f"non-standard JSON constant {c}"))


@given(st.floats())
def test_non_finite_floats_become_null(f: float) -> None:
    assert json.loads(dumps(f)) == (f if math.isfinite(f) else None)


def test_a_lone_surrogate_still_gives_encodable_json():
    value = json.loads('{"a": "\\ud800", "b": "é✓"}')  # JSON accepts the escape; UTF-8 cannot hold it
    text = dumps(value)
    text.encode("utf-8")
    assert json.loads(text) == value


def test_ordinary_unicode_is_kept_readable():
    assert dumps({"a": "é✓"}) == '{"a": "é✓"}'
