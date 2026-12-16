import asyncio
import time

LABEL = 'Charts · Radar refuses a lone number'
EXPECTED = 'ValueError: payload: a number needs msg.topic, its label; or send {"label": number, ...}'
COUNT, EXACT, PICK, SETTLE = 1, True, 'error.message', 0.25


def pick(msg):
    if PICK == "msg":
        return {k: v for k, v in msg.items() if k != "_msgid"}
    if PICK == "out":
        return [msg.get("_out"), msg.get("payload")]
    value = msg
    for key in PICK.split("."):
        value = value.get(key) if isinstance(value, dict) else None
    return value


def verdict(got, times):
    value = got[0] if COUNT == 1 else got
    return value == EXPECTED, value


def result(ok, shown):
    node.status("green" if ok else "red", "as expected" if ok else f"got {shown!r}"[:120])
    return {"payload": shown, "ok": ok, "expected": EXPECTED, "topic": LABEL}


async def decide(send):
    await asyncio.sleep(SETTLE)  # a message too many would come now
    got, times = context.get("got"), context.get("times")
    if EXACT and len(got) > COUNT:
        return
    context.set("done", True)
    await send(result(*verdict(got[:COUNT], times[:COUNT])))


async def on_message(msg, send):
    if context.get("done"):  # a new run of the test: start from nothing
        context.set("got", [])
        context.set("times", [])
        context.set("done", False)
    if not EXACT and len(context.get("got", [])) >= COUNT:
        return None  # enough: the others are ignored
    got = context.get("got", []) + [pick(msg)]
    times = context.get("times", []) + [time.time()]
    context.set("got", got)
    context.set("times", times)
    if len(got) < COUNT:
        node.status("blue", f"{len(got)}/{COUNT} received")
    elif len(got) == COUNT:
        context.set("task", asyncio.ensure_future(decide(send)))
    elif EXACT:
        context.set("done", True)
        return result(False, f"{len(got)} messages, expected {COUNT}: {got!r}")
    return None
