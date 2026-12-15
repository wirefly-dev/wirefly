"""Opens the test project in Wirefly, ready to look at: everything at once.

    cd backend && uv run python scripts/node_tests/run.py [--build] [--port 1890] [--ui DIR]

- `--build` regenerates the project from cases.py first;
- an MQTT broker is started on localhost:1883 for the tab MQTT, unless one already listens there;
- then `wirefly run ../examples/tests`: the editor on http://localhost:<port>; its Tests tab › Run all
  runs every check (one Assert each), and the dashboard page Tests shows one Light per check. The pages
  Widgets and Light colours are there to look at. Ctrl+C stops everything.

Other options (--port, --ui, --host, --log-level) go to `wirefly run`.
"""

from __future__ import annotations

import asyncio
import socket
import sys
import threading
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from build import ROOT  # noqa: E402
from build import main as build  # noqa: E402
from mqtt_broker import MiniBroker  # noqa: E402

MQTT_PORT = 1883


def port_in_use(port: int) -> bool:
    with socket.socket() as s:
        return s.connect_ex(("127.0.0.1", port)) == 0


def start_broker() -> None:
    """The small in-memory broker, in a thread of its own, for as long as Wirefly runs."""
    ready = threading.Event()

    def serve() -> None:
        async def main() -> None:
            await MiniBroker().start(MQTT_PORT)
            ready.set()
            await asyncio.Event().wait()

        asyncio.run(main())

    threading.Thread(target=serve, name="mqtt-broker", daemon=True).start()
    ready.wait(5)


def main() -> None:
    args = sys.argv[1:]
    if "--build" in args:
        args.remove("--build")
        build()
    if port_in_use(MQTT_PORT):
        print(f"MQTT: a broker already listens on localhost:{MQTT_PORT}, the tab MQTT uses it", flush=True)  # noqa: T201
    else:
        start_broker()
        print(f"MQTT: test broker started on localhost:{MQTT_PORT}", flush=True)  # noqa: T201

    from wirefly.cli import main as wirefly  # noqa: PLC0415

    sys.argv = ["wirefly", "run", str(ROOT), *args]
    try:
        wirefly()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
