"""The Ask node's dialogs: small Wirefly windows (pywebview), so they look the same on every OS."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import threading
from dataclasses import dataclass
from typing import Any

log = logging.getLogger("wirefly.desktop")


@dataclass
class Answer:
    button: int | None  # index of the button pressed; None: closed or timed out
    text: str | None  # the text field, when there is one
    reason: str = ""  # "closed" / "timeout" when button is None


PAGE = """<!doctype html>
<html><head><meta charset="utf-8"><style>
:root { color-scheme: light dark; --bg: #f7f8fb; --fg: #1d2330; --muted: #5d6780; --line: #d7dbe5;
        --accent: #2f5bea; --accent-fg: #fff; --field: #fff; }
@media (prefers-color-scheme: dark) {
  :root { --bg: #11151d; --fg: #e6e9f0; --muted: #98a1b6; --line: #2a3140; --accent: #5b8cff; --field: #191e29; }
}
* { box-sizing: border-box; }
html, body { margin: 0; height: 100%; }
body { background: var(--bg); color: var(--fg); font: 14px/1.5 system-ui, -apple-system, "Segoe UI", sans-serif;
       display: flex; flex-direction: column; padding: 20px 22px 18px; gap: 14px; }
h1 { margin: 0; font-size: 16px; font-weight: 600; }
p { margin: 0; color: var(--muted); white-space: pre-wrap; overflow-wrap: anywhere; flex: 1; overflow: auto; }
input { width: 100%; padding: 8px 10px; border-radius: 8px; border: 1px solid var(--line); background: var(--field);
        color: var(--fg); font: inherit; }
input:focus { outline: 2px solid var(--accent); outline-offset: -1px; }
.row { display: flex; gap: 8px; justify-content: flex-end; flex-wrap: wrap; }
button { padding: 7px 14px; border-radius: 8px; border: 1px solid var(--line); background: transparent;
         color: var(--fg); font: inherit; cursor: pointer; }
button.primary { background: var(--accent); border-color: var(--accent); color: var(--accent-fg); }
button:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }
</style></head><body>
<h1 id="t"></h1><p id="m"></p><input id="i" hidden><div class="row" id="b"></div>
<script>
const D = __DATA__;
document.getElementById('t').textContent = D.title;
document.getElementById('m').textContent = D.message;
const input = document.getElementById('i');
if (D.input) { input.hidden = false; input.value = D.default; }
let sent = false;
function answer(i) {
  if (sent || !window.pywebview) return;
  sent = true;
  window.pywebview.api.answer(i, D.input ? input.value : null);
}
const row = document.getElementById('b');
D.buttons.forEach((label, i) => {
  const b = document.createElement('button');
  b.textContent = label;
  if (i === 0) b.className = 'primary';
  b.onclick = () => answer(i);
  row.prepend(b);  // the first button is the main one: rightmost
});
document.addEventListener('keydown', (e) => {
  if (e.key === 'Enter') { e.preventDefault(); answer(0); }
  if (e.key === 'Escape') { e.preventDefault(); answer(null); }
});
window.addEventListener('pywebviewready', () => (D.input ? input : row.lastElementChild).focus());
</script></body></html>"""


def page(title: str, message: str, buttons: list[str], text_input: bool, default: str) -> str:
    data = {"title": title, "message": message, "buttons": buttons, "input": text_input, "default": default}
    return PAGE.replace("__DATA__", json.dumps(data).replace("</", "<\\/"))


class PywebviewDialogs:
    """Each question opens its own small window; several can be open at once."""

    async def ask(
        self, title: str, message: str, buttons: list[str], text_input: bool = False, default: str = "", timeout: float = 0
    ) -> Answer:
        import webview

        loop = asyncio.get_running_loop()
        fut: asyncio.Future[Answer] = loop.create_future()
        holder: dict[str, Any] = {}

        def finish(answer: Answer) -> None:
            loop.call_soon_threadsafe(lambda: fut.done() or fut.set_result(answer))

        def close() -> None:
            window = holder.get("window")
            if window is not None:
                threading.Thread(target=lambda: _destroy(window), daemon=True).start()

        class Api:  # only methods: pywebview exposes the attributes of this object to the page
            def answer(self, button: Any = None, text: Any = None) -> None:
                index = button if isinstance(button, int) and 0 <= button < len(buttons) else None
                finish(Answer(index, str(text) if text is not None else None, "" if index is not None else "closed"))
                close()

        # A window made with the persistent profile gets one of its own, under the same name and storage
        # as the main window's (pywebview, Qt): closing it broke the main window and kept Wirefly from
        # quitting. A question needs no storage: its windows are private. The main window was made at
        # start, before any question, so it keeps its persistent profile.
        webview._state["private_mode"] = True
        height = 190 + (50 if text_input else 0) + min(message.count("\n"), 8) * 20
        window = await asyncio.to_thread(
            webview.create_window,
            f"Wirefly — {title}",
            html=page(title, message, buttons, text_input, default),
            js_api=Api(),
            width=440,
            height=height,
            resizable=True,
            on_top=True,
        )
        holder["window"] = window
        window.events.closed += lambda: finish(Answer(None, None, "closed"))
        try:
            if timeout > 0:
                return await asyncio.wait_for(asyncio.shield(fut), timeout)
            return await fut
        except TimeoutError:
            close()
            return Answer(None, None, "timeout")
        except asyncio.CancelledError:
            close()
            raise


def _destroy(window: Any) -> None:
    with contextlib.suppress(Exception):
        window.destroy()
