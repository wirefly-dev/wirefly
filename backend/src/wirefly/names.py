"""Name rules shared by the Studio and the packs (a module of its own: both import it)."""

from __future__ import annotations

import re

NAME_RE = re.compile(r"^[a-z][a-z0-9_]{0,40}$")  # a node file (project or pack), without .py
PACK_NAME_RE = re.compile(r"^[a-z][a-z0-9_-]{0,63}$")  # a pack
PACKAGE_RE = re.compile(r"^[a-z][a-z0-9_]{0,40}$")  # the Python package a pack ships
