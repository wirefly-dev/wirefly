"""Fail when a Linux build needs a newer glibc than the oldest distributions it must run on.

    python desktop/check_glibc.py dist/Wirefly 2.35

Runs `objdump -T` (binutils) on every ELF file of the folder and prints those that need more than the
limit. Exit 1 when there is any, 0 otherwise.
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

_VERSION = re.compile(r"\bGLIBC_(\d+)\.(\d+)\b")


def required_glibc(objdump_output: str) -> tuple[int, int] | None:
    """The highest GLIBC_x.y symbol version in `objdump -T` output, or None."""
    versions = [(int(a), int(b)) for a, b in _VERSION.findall(objdump_output)]
    return max(versions) if versions else None


def _is_elf(path: Path) -> bool:
    try:
        with path.open("rb") as f:
            return f.read(4) == b"\x7fELF"
    except OSError:
        return False


def main(argv: list[str]) -> int:
    folder, limit_text = Path(argv[0]), argv[1]
    limit = tuple(int(x) for x in limit_text.split("."))
    offenders = []
    checked = 0
    for path in sorted(p for p in folder.rglob("*") if p.is_file() and not p.is_symlink() and _is_elf(p)):
        out = subprocess.run(["objdump", "-T", str(path)], capture_output=True, text=True).stdout
        checked += 1
        needed = required_glibc(out)
        if needed and needed > limit:
            offenders.append((needed, path))
    for needed, path in sorted(offenders):
        print(f"GLIBC_{needed[0]}.{needed[1]} {path.relative_to(folder)}")
    print(f"check_glibc: {checked} ELF files, {len(offenders)} need more than GLIBC_{limit_text}")
    return 1 if offenders else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
