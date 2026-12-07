"""Every built-in node carries a markdown help (its docstring) in a common format.

    One-sentence summary, ending with a period (the palette description).

    Optional paragraph(s) explaining what the node is for.

    ### Inputs
    - `payload` — what the node expects …          (only if the node has inputs)

    ### Outputs
    1. **Label** — what is sent on output 1 …       (only if the node has outputs)

    ### Configuration
    - **Field title** — what it does …              (every field except Name)

    ### Details                                     (optional: behaviour, edge cases, examples)
"""

import re

import pytest

from wirefly.desktop.nodes import NODES as DESKTOP_NODES
from wirefly.registry import default_registry

REG = default_registry()
REG.register_all(DESKTOP_NODES)  # registered by the desktop app only, documented the same way
BUILTINS = sorted(
    (cls for t in [d["type"] for d in REG.describe()] if REG.source(t) == "builtin" for cls in [REG.get(t)]),
    key=lambda c: c.type,
)
IDS = [c.type for c in BUILTINS]


def section(md: str, title: str) -> str | None:
    m = re.search(rf"^### {title}\s*$(.*?)(?=^### |\Z)", md, re.M | re.S)
    return m.group(1) if m else None


@pytest.mark.parametrize("cls", BUILTINS, ids=IDS)
def test_help_starts_with_a_one_sentence_summary(cls) -> None:
    md = cls.help_text()
    first = md.split("\n")[0]
    assert first, f"{cls.type}: no help (write a markdown docstring)"
    assert first.endswith("."), f"{cls.type}: summary must be one sentence ending with '.'"
    assert len(first) <= 90, f"{cls.type}: summary too long for the palette ({len(first)} chars)"
    assert not first.startswith("#"), f"{cls.type}: the first line is a sentence, not a heading"


@pytest.mark.parametrize("cls", BUILTINS, ids=IDS)
def test_help_documents_inputs_and_outputs(cls) -> None:
    md, d = cls.help_text(), cls.describe()
    if d["inputs"]:
        assert section(md, "Inputs"), f"{cls.type}: missing '### Inputs'"
    else:
        assert section(md, "Inputs") is None, f"{cls.type}: has no input, remove '### Inputs'"
    if d["outputs"]:
        outs = section(md, "Outputs")
        assert outs, f"{cls.type}: missing '### Outputs'"
        if d["outputs"] > 1:
            for i in range(1, d["outputs"] + 1):
                assert re.search(rf"^{i}\. ", outs, re.M), f"{cls.type}: output {i} not described ('{i}. …')"
    else:
        assert section(md, "Outputs") is None, f"{cls.type}: has no output, remove '### Outputs'"


@pytest.mark.parametrize("cls", BUILTINS, ids=IDS)
def test_help_documents_every_config_field(cls) -> None:
    md = cls.help_text()
    props = cls.Config.model_json_schema().get("properties", {})
    fields = {k: p.get("title", k) for k, p in props.items() if k != "name"}
    if not fields:
        return
    conf = section(md, "Configuration")
    assert conf, f"{cls.type}: missing '### Configuration'"
    for key, title in fields.items():
        assert f"**{title}**" in conf, f"{cls.type}: config field {key!r} not documented as **{title}**"


@pytest.mark.parametrize("cls", BUILTINS, ids=IDS)
def test_help_is_well_formed_markdown(cls) -> None:
    md = cls.help_text()
    assert md.count("```") % 2 == 0, f"{cls.type}: unbalanced code fence"
    assert "\t" not in md, f"{cls.type}: tabs in help"
    for title in re.findall(r"^#+ (.+)$", md, re.M):
        assert title in ("Inputs", "Outputs", "Configuration", "Details", "Example", "Examples"), (
            f"{cls.type}: unexpected heading {title!r}"
        )
    assert len(md.split("\n")) >= 5, f"{cls.type}: help too short to be useful"
