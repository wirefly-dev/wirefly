import asyncio

MSGS = [{'payload': 'motion'}]
WAIT, GAP = 1.0, 0.0


async def on_message(msg, send):
    """Sends the messages of this test one after the other."""
    if WAIT:
        await asyncio.sleep(WAIT)
    for i, m in enumerate(MSGS):
        if i and GAP:
            await asyncio.sleep(GAP)
        await send(dict(m))
