"""Storage nodes: read and write files."""

import asyncio
import copy
from pathlib import Path
from typing import Any, Literal

from pydantic import Field

from wirefly.jsonutil import dumps
from wirefly.node import Msg, Node, SendFn


def _encode(payload: Any, newline: bool) -> bytes:
    if isinstance(payload, bytes):
        return payload
    # JSON for structures and JSON literals (None → null, True → true); plain text otherwise
    text = payload if isinstance(payload, str) else dumps(payload)
    # a lone surrogate cannot be written as UTF-8: it becomes "?" instead of failing the write
    return (text + "\n" if newline else text).encode("utf-8", errors="replace")


def _write(path: Path, data: bytes, append: bool) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("ab" if append else "wb") as f:
        f.write(data)


class FileIn(Node):
    """Reads a file.

    Reads a file from the disk of the Wirefly server and sends its content. The file can also be
    chosen per message with `msg.filename`.

    ### Inputs
    - `filename` — optional path of the file to read. When it is set, it replaces **Path** for this message.
    - Any other property of the message is kept.

    ### Outputs
    - **Output** — the message with `payload` set to the file content: one text or bytes value, or one
      message per line in **Output** `lines` mode.

    ### Configuration
    - **Path** — the file to read. Default `/data/input.txt`. A relative path is relative to the
      working directory of the server.
    - **Output** — `text` (default) sends the whole file as text (UTF-8); `lines` sends one message per
      line; `bytes` sends the raw content.

    ### Details
    - `lines` mode: each line is a separate message with `parts` set to `{"index": i, "count": n}`
      (position from 0, and total number of lines). Lines end with LF or CRLF; a final line break
      does not create an empty line, and an empty file sends nothing.
    - The file is read in full at each message, and kept in memory while it is processed.
    - A missing file, or a file that is not UTF-8 in `text` or `lines` mode, is an error: the message is
      dropped and a Catch node gets the error.
    - Example: a file containing `a`, `b` and `c` in `lines` mode sends three messages, the first one with
      `payload` `a` and `parts` `{"index": 0, "count": 3}`.
    """

    type = "file-in"
    label = "File in"
    category = "storage"
    icon = "file-input"
    description = "Reads a file."
    inputs = 1
    outputs = 1

    class Config(Node.Config):
        path: str = Field(default="/data/input.txt", title="Path")
        mode: Literal["text", "lines", "bytes"] = Field(default="text", title="Output")

    async def on_message(self, msg: Msg, send: SendFn) -> None:
        name = msg.get("filename")
        path = Path(name) if isinstance(name, str) and name else Path(self.config.path)
        if self.config.mode == "bytes":
            msg["payload"] = await asyncio.to_thread(path.read_bytes)
            await send(msg)
        elif self.config.mode == "text":
            msg["payload"] = await asyncio.to_thread(path.read_text, encoding="utf-8")
            await send(msg)
        else:
            text = await asyncio.to_thread(path.read_text, encoding="utf-8")
            # only real line breaks (\n, \r\n) — not the exotic separators splitlines() knows
            lines = text.split("\n")
            if lines and lines[-1] == "":
                lines.pop()
            lines = [line.removesuffix("\r") for line in lines]
            for i, line in enumerate(lines):
                # each line gets its own message: downstream nodes must not share nested objects
                base = msg if i == 0 else copy.deepcopy(msg)
                await send({**base, "payload": line, "parts": {"index": i, "count": len(lines)}})


class FileOut(Node):
    """Writes, appends to or deletes a file.

    Saves `msg.payload` to a file on the Wirefly server, for example to log readings line by line.
    The message is passed on once the write is done.

    ### Inputs
    - `payload` — the content to write: text as is, bytes as is, other values as JSON (`null` for None,
      `true` for True, objects as JSON text).

    ### Outputs
    - **Output** — the same message, sent after the file has been written or deleted.

    ### Configuration
    - **Path** — the file to write. Default `/data/log.csv`. Missing folders are created.
    - **Action** — `append` (default) adds to the end of the file and creates it if needed; `overwrite`
      replaces its content; `delete` removes the file (the payload is not used).
    - **Add newline** — add a line break after each written value. On by default. Bytes are written
      as they are, without a line break.

    ### Details
    - Files are written as UTF-8, and the write runs in a worker thread so that other nodes are not blocked.
    - Deleting a file that does not exist is not an error. A path that is a folder is an error.
    - Example: **Action** `append` with the payload `21.5,kitchen` adds the line `21.5,kitchen` to the file.
    """

    type = "file-out"
    label = "File out"
    category = "storage"
    icon = "file-output"
    description = "Writes or appends to a file."
    inputs = 1
    outputs = 1

    class Config(Node.Config):
        path: str = Field(default="/data/log.csv", title="Path")
        mode: Literal["append", "overwrite", "delete"] = Field(default="append", title="Action")
        newline: bool = Field(default=True, title="Add newline")

    async def on_message(self, msg: Msg, send: SendFn) -> None:
        path = Path(self.config.path)
        if self.config.mode == "delete":
            await asyncio.to_thread(path.unlink, missing_ok=True)
        else:
            data = _encode(msg.get("payload"), self.config.newline)
            await asyncio.to_thread(_write, path, data, self.config.mode == "append")
        await send(msg)


NODES = [FileIn, FileOut]
