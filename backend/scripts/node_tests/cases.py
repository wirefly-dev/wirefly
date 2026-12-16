"""The checks of the test project, one family (one flow tab) per group of nodes. See build.py.

A case gives the nodes under test (chained, unless `to` says otherwise), what is sent and what the
check must see. Errors are checked through a Catch node, statuses through a Status node, the end
of a message through a Complete node: these are tested along the way.
"""

from __future__ import annotations

from build import BASE, BROKER, DIR, WIDGETS_PAGE, WS, Case, Family, N, Subflow
from wirefly.subflows import SubflowParam

# Checks measuring time gaps (through a feed) start this long after the deploy: the test project starts ~1300 nodes at
# once, and the event loop busy with that burst would delay (and squeeze) the first messages measured.
SETTLE = 1.0

TIME_GAP = '''gaps = [b - a for a, b in zip(times, times[1:])]
return got == EXPECTED and all(g >= {min} for g in gaps), (got, [round(g, 2) for g in gaps])'''


def caught(node_type: str, cfg: dict | None = None, **case: object) -> Case:
    """A case whose node under test fails: a Catch node watching it reports the error."""
    return Case(
        nodes=[N(node_type, cfg or {}, id="bad", to=[[]] * max(1, int((cfg or {}).get("outputs", 1)))), N("catch", {"scope": "selected nodes", "nodes": ["@bad"]})],
        pick="error.source.type",
        expect=node_type,
        **case,  # type: ignore[arg-type]
    )


def fn(code: str, **cfg: object) -> N:
    return N("function", {"code": code, **cfg})


# ------------------------------------------------------------------ Inject & Debug

INJECT = Family(
    "inject",
    "Inject & Debug",
    "The Inject node starts every check; its payload is parsed as JSON. A Debug node ends a flow.",
    [
        Case("Number payload", [], inject={"payload": "42"}, expect=42),
        Case("Object payload", [], inject={"payload": '{"a": [1, true, null]}'}, expect={"a": [1, True, None]}),
        Case("Text that is not JSON", [], inject={"payload": "hello world"}, expect="hello world"),
        Case("Boolean payload", [], inject={"payload": "false"}, expect=False),
        Case("Topic", [], inject={"payload": "1", "topic": "home/kitchen"}, pick="topic", expect="home/kitchen"),
        Case(
            "Timestamp is now",
            [],
            inject={"payload": "timestamp"},
            verdict="return isinstance(got[0], int) and abs(got[0] / 1000 - times[0]) < 5, got[0]",
        ),
        Case(
            "Repeat at an interval",
            [],
            inject={"payload": '"tick"', "repeat": "interval", "interval": 0.2},
            count=3,
            exact=False,
            expect=["tick", "tick", "tick"],
            # the first message is the test input firing the inject, at any moment of its interval: the gap
            # measured is the one between two ticks of the interval (the inject itself: no feed, no SETTLE)
            verdict="gap = times[2] - times[1]\nreturn got == EXPECTED and gap >= 0.1, (got, round(gap, 2))",
        ),
        Case("Debug finishes the message", [N("debug", {"output": "msg"}, id="dbg", to=[]), N("complete", {"nodes": ["@dbg"]})], send="seen", expect="seen"),
    ],
)

# ------------------------------------------------------------------ Function

FUNCTION = Family(
    "function",
    "Function",
    "Python code on each message: outputs, return values, the context stores, on_start.",
    [
        Case("Return the message", [fn("def on_message(msg, send):\n    msg['payload'] *= 2\n    return msg\n")], send=21, expect=42),
        Case("Async code", [fn("import asyncio\n\n\nasync def on_message(msg, send):\n    await asyncio.sleep(0.05)\n    msg['payload'] = 'later'\n    return msg\n")], send=0, expect="later"),
        Case("send() to output 2", [fn("def on_message(msg, send):\n    send(msg, 1)\n", outputs=2)], send="x", tag=True, pick="out", expect=[1, "x"]),
        Case("Return a list per output", [fn("def on_message(msg, send):\n    return [None, None, {'payload': 3}]\n", outputs=3)], send=0, tag=True, pick="out", expect=[2, 3]),
        Case("Return None sends nothing", [fn("def on_message(msg, send):\n    return msg if msg['payload'] % 2 == 0 else None\n")], msgs=[{"payload": 1}, {"payload": 2}, {"payload": 3}], expect=2),
        Case(
            "Context keeps a total",
            [fn("def on_message(msg, send):\n    total = context.get('total', 0) + msg['payload']\n    context.set('total', total)\n    msg['payload'] = total\n    return msg\n")],
            msgs=[{"payload": 1}, {"payload": 2}, {"payload": 3}],
            count=3,
            expect=[1, 3, 6],
        ),
        Case(
            "Flow context is shared",
            [
                fn("def on_message(msg, send):\n    flow.set('shared', msg['payload'] * 10)\n    return msg\n"),
                fn("def on_message(msg, send):\n    msg['payload'] = flow.get('shared')\n    return msg\n"),
            ],
            send=5,
            expect=50,
        ),
        Case(
            "Global context is shared",
            [
                fn("def on_message(msg, send):\n    global_.set('node-tests', 'everywhere')\n    return msg\n"),
                fn("def on_message(msg, send):\n    msg['payload'] = global_.get('node-tests')\n    global_.delete('node-tests')\n    return msg\n"),
            ],
            send=0,
            expect="everywhere",
        ),
        Case("on_start runs first", [fn("def on_start():\n    context.set('ready', 'yes')\n\n\ndef on_message(msg, send):\n    msg['payload'] = context.get('ready')\n    return msg\n")], send=0, expect="yes"),
        caught("function", {"code": "def on_message(msg, send):\n    raise ValueError('boom')\n"}, name="An exception is caught"),
    ],
)
FUNCTION.cases[-1].pick = "error.message"
FUNCTION.cases[-1].expect = "ValueError: boom"

# ------------------------------------------------------------------ Change


def change(**cfg: object) -> list[N]:
    return [N("change", dict(cfg))]


CHANGE = Family(
    "change",
    "Change",
    "Set, change (search & replace), move and delete message properties.",
    [
        Case("Set a number", change(to="42"), send="x", expect=42),
        Case("Set an object", change(to='{"unit": "C"}'), send="x", expect={"unit": "C"}),
        Case("Set text", change(to="hello world"), send=1, expect="hello world"),
        Case("Set timestamp is text", change(to="timestamp"), send=1, expect="timestamp"),
        Case("Set a nested property", change(property="msg.data.temp", to="21.5"), send=1, pick="data", expect={"temp": 21.5}),
        Case("Set the topic", change(property="msg.topic", to="kitchen"), send=1, pick="topic", expect="kitchen"),
        Case("Change replaces text", change(action="change", search="a", to="o"), send="banana", expect="bonono"),
        Case("Change a whole number", change(action="change", search="5", to="five"), send=5, expect="five"),
        Case("Change with nothing to find", change(action="change", search="z", to="o"), send="banana", expect="banana"),
        Case("Move a property", change(action="move", to="msg.reading"), send="v", pick="msg", expect={"topic": "", "reading": "v"}),
        Case("Delete a property", change(action="delete", property="msg.topic"), inject={"payload": "1", "topic": "t"}, pick="msg", expect={"payload": 1}),
        caught("change", {"property": "msg..temp", "to": "1"}, name="An invalid path is an error"),
    ],
)

# ------------------------------------------------------------------ Switch


def switch(operator: str, value: str, **cfg: object) -> list[N]:
    return [N("switch", {"operator": operator, "value": value, **cfg})]


def routed(name: str, nodes: list[N], *pairs: tuple[int, object], msgs: list[object] | None = None) -> Case:
    """Messages through a routing node: `pairs` are the expected (output, payload), in order."""
    sent = msgs if msgs is not None else [p for _, p in pairs]
    expect = [list(p) for p in pairs]
    msgs = [m if isinstance(m, dict) else {"payload": m} for m in sent]
    return Case(name, nodes, msgs=msgs, tag=True, pick="out", count=len(pairs), expect=expect if len(pairs) > 1 else expect[0])


SWITCH = Family(
    "switch",
    "Switch",
    "One rule: matching messages leave on output 1, the others on output 2.",
    [
        routed("Greater than", switch(">", "24"), (0, 30), (1, 12)),
        routed("At least, numeric text", switch(">=", "24"), (0, "24"), (1, "23.9")),
        routed("Less than", switch("<", "10"), (0, 5), (1, 50)),
        routed("Text equals", switch("==", "on"), (0, "on"), (1, "off")),
        routed("Numbers equal", switch("==", "2"), (0, 2.0), (1, 3)),
        routed("Not equal matches a missing property", switch("!=", "1", property="msg.data.x"), (0, 1)),
        routed("Contains", switch("contains", "err"), (0, "an error"), (1, "fine")),
        routed("Regular expression", switch("regex", r"^t\d+$"), (0, "t42"), (1, "x42")),
        routed("Text never compares as a number", switch(">", "1"), (1, "abc"), (1, True)),
        routed("Without otherwise", switch(">", "24", otherwise=False), (0, 30), msgs=[12, 30]),
        routed("Rule on the topic", switch("==", "a", property="msg.topic"), (0, 1), (1, 2), msgs=[{"topic": "a", "payload": 1}, {"topic": "b", "payload": 2}]),
    ],
)

# ------------------------------------------------------------------ Filter & Range

FILTER = Family(
    "filter",
    "Filter & Range",
    "Filter passes changes only; Range scales a number from one range to another.",
    [
        Case("On change", [N("filter")], msgs=[{"payload": v} for v in [1, 1, 2, 2, 1]], count=3, expect=[1, 2, 1]),
        Case("On change sees the type", [N("filter")], msgs=[{"payload": 1}, {"payload": "1"}], count=2, expect=[1, "1"]),
        Case("On change per topic", [N("filter")], msgs=[{"topic": "a", "payload": 1}, {"topic": "b", "payload": 1}, {"topic": "a", "payload": 1}], pick="topic", count=2, expect=["a", "b"]),
        Case("Deadband", [N("filter", {"mode": "deadband", "band": 0.5})], msgs=[{"payload": v} for v in [20.0, 20.2, 20.6, 20.4, 21.2]], count=3, expect=[20.0, 20.6, 21.2]),
        Case("Deadband keeps the text", [N("filter", {"mode": "deadband", "band": 0.5})], msgs=[{"payload": v} for v in ["21.3", "21.4", "22"]], count=2, expect=["21.3", "22"]),
        Case("Range scales", [N("range")], send=512, expect=50.048876),
        Case("Range of numeric text", [N("range")], send="512", expect=50.048876),
        Case("Range rounds", [N("range", {"round": True})], send=512, expect=50),
        Case("Range clamps", [N("range")], send=2000, expect=100.0),
        Case("Range without clamp", [N("range", {"from_max": 10, "clamp": False})], send=20, expect=200.0),
        Case("Reversed range", [N("range", {"from_max": 100, "to_min": 100, "to_max": 0})], send=25, expect=75.0),
        caught("range", name="Not a number is an error", send="abc"),
    ],
)

# ------------------------------------------------------------------ Template

TEMPLATE = Family(
    "template",
    "Template",
    "Jinja2 templates rendered with the message, as text, JSON or YAML.",
    [
        Case("Text", [N("template")], send=21, expect="Temperature is 21°C"),
        Case("Topic and payload", [N("template", {"template": "{{ topic }}={{ payload }}"})], inject={"payload": "1", "topic": "t"}, expect="t=1"),
        Case("Missing property is empty", [N("template", {"template": "[{{ nothing }}]"})], send=1, expect="[]"),
        Case("tojson filter", [N("template", {"template": "{{ payload | tojson }}"})], send={"a": 1}, expect='{"a": 1}'),
        Case(
            "JSON output",
            [N("template", {"format": "json", "template": '{"temp": {{ payload }}, "topic": "{{ topic }}"}'})],
            inject={"payload": "21.5", "topic": "home/kitchen"},
            expect={"temp": 21.5, "topic": "home/kitchen"},
        ),
        Case("YAML output", [N("template", {"format": "yaml", "template": "a: {{ payload }}\nb: [1, 2]"})], send=3, expect={"a": 3, "b": [1, 2]}),
        caught("template", {"format": "json", "template": "{{ payload }}"}, name="Invalid JSON is an error", send="not json"),
    ],
)

# ------------------------------------------------------------------ Delay & Trigger

TIMING = Family(
    "timing",
    "Delay & Trigger",
    "Timers: Delay holds messages back, Trigger sends a second message after a silence.",
    [
        Case(
            "Delay holds the message",
            [N("delay", {"seconds": 0.3})],
            inject={"payload": "timestamp"},
            verdict="waited = times[0] - got[0] / 1000\nreturn 0.28 <= waited < 2, round(waited, 2)",
        ),
        Case("Delay keeps the order", [N("delay", {"seconds": 0.2})], msgs=[{"payload": v} for v in [1, 2, 3]], count=3, expect=[1, 2, 3]),
        Case(
            "Rate limit spaces messages",
            [N("delay", {"mode": "rate limit", "seconds": 0.2})],
            msgs=[{"payload": v} for v in [1, 2, 3]],
            count=3,
            expect=[1, 2, 3],
            wait=SETTLE,
            verdict=TIME_GAP.format(min=0.12),
        ),
        Case("Trigger then", [N("trigger", {"after": 0.2})], send="motion", count=2, expect=[1, 0], wait=SETTLE, verdict=TIME_GAP.format(min=0.12)),
        Case("Trigger JSON values", [N("trigger", {"first": "true", "then": "false", "after": 0.1})], send=0, count=2, expect=[True, False]),
        Case(
            "Trigger restarts its timer",
            [N("trigger", {"after": 0.5})],
            msgs=[{"payload": "a"}, {"payload": "b"}],
            gap=0.2,
            count=2,
            expect=[1, 0],
            # restarted: 0.7 s; not restarted, it would be 0.5 s. "b" has 0.3 s of slack before the timer
            # ends, so a busy machine delaying it does not turn the check red
            wait=SETTLE,
            verdict=TIME_GAP.format(min=0.6),
        ),
        Case("Trigger then uses the last message", [N("trigger", {"after": 0.1})], msgs=[{"topic": "first", "payload": 1}, {"topic": "last", "payload": 2}], pick="topic", count=2, expect=["first", "last"]),
        Case("Complete after a delay", [N("delay", {"seconds": 0.2}, id="slow", to=[[]]), N("complete", {"nodes": ["@slow"]})], send=5, expect=5),
    ],
)

# ------------------------------------------------------------------ Sequences


def seq(*nodes: N) -> list[N]:
    return list(nodes)


SEQUENCE = Family(
    "sequence",
    "Split, Join, Sort, Batch",
    "Sequences of messages: split a value, rebuild it, sort it, group it.",
    [
        Case("Text split then joined", seq(N("split", {"separator": ","}), N("join")), send="a,b,c", expect="a,b,c"),
        Case("Text split by line", seq(N("split")), send="a\nb", count=2, expect=["a", "b"]),
        Case("Text split by length", seq(N("split", {"text_by": "length", "text_length": 2})), send="abcde", count=3, expect=["ab", "cd", "e"]),
        Case("Array split then joined", seq(N("split"), N("join")), send=[1, 2, 3], expect=[1, 2, 3]),
        Case("Array in chunks", seq(N("split", {"array_length": 2})), send=[1, 2, 3, 4, 5], count=3, expect=[[1, 2], [3, 4], [5]]),
        Case("Split parts", seq(N("split")), send=["x", "y"], pick="parts.index", count=2, expect=[0, 1]),
        Case("Object split then joined", seq(N("split"), N("join")), send={"x": 1, "y": 2}, expect={"x": 1, "y": 2}),
        Case("Object keys to the topic", seq(N("split")), send={"x": 1, "y": 2}, pick="topic", count=2, expect=["x", "y"]),
        Case("Nested split and join", seq(N("split"), N("split"), N("join"), N("join")), send=[[1, 2], [3]], expect=[[1, 2], [3]]),
        Case("Manual join of 3", seq(N("split"), N("join", {"mode": "manual", "count": 3})), send=[4, 5, 6], expect=[4, 5, 6]),
        Case("Manual join as text", seq(N("split"), N("join", {"mode": "manual", "build": "a text", "joiner": "-", "count": 2})), send=["a", "b"], expect="a-b"),
        Case("Manual join as object", seq(N("join", {"mode": "manual", "build": "an object", "count": 2})), msgs=[{"topic": "a", "payload": 1}, {"topic": "b", "payload": 2}], expect={"a": 1, "b": 2}),
        Case("Manual join merged", seq(N("join", {"mode": "manual", "build": "a merged object", "count": 2})), msgs=[{"payload": {"a": 1}}, {"payload": {"b": 2}}], expect={"a": 1, "b": 2}),
        Case("Join on complete", seq(N("join", {"mode": "manual"})), msgs=[{"payload": 1}, {"payload": 2}, {"payload": 3, "complete": True}], expect=[1, 2, 3]),
        Case("Join after a timeout", seq(N("join", {"mode": "manual", "timeout": 0.2})), msgs=[{"payload": 1}, {"payload": 2}], expect=[1, 2]),
        Case("Sort a list", seq(N("sort")), send=[3, 1, 2], expect=[1, 2, 3]),
        Case("Sort by key, descending", seq(N("sort", {"key": "t", "order": "descending"})), send=[{"t": 1}, {"t": 3}, {"t": 2}], expect=[{"t": 3}, {"t": 2}, {"t": 1}]),
        Case("Sort as numbers", seq(N("sort", {"as_numbers": True})), send=["10", "9", "1"], expect=["1", "9", "10"]),
        Case("Sort mixed types", seq(N("sort")), send=["b", 2, "a", 1], expect=[1, 2, "a", "b"]),
        Case("Missing key sorts last", seq(N("sort", {"key": "t", "order": "descending"})), send=[{"t": 1}, {}, {"t": 2}], expect=[{"t": 2}, {"t": 1}, {}]),
        Case("Sort a sequence", seq(N("split"), N("sort", {"target": "a sequence of messages"}), N("join")), send=[3, 1, 2], expect=[1, 2, 3]),
        Case("Batch by 2", seq(N("split"), N("batch", {"count": 2}), N("join"), N("join", {"mode": "manual", "count": 2})), send=[1, 2, 3, 4], expect=[[1, 2], [3, 4]]),
        Case("Batch with overlap", seq(N("split"), N("batch", {"count": 3, "overlap": 1}), N("join")), send=[1, 2, 3, 4, 5], count=2, expect=[[1, 2, 3], [3, 4, 5]]),
        Case("Batch by interval", seq(N("batch", {"mode": "interval", "interval": 0.2}), N("join")), msgs=[{"payload": v} for v in [1, 2, 3]], expect=[1, 2, 3]),
    ],
)

# ------------------------------------------------------------------ Parsers

PARSERS = Family(
    "parsers",
    "Parsers",
    "JSON, YAML, XML, CSV and HTML: text to objects and back.",
    [
        Case("JSON text to object", [N("json")], send='{"a": [1, 2]}', expect={"a": [1, 2]}),
        Case("JSON object to text", [N("json")], send={"a": 1}, expect='{"a": 1}'),
        Case("JSON pretty", [N("json", {"pretty": True})], send={"a": 1}, expect='{\n  "a": 1\n}'),
        Case("JSON keeps accents", [N("json")], send={"t": "été"}, expect='{"t": "été"}'),
        Case("JSON to object only", [N("json", {"action": "to object"})], send={"a": 1}, expect={"a": 1}),
        Case("JSON of another property", [N("json", {"property": "msg.raw"})], msgs=[{"payload": 0, "raw": "[1]"}], pick="raw", expect=[1]),
        caught("json", name="Invalid JSON is an error", send="{oops"),
        Case("YAML text to object", [N("yaml")], send="a: 1\nb: [x, y]\n", expect={"a": 1, "b": ["x", "y"]}),
        Case("YAML keeps the key order", [N("yaml")], send={"b": 1, "a": 2}, expect="b: 1\na: 2\n"),
        caught("yaml", name="YAML tags are refused", send="!!python/object:os.system x"),
        Case("XML text to object", [N("xml")], send='<a x="1"><b>hi</b><b>yo</b></a>', expect={"a": {"$": {"x": "1"}, "b": ["hi", "yo"]}}),
        Case("XML round trip", [N("xml"), N("xml"), N("xml")], send='<a x="1"><b>hi</b></a>', expect={"a": {"$": {"x": "1"}, "b": ["hi"]}}),
        caught("xml", name="Invalid XML is an error", send="<a><b></a>"),
        Case("CSV text to rows", [N("csv", {"output": "a single array"})], send="room,temp\nkitchen,21\nbedroom,19.5\n", expect=[{"room": "kitchen", "temp": 21}, {"room": "bedroom", "temp": 19.5}]),
        Case("CSV one message per row", [N("csv")], send="t,h\n21.5,40\n22,41\n", count=2, expect=[{"t": 21.5, "h": 40}, {"t": 22, "h": 41}]),
        Case("CSV rows joined again", [N("csv"), N("join")], send="t\n1\n2\n", expect=[{"t": 1}, {"t": 2}]),
        Case("CSV columns, numbers as text", [N("csv", {"columns": "a,b", "parse_numbers": False, "output": "a single array"})], send="1,2", expect=[{"a": "1", "b": "2"}]),
        Case("CSV semicolons", [N("csv", {"separator": ";", "output": "a single array"})], send="a;b\n1;2\n", expect=[{"a": 1, "b": 2}]),
        Case("CSV rows to text", [N("csv", {"header_out": "always"})], send=[{"room": "kitchen", "temp": 21}], expect="room,temp\nkitchen,21\n"),
        Case("CSV quotes a separator", [N("csv")], send=[{"n": "a,b"}], expect='"a,b"\n'),
        Case("HTML select text", [N("html", {"selector": "li", "output": "text"})], send="<ul><li>One</li><li class='x'>Two <b>2</b></li></ul>", expect=["One", "Two 2"]),
        Case("HTML inner HTML", [N("html", {"selector": "li"})], send="<ul><li>One <b>1</b></li><li>Two</li></ul>", expect=["One <b>1</b>", "Two"]),
        Case("HTML attributes", [N("html", {"selector": "a", "output": "attributes"})], send='<a href="/x" class="a b">l</a>', expect=[{"href": "/x", "class": "a b"}]),
        Case("HTML one message per element", [N("html", {"selector": "li", "output": "text", "send": "one message per element"})], send="<li>One</li><li>Two</li>", count=2, expect=["One", "Two"]),
        Case("HTML without a match", [N("html", {"selector": "p"})], send="<div></div>", expect=[]),
    ],
)

# ------------------------------------------------------------------ Links

LINKS = Family(
    "links",
    "Links",
    "Link out → Link in in the same tab or another one; Link call waits for the answer of a Link out in return mode (the called parts are in the tab Links (called)).",
    [
        Case("Link in the same tab", [N("link-out", {"channel": "node-tests-same"}, to=[]), N("link-in", {"channel": "node-tests-same"})], send="here", expect="here"),
        Case("Link to another tab", [N("link-out", {"channel": "node-tests-cross-tab"}, to=[])], send="hello", expect="hello"),
        Case(
            "Each Link in gets a copy",
            [N("link-out", {"channel": "node-tests-fan"}, to=[]), N("link-in", {"channel": "node-tests-fan"}, to=[["check"]]), N("link-in", {"channel": "node-tests-fan"}, to=[["check"]], lane=1, col=2)],
            send=7,
            count=2,
            expect=[7, 7],
        ),
        Case("Link call answers", [N("link-call", {"channel": "node-tests-double", "timeout": 5})], send=21, expect=42),
        Case("Link call to msg.target", [N("link-call", {"timeout": 5})], msgs=[{"payload": 2, "target": "node-tests-double"}], expect=4),
        Case("Nested link calls", [N("link-call", {"channel": "node-tests-quad", "timeout": 5})], send=3, expect=12),
        Case("Complete after a link call", [N("link-call", {"channel": "node-tests-double", "timeout": 5}, id="call", to=[[]]), N("complete", {"nodes": ["@call"]})], send=1, expect=2),
        caught("link-call", {"channel": "node-tests-silent", "timeout": 0.2}, name="Link call times out"),
    ],
)

LINKS_CALLED = Family(
    "links-called",
    "Links (called)",
    "What the tab Links calls: a Link in receiving from the other tab, and called parts that answer.",
    [],
    fixtures=[
        [N("link-in", {"channel": "node-tests-silent", "name": "never answers"}, to=[[]])],
        [
            N("link-in", {"channel": "node-tests-double"}),
            N("function", {"name": "double", "code": "def on_message(msg, send):\n    msg['payload'] = msg['payload'] * 2\n    return msg\n"}),
            N("link-out", {"mode": "return"}),
        ],
        [
            N("link-in", {"channel": "node-tests-quad"}),
            N("link-call", {"channel": "node-tests-double", "timeout": 5}),
            N("link-call", {"channel": "node-tests-double", "timeout": 5}),
            N("link-out", {"mode": "return"}),
        ],
    ],
)
# "Link to another tab" is checked in the tab Links: its check is fed by a Link in of the same tab
LINKS.cases[1].nodes.append(N("link-in", {"channel": "node-tests-cross-tab-back"}))
LINKS_CALLED.fixtures.append([N("link-in", {"channel": "node-tests-cross-tab"}), N("link-out", {"channel": "node-tests-cross-tab-back"})])

# ------------------------------------------------------------------ Catch, Status, Complete

RAISE_ODD = "def on_message(msg, send):\n    if msg['payload'] % 2:\n        raise ValueError(f\"odd: {msg['payload']}\")\n    return msg\n"

EVENTS = Family(
    "events",
    "Catch, Status, Complete",
    "Nodes that watch the others: errors (Catch), statuses (Status), messages finished (Complete).",
    [
        Case("Catch the error message", [N("function", {"code": RAISE_ODD}, id="bad", to=[[]]), N("catch", {"scope": "selected nodes", "nodes": ["@bad"]})], send=3, pick="error.message", expect="ValueError: odd: 3"),
        Case("Catch keeps the message", [N("function", {"code": RAISE_ODD}, id="bad", to=[[]]), N("catch", {"scope": "selected nodes", "nodes": ["@bad"]})], inject={"payload": "1", "topic": "sensor/1"}, pick="topic", expect="sensor/1"),
        Case("Catch names the failing node", [N("function", {"code": RAISE_ODD, "name": "odd refuser"}, id="bad", to=[[]]), N("catch", {"scope": "selected nodes", "nodes": ["@bad"]})], send=1, pick="error.source.name", expect="odd refuser"),
        Case(
            "A failed message does not stop the node",
            [N("function", {"code": RAISE_ODD}, id="bad")],
            msgs=[{"payload": v} for v in [1, 2, 3, 4]],
            count=2,
            expect=[2, 4],
        ),
        Case(
            "Status reports the text",
            [N("function", {"code": "def on_message(msg, send):\n    node.status('green', 'hello')\n"}, id="talker", to=[[]]), N("status", {"scope": "selected nodes", "nodes": ["@talker"]})],
            send=0,
            expect="hello",
        ),
        Case(
            "Status reports the colour",
            [N("function", {"code": "def on_message(msg, send):\n    node.status('yellow', 'careful')\n"}, id="talker", to=[[]]), N("status", {"scope": "selected nodes", "nodes": ["@talker"]})],
            send=0,
            pick="status.color",
            expect="yellow",
        ),
        Case(
            "Status is not repeated",
            [N("function", {"code": "def on_message(msg, send):\n    node.status('blue', 'hi' if msg['payload'] < 3 else 'bye')\n"}, id="talker", to=[[]]), N("status", {"scope": "selected nodes", "nodes": ["@talker"]})],
            msgs=[{"payload": v} for v in [1, 2, 3]],
            count=2,
            expect=["hi", "bye"],
        ),
        Case(
            "Complete skips failed messages",
            [N("function", {"code": RAISE_ODD}, id="bad", to=[[]]), N("complete", {"nodes": ["@bad"]})],
            msgs=[{"payload": v} for v in [1, 2]],
            expect=2,
        ),
    ],
)

CATCH_ALL = Family(
    "catch-all",
    "Catch all",
    "A Catch node of scope 'all nodes' gets the errors of every node of its tab: this tab has only one failing node.",
    [Case("Catch every node of the tab", [N("range", id="bad", to=[[]]), N("catch")], send="x", pick="error.source.type", expect="range")],
)

# ------------------------------------------------------------------ Env & Subflows

SUBFLOWS = [
    Subflow(
        "node-tests-scale",
        "Scale (test)",
        [
            N("subflow-in"),
            N("function", {"name": "× factor", "code": "def on_message(msg, send):\n    msg['payload'] = msg['payload'] * float(env['factor'])\n    return msg\n"}),
            N("subflow-out"),
        ],
        params=[SubflowParam("factor", "Factor", "num", 2)],
    ),
    Subflow(
        "node-tests-greet",
        "Greet (test)",
        [N("subflow-in"), N("change", {"to": "hello ${who}"}), N("subflow-out")],
        params=[SubflowParam("who", "Who", "str", "world")],
    ),
    Subflow(
        "node-tests-fail",
        "Fail (test)",
        [N("subflow-in"), N("range")],
    ),
    Subflow(
        "node-tests-two-outputs",
        "Two outputs (test)",
        [N("subflow-in", to=[["sw"]]), N("switch", {"operator": ">", "value": "0"}, id="sw", to=[["o1"], ["o2"]]), N("subflow-out", id="o1"), N("subflow-out", {"port": 2}, id="o2")],
    ),
]

ENV = Family(
    "env",
    "Env & Subflows",
    "Variables of Env nodes (${NAME} in settings, env in Function code) and subflow instances with their parameters.",
    [
        Case("Wired variable in a setting", [N("env", {"scope": "wired", "vars": [{"name": "GREETING", "value": "hello"}]}, id="vars", to=[]), N("change", {"to": "${GREETING} world"}, env_from=["@vars"])], send=0, expect="hello world"),
        Case("Wired variable in Function code", [N("env", {"scope": "wired", "vars": [{"name": "GREETING", "value": "hi"}]}, id="vars", to=[]), N("function", {"code": "def on_message(msg, send):\n    msg['payload'] = env['GREETING']\n    return msg\n"}, env_from=["@vars"])], send=0, expect="hi"),
        Case("Page variable", [N("change", {"to": "${NODE_TESTS_PAGE}"})], send=0, expect="page"),
        Case("Wired wins over page", [N("env", {"scope": "wired", "vars": [{"name": "NODE_TESTS_PAGE", "value": "wired"}]}, id="vars", to=[]), N("change", {"to": "${NODE_TESTS_PAGE}"}, env_from=["@vars"])], send=0, expect="wired"),
        Case("Default of a missing variable", [N("change", {"to": "${NODE_TESTS_NOT_SET:-fallback}"})], send=0, expect="fallback"),
        Case("Subflow parameter", [N("subflow:node-tests-scale", {"factor": 3})], send=7, expect=21.0),
        Case("Subflow default parameter", [N("subflow:node-tests-scale")], send=7, expect=14.0),
        Case("Subflow parameter in a setting", [N("subflow:node-tests-greet", {"who": "Ada"})], send=0, expect="hello Ada"),
        Case("Subflow with two outputs", [N("subflow:node-tests-two-outputs")], msgs=[{"payload": 1}, {"payload": -1}], tag=2, pick="out", count=2, expect=[[0, 1], [1, -1]]),
        Case("Error inside a subflow", [N("subflow:node-tests-fail", id="inst", to=[]), N("catch", {"scope": "selected nodes", "nodes": ["@inst"]})], send="x", pick="error.source.type", expect="range"),
    ],
    fixtures=[[N("env", {"name": "page variables", "scope": "page", "vars": [{"name": "NODE_TESTS_PAGE", "value": "page"}]})]],
)

# ------------------------------------------------------------------ Files & commands

FILES = Family(
    "system",
    "Files & Exec",
    f"File in / File out / Watch in the folder {DIR}, and commands run by Exec.",
    [
        Case("Write then read", [N("file-out", {"path": f"{DIR}/write.txt", "mode": "overwrite", "newline": False}), N("file-in", {"path": f"{DIR}/write.txt"})], send="hello", expect="hello"),
        Case(
            "Append then read lines",
            [
                N("file-out", {"path": f"{DIR}/append.txt", "mode": "overwrite"}),
                N("change", {"to": "second"}),
                N("file-out", {"path": f"{DIR}/append.txt"}),
                N("file-in", {"path": f"{DIR}/append.txt", "mode": "lines"}),
            ],
            send="first",
            count=2,
            expect=["first", "second"],
        ),
        Case("Lines carry parts", [N("file-out", {"path": f"{DIR}/parts.txt", "mode": "overwrite"}), N("file-in", {"path": f"{DIR}/parts.txt", "mode": "lines"})], send="a\nb", pick="parts", count=2, expect=[{"index": 0, "count": 2}, {"index": 1, "count": 2}]),
        Case("Read bytes", [N("file-out", {"path": f"{DIR}/bytes.txt", "mode": "overwrite", "newline": False}), N("file-in", {"path": f"{DIR}/bytes.txt", "mode": "bytes"})], send="hi", expect=b"hi"),
        Case("An object is written as JSON", [N("file-out", {"path": f"{DIR}/object.txt", "mode": "overwrite", "newline": False}), N("file-in", {"path": f"{DIR}/object.txt"})], send={"a": 1}, expect='{"a": 1}'),
        Case("File name from the message", [N("file-out", {"path": f"{DIR}/by-name.txt", "mode": "overwrite", "newline": False}), N("change", {"property": "msg.filename", "to": f"{DIR}/by-name.txt"}), N("file-in", {"path": "/nonexistent"})], send="named", expect="named"),
        Case(
            "Deleted file cannot be read",
            [
                N("file-out", {"path": f"{DIR}/deleted.txt", "mode": "overwrite"}),
                N("file-out", {"path": f"{DIR}/deleted.txt", "mode": "delete"}),
                N("file-in", {"path": f"{DIR}/deleted.txt"}, id="read", to=[[]]),
                N("catch", {"scope": "selected nodes", "nodes": ["@read"]}, lane=1),
            ],
            send="x",
            pick="error.source.type",
            expect="file-in",
        ),
        Case(
            "Watch sees a new file",
            [
                N("file-out", {"name": "create the folder", "path": f"{DIR}/watched/.keep", "mode": "overwrite"}),
                N("delay", {"name": "until Watch has seen it", "seconds": 2.5}),
                N("file-out", {"path": f"{DIR}/watched/new.txt", "mode": "overwrite"}, to=[[]]),
                N("watch", {"path": f"{DIR}/watched", "pattern": "new.txt"}, lane=1, col=1),
            ],
            send="x",
            pick="file",
            exact=False,
            expect="new.txt",
        ),
        Case("Exec prints", [N("exec", {"command": "echo"}, to=[["check"], [], []])], send="hi", expect="hi\n"),
        Case("Exec exit code", [N("exec", {"command": "sh -c 'exit 3'", "append_payload": False}, to=[[], [], ["check"]])], send=0, expect=3),
        Case("Exec error output", [N("exec", {"command": "echo oops >&2", "shell": True, "append_payload": False}, to=[[], ["check"], []])], send=0, expect="oops\n"),
        Case("Exec quotes the payload", [N("exec", {"command": "echo", "shell": True}, to=[["check"], [], []])], send="a; echo b", expect="a; echo b\n"),
        Case("Exec streams lines", [N("exec", {"command": "printf 'a\\nb\\n'", "append_payload": False, "mode": "stream"}, to=[["check"], [], []])], send=0, count=2, expect=["a", "b"]),
        Case("Exec timeout", [N("exec", {"command": "sleep 5", "append_payload": False, "timeout": 0.3}, to=[[], [], ["check"]])], send=0, pick="signal", expect="SIGTERM"),
    ],
)

# ------------------------------------------------------------------ HTTP & WebSocket


def endpoint(method: str, path: str, *between: N) -> list[N]:
    """An HTTP in → … → HTTP response endpoint, on the second lane of the case."""
    chain = [N("http-in", {"method": method, "url": path}, id="ep", lane=1, col=1), *between, N("http-response", id="resp", lane=1)]
    for i, n in enumerate(chain[1:-1], start=2):
        n.lane, n.col = 1, i
    chain[-1].col = len(chain)
    return chain


def request(url: str, **cfg: object) -> N:
    return N("http-request", {"url": url, **cfg}, id="req", to=[["check"]])


HTTP = Family(
    "network",
    "HTTP & WebSocket",
    "HTTP request calls HTTP in endpoints of this same server; WebSocket clients talk to WebSocket servers of this server.",
    [
        Case("GET an endpoint", [request(f"{BASE}/node-tests/hello", parse="text"), *endpoint("GET", "/node-tests/hello", N("change", {"to": "hi"}))], send=0, wait=1, expect="hi"),
        Case(
            "POST JSON",
            [request(f"{BASE}/node-tests/echo", method="POST"), *endpoint("POST", "/node-tests/echo", fn("def on_message(msg, send):\n    msg['payload'] = {'got': msg['payload']}\n    return msg\n"))],
            send={"a": 1},
            wait=1,
            expect={"got": {"a": 1}},
        ),
        Case("Query string", [request(f"{BASE}/node-tests/query?x=1"), *endpoint("GET", "/node-tests/query")], send=0, wait=1, expect={"x": "1"}),
        Case("Params of the message", [request(f"{BASE}/node-tests/params"), *endpoint("GET", "/node-tests/params")], msgs=[{"payload": 0, "params": {"y": "2"}}], wait=1, expect={"y": "2"}),
        Case("Status code", [request(f"{BASE}/node-tests/missing"), *endpoint("GET", "/node-tests/missing")], send=0, wait=1, pick="statusCode", expect=404),
        Case("Status code of the message", [request(f"{BASE}/node-tests/created"), *endpoint("GET", "/node-tests/created", N("change", {"property": "msg.statusCode", "to": "201"}))], send=0, wait=1, pick="statusCode", expect=201),
        Case(
            "Response headers",
            [request(f"{BASE}/node-tests/headers"), *endpoint("GET", "/node-tests/headers", N("change", {"property": "msg.headers", "to": '{"X-Node-Tests": "yes"}'}))],
            send=0,
            wait=1,
            pick="responseHeaders.x-node-tests",
            expect="yes",
        ),
        Case("Request headers", [request(f"{BASE}/node-tests/req-headers"), *endpoint("GET", "/node-tests/req-headers", fn("def on_message(msg, send):\n    msg['payload'] = msg['req']['headers'].get('x-asked')\n    return msg\n"))], msgs=[{"payload": 0, "headers": {"X-Asked": "please"}}], wait=1, expect="please"),
        caught("http-request", {"url": "http://127.0.0.1:9/", "timeout": 2}, name="Refused connection is an error", send=0),
        Case(
            "WebSocket echo",
            [N("websocket", {"url": f"{WS}/node-tests/ws"}, to=[["check"]]), N("websocket", {"mode": "server", "url": "/node-tests/ws"}, id="srv", to=[["srv"]], lane=1, col=2)],
            send="ping",
            wait=1,
            expect="ping",
        ),
        Case(
            "WebSocket JSON",
            [N("websocket", {"url": f"{WS}/node-tests/ws-json"}, to=[["check"]]), N("websocket", {"mode": "server", "url": "/node-tests/ws-json"}, id="srv", to=[["srv"]], lane=1, col=2)],
            send={"cmd": "ping"},
            wait=1,
            expect={"cmd": "ping"},
        ),
        Case(
            "WebSocket server sees the session",
            [N("websocket", {"url": f"{WS}/node-tests/ws-session"}, to=[[]]), N("websocket", {"mode": "server", "url": "/node-tests/ws-session"}, lane=1, col=2)],
            send="hello",
            wait=1,
            verdict="return isinstance(got[0], dict) and bool(got[0].get('id')), got[0]",
            pick="_session",
        ),
    ],
)
HTTP.cases[4].nodes[-1].cfg = {"status": 404}

# ------------------------------------------------------------------ MQTT


def mqtt(name: str, topic: str, sub: str | None = None, out: str = "auto", **case: object) -> Case:
    return Case(
        name,
        [
            N("mqtt-out", {"topic": topic}, uses={"broker": "mqtt-fx0-b"}, to=[]),
            N("mqtt-in", {"topic": sub or topic, "output": out}, uses={"broker": "mqtt-fx0-b"}, to=[["check"]], lane=1, col=2),
        ],
        wait=1,
        **case,  # type: ignore[arg-type]
    )


MQTT = Family(
    "mqtt",
    "MQTT",
    f"MQTT out publishes, MQTT in receives, through the broker {BROKER}.",
    [
        mqtt("Text", "node-tests/text", send="hello", expect="hello"),
        mqtt("Number", "node-tests/number", send=21.5, expect=21.5),
        mqtt("JSON object", "node-tests/json", send={"t": 21.5}, expect={"t": 21.5}),
        mqtt("Text output", "node-tests/string", out="string", send=42, expect="42"),
        mqtt("Topic wildcard", "node-tests/plus/kitchen/temp", sub="node-tests/plus/+/temp", send=1, pick="topic", expect="node-tests/plus/kitchen/temp"),
        mqtt("Multi-level wildcard", "node-tests/hash/a/b", sub="node-tests/hash/#", send=1, pick="topic", expect="node-tests/hash/a/b"),
    ],
    fixtures=[[N("mqtt-broker", {"name": "test broker", "address": BROKER}, id="b")]],
)

MQTT_REF = Family(
    "servers",
    "Server shortcut",
    "A shortcut to the MQTT broker of the tab MQTT: the nodes here use that broker.",
    [
        Case(
            "MQTT through a shortcut",
            [
                N("mqtt-out", {"topic": "node-tests/shortcut"}, uses={"broker": "@ref"}, to=[]),
                N("mqtt-in", {"topic": "node-tests/shortcut"}, uses={"broker": "@ref"}, lane=1, col=2),
                N("server-ref", {"server": "mqtt-fx0-b"}, id="ref", lane=2, col=1),
            ],
            send="via the shortcut",
            wait=1,
            expect="via the shortcut",
        )
    ],
)
# the MQTT in feeds the check; the shortcut has no wire
MQTT_REF.cases[0].nodes[1].to = [["check"]]
MQTT_REF.cases[0].nodes[2].to = []

# ------------------------------------------------------------------ Ping

PING = Family(
    "ping",
    "Ping",
    "ICMP echo: needs unprivileged ICMP sockets (the pytest skips this tab where they are not allowed).",
    [
        Case("Localhost answers", [N("ping", {"host": "127.0.0.1"})], send="", tag=True, verdict="return got[0][0] == 0 and isinstance(got[0][1], float), got[0]", pick="out"),
        Case("Host from the payload", [N("ping")], send="127.0.0.1", tag=True, pick="out", verdict="return got[0][0] == 0, got[0]"),
        Case("A dead address times out", [N("ping", {"host": "192.0.2.1", "timeout": 0.5})], send="", tag=True, pick="out", expect=[1, "192.0.2.1"]),
        caught("ping", {"host": "nowhere.invalid"}, name="Unknown host is an error", send=""),
    ],
)
PING.cases[-1].nodes[0].to = [[], []]

# ------------------------------------------------------------------ Dashboard widgets


def widget(type_: str, cfg: dict, **kw: object) -> N:
    return N(type_, {"group": WIDGETS_PAGE, **cfg}, **kw)  # type: ignore[arg-type]


WIDGETS = Family(
    "widgets",
    "Dashboard widgets",
    "Widgets of the page Widgets: inputs pass through, statuses and completions are checked (their drawing is not).",
    [
        Case("Button passes its input", [widget("ui-button", {"label": "Test button"})], send=5, expect=5),
        Case("Slider passes its input", [widget("ui-slider", {"label": "Test slider"})], send="42", expect="42"),
        Case("Switch passes its input", [widget("ui-switch", {"label": "Test switch"})], send="on", expect="on"),
        Case("Text shows the message", [widget("ui-text", {"label": "Test text", "format": "{{ payload }} °C"}, id="w", to=[]), N("complete", {"nodes": ["@w"]})], send=21.5, expect=21.5),
        Case("Text renders Markdown", [widget("ui-text", {"label": "Test Markdown", "render": "markdown", "format": "**IP** `{{ payload }}`"}, id="w", to=[]), N("complete", {"nodes": ["@w"]})], send="1.2.3.4", expect="1.2.3.4"),
        Case("Gauge refuses text", [widget("ui-gauge", {"label": "Test gauge"}, id="w", to=[]), N("status", {"scope": "selected nodes", "nodes": ["@w"]})], send="warm", expect="payload is not a number"),
        Case("Gauge takes a number", [widget("ui-gauge", {"label": "Test gauge 2"}, id="w", to=[]), N("complete", {"nodes": ["@w"]})], send=42, expect=42),
        Case("Energy flow takes powers", [widget("ui-energy-flow", {"label": "Test energy"}, id="w", to=[]), N("status", {"scope": "selected nodes", "nodes": ["@w"]})], send={"solar": 1460, "grid": -320, "home": 1130}, expect="solar 1.5 kW · home 1.1 kW · grid -320 W"),
        Case("Energy flow refuses text", [widget("ui-energy-flow", {"label": "Test energy 2"}, id="w", to=[]), N("status", {"scope": "selected nodes", "nodes": ["@w"]})], send="sunny", pick="status.color", expect="yellow"),
        Case("Table takes rows", [widget("ui-table", {"label": "Test table", "key": "name"}, id="w", to=[[]]), N("status", {"scope": "selected nodes", "nodes": ["@w"]})], send=[{"name": "nginx", "state": "running"}, {"name": "db", "state": "exited"}], expect="2 rows"),
        Case("Table refuses text", [widget("ui-table", {"label": "Test table 2"}, id="w", to=[[]]), N("status", {"scope": "selected nodes", "nodes": ["@w"]})], send="nginx", pick="status.color", expect="yellow"),
        Case("Map takes a position", [widget("ui-map", {"label": "Test map"}, id="w", to=[]), N("status", {"scope": "selected nodes", "nodes": ["@w"]})], send={"lat": 48.8584, "lon": 2.2945}, expect="position 48.85840, 2.29450"),
        Case("Map refuses text", [widget("ui-map", {"label": "Test map 2"}, id="w", to=[]), N("status", {"scope": "selected nodes", "nodes": ["@w"]})], send="Paris", pick="status.color", expect="yellow"),
        Case("Chart ignores text", [widget("ui-chart", {"label": "Test chart"}, id="w", to=[]), N("status", {"scope": "selected nodes", "nodes": ["@w"]})], send="warm", pick="status.color", expect="yellow"),
        Case("Notification", [N("ui-notification", {"level": "success", "duration": 1}, id="w", to=[]), N("complete", {"nodes": ["@w"]})], send="Node tests: a notification", expect="Node tests: a notification"),
    ],
)

# ------------------------------------------------------------------ Ready-made widgets


def watched(node: N, watcher: str, *after: N) -> list[N]:
    """`node` (id w, no wires) and a Catch, Status or Complete node watching it, then `after`."""
    node.id, node.to = "w", [[]] * max(1, len(node.to or [])) if node.to else []
    return [node, N(watcher, {"scope": "selected nodes", "nodes": ["@w"]} if watcher != "complete" else {"nodes": ["@w"]}), *after]


def failing(type_: str, outputs: int, **case: object) -> Case:
    """A widget node refusing its input: a Catch node watching it reports the error."""
    return Case(nodes=watched(widget(type_, {}, to=[[]] * outputs), "catch"), pick="error.source.type", expect=type_, **case)  # type: ignore[arg-type]


# a status of the watched node that counts something (the empty ones at start are skipped)
COUNTED = switch("regex", r"^[1-9]")

READY = Family(
    "ready-widgets",
    "Clock, Timer, Calendar, Alerts",
    "Ready-made widgets and the Custom widget (page Widgets): what they keep and send is checked, not their drawing.",
    [
        Case("Clock takes a display", watched(widget("ui-clock", {"label": "Test clock"}), "complete"), send="digital", expect="digital"),
        failing("ui-clock", 0, name="Clock refuses other displays", send="sundial"),
        Case(
            "Timer rings once, on done",
            [widget("ui-timer", {"label": "Test timer"}, to=[[], ["check"]])],
            msgs=[{"topic": "start", "payload": 0.2}],
            count=1,
            exact=True,
            expect=0.2,
        ),
        Case(
            "Timer pauses and resumes",
            [widget("ui-timer", {"label": "Test timer 2"}, to=[["check"], []])],
            msgs=[{"topic": "start", "payload": 0.3}, {"topic": "pause"}, {"topic": "resume"}],
            gap=0.1,
            pick="payload.status",
            count=4,
            exact=True,
            expect=["running", "paused", "running", "done"],
        ),
        Case(
            "Timer stops",
            [widget("ui-timer", {}, to=[["check"], ["check"]])],
            msgs=[{"payload": 30}, {"topic": "stop"}],
            pick="payload.status",
            count=2,
            exact=True,
            expect=["running", "idle"],
        ),
        failing("ui-timer", 2, name="Timer refuses a bad duration", msgs=[{"topic": "start", "payload": "soon"}]),
        Case(
            "Calendar counts the events",
            watched(widget("ui-calendar", {"label": "Test calendar", "holidays": "fr"}), "status", *COUNTED),
            send={"2026-12-24": "Christmas Eve", "2026-12-31": ["Party", "Fireworks"]},
            expect="3 events",
        ),
        Case(
            "Calendar sets one day",
            watched(widget("ui-calendar", {}), "status", *COUNTED),
            msgs=[{"topic": "2026-07-14", "payload": "Fireworks"}, {"topic": "2026-07-15", "payload": ["Rest", "Tidy up"]}],
            count=2,
            expect=["1 event", "3 events"],
        ),
        failing("ui-calendar", 1, name="Calendar refuses a bad date", send={"24/12/2026": "x"}),
        Case(
            "Alerts count what to acknowledge",
            watched(widget("ui-alerts", {"label": "Test alerts"}), "status", *COUNTED),
            msgs=[{"payload": "Door open", "topic": "hall"}, {"payload": {"level": "warning", "text": "Hot"}}],
            count=2,
            expect=["1 to acknowledge", "2 to acknowledge"],
        ),
        Case(
            "Alerts take a Catch message",
            [
                N("function", {"code": RAISE_ODD}, id="bad", to=[[]]),
                N("catch", {"scope": "selected nodes", "nodes": ["@bad"]}, to=[["w"]]),
                *watched(widget("ui-alerts", {}), "complete"),
            ],
            send=3,
            pick="error.message",
            expect="ValueError: odd: 3",
        ),
        failing("ui-alerts", 1, name="Alerts refuse an unknown level", msgs=[{"payload": "x", "level": "panic"}]),
        Case(
            "Custom widget keeps one value per topic",
            watched(widget("ui-html", {"label": "Test custom widget", "widget": "wirefly/clock"}), "status", *COUNTED),
            msgs=[{"topic": "a", "payload": 1}, {"topic": "b", "payload": 2}, {"topic": "a", "payload": 3}],
            count=2,
            expect=["1 topic", "2 topics"],
        ),
    ],
)

# ------------------------------------------------------------------ Charts


def chart(kind: str, **cfg: object) -> N:
    return widget("ui-chart", {"kind": kind, "label": f"Test {kind}", **cfg})


CHARTS = Family(
    "charts",
    "Charts",
    "The Chart node, every family of kinds (page Widgets): what it takes, refuses and reports; the drawing is the frontend's.",
    [
        Case("Line takes a number", watched(chart("line"), "complete"), send=21.5, expect=21.5),
        Case("Series by topic", watched(chart("stacked-area"), "complete"), msgs=[{"topic": "salon", "payload": 1}, {"topic": "cuisine", "payload": 2}], pick="topic", count=2, expect=["salon", "cuisine"]),
        Case("An object is one point per series", watched(chart("line"), "complete"), send={"temp": 21, "hum": 40}, pick="payload.hum", expect=40),
        Case("Text is not a number", watched(chart("area"), "status"), send="warm", expect="payload is not a number"),
        Case("Aggregates per period", watched(chart("line", aggregate="avg", period=60), "complete"), msgs=[{"payload": 2}, {"payload": 4}], count=2, expect=[2, 4]),
        Case("Bars take labels", watched(chart("bars"), "complete"), send={"Salon": 21, "Cuisine": 19}, pick="payload.Cuisine", expect=19),
        Case("Pie takes one label per message", watched(chart("pie"), "complete"), msgs=[{"topic": "Heating", "payload": 12}, {"topic": "Water", "payload": 4}], pick="topic", count=2, expect=["Heating", "Water"]),
        Case("Several series by label", watched(chart("stacked-bars"), "complete"), send={"2025": {"Jan": 3}, "2026": {"Jan": 5}}, pick="payload.2026.Jan", expect=5),
        Case("Radar refuses a lone number", watched(chart("radar"), "catch"), send=3, pick="error.message", expect="ValueError: payload: a number needs msg.topic, its label; or send {\"label\": number, ...}"),
        Case("Reset is accepted", watched(chart("donut"), "complete"), msgs=[{"reset": True}], pick="reset", expect=True),
        Case("Scatter takes a point", watched(chart("scatter"), "complete"), send={"x": 1, "y": 2}, pick="payload.y", expect=2),
        Case("Bubbles take a list", watched(chart("bubble"), "complete"), send=[[1, 2, 3], [4, 5, 6]], expect=[[1, 2, 3], [4, 5, 6]]),
        Case("Heatmap takes a cell", watched(chart("heatmap"), "complete"), send={"x": "8h", "y": "Mon", "value": 3}, pick="payload.value", expect=3),
        Case("Calendar takes a day by topic", watched(chart("calendar"), "complete"), msgs=[{"topic": "2026-11-26", "payload": 12.4}], pick="topic", expect="2026-11-26"),
        Case("Calendar refuses a bad date", watched(chart("calendar"), "catch"), send={"26/11/2026": 1}, pick="error.source.type", expect="ui-chart"),
        Case("Box plot takes numbers", watched(chart("boxplot"), "complete"), msgs=[{"payload": v} for v in (1, 5, 3)], count=3, expect=[1, 5, 3]),
        Case("Candlesticks take numbers", watched(chart("candlestick", period=60), "complete"), send=21.5, expect=21.5),
        Case("Sankey takes links", watched(chart("sankey"), "complete"), send=[{"from": "Solar", "to": "House", "value": 3}], expect=[{"from": "Solar", "to": "House", "value": 3}]),
        Case("Sankey refuses a loop", watched(chart("sankey"), "catch"), send={"from": "A", "to": "A", "value": 1}, pick="error.source.type", expect="ui-chart"),
        Case("Funnel takes labels", watched(chart("funnel"), "complete"), send={"Visits": 100, "Carts": 30}, pick="payload.Carts", expect=30),
        Case("Treemap takes labels", watched(chart("treemap"), "complete"), send={"Heating": 12}, pick="payload.Heating", expect=12),
        Case("Kept after restart: the setting is accepted", watched(chart("line", persist=True), "complete"), send=1, expect=1),
        Case("Histogram counts numbers", watched(chart("histogram", bins=5), "complete"), msgs=[{"payload": v} for v in (1, 2, 2)], count=3, expect=[1, 2, 2]),
    ],
)

FAMILIES = [INJECT, FUNCTION, CHANGE, SWITCH, FILTER, TEMPLATE, TIMING, SEQUENCE, PARSERS, LINKS, LINKS_CALLED, EVENTS, CATCH_ALL, ENV, FILES, HTTP, MQTT, MQTT_REF, PING, WIDGETS, READY, CHARTS]
