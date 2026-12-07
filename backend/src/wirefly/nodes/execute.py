"""Exec: run a command on the machine Wirefly runs on."""

from __future__ import annotations

import asyncio
import contextlib
import copy
import os
import shlex
import signal
import sys
from typing import Any, Literal

from pydantic import Field, field_validator

from ..jsonutil import dumps
from ..node import NODE_FAILURES, Msg, Node, SendFn

MAX_OUTPUT = 16 * 1024 * 1024  # bytes kept per stream in `wait` mode
PIPE_GRACE = 0.5  # seconds given to the output pipes after the command exits


def payload_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, bytes | bytearray):
        return bytes(value).decode("utf-8", errors="replace")
    return dumps(value)


class Exec(Node):
    """Runs a command and sends what it prints and its exit code.

    ### Inputs
    - **Input** — runs the command once per message (several can run at once). With **Append payload**
      on, `payload` is added as the last argument. A message with `kill` set to `true` stops the
      commands still running instead.

    ### Outputs
    1. **stdout** — what the command printed: the whole text when it ends (`wait`), or one message per
       line (`stream`). The incoming message with `payload` replaced.
    2. **stderr** — the same for its error output (nothing when it printed no error).
    3. **Exit code** — when the command ends: `payload` is its exit code (`0` usually means success);
       `signal` names the signal that stopped it (e.g. `SIGTERM` after a timeout), else `null`.

    ### Configuration
    - **Command** — the program and its arguments, e.g. `ls -l /tmp` or `python3 script.py`. Quotes
      group words as in a shell. Default `echo`.
    - **Append payload** — add `payload` as the last argument (text as is, anything else as JSON).
      On by default.
    - **Use shell** — run the command through the shell (`sh -c`), for pipes, `&&`, `$VAR`, `~`…
      The payload is then quoted, so it is passed as one argument and never run as shell code. Off by default.
    - **Output** — `wait` (default): send the output when the command ends; `stream`: send each line as
      soon as it is printed.
    - **Timeout** — seconds after which the command is stopped (SIGTERM, then SIGKILL); `0` (default):
      no limit.

    ### Details
    - The command runs in the project folder, with Wirefly's environment plus the parameters of the
      enclosing subflow.
    - Output is decoded as UTF-8; in `wait` mode, up to 16 MB per output are kept.
    - After a timeout, what the command had printed so far is still sent.
    - The exit code is sent when the command itself ends, even if a program it left running in the
      background keeps printing: that later output is not waited for.
    - Stopping the flow (redeploy) stops the commands still running.
    - A command that cannot start (program not found…) is an error that a Catch node can handle.
    - Status: blue with the number of commands running, then green `exit 0` or red with the code.
    """

    type = "exec"
    label = "Exec"
    category = "function"
    icon = "terminal"
    inputs = 1
    outputs = 3
    output_labels = ["stdout", "stderr", "exit code"]

    class Config(Node.Config):
        command: str = Field(default="echo", title="Command", max_length=10000, json_schema_extra={"format": "shell"})
        append_payload: bool = Field(default=True, title="Append payload")
        shell: bool = Field(default=False, title="Use shell")
        mode: Literal["wait", "stream"] = Field(default="wait", title="Output")
        timeout: float = Field(default=0, ge=0, le=86400, title="Timeout")

        @field_validator("command")
        @classmethod
        def _check_command(cls, value: str) -> str:
            if not value.strip():
                raise ValueError("a command is required")
            try:
                shlex.split(value)
            except ValueError as e:
                raise ValueError(f"cannot read the command: {e}") from e
            return value

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.running: set[asyncio.subprocess.Process] = set()

    async def on_message(self, msg: Msg, send: SendFn) -> None:
        if msg.get("kill") is True:
            await self._kill_all()
            return
        self.create_task(self._run_guarded(msg, send))

    async def _run_guarded(self, msg: Msg, send: SendFn) -> None:
        try:
            await self._execute(msg, send)
        except NODE_FAILURES as exc:
            self._rt.report_error(self, exc, msg)

    async def _spawn(self, msg: Msg) -> asyncio.subprocess.Process:
        cfg = self.config
        extra = [payload_text(msg.get("payload"))] if cfg.append_payload and msg.get("payload") is not None else []
        common: dict[str, Any] = {
            "stdin": asyncio.subprocess.DEVNULL,
            "stdout": asyncio.subprocess.PIPE,
            "stderr": asyncio.subprocess.PIPE,
            "env": {**os.environ, **self.env},
        }
        if sys.platform != "win32":
            common["start_new_session"] = True  # its own process group: a timeout stops its children too
        if cfg.shell:
            line = " ".join([cfg.command, *(shlex.quote(e) for e in extra)])
            return await asyncio.create_subprocess_shell(line, **common)
        argv = shlex.split(cfg.command) + extra
        try:
            return await asyncio.create_subprocess_exec(*argv, **common)
        except FileNotFoundError as e:
            raise FileNotFoundError(f"program not found: {argv[0]}") from e
        except PermissionError as e:
            raise PermissionError(f"not allowed to run {argv[0]}") from e

    async def _execute(self, msg: Msg, send: SendFn) -> None:
        proc = await self._spawn(msg)
        assert proc.stdout and proc.stderr
        self.running.add(proc)
        self._show_running()
        timed_out = False
        streaming = self.config.mode == "stream"
        out, err = bytearray(), bytearray()
        if streaming:
            readers = [self._pump(proc.stdout, msg, send, 0), self._pump(proc.stderr, msg, send, 1)]
        else:
            readers = [_read_capped(proc.stdout, out), _read_capped(proc.stderr, err)]
        reading = asyncio.ensure_future(asyncio.gather(*readers))
        try:
            try:
                await asyncio.wait_for(proc.wait(), self.config.timeout or None)
            except TimeoutError:
                timed_out = True
                await self._terminate(proc)
            code = await proc.wait()
            # The command ended. A child it left in the background may keep the pipes open for as
            # long as it lives: read what is there, then stop waiting.
            try:
                await asyncio.wait_for(asyncio.shield(reading), PIPE_GRACE)
            except TimeoutError:
                pass
        finally:
            if proc.returncode is None:  # cancelled (flow stopped): don't leave it behind
                await self._terminate(proc)
            if not reading.done():
                reading.cancel()
                await asyncio.gather(reading, return_exceptions=True)
            self.running.discard(proc)
        if not streaming:
            await send({**msg, "payload": bytes(out).decode("utf-8", errors="replace")}, 0)
            if err:
                await send({**copy.deepcopy(msg), "payload": bytes(err).decode("utf-8", errors="replace")}, 1)
        sig = signal.Signals(-code).name if code < 0 and -code in signal.Signals._value2member_map_ else None
        text = "timeout" if timed_out else f"killed ({sig})" if sig else f"exit {code}"
        self.status("green" if code == 0 else "red", text)
        if self.running:
            self._show_running()
        # its own copy: the three outputs must not share nested objects of the incoming message
        await send({**copy.deepcopy(msg), "payload": code, "signal": sig, "timeout": timed_out}, 2)

    async def _pump(self, stream: asyncio.StreamReader, msg: Msg, send: SendFn, output: int) -> None:
        """Stream mode: one message per line, as soon as it is printed."""

        async def emit(line: bytes) -> None:
            await send({**copy.deepcopy(msg), "payload": line.rstrip(b"\r").decode("utf-8", errors="replace")}, output)

        # split lines ourselves: readline() drops a line longer than the reader's 64 KiB limit
        pending = b""
        while chunk := await stream.read(65536):
            pending += chunk
            *lines, pending = pending.split(b"\n")
            for line in lines:
                await emit(line)
            if len(pending) > MAX_OUTPUT:  # an endless line: send it in pieces
                await emit(pending)
                pending = b""
        if pending:
            await emit(pending)

    def _show_running(self) -> None:
        self.status("blue", f"running: {len(self.running)}")

    async def _terminate(self, proc: asyncio.subprocess.Process) -> None:
        def signal_group(sig: int) -> None:
            with contextlib.suppress(ProcessLookupError, PermissionError):
                if sys.platform != "win32":
                    os.killpg(proc.pid, sig)
                else:
                    proc.kill()

        if proc.returncode is not None:
            return
        signal_group(signal.SIGTERM)
        try:
            await asyncio.wait_for(asyncio.shield(proc.wait()), 2)
        except TimeoutError:
            signal_group(signal.SIGKILL if sys.platform != "win32" else signal.SIGTERM)
            await proc.wait()

    async def _kill_all(self) -> None:
        await asyncio.gather(*(self._terminate(p) for p in list(self.running)))

    async def on_stop(self) -> None:
        await self._kill_all()


async def _read_capped(stream: asyncio.StreamReader, into: bytearray) -> None:
    """Read a stream to its end into `into` (which keeps what was read if we stop waiting)."""
    while chunk := await stream.read(65536):
        if len(into) < MAX_OUTPUT:
            into += chunk[: MAX_OUTPUT - len(into)]
        # keep reading past the cap: a full pipe would block the command


NODES: list[type[Node]] = [Exec]
