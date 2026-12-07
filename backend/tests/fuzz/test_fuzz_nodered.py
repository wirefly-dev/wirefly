"""Property-based tests of the Node-RED importer: any export, however odd, imports or is refused cleanly."""

import os

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from wirefly.importers.nodered import HANDLERS, convert
from wirefly.server import ApiFlows

EXAMPLES = int(os.environ.get("FUZZ_EXAMPLES", "20")) * 5

TYPES = [*HANDLERS, "link in", "link out", "junction", "exec", "split", "subflow:s1", "subflow:nope", "tab", "subflow"]
FIELDS = [
    "payload", "payloadType", "repeat", "crontab", "once", "topic", "complete", "scope", "func", "outputs",
    "rules", "property", "propertyType", "checkall", "minin", "maxout", "timeout", "timeoutUnits", "pauseType",
    "rate", "nbRateUnits", "rateUnits", "op1", "op1type", "duration", "units", "gap", "broker", "qos", "retain",
    "datatype", "method", "url", "ret", "statusCode", "server", "group", "min", "max", "step", "label", "title",
    "format", "template", "syntax", "filename", "overwriteFile", "links", "mode", "env", "in", "out", "name",
]  # fmt: skip
IDS = ["t1", "t2", "s1", "a", "b", "c", "d.e", "../x", "", "1"]

scalars = st.one_of(
    st.none(), st.booleans(), st.integers(-10**6, 10**6), st.floats(allow_nan=True, allow_infinity=True),
    st.text(max_size=20), st.sampled_from(IDS),
)  # fmt: skip
values = st.recursive(scalars, lambda c: st.lists(c, max_size=4) | st.dictionaries(st.sampled_from(["t", "v", "vt", "p", "pt", "to", "tot", "id", "port", "wires", "name", "type", "value"]), c, max_size=4), max_leaves=12)


@st.composite
def nr_node(draw):
    node = {"id": draw(st.sampled_from(IDS)), "type": draw(st.sampled_from(TYPES))}
    if draw(st.booleans()):
        node["z"] = draw(st.sampled_from(IDS))
    node["wires"] = draw(st.lists(st.lists(st.sampled_from(IDS), max_size=3), max_size=3))
    for key in draw(st.lists(st.sampled_from(FIELDS), max_size=6, unique=True)):
        node[key] = draw(values)
    if draw(st.booleans()):
        node["x"], node["y"] = draw(scalars), draw(scalars)
    return node


@settings(max_examples=EXAMPLES, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(st.lists(nr_node(), max_size=12), st.lists(st.sampled_from(IDS), max_size=3))
def test_any_export_imports_as_deployable_flows_or_is_refused(export, taken) -> None:
    try:
        result = convert(export, set(taken))
    except ValueError:
        return
    ApiFlows.model_validate({"tabs": result["tabs"], "subflows": result["subflows"]})
    produced = [t["id"] for t in result["tabs"] + result["subflows"]] + [
        n["id"] for t in result["tabs"] + result["subflows"] for n in t["nodes"]
    ]
    assert not set(produced) & set(taken), "imported ids must not reuse the editor's ids"
    for graph in result["tabs"] + result["subflows"]:
        for n in graph["nodes"]:
            if n["type"] == "function":
                compile(n["config"]["code"], n["id"], "exec")  # generated Python is always valid
    for r in result["report"]:
        assert r["level"] in ("info", "warning") and isinstance(r["message"], str)
