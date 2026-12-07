"""The Python shown on the site (site/src/snippets/*.py) is real code that runs."""

import importlib.util
from pathlib import Path

from wirefly.node import Node
from wirefly.testing import NodeHarness

SNIPPETS = Path(__file__).resolve().parents[2] / "site" / "src" / "snippets"


def _node_class(filename: str) -> type[Node]:
    spec = importlib.util.spec_from_file_location(filename.removesuffix(".py"), SNIPPETS / filename)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    classes = [v for v in vars(module).values() if isinstance(v, type) and issubclass(v, Node) and v is not Node]
    assert len(classes) == 1, classes
    return classes[0]


async def test_landing_snippet_runs():
    cls = _node_class("thermostat.py")
    assert len((SNIPPETS / "thermostat.py").read_text().splitlines()) <= 22
    h = NodeHarness(cls)  # default config: target 20 °C, margin 0.5
    await h.start()
    await h.input({"payload": 18.2, "topic": "living"})
    await h.input({"payload": 20.1, "topic": "living"})  # inside the margin: nothing
    await h.input({"payload": "21", "topic": "living"})
    assert h.sent == [(0, {"payload": "ON", "topic": "living"}), (0, {"payload": "OFF", "topic": "living"})]
    assert h.status == {"color": "grey", "text": "21.0 °C → OFF"}
    await h.stop()


def test_landing_snippet_form_is_generated():
    schema = _node_class("thermostat.py").Config.model_json_schema()["properties"]
    assert schema["target"]["title"] == "Target (°C)" and schema["target"]["default"] == 20.0
    assert schema["margin"]["minimum"] == 0


async def test_multiply_snippet_runs():
    h = NodeHarness(_node_class("multiply.py"), {"factor": 3})
    await h.start()
    await h.input({"payload": 2, "topic": "t"})
    assert h.sent == [(0, {"payload": 6, "topic": "t"})]
    await h.stop()


async def test_ticker_snippet_counts_and_stops():
    h = NodeHarness(_node_class("ticker.py"), {"every": 0.05})
    await h.start()
    await h.wait(0.18)
    await h.stop()
    payloads = [m["payload"] for port, m in h.sent if port == 0]
    assert payloads[:3] == [1, 2, 3]
    assert h.status == {"color": "green", "text": f"{payloads[-1]} ticks"}
    sent = len(h.sent)
    await h.wait(0.12)  # stopped: no more ticks
    assert len(h.sent) == sent
