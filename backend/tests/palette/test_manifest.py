"""A pack's manifest, wirefly-pack.toml (palette/manifest.py): every rule, accepted and refused."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from wirefly import __version__
from wirefly.palette.checks import Checks, summary
from wirefly.palette.manifest import (
    MAX_BYTES,
    ManifestError,
    describe,
    install_command,
    linux_family,
    parse_manifest,
    read_manifest,
    this_platform,
)

BASE = {
    "pack": 'name = "voice"\nversion = "0.2.0"\ndescription = "Voice nodes"\nlicense = "MIT"\nwirefly = ">=0.1"\n',
    "nodes": 'files = ["voice_nodes.py"]\n',
}


def toml(pack: str = "", nodes: str | None = None, rest: str = "") -> str:
    """The base manifest, `pack` lines added to [pack] (a key given again replaces the base's)."""
    keys = {line.split("=")[0].strip(): line for line in (BASE["pack"] + pack).splitlines() if line.strip()}
    text = "[pack]\n" + "\n".join(keys.values()) + "\n"
    text += "[nodes]\n" + (BASE["nodes"] if nodes is None else nodes)
    return text + rest


def problems(text: str) -> list[str]:
    with pytest.raises(ManifestError) as info:
        parse_manifest(text)
    return [p["message"] for p in info.value.problems]


def test_minimal_manifest_and_defaults() -> None:
    m = parse_manifest(toml())
    assert m.pack.name == "voice" and m.title == "voice" and m.pack.platforms == ["linux", "macos", "windows"]
    assert m.python.package is None and m.python.requires == [] and m.system == [] and m.downloads == []
    assert m.examples is None and m.tests is None and m.pack.authors == [] and m.pack.homepage is None


def test_full_manifest() -> None:
    m = parse_manifest(
        toml(
            'title = "Voice"\nauthors = ["X99"]\nhomepage = "https://example.com/voice"\nplatforms = ["linux", "macos"]\nlicense = "gpl-3.0-or-later"\n',
            rest=(
                '[python]\npackage = "wirefly_voice"\nrequires = ["numpy>=2", "sounddevice>=0.5"]\n'
                '[[system]]\nname = "PortAudio"\nwhy = "microphone"\ninstall = { arch = "portaudio", debian = "libportaudio2" }\n'
                '[[system]]\nname = "espeak-ng"\nwhy = "speech"\nplatforms = ["linux"]\nbinary = "espeak-ng"\n'
                '[[downloads]]\nwhat = "Whisper model"\nsize = "75 MB"\nwhen = "first use"\n'
                '[examples]\nflows = ["examples/voice.yaml"]\n[tests]\nflows = "examples/tests"\n'
            ),
        )
    )
    assert m.title == "Voice" and m.pack.license == "GPL-3.0-or-later"  # canonical SPDX
    assert m.python.requires == ["numpy>=2", "sounddevice>=0.5"]
    assert [s.name for s in m.system] == ["PortAudio", "espeak-ng"]
    assert m.downloads[0].when == "first use"
    assert m.examples is not None and m.examples.flows == ["examples/voice.yaml"]
    assert m.tests is not None and m.tests.flows == "examples/tests"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("[nodes]\nfiles = ['a.py']\n", ["pack: required"]),
        (toml(nodes=""), ["nodes.files: required"]),
        (toml().replace("[nodes]\n" + BASE["nodes"], ""), ["nodes: required"]),
        (toml(nodes="files = []\n"), ["nodes.files: must not be empty"]),
        (toml('colour = "blue"\n'), ["pack.colour: unknown key"]),
        (toml(rest="[extra]\na = 1\n"), ["extra: unknown key"]),
        (toml('name = "Voice"\n'), ["pack.name: lowercase letters"]),
        (toml('name = "' + "a" * 65 + '"\n'), ["pack.name: lowercase letters"]),
        (toml('version = "one"\n'), ["pack.version: 'one' is not a version"]),
        (toml('license = "Not A Licence"\n'), ["pack.license: 'Not A Licence' is not an SPDX licence expression"]),
        (toml('wirefly = "0.7"\n'), ["pack.wirefly: '0.7' is not a version specifier"]),
        (toml('platforms = ["linux", "beos"]\n'), ["pack.platforms[2]: input should be 'linux', 'macos' or 'windows'"]),
        (toml("platforms = []\n"), ["pack.platforms: at least one of linux, macos, windows"]),
        (toml('platforms = ["linux", "linux"]\n'), ["pack.platforms: a platform is listed twice"]),
        (toml('homepage = "ftp://x"\n'), ["pack.homepage: an http:// or https:// address"]),
        (toml('description = "two\\nlines"\n'), ["pack.description: it is one line"]),
        (toml('description = "' + "d" * 201 + '"\n'), ["pack.description: String should have at most 200 characters"]),
        (toml('title = "' + "t" * 61 + '"\n'), ["pack.title: String should have at most 60 characters"]),
        (toml(nodes='files = ["sub/a.py"]\n'), ["nodes.files: 'sub/a.py': a node file at the root"]),
        (toml(nodes='files = ["A.py"]\n'), ["nodes.files: 'A.py': a node file at the root"]),
        (toml(nodes='files = ["a.txt"]\n'), ["nodes.files: 'a.txt': a node file at the root"]),
        (toml(nodes='files = ["a.py", "a.py"]\n'), ["nodes.files: a file is listed twice"]),
        (toml(rest='[python]\npackage = "Bad-Name"\n'), ["python.package: lowercase letters"]),
        (toml(rest='[python]\nrequires = ["-e ."]\n'), ["python.requires: only package names with versions are accepted ('-e .')"]),
        (toml(rest='[python]\nrequires = ["pkg @ https://x/p.whl"]\n'), ["python.requires: only package names"]),
        (toml(rest='[python]\nrequires = ["a", "a"]\n'), ["python.requires: a package is listed twice"]),
        (toml(rest='[python]\npackage = "voice_nodes"\n'), ["'voice_nodes' is both the package and a node file"]),
        (toml(rest='[[system]]\nname = "x"\n'), ["system[1].why: required"]),
        (toml(rest='[[system]]\nname = "x"\nwhy = "y"\nbinary = "/usr/bin/x"\n'), ["system[1].binary: a command name, without a path"]),
        (toml(rest='[[system]]\nname = "x"\nwhy = "y"\ninstall = { apk = "x" }\n'), ["system[1].install.apk: unknown package manager (arch, debian, fedora, brew or winget)"]),
        (toml(rest='[[system]]\nname = "x"\nwhy = "y"\ninstall = { arch = "x; rm -rf /" }\n'), ["system[1].install: 'x; rm -rf /' is not a package name"]),
        (toml(rest='[[downloads]]\nwhat = "model"\n'), ["downloads[1].size: required"]),
        (toml(rest='[examples]\nflows = ["../outside.yaml"]\n'), ["examples.flows: '../outside.yaml' is not a path inside the repository"]),
        (toml(rest='[examples]\nflows = ["/etc/x.yaml"]\n'), ["examples.flows: '/etc/x.yaml' is not a path inside the repository"]),
        (toml(rest='[examples]\nflows = ["a.json"]\n'), ["examples.flows: flow files end with .yaml"]),
        (toml(rest="[tests]\n"), ["tests.flows: required"]),
    ],
)
def test_refused(text: str, expected: list[str]) -> None:
    got = problems(text)
    assert len(got) == len(expected), got
    for g, e in zip(got, expected, strict=True):
        assert g.lower().startswith(e.lower()), (g, e)


def test_every_problem_is_reported_at_once() -> None:
    got = problems(toml('version = "x"\nlicense = "?"\nnope = 1\n'))
    assert [g.split(":")[0] for g in got] == ["pack.version", "pack.license", "pack.nope"]


def test_bad_toml_gives_its_line() -> None:
    with pytest.raises(ManifestError) as info:
        parse_manifest('[pack]\nname = "a"\nversion = \n')
    (p,) = info.value.problems
    assert p["line"] == 3 and p["message"].startswith("not valid TOML: ")


def test_too_large() -> None:
    assert problems(toml() + "#" * MAX_BYTES) == ["wirefly-pack.toml is larger than 64 KiB"]


def test_read_manifest_missing_link_and_not_utf8(tmp_path: Path) -> None:
    with pytest.raises(ManifestError, match="is missing at the root of the repository: this is not a Wirefly pack"):
        read_manifest(tmp_path)
    (tmp_path / "real.toml").write_text(toml())
    (tmp_path / "wirefly-pack.toml").symlink_to(tmp_path / "real.toml")
    with pytest.raises(ManifestError, match="symbolic link"):
        read_manifest(tmp_path)
    (tmp_path / "wirefly-pack.toml").unlink()
    (tmp_path / "wirefly-pack.toml").write_bytes(b"\xff\xfe[pack]")
    with pytest.raises(ManifestError, match="not UTF-8"):
        read_manifest(tmp_path)
    (tmp_path / "wirefly-pack.toml").write_text(toml())
    assert read_manifest(tmp_path).pack.name == "voice"


@pytest.mark.parametrize(
    ("spec", "version", "ok"),
    [(">=0.7", "0.7.0", True), (">=0.7", "0.6.2", False), (">=0.6,<0.8", "0.7.1", True), ("==0.7.*", "0.7.0rc1", True), ("<1", "1.0.0", False)],
)
def test_runs_on_this_wirefly(spec: str, version: str, ok: bool) -> None:
    assert parse_manifest(toml(f'wirefly = "{spec}"\n')).runs_on_this_wirefly(version) is ok


def test_runs_on_the_running_wirefly() -> None:
    assert parse_manifest(toml(f'wirefly = "=={__version__}"\n')).runs_on_this_wirefly()


def test_platforms_and_needs_here() -> None:
    m = parse_manifest(
        toml('platforms = ["linux", "macos"]\n', rest='[[system]]\nname = "a"\nwhy = "x"\n[[system]]\nname = "b"\nwhy = "x"\nplatforms = ["macos"]\n')
    )
    assert m.runs_here("linux") and m.runs_here("macos") and not m.runs_here("windows")
    assert [s.name for s in m.needs_here("linux")] == ["a"]
    assert [s.name for s in m.needs_here("macos")] == ["a", "b"]
    assert this_platform() == {"darwin": "macos", "win32": "windows"}.get(sys.platform, "linux")


@pytest.mark.parametrize(
    ("release", "family"),
    [
        ('ID=arch\n', "arch"),
        ('ID="ubuntu"\nID_LIKE=debian\n', "debian"),
        ('ID=raspbian\nID_LIKE="debian"\n', "debian"),
        ('ID=fedora\n', "fedora"),
        ('ID=rocky\nID_LIKE="rhel centos fedora"\n', "fedora"),
        ('ID=alpine\n', None),
    ],
)
def test_linux_family(tmp_path: Path, release: str, family: str | None) -> None:
    (tmp_path / "os-release").write_text(release)
    assert linux_family(tmp_path / "os-release") == family
    assert linux_family(tmp_path / "missing") is None


def test_describe_fills_title_found_and_command() -> None:
    m = parse_manifest(
        toml(
            rest=(
                '[[system]]\nname = "espeak-ng"\nwhy = "speech"\nbinary = "espeak-ng"\ninstall = { arch = "espeak-ng", brew = "espeak" }\n'
                '[[system]]\nname = "PortAudio"\nwhy = "microphone"\n'
            )
        )
    )
    d = describe(m, platform="macos", which=lambda name: None)
    assert d["pack"]["title"] == "voice"
    assert d["system"][0] | {} == {**d["system"][0], "found": False, "command": "brew install espeak"}
    assert d["system"][1]["found"] is None and d["system"][1]["command"] is None
    assert describe(m, platform="macos", which=lambda name: f"/usr/bin/{name}")["system"][0]["found"] is True
    assert install_command(m.system[0], "debian") is None and install_command(m.system[0], None) is None



def test_a_library_is_looked_for_where_the_linker_finds_it() -> None:
    m = parse_manifest(
        toml(
            rest=(
                '[[system]]\nname = "PortAudio"\nwhy = "microphone"\nlibrary = "portaudio"\n'
                '[[system]]\nname = "both"\nwhy = "x"\nbinary = "tool"\nlibrary = "tool"\n'
            )
        )
    )
    seen: list[str] = []

    def libs(found: set[str]):
        return lambda name: seen.append(name) or (f"lib{name}.so.2" if name in found else None)

    on_path = lambda name: f"/usr/bin/{name}"  # noqa: E731
    d = describe(m, platform="linux", which=on_path, find_library=libs({"portaudio"}))
    assert [n["found"] for n in d["system"]] == [True, False] and d["system"][0]["library"] == "portaudio"
    assert seen == ["portaudio", "tool"]
    assert describe(m, platform="linux", which=lambda name: None, find_library=libs({"portaudio", "tool"}))["system"][1]["found"] is False
    assert describe(m, platform="linux", which=on_path, find_library=libs({"tool"}))["system"][0]["found"] is False


@pytest.mark.parametrize("library", ["/usr/lib/libportaudio.so", "a b", "", "-x"])
def test_a_library_is_a_name(library: str) -> None:
    with pytest.raises(ManifestError) as err:
        parse_manifest(toml(rest=f'[[system]]\nname = "x"\nwhy = "y"\nlibrary = "{library}"\n'))
    assert "system[1].library: a library name" in str(err.value.problems)


def test_a_real_library_is_found() -> None:
    """The C library is everywhere Wirefly runs; the default lookup is ctypes'."""
    from wirefly.palette.manifest import found_here, SystemNeed

    assert found_here(SystemNeed(name="libc", why="x", library="c")) is True
    assert found_here(SystemNeed(name="none", why="x", library="no-such-library-anywhere")) is False

# ---- the checks list


def test_checks_order_states_and_summary() -> None:
    c = Checks()
    c.add("nodes", "Node files", "ok")
    c.add("manifest", "Manifest", "ok", ["a", "b"])
    c.add("system", "Needs", "warning", "espeak-ng missing")
    assert [i["id"] for i in c.items()] == ["manifest", "nodes", "system"]  # the fixed order
    assert c.items()[0]["detail"] == "a\nb"
    assert c.ok and c.summary() == "2 passed, 1 warning"
    c.skip("name", "Name")
    assert c.state("name") == "skipped" and c.ok
    c.add("wirefly", "Runs on this Wirefly", "error", "needs >=9")
    assert not c.ok and c.summary() == "Not installable: 1 check failed"


@pytest.mark.parametrize(
    ("states", "line"),
    [
        (["ok"], "1 check passed"),
        (["ok"] * 11, "11 checks passed"),
        (["ok", "warning", "warning"], "1 passed, 2 warnings"),
        (["ok", "error", "error", "skipped"], "Not installable: 2 checks failed"),
    ],
)
def test_summary_line(states: list[str], line: str) -> None:
    assert summary([{"state": s} for s in states]) == line
