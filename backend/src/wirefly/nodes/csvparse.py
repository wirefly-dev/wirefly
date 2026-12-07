"""CSV parser node: CSV text to rows, and rows back to CSV text."""

from __future__ import annotations

import copy
import csv
import io
import re
from typing import Any, Literal

from pydantic import Field

from ..node import Msg, Node, SendFn, new_msgid
from ._seq import new_parts, unescape
from .parser import as_text

Output = Literal["one message per row", "a single array"]
HeaderOut = Literal["never", "always", "first message only"]

_NUMBER = re.compile(r"-?[0-9]+(\.[0-9]+)?([eE][-+]?[0-9]+)?")


def _number(text: str) -> Any:
    """`text` as a number when it looks like one (`007` gives 7, `1.5` gives 1.5), else as it is."""
    if not _NUMBER.fullmatch(text):
        return text
    try:
        return float(text) if any(c in text for c in ".eE") else int(text)
    except ValueError:  # an integer with too many digits for Python: keep the text
        return text


class Csv(Node):
    r"""Converts CSV text to rows (objects or arrays), and rows back to CSV text.

    Reads CSV exported by a spreadsheet, a sensor or a file into objects the next nodes can read, and
    writes rows back as CSV text to save or send.

    ### Inputs
    - `payload` — CSV text (or bytes) to read; or a list of rows (objects or arrays), or one object, to
      write as CSV text.

    ### Outputs
    - **Output** — the rows: one message per row, or one message with the list of rows (see
      **Output**). Written as text: one message with the CSV text in `msg.payload`.

    ### Configuration
    - **Columns** — comma-separated column names, such as `temp,hum`. Empty: the names come from the first
      row (see **First row has the column names**), or are `col1`, `col2`…
    - **Separator** — the character between two fields: `,` (default), `;`, or `\t` for tabs. Must be
      exactly one character.
    - **First row has the column names** — on by default: the first row gives the names. Ignored when
      **Columns** is set: the first row is then data.
    - **Skip first lines** — number of lines to ignore at the start of the text, such as a title. Default 0.
    - **Parse numbers** — on by default: a field such as `21.5` or `-3` becomes a number, and `007` becomes
      `7`. Off: every value stays text.
    - **Keep empty values** — off by default: an empty field is left out of its row. On: it is kept as `""`.
    - **Output** — `one message per row` (default): each row is sent as its own message, with `msg.parts`.
      `a single array`: one message whose payload is the list of rows.
    - **Header in text output** — for rows written as text: `never` (default), `always` (a header line
      before every message), or `first message only` (once, until a message has `reset`).

    ### Details
    - Names: with **Columns** or a header row, a row with more fields than names names the extra fields
      `col<N>`, N being their 1-based position. Without any names, the fields are `col1`, `col2`…
    - `msg.columns` holds the comma-joined column names: the configured or header names, or `col1,col2…`.
    - `msg.parts` is Node-RED's format: the rows of one text share an `id`, with `index` from 0 and `count`.
      Join rebuilds the rows from them.
    - Quoting follows the CSV rules: a field holding the separator, a quote or a line break is wrapped in
      `"`, and `""` stands for one quote. Blank lines are skipped; Windows line endings are read as line
      ends.
    - Writing text: the columns are **Columns**, else the keys of the first object, in order. A row lacking
      a column writes an empty field. A `reset` message starts the header again in `first message only` mode.
    - Invalid CSV, a separator that is not one character, or a payload that is neither text nor a list or
      object, is an error: the message is dropped and a Catch node gets the error.
    - Example: the text `temp,hum\n21.5,40\n` gives one message with `{"temp": 21.5, "hum": 40}` in
      one-message-per-row mode, and one message with `[{"temp": 21.5, "hum": 40}]` in single-array mode.
    """

    type = "csv"
    label = "CSV"
    icon = "table"
    category = "parser"
    description = "Converts between CSV text and rows (objects or arrays)."
    inputs = 1
    outputs = 1

    class Config(Node.Config):
        columns: str = Field(default="", title="Columns")
        separator: str = Field(default=",", title="Separator")
        header_in: bool = Field(default=True, title="First row has the column names")
        skip: int = Field(default=0, ge=0, title="Skip first lines")
        parse_numbers: bool = Field(default=True, title="Parse numbers")
        keep_empty: bool = Field(default=False, title="Keep empty values")
        output: Output = Field(default="one message per row", title="Output")
        header_out: HeaderOut = Field(default="never", title="Header in text output")

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._header_written = False  # "first message only": header already written since the last reset

    async def on_message(self, msg: Msg, send: SendFn) -> None:
        if msg.get("reset"):
            self._header_written = False
        sep = unescape(self.config.separator)
        if len(sep) != 1:
            raise ValueError(f"the separator must be exactly one character, got {self.config.separator!r}")
        text = as_text(msg.get("payload"))
        if text is not None:
            await self._read(msg, text, sep, send)
        elif isinstance(msg.get("payload"), (list, dict)):
            msg["payload"] = self._write(msg, sep)
            await send(msg)
        else:
            raise ValueError("CSV needs text, or a list of rows or an object to write as text")

    # ------------------------------------------------------------ text to rows

    async def _read(self, msg: Msg, text: str, sep: str, send: SendFn) -> None:
        cfg = self.config
        names = [c.strip() for c in cfg.columns.split(",")] if cfg.columns.strip() else []
        stream = io.StringIO(text)
        for _ in range(cfg.skip):
            if not stream.readline():
                break
        try:
            rows = [row for row in csv.reader(stream, delimiter=sep, quotechar='"') if row]
        except csv.Error as exc:
            raise ValueError(f"invalid CSV: {exc}") from exc
        if not names and cfg.header_in and rows:
            names = rows.pop(0)

        records: list[dict[str, Any]] = []
        for fields in rows:
            record: dict[str, Any] = {}
            for i, value in enumerate(fields):
                if value == "" and not cfg.keep_empty:
                    continue
                key = names[i] if i < len(names) else f"col{i + 1}"
                record[key] = _number(value) if cfg.parse_numbers else value
            records.append(record)

        if names:
            columns = ",".join(names)
        else:
            width = max((len(fields) for fields in rows), default=0)
            columns = ",".join(f"col{i}" for i in range(1, width + 1))

        if cfg.output == "a single array":
            msg["payload"] = records
            msg["columns"] = columns
            await send(msg)
            return
        seq_id = new_msgid()
        rest = {k: v for k, v in msg.items() if k != "payload"}
        for i, record in enumerate(records):
            out = copy.deepcopy(rest)
            out["payload"] = record
            out["columns"] = columns
            out["parts"] = new_parts(seq_id, i, len(records), "array")
            await send(out)

    # ------------------------------------------------------------ rows to text

    def _write(self, msg: Msg, sep: str) -> str:
        cfg = self.config
        payload = msg["payload"]
        rows = [payload] if isinstance(payload, dict) else payload
        for row in rows:
            if not isinstance(row, (dict, list)):
                raise ValueError(f"CSV rows must be objects or arrays, got {type(row).__name__}")
        if cfg.columns.strip():
            columns = [c.strip() for c in cfg.columns.split(",")]
        else:
            first = next((row for row in rows if isinstance(row, dict)), None)
            columns = list(first) if first is not None else []

        out = io.StringIO()
        try:
            writer = csv.writer(out, delimiter=sep, quotechar='"', lineterminator="\n")
            wants_header = cfg.header_out == "always" or (
                cfg.header_out == "first message only" and not self._header_written
            )
            if columns and wants_header:
                writer.writerow(columns)
                self._header_written = True
            for row in rows:
                if isinstance(row, dict):
                    writer.writerow([row.get(c, "") for c in columns])
                else:
                    writer.writerow(row)
        except csv.Error as exc:
            raise ValueError(f"cannot write this value as CSV: {exc}") from exc
        return out.getvalue()


NODES = [Csv]
