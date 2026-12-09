"""The checks of an install or update preview (palette/git.py `inspect`), over the API: each check in each
of its states, the ones left out, the summary line, and that `ok` is false exactly when a check failed."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from wirefly import __version__
from wirefly.palette import manifest as manifest_mod

from .test_git import INSTALL, PACKS, PREVIEW, author, client, manifest, node, palette, publish, upstream, with_manifest  # noqa: F401 (fixtures)

HERE = {"darwin": "macOS", "win32": "Windows"}.get(sys.platform, "Linux")


def preview(client: TestClient, tmp_path: Path, upstream: Path, files: dict[str, str | None]) -> dict:
    publish(author(tmp_path, upstream), files)
    r = client.post(PREVIEW, json={"url": str(upstream)})
    assert r.status_code == 200, r.text
    return r.json()


def check(p: dict, id_: str) -> dict:
    (c,) = [c for c in p["checks"] if c["id"] == id_]
    return c


def ids(p: dict) -> list[str]:
    return [c["id"] for c in p["checks"]]


def assert_refused(client: TestClient, p: dict, label: str) -> None:
    assert p["ok"] is False and p["summary"].startswith("Not installable")
    r = client.post(INSTALL, json={"token": p["token"]})
    assert r.status_code == 422 and label in r.json()["detail"], r.text


def test_a_plain_pack_shows_the_six_base_checks(client, tmp_path, upstream) -> None:
    p = preview(client, tmp_path, upstream, with_manifest({"demo_node.py": node("demo-pack-node")}))
    assert ids(p) == ["manifest", "name", "wirefly", "platform", "links", "nodes"]  # nothing for parts it lacks
    assert check(p, "manifest")["detail"] == "demo-pack 1.0.0 · MIT"
    assert check(p, "name")["label"] == 'Name "demo-pack" is free'
    assert check(p, "wirefly")["detail"] == f"needs >=0.1, this is {__version__}"
    assert check(p, "platform") == {"id": "platform", "label": f"Runs on {HERE}", "state": "ok", "detail": "Linux, macOS, Windows"}
    assert p["ok"] and p["summary"] == "6 checks passed"


def test_no_manifest_skips_what_needs_it(client, tmp_path, upstream) -> None:
    p = preview(client, tmp_path, upstream, {"demo_node.py": node("demo-pack-node")})
    assert [(c["id"], c["state"]) for c in p["checks"]] == [
        ("manifest", "error"), ("name", "skipped"), ("wirefly", "skipped"), ("platform", "skipped"), ("links", "ok"), ("nodes", "skipped"),
    ]
    assert "wirefly-pack.toml is missing at the root of the repository" in check(p, "manifest")["detail"]
    assert check(p, "name")["detail"] == "needs a valid manifest"
    assert p["name"] is None and p["manifest"] is None and p["files"] == []
    assert_refused(client, p, "Manifest wirefly-pack.toml")


def test_invalid_manifest_lists_every_problem(client, tmp_path, upstream) -> None:
    p = preview(client, tmp_path, upstream, {"demo_node.py": node("x"), "wirefly-pack.toml": manifest(files=["demo_node.py"], version="v?", license="??")})
    detail = check(p, "manifest")["detail"].splitlines()
    assert [d.split(":")[0] for d in detail] == ["pack.version", "pack.license"]


def test_bad_toml_gives_the_line(client, tmp_path, upstream) -> None:
    p = preview(client, tmp_path, upstream, {"demo_node.py": node("x"), "wirefly-pack.toml": "[pack]\nname = \n"})
    assert check(p, "manifest")["detail"].startswith("line 2: not valid TOML")


def test_name_already_installed(client, tmp_path, upstream) -> None:
    p = preview(client, tmp_path, upstream, with_manifest({"demo_node.py": node("demo-pack-node")}))
    assert client.post(INSTALL, json={"token": p["token"]}).status_code == 200
    again = client.post(PREVIEW, json={"url": str(upstream)}).json()
    assert check(again, "name")["state"] == "error" and check(again, "name")["detail"] == "a pack named 'demo-pack' is already installed"
    assert_refused(client, again, 'Name "demo-pack" is free')


def test_wrong_wirefly_version(client, tmp_path, upstream) -> None:
    p = preview(client, tmp_path, upstream, with_manifest({"demo_node.py": node("x")}, wirefly=">=99"))
    assert check(p, "wirefly") == {"id": "wirefly", "label": "Runs on this Wirefly", "state": "error", "detail": f"needs >=99, this is {__version__}"}
    assert_refused(client, p, "Runs on this Wirefly")


def test_other_platform_only(client, tmp_path, upstream) -> None:
    other = "windows" if sys.platform != "win32" else "linux"
    p = preview(client, tmp_path, upstream, with_manifest({"demo_node.py": node("x")}, platforms=[other]))
    assert check(p, "platform")["state"] == "error" and check(p, "platform")["detail"] == f"made for {manifest_mod.PLATFORM_NAMES[other]} only"
    assert_refused(client, p, f"Runs on {HERE}")


def test_nodes_missing_unlisted_and_counts(client, tmp_path, upstream) -> None:
    files = {"a.py": node("a-node"), "helper.py": "X = 1\n", "wirefly-pack.toml": manifest(files=["a.py", "gone.py"])}
    p = preview(client, tmp_path, upstream, files)
    c = check(p, "nodes")
    assert c["state"] == "error" and c["label"] == "Node files (1 file, 1 node)"
    assert c["detail"].splitlines() == ["gone.py is listed but missing", "helper.py is not in [nodes].files: not loaded"]
    assert [f["file"] for f in p["files"]] == ["a.py"]


def test_an_unlisted_file_is_a_warning_and_is_not_installed_as_a_node(client, tmp_path, upstream) -> None:
    files = {"a.py": node("a-node"), "build.py": "raise SystemExit('a script, not a node')\n", "wirefly-pack.toml": manifest(files=["a.py"])}
    p = preview(client, tmp_path, upstream, files)
    assert check(p, "nodes")["state"] == "warning" and p["ok"] and p["summary"] == "5 passed, 1 warning"
    assert client.post(INSTALL, json={"token": p["token"]}).status_code == 200
    assert "a-node" in palette(client)
    (pack,) = client.get(PACKS).json()
    assert pack["files"] == ["a.py"] and pack["problems"] == {}


def test_package_missing_or_doubled(client, tmp_path, upstream) -> None:
    p = preview(client, tmp_path, upstream, with_manifest({"a.py": node("a-node")}, package="demo_missing_lib"))
    assert check(p, "package") == {
        "id": "package", "label": "Python package demo_missing_lib", "state": "error", "detail": "the folder demo_missing_lib/ with an __init__.py is missing",
    }


def test_package_ok(client, tmp_path, upstream) -> None:
    files = with_manifest({"demo_ok_lib/__init__.py": "X = 1\n", "a.py": node("a-node")}, package="demo_ok_lib")
    p = preview(client, tmp_path, upstream, files)
    assert check(p, "package")["state"] == "ok" and p["package"] == "demo_ok_lib"


def test_requirements_txt_is_ignored_with_a_warning(client, tmp_path, upstream) -> None:
    p = preview(client, tmp_path, upstream, with_manifest({"a.py": node("a-node"), "requirements.txt": "numpy\n"}))
    c = check(p, "requires")
    assert c == {"id": "requires", "label": "Python dependencies (0)", "state": "warning", "detail": "requirements.txt is ignored: list the packages in [python].requires"}
    assert p["requirements"] == [] and p["ok"]


def test_requires_installed_in_the_preview(client, tmp_path, upstream, wheelhouse) -> None:
    p = preview(client, tmp_path, upstream, with_manifest({"a.py": node("a-node")}, requires=["demo-dep==1.0"]))
    assert check(p, "requires") == {"id": "requires", "label": "Python dependencies (1)", "state": "ok", "detail": "installed in the preview"}


def test_system_needs_found_missing_or_unknown(client, tmp_path, upstream, monkeypatch) -> None:
    monkeypatch.setattr(manifest_mod, "installer_here", lambda platform=None: "arch")
    extra = (
        '[[system]]\nname = "Git"\nwhy = "always here"\nbinary = "git"\n'
        '[[system]]\nname = "Nope"\nwhy = "never here"\nbinary = "no-such-binary-xyz"\ninstall = { arch = "nope-pkg" }\n'
        '[[system]]\nname = "Lib"\nwhy = "a library"\n'
        '[[system]]\nname = "Elsewhere"\nwhy = "not on this OS"\nplatforms = ["' + ("windows" if sys.platform != "win32" else "linux") + '"]\n'
    )
    p = preview(client, tmp_path, upstream, {"a.py": node("a-node"), "wirefly-pack.toml": manifest(files=["a.py"], extra=extra)})
    c = check(p, "system")
    assert c["state"] == "warning" and c["label"] == "Needs on this computer"
    assert c["detail"].splitlines() == [
        "Git (always here): found",
        "Nope (never here): missing — sudo pacman -S nope-pkg",
        "Lib (a library): install it yourself",
    ]
    assert [s["name"] for s in p["manifest"]["system"]] == ["Git", "Nope", "Lib"]
    assert p["ok"]  # a warning does not stop the install


def test_examples_and_tests(client, tmp_path, upstream) -> None:
    extra = '[examples]\nflows = ["examples/demo.yaml", "examples/gone.yaml"]\n[tests]\nflows = "examples/tests"\n'
    files = {"a.py": node("a-node"), "examples/demo.yaml": "id: demo\n", "examples/tests/wirefly.yaml": "name: t\n", "wirefly-pack.toml": manifest(files=["a.py"], extra=extra)}
    p = preview(client, tmp_path, upstream, files)
    assert check(p, "examples") == {"id": "examples", "label": "Example flows (2)", "state": "error", "detail": "examples/gone.yaml is missing"}
    assert check(p, "tests") == {"id": "tests", "label": "Test flows", "state": "ok", "detail": "examples/tests"}
    assert ids(p)[-2:] == ["examples", "tests"]


def test_tests_folder_without_project(client, tmp_path, upstream) -> None:
    extra = '[tests]\nflows = "examples/tests"\n'
    p = preview(client, tmp_path, upstream, {"a.py": node("a-node"), "examples/tests/x.yaml": "x\n", "wirefly-pack.toml": manifest(files=["a.py"], extra=extra)})
    assert check(p, "tests")["state"] == "error" and check(p, "tests")["detail"] == "examples/tests/wirefly.yaml is missing"


def test_manifest_shown_in_preview_and_packs(client, tmp_path, upstream) -> None:
    extra = '[[downloads]]\nwhat = "A model"\nsize = "75 MB"\n'
    files = {"a.py": node("a-node"), "wirefly-pack.toml": manifest(files=["a.py"], title="Demo", homepage="https://example.com", authors=["Ann"], extra=extra)}
    p = preview(client, tmp_path, upstream, files)
    assert p["manifest"]["pack"]["title"] == "Demo" and p["manifest"]["pack"]["homepage"] == "https://example.com"
    assert p["manifest"]["downloads"] == [{"what": "A model", "size": "75 MB", "when": None}]
    assert client.post(INSTALL, json={"token": p["token"]}).status_code == 200
    (pack,) = client.get(PACKS).json()
    assert pack["manifest"]["pack"]["authors"] == ["Ann"] and pack["blocked"] is None


# ---- update


def install(client, tmp_path, upstream, files) -> Path:
    work = author(tmp_path, upstream)
    publish(work, files)
    p = client.post(PREVIEW, json={"url": str(upstream)}).json()
    assert client.post(INSTALL, json={"token": p["token"]}).status_code == 200, p
    return work


def test_update_that_renames_the_pack_is_refused(client, tmp_path, upstream) -> None:
    work = install(client, tmp_path, upstream, with_manifest({"a.py": node("a-node")}))
    publish(work, with_manifest({"a.py": node("a-node")}, name="renamed"))
    up = client.post(f"{PACKS}/demo-pack/update/preview").json()
    assert check(up, "name") == {
        "id": "name", "label": 'Name "renamed"', "state": "error", "detail": "the pack is now named 'renamed', it was 'demo-pack': remove it and install it again",
    }
    r = client.post(f"{PACKS}/demo-pack/update", json={"token": up["token"]})
    assert r.status_code == 422 and 'Name "renamed"' in r.json()["detail"]


def test_update_brings_a_manifest_to_a_pack_installed_before_them(client, tmp_path, upstream) -> None:
    """A pack installed by an older Wirefly has no manifest: it is not loaded, and its update brings one."""
    work = install(client, tmp_path, upstream, with_manifest({"a.py": node("a-node", "Old")}))
    pack_dir = tmp_path / "nodes" / "packs" / "demo-pack"
    (pack_dir / "wirefly-pack.toml").unlink()  # as an older Wirefly left it
    studio = client.app.state.studio
    studio.unload_pack("demo-pack")
    assert studio.try_load_pack("demo-pack") is False
    (pack,) = client.get(PACKS).json()
    assert pack["blocked"] == "made for an older Wirefly (no wirefly-pack.toml): update it" and pack["manifest"] is None
    assert "a-node" not in palette(client)

    publish(work, with_manifest({"a.py": node("a-node", "New")}))
    up = client.post(f"{PACKS}/demo-pack/update/preview").json()
    assert up["ok"] and up["previous"] is None and up["changed"] == ["a.py"]
    assert client.post(f"{PACKS}/demo-pack/update", json={"token": up["token"]}).status_code == 200
    assert palette(client)["a-node"]["label"] == "New"
    assert client.get(PACKS).json()[0]["blocked"] is None


@pytest.mark.parametrize("state", ["ok", "warning", "error"])
def test_ok_is_false_exactly_when_a_check_failed(client, tmp_path, upstream, state) -> None:
    files: dict[str, str | None] = {"a.py": node("a-node")}
    if state == "warning":
        files["requirements.txt"] = "numpy\n"
    kw = {"wirefly": ">=99"} if state == "error" else {}
    p = preview(client, tmp_path, upstream, with_manifest(files, **kw))
    assert p["ok"] is (state != "error")
    assert any(c["state"] == state for c in p["checks"])
