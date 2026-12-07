from wirefly.node import Field, Node


class Multiply(Node):
    """Multiplies the payload by a factor.

    ### Inputs
    - `payload` — a number.

    ### Outputs
    - The same message, `payload` multiplied by **Factor**.
    """

    type = "multiply"
    label = "Multiply"
    category = "function"
    icon = "x"  # any Lucide icon name

    class Config(Node.Config):  # the editor builds the node's form from this
        factor: float = Field(2.0, title="Factor")

    async def on_message(self, msg, send):
        msg["payload"] *= self.config.factor
        await send(msg)
