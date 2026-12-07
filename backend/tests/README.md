# Node testing standard

**Every node is tested extensively.** A node is not done until its test file
covers each item of this checklist (or says in a comment why an item does not apply).

One test file per node module: `tests/nodes/test_<module>.py`. Use
`wirefly.testing.NodeHarness` for unit tests and a real `Runtime` for the
integration test.

## Checklist (per node)

1. **Metadata & schema**: `describe()` returns the expected type, category, inputs/outputs;
   the JSON schema has every field with a title and a default; `Config()` with defaults is valid.
2. **Config validation**: invalid values are rejected (out-of-bounds numbers, unknown enum values,
   wrong types). Edge values at the bounds are accepted. `check=`/`regex=` rules: one valid value, one
   invalid value and `""` per rule.
3. **Happy path, every mode**: one test per enum value / mode / option that changes behaviour.
4. **Input edge cases**: missing `payload`, `None`, empty string, wrong type (str vs number, bytes,
   nested dict/list), unicode.
5. **Message preservation**: `_msgid`, `topic` and unknown extra keys survive; the right output index
   is used; nothing is sent when nothing should be.
6. **Errors**: invalid input raises a clear exception (the runtime turns it into a catchable error);
   the message text is useful.
7. **Status**: the status shown under the node is set and cleared at the right moments.
8. **Lifecycle**: `stop()` cancels timers/tasks and releases resources; start → stop → start works;
   no message is emitted after stop.
9. **Timing** (timer nodes): ordering, concurrency, restart/cancel semantics — use short durations
   (≤ 0.1 s), never sleep longer than needed.
10. **Integration**: at least one test deploying the node in a real `Runtime` wired to a `debug` node
    (see `tests/test_runtime.py` for the pattern).
11. **Help**: the class docstring is the node's markdown help (summary sentence, `### Inputs`,
    `### Outputs`, `### Configuration` with every field as **Title**, optional `### Details`);
    `tests/test_help.py` enforces the format for every built-in node.

External services are never hit for real: fake the MQTT client, use `httpx.MockTransport`,
use `tmp_path` for files.

## Fuzzing (property-based, Hypothesis)

Example-based tests only cover the cases someone thought of. `tests/fuzz/` generates random,
nasty inputs and checks invariants that hold for **every** node and endpoint:

- `test_fuzz_nodes.py` — every built-in node, with configs derived from its schema and random
  message sequences: it may refuse input with a *deliberate* error (`ValueError`, `OSError`…),
  never with a bug-type error (`TypeError`, `AttributeError`, `KeyError`…); everything sent is a
  dict on an existing output and strict JSON once sanitized; nothing is sent after `stop()`.
- `test_fuzz_api.py` — random bodies (NaN/Infinity included), ids and paths: the server never
  answers 500 and never writes outside the project folder.
- `test_fuzz_nodered.py` — random Node-RED exports (every handled type, absurd settings, broken
  references, duplicate ids): the import either refuses with a clear `ValueError` or returns
  flows the API accepts as is, never reusing the editor's ids.
- `test_fuzz_subflows.py` — random nested subflow graphs (self-containing ones, port loops…):
  expansion always yields unique ids, wires to existing nodes only, no port or instance left.

A new node is covered automatically. Everyday runs use 20 examples per node; for a deep campaign:

```bash
FUZZ_EXAMPLES=500 uv run pytest tests/fuzz
```

Hypothesis remembers failing inputs (`.hypothesis/`) and replays them first.
