"""Entry script of the frozen desktop app (PyInstaller)."""

import logging
import multiprocessing
import os
import sys


def run(entry) -> None:
    """Run the app, then end the process whatever happened.

    Everything is saved and the project lock released when `entry` returns or raises. Leave right away:
    tearing down Qt WebEngine at interpreter exit can hang (seen on Fedora), and a thread such as the
    Windows tray icon's would keep a windowless process alive after an error.
    """
    code = 1
    try:
        code = entry()
    except SystemExit as e:
        code = e.code if isinstance(e.code, int) else (0 if e.code is None else 1)
    except BaseException:  # noqa: BLE001 - reported, then the process ends
        logging.getLogger("wirefly.desktop").exception("Wirefly stopped on an error")
    finally:
        logging.shutdown()
        for stream in (sys.stdout, sys.stderr):
            if stream is not None:
                stream.flush()
        os._exit(code if isinstance(code, int) else 0)


if __name__ == "__main__":
    multiprocessing.freeze_support()
    from wirefly.desktop import main

    run(main)
