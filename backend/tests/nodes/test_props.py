"""Tests for the dot-path helpers in wirefly.nodes._props: get_prop, set_prop, del_prop.

This is a helper module, not a node, so the node-only checklist items (metadata, status,
timing, runtime integration) do not apply; each skipped item is noted in a comment.
"""

import pytest

from wirefly.nodes._props import del_prop, get_prop, set_prop

# ---------------------------------------------------------- path syntax


@pytest.mark.parametrize("path", ["msg.a.b", "a.b"])
def test_both_msg_prefixed_and_bare_paths_address_the_same_value(path):
    assert get_prop({"a": {"b": 1}}, path) == 1


def test_msg_prefix_is_only_stripped_with_its_dot():
    # "msgpayload" is a plain key, not "msg" + "payload".
    assert get_prop({"msgpayload": 1}, "msgpayload") == 1
    assert get_prop({"msgs": {"x": 2}}, "msgs.x") == 2


def test_keys_may_contain_spaces_and_unicode():
    msg = {"sensor name": {"température": 21.5}}
    assert get_prop(msg, "msg.sensor name.température") == 21.5


# ---------------------------------------------------------- get_prop


def test_get_top_level_and_nested_values():
    msg = {"payload": 3, "data": {"label": "x", "inner": {"deep": True}}}
    assert get_prop(msg, "msg.payload") == 3
    assert get_prop(msg, "msg.data.label") == "x"
    assert get_prop(msg, "msg.data.inner.deep") is True


def test_get_returns_none_for_missing_keys_at_any_depth():
    msg = {"a": {"b": 1}}
    assert get_prop(msg, "msg.nope") is None
    assert get_prop(msg, "msg.a.nope") is None
    assert get_prop(msg, "msg.x.y.z") is None


def test_get_returns_none_when_an_intermediate_is_not_an_object():
    msg = {"a": "text", "n": 5, "none": None}
    assert get_prop(msg, "msg.a.b") is None
    assert get_prop(msg, "msg.n.b") is None
    assert get_prop(msg, "msg.none.b") is None


@pytest.mark.parametrize("value", [0, "", False, [], {}, None])
def test_get_returns_falsy_values_as_they_are(value):
    assert get_prop({"v": value}, "msg.v") is value


def test_get_on_empty_path_returns_the_whole_message():
    msg = {"payload": 1}
    assert get_prop(msg, "msg.") is msg


# ---------------------------------------------------------- set_prop


def test_set_top_level_value():
    msg = {"payload": 1}
    set_prop(msg, "msg.payload", 2)
    assert msg == {"payload": 2}


def test_set_creates_missing_intermediate_objects():
    msg = {}
    set_prop(msg, "msg.a.b.c", "v")
    assert msg == {"a": {"b": {"c": "v"}}}


def test_set_keeps_siblings_of_the_leaf():
    msg = {"a": {"b": 1, "c": 2}}
    set_prop(msg, "msg.a.b", 9)
    assert msg == {"a": {"b": 9, "c": 2}}


def test_set_replaces_an_object_with_a_new_value():
    msg = {"a": {"b": {"deep": 1}}}
    set_prop(msg, "msg.a.b", [1, 2])
    assert msg == {"a": {"b": [1, 2]}}


def test_set_replaces_a_non_object_intermediate_with_an_object():
    # set_prop "creates intermediate dicts as needed" (its docstring), so a scalar on the
    # way is replaced. Pinned here as the documented behaviour.
    msg = {"payload": 5}
    set_prop(msg, "msg.payload.x", 1)
    assert msg == {"payload": {"x": 1}}


def test_set_accepts_unicode_and_path_without_prefix():
    msg = {}
    set_prop(msg, "données.valeur", "ok")
    assert get_prop(msg, "msg.données.valeur") == "ok"


@pytest.mark.parametrize("path", ["", "msg.", "msg..", "."])
def test_set_rejects_empty_paths_with_a_clear_error(path):
    with pytest.raises(ValueError, match="invalid property path"):
        set_prop({}, path, 1)


def test_set_empty_path_does_not_modify_the_message():
    msg = {"payload": 1}
    with pytest.raises(ValueError):
        set_prop(msg, "msg.", 2)
    assert msg == {"payload": 1}


def test_set_rejects_paths_with_empty_segments():
    with pytest.raises(ValueError):
        set_prop({}, "msg.a..b", 1)


# ---------------------------------------------------------- del_prop


def test_del_top_level_key():
    msg = {"payload": 1, "topic": "t"}
    del_prop(msg, "msg.payload")
    assert msg == {"topic": "t"}


def test_del_nested_key_keeps_the_parent_object():
    msg = {"data": {"x": 1, "y": 2}}
    del_prop(msg, "msg.data.x")
    assert msg == {"data": {"y": 2}}


def test_del_key_whose_value_is_none_removes_it():
    msg = {"v": None}
    del_prop(msg, "msg.v")
    assert msg == {}


@pytest.mark.parametrize(
    "path",
    ["msg.missing", "msg.a.missing", "msg.missing.deeper", "msg.a.b.c.d"],
)
def test_del_missing_path_is_a_no_op(path):
    msg = {"a": {"b": 1}}
    del_prop(msg, path)
    assert msg == {"a": {"b": 1}}


def test_del_through_a_non_object_intermediate_is_a_no_op():
    msg = {"a": "text"}
    del_prop(msg, "msg.a.b")
    assert msg == {"a": "text"}


@pytest.mark.parametrize("path", ["", "msg.", "."])
def test_del_rejects_empty_paths(path):
    with pytest.raises(ValueError, match="invalid property path"):
        del_prop({"payload": 1}, path)


# ---------------------------------------------------------- round trip


def test_set_then_get_then_del_round_trip():
    msg = {"_msgid": "x1", "topic": "t"}
    set_prop(msg, "msg.reading.temp.c", 21.5)
    assert get_prop(msg, "msg.reading.temp.c") == 21.5
    del_prop(msg, "msg.reading.temp.c")
    assert get_prop(msg, "msg.reading.temp.c") is None
    assert msg == {"_msgid": "x1", "topic": "t", "reading": {"temp": {}}}


# ---------------------------------------------------------- checklist items that do not apply
# 1 metadata/schema, 7 status, 9 timing and 10 integration: _props is a plain helper with
# no node class, no config, no status and no timers. It is exercised through the nodes'
# own integration tests in test_logic.py and test_storage.py.
