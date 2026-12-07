import asyncio

from wirefly.node import Field, Node


class Ticker(Node):
    """Sends a counter every few seconds, from the deploy on."""

    type = "ticker"
    label = "Ticker"
    category = "common"
    icon = "timer"
    inputs = 0  # nothing comes in: the node starts messages itself

    class Config(Node.Config):
        every: float = Field(5.0, title="Every (s)", gt=0)

    async def on_start(self):
        self.count = 0
        self.create_task(self.tick())  # cancelled for you when the node stops

    async def tick(self):
        while True:
            await asyncio.sleep(self.config.every)
            self.count += 1
            self.status("green", f"{self.count} ticks")
            await self.send(self.new_message(self.count, topic="tick"))
