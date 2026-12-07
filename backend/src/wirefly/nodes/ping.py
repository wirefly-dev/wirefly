"""Ping: ICMP echo to a host, routed by the answer (unprivileged ICMP sockets, no root)."""

from __future__ import annotations

import asyncio
import socket
import struct
import time

from pydantic import Field

from wirefly.node import Msg, Node, SendFn


class Ping(Node):
    """Pings a host (ICMP echo) and routes the message by the answer.

    ### Inputs
    - `payload` — the host to ping (name or IPv4 address), used when **Host** is empty.

    ### Outputs
    1. **Alive** — `payload` = the round-trip time, in milliseconds.
    2. **Dead** — no answer within **Timeout**: `payload` = the host.

    ### Configuration
    - **Host** — the host to ping; leave empty to ping the payload.
    - **Timeout (s)** — how long to wait for the answer.

    ### Details
    `msg.host` is the pinged host and `msg.ok` is `true` (alive) or `false` (dead), on both
    outputs: wire both to a **Light** whose **Property** is `ok`. An unknown host name raises an error
    (a Catch node can handle it). No root needed: it uses Linux's unprivileged ICMP sockets.
    """

    type = "ping"
    label = "Ping"
    category = "network"
    icon = "radar"
    outputs = 2
    output_labels = ["alive", "dead"]

    class Config(Node.Config):
        host: str = Field(default="", title="Host")
        timeout: float = Field(default=1.0, title="Timeout (s)", gt=0, le=30)

    async def on_start(self) -> None:
        self.seq = 0

    async def on_message(self, msg: Msg, send: SendFn) -> None:
        host = (self.config.host or str(msg.get("payload") or "")).strip()
        if not host:
            raise ValueError("no host: fill in Host, or send the host as the payload")
        msg["host"] = host
        self.seq = (self.seq + 1) % 65536
        self.status("blue", f"pinging {host}…")
        try:
            ms = await self.ping(host, self.seq)
        except TimeoutError:
            self.status("red", f"{host}: no answer")
            msg["payload"] = host
            msg["ok"] = False
            await send(msg, 1)
            return
        except OSError as exc:  # unknown host, network unreachable…
            self.status("red", f"{host}: {exc.strerror or exc}")
            raise
        self.status("green", f"{host}: {ms} ms")
        msg["payload"] = ms
        msg["ok"] = True
        await send(msg, 0)

    async def ping(self, host: str, seq: int) -> float:
        """The round-trip time to `host`, in ms; TimeoutError when no answer comes in time."""
        loop = asyncio.get_running_loop()
        infos = await loop.getaddrinfo(host, None, family=socket.AF_INET)
        address = infos[0][4][0]
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_ICMP) as sock:
            sock.setblocking(False)
            # Wait for the replies with add_reader: uvloop (the server's event loop) has no
            # sock_sendto / sock_recvfrom. A single small datagram is sent at once.
            replies: asyncio.Queue[bytes] = asyncio.Queue()
            def readable() -> None:
                try:
                    replies.put_nowait(sock.recv(1024))
                except BlockingIOError:  # a spurious wake-up: nothing to read yet
                    pass

            loop.add_reader(sock.fileno(), readable)
            try:
                started = time.perf_counter()
                # ICMP echo request (type 8): the kernel fills in the checksum and the identifier
                sock.sendto(struct.pack("!BBHHH", 8, 0, 0, 0, seq) + b"wirefly", (address, 0))
                async with asyncio.timeout(self.config.timeout):
                    while True:
                        reply = await replies.get()
                        # an echo reply (type 0) carrying our sequence number
                        if reply[0] == 0 and struct.unpack("!H", reply[6:8])[0] == seq:
                            return round((time.perf_counter() - started) * 1000, 2)
            finally:
                loop.remove_reader(sock.fileno())


NODES = [Ping]
