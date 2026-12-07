"""Env: variables for the nodes of a page, a flow, or the nodes wired to it."""

from __future__ import annotations

import re
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

from ..node import Server, show_if

NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")  # what ${NAME} accepts


class EnvVar(BaseModel):
    name: str = Field(default="", title="Name", max_length=100)
    value: str = Field(default="", title="Value", max_length=10_000)
    secret: bool = Field(default=False, title="Secret")

    @field_validator("name")
    @classmethod
    def _name(cls, v: str) -> str:
        if not NAME_RE.match(v):
            raise ValueError(f"variable name {v!r}: letters, digits and _, not starting with a digit")
        return v


class Env(Server):
    """Variables for other nodes: `${NAME}` in any setting, `env["NAME"]` in Function code.

    ### Configuration
    - **Variables** — name, value, and **secret** (the value is kept out of the flow files, in the
      project's `secrets.yaml`, not shared through git; `${VAR}` as a value reads it from the environment).
    - **Scope** — which nodes see the variables:
      - *Wired nodes* — the nodes this Env node is linked to. Drag a wire from its diamond: an **env**
        diamond appears on every node while you drag; drop it on the nodes that need the variables.
      - *Their flow* — every node connected by message wires to a node it is linked to (the group stops at
        Link nodes).
      - *This page* — every node of this editor tab (no wire). Inside a subflow: the subflow's nodes.
      - *Pages* — every node of the chosen tabs (no wire).
    - **Pages** — the tabs, for the *Pages* scope; none chosen means all tabs.

    ### Details
    The narrowest scope wins: Wired nodes, then Their flow, then This page, then Pages (a list of tabs
    before "all tabs"), then the Wirefly process environment. Inside a subflow, the instance's parameters
    win over everything. Two Env nodes of the same scope giving one node the same variable is an error on
    that node. A value may use `${OTHER}` from a wider scope.

    A server (an MQTT broker…) gets the variables of the Env nodes linked to it and of This page / Pages of
    its own tab. An Env node in a tab made by an AI client reaches only the AI's tabs, and the AI's tabs never
    get your secret variables (an AI client reading your tabs sees them empty).
    """

    type = "env"
    label = "Env"
    icon = "variable"
    provides = "env"

    class Config(Server.Config):
        vars: list[EnvVar] = Field(default=[], title="Variables", json_schema_extra={"format": "env-vars"})
        scope: Literal["wired", "flow", "page", "pages"] = Field(
            default="page",
            title="Scope",
            json_schema_extra={"enumLabels": ["Wired nodes", "Their flow", "This page", "Pages"]},
        )
        pages: list[str] = Field(
            default=[],
            title="Pages",
            json_schema_extra={"format": "flow-tab-list", **show_if(scope="pages")},
        )

        @field_validator("vars", "pages", mode="before")
        @classmethod
        def _empty_is_none(cls, v: Any) -> Any:
            return [] if v in ("", None) else v  # flows saved before the lists had defaults hold ''

        @field_validator("vars")
        @classmethod
        def _unique(cls, rows: list[EnvVar]) -> list[EnvVar]:
            seen: set[str] = set()
            for r in rows:
                if r.name in seen:
                    raise ValueError(f"variable {r.name} is defined twice")
                seen.add(r.name)
            return rows

    @staticmethod
    def variables(config: dict[str, Any]) -> dict[str, str]:
        """name -> value of an Env node's config (unvalidated rows without a name are skipped)."""
        out: dict[str, str] = {}
        for row in config.get("vars") or []:
            if isinstance(row, dict) and isinstance(row.get("name"), str) and row["name"]:
                out[row["name"]] = str(row.get("value", ""))
        return out

    async def on_start(self) -> None:
        n = len(self.config.vars)
        self.status("grey", f"{n} variable{'s' if n != 1 else ''}")


NODES = [Env]
