from wirefly.node import Field, Node


class Thermostat(Node):
    """Turns the heating ON below the target temperature, OFF above it."""

    type = "thermostat"
    label = "Thermostat"
    category = "logic"
    icon = "thermometer"

    class Config(Node.Config):  # the editor builds the node's form from this
        target: float = Field(20.0, title="Target (°C)", ge=5, le=30)
        margin: float = Field(0.5, title="Margin (°C)", ge=0)

    async def on_message(self, msg, send):
        t, c = float(msg["payload"]), self.config
        state = "ON" if t < c.target - c.margin else "OFF" if t > c.target + c.margin else None
        if state:
            self.status("blue" if state == "ON" else "grey", f"{t} °C → {state}")
            await send({**msg, "payload": state})
