"""Version control of a project with git: status, commit, history, push and pull, from the editor.

Every command runs `git -C <project>` with a time limit and never asks anything (no terminal prompt, no
editor): a push that needs a password fails with git's message instead of hanging. What is committed is
always limited to the project folder (`-- .`), so a project inside a larger repository commits its own files
only. `secrets.yaml` and `auth.yaml` stay out of git: they are added to .gitignore, and a commit is refused
while git tracks one of them.

SSH remotes use the project's own deploy key, `.ssh/id_ed25519` (made on request, kept out of git like the
secrets), with the hosts it met in `.ssh/known_hosts`: a key that lives with the project, not with the machine
(a container's home is not kept). A GIT_SSH_COMMAND set on the server wins over all of this.
"""

from __future__ import annotations

import os
import re
import shlex
import shutil
import subprocess
import tarfile
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .project import ignore_in_git

NEVER = ("secrets.yaml", "auth.yaml", ".ssh/")  # passwords, sessions, the deploy key: never in a repository
SSH_DIR = ".ssh"
SSH_KEY = "id_ed25519"
TIMEOUT = 30.0  # seconds, local commands
NETWORK_TIMEOUT = 90.0  # seconds, push and pull
MAX_MESSAGE = 2000
REMOTE_RE = re.compile(r"^(https?://|ssh://|git@|file://|/)[^\s]+$")


class GitError(Exception):
    """A git command failed: the message is what git said (or why it could not run)."""

    def __init__(self, message: str, status: int = 409) -> None:
        super().__init__(message)
        self.status = status


@dataclass
class Result:
    code: int
    out: str
    err: str


def available() -> bool:
    return shutil.which("git") is not None


def _ssh_command(root: Path) -> str:
    """ssh never asks: no password prompt, and a host met for the first time is trusted (then pinned)."""
    args = ["ssh", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=accept-new"]
    key = root / SSH_DIR / SSH_KEY
    if key.exists():
        args += ["-i", str(key), "-o", "IdentitiesOnly=yes", "-o", f"UserKnownHostsFile={key.parent / 'known_hosts'}"]
    return shlex.join(args)


def _env(root: Path) -> dict[str, str]:
    env = dict(os.environ)
    env.update(
        GIT_TERMINAL_PROMPT="0",  # no "Username for https://…": fail instead
        GIT_ASKPASS="",
        SSH_ASKPASS="",
        GIT_EDITOR="true",
        GIT_SSH_COMMAND=env.get("GIT_SSH_COMMAND") or _ssh_command(root),
        LC_ALL="C",
        GIT_OPTIONAL_LOCKS="0",  # a status reads, and writes nothing (not even the index's stat cache)
    )
    return env


def git(root: Path, *args: str, timeout: float = TIMEOUT, check: bool = True) -> Result:
    if not available():
        raise GitError("git is not installed on the server", 501)
    try:
        p = subprocess.run(
            ["git", "-C", str(root), *args], capture_output=True, text=True, timeout=timeout, env=_env(root), stdin=subprocess.DEVNULL
        )
    except subprocess.TimeoutExpired as exc:
        raise GitError(f"git {args[0]} took more than {timeout:g} s and was stopped") from exc
    except OSError as exc:
        raise GitError(f"git could not run: {exc}", 500) from exc
    res = Result(p.returncode, p.stdout, p.stderr)
    if check and res.code != 0:
        raise GitError(_said(res) or f"git {args[0]} failed (exit {res.code})")
    return res


def _said(res: Result) -> str:
    lines = [line.strip() for line in (res.err or res.out).splitlines() if line.strip()]
    # git's hints repeat what the error says, at length
    kept = [line for line in lines if not line.startswith("hint:")]
    return "\n".join(kept[-6:])


# ------------------------------------------------------------------ status


def toplevel(root: Path) -> Path | None:
    """The repository the project belongs to (its own, or a larger one), or None."""
    res = git(root, "rev-parse", "--show-toplevel", check=False)
    return Path(res.out.strip()).resolve() if res.code == 0 and res.out.strip() else None


def _branch(root: Path) -> str:
    res = git(root, "symbolic-ref", "--short", "-q", "HEAD", check=False)
    if res.code == 0:
        return res.out.strip()
    head = git(root, "rev-parse", "--short", "HEAD", check=False)
    return f"(detached at {head.out.strip()})" if head.code == 0 else ""


def _changes(root: Path) -> list[dict[str, str]]:
    out = git(root, "status", "--porcelain=v1", "-z", "--untracked-files=all", "--", ".").out
    files = []
    entries = out.split("\0")
    i = 0
    while i < len(entries):
        entry = entries[i]
        i += 1
        if len(entry) < 4:
            continue
        code, path = entry[:2], entry[3:]
        if code[0] in "RC":  # a rename: the old path follows
            i += 1
        kind = "added" if code == "??" or "A" in code else "deleted" if "D" in code else "renamed" if "R" in code else "modified"
        files.append({"path": path, "change": kind})
    top = toplevel(root)
    if top is not None and top != root.resolve():  # paths come relative to the repository: show them from the project
        prefix = root.resolve().relative_to(top).as_posix() + "/"
        for f in files:
            f["path"] = f["path"].removeprefix(prefix)
    return files


def _tracked_secrets(root: Path) -> list[str]:
    out = git(root, "ls-files", "--", *NEVER).out
    return [line for line in out.splitlines() if line]


def _ahead_behind(root: Path) -> tuple[int, int] | None:
    res = git(root, "rev-list", "--left-right", "--count", "HEAD...@{upstream}", check=False)
    if res.code != 0:
        return None
    ahead, behind = (int(x) for x in res.out.split())
    return ahead, behind


def status(root: Path) -> dict[str, Any]:
    """Everything the Version control dialog shows."""
    if not available():
        return {"available": False, "repository": False}
    top = toplevel(root)
    if top is None:
        return {"available": True, "repository": False}
    remote = git(root, "remote", "get-url", "origin", check=False)
    counts = _ahead_behind(root)
    head = git(root, "rev-parse", "HEAD", check=False)
    return {
        "available": True,
        "repository": True,
        "own": top == root.resolve(),  # False: the project is a folder of a larger repository
        "toplevel": str(top),
        "branch": _branch(root),
        "commits": head.code == 0,
        "remote": remote.out.strip() if remote.code == 0 else "",
        "upstream": counts is not None,
        "ahead": counts[0] if counts else 0,
        "behind": counts[1] if counts else 0,
        "changes": _changes(root),
        "tracked_secrets": _tracked_secrets(root),
        "ssh": shutil.which("ssh") is not None,
        "ssh_key": _public_key(root),
    }


def log(root: Path, limit: int = 30) -> list[dict[str, Any]]:
    if git(root, "rev-parse", "HEAD", check=False).code != 0:
        return []  # no commit yet
    out = git(root, "log", f"-n{limit}", "--format=%H%x1f%an%x1f%at%x1f%s%x1e", "--", ".").out
    rows = []
    for rec in out.split("\x1e"):
        parts = rec.strip().split("\x1f")
        if len(parts) == 4:
            sha, author, at, subject = parts
            rows.append({"sha": sha, "short": sha[:7], "author": author, "time": int(at), "subject": subject})
    return rows


# ------------------------------------------------------------------ changes


def keep_secrets_out(root: Path) -> None:
    for name in NEVER:
        ignore_in_git(root, name)


def init(root: Path) -> dict[str, Any]:
    if toplevel(root) is not None:
        raise GitError("the project is already in a git repository")
    keep_secrets_out(root)
    # git's own default is still "master" where nobody chose: "main", unless the machine says otherwise
    chosen = git(root, "config", "--get", "init.defaultBranch", check=False).out.strip()
    git(root, *([] if chosen else ["-c", "init.defaultBranch=main"]), "init", "-q")
    return status(root)


def _identity(root: Path, user: str) -> list[str]:
    """`-c user.name=… -c user.email=…` when git has none configured: the Wirefly account commits."""
    args = []
    if not git(root, "config", "user.name", check=False).out.strip():
        args += ["-c", f"user.name={user or 'Wirefly'}"]
    if not git(root, "config", "user.email", check=False).out.strip():
        safe = re.sub(r"[^A-Za-z0-9._-]", "", user) or "wirefly"
        args += ["-c", f"user.email={safe}@wirefly.local"]
    return args


def commit(root: Path, message: str, user: str = "") -> dict[str, Any]:
    """Commit every change of the project folder. Nothing to commit: GitError."""
    message = message.strip()
    if not message:
        raise GitError("write a message: what changed, and why", 422)
    if len(message) > MAX_MESSAGE:
        raise GitError(f"a message of {MAX_MESSAGE} characters at most", 422)
    if toplevel(root) is None:
        raise GitError("the project is not in a git repository yet", 409)
    keep_secrets_out(root)
    tracked = _tracked_secrets(root)
    if tracked:
        raise GitError(
            f"git tracks {', '.join(tracked)}, which hold passwords: remove it from the repository first "
            f"(git rm --cached {' '.join(tracked)}) and commit that"
        )
    git(root, "add", "-A", "--", ".")
    if not git(root, "diff", "--cached", "--name-only", "--", ".").out.strip():
        raise GitError("nothing to commit: the project is as in the last commit")
    git(root, *_identity(root, user), "commit", "-q", "-m", message, "--", ".")
    return log(root, 1)[0]


def set_remote(root: Path, url: str) -> dict[str, Any]:
    url = url.strip()
    if url and not REMOTE_RE.match(url):
        raise GitError("a remote is an URL (https://…, ssh://…, git@host:path) or a folder path", 422)
    if toplevel(root) is None:
        raise GitError("the project is not in a git repository yet")
    has = git(root, "remote", "get-url", "origin", check=False).code == 0
    if not url:
        if has:
            git(root, "remote", "remove", "origin")
    elif has:
        git(root, "remote", "set-url", "origin", url)
    else:
        git(root, "remote", "add", "origin", url)
    return status(root)


def _public_key(root: Path) -> str:
    pub = root / SSH_DIR / f"{SSH_KEY}.pub"
    return pub.read_text(encoding="utf-8").strip() if pub.exists() else ""


def ssh_key(root: Path) -> dict[str, Any]:
    """Make the project's deploy key (once): its public half goes to the git server, with write access."""
    if toplevel(root) is None:
        raise GitError("the project is not in a git repository yet")
    keep_secrets_out(root)
    key = root / SSH_DIR / SSH_KEY
    if not key.exists():
        if shutil.which("ssh-keygen") is None:
            raise GitError("ssh is not installed on the server running Wirefly (ssh-keygen not found)", 501)
        key.parent.mkdir(mode=0o700, exist_ok=True)
        res = subprocess.run(
            ["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", f"wirefly@{root.resolve().name}", "-f", str(key)],
            capture_output=True,
            text=True,
            timeout=TIMEOUT,
            stdin=subprocess.DEVNULL,
            check=False,
        )
        if res.returncode != 0:
            raise GitError(f"ssh-keygen failed: {(res.stderr or res.stdout).strip()}", 500)
    return status(root)


def _ready_for_network(st: dict[str, Any]) -> None:
    if not st["repository"] or not st["remote"]:
        raise GitError("set a remote (origin) first")
    if not re.match(r"^(https?|file)://|^/", st["remote"]) and not st["ssh"]:
        raise GitError("the remote is reached over SSH, and ssh is not installed on the server running Wirefly", 501)


def push(root: Path) -> dict[str, Any]:
    st = status(root)
    _ready_for_network(st)
    if not st["commits"]:
        raise GitError("nothing to push: commit first")
    try:
        git(root, "push", "-u", "origin", "HEAD", timeout=NETWORK_TIMEOUT)
    except GitError as exc:
        if "hash algorithm" not in str(exc):
            raise
        mine = git(root, "rev-parse", "--show-object-format", check=False).out.strip() or "sha1"
        other = "sha256" if mine == "sha1" else "sha1"
        raise GitError(
            f"the remote repository stores its commits in {other.upper()}, this one in {mine.upper()}: git cannot push "
            f"from one to the other. Make the remote again in {mine.upper()} (GitHub's default), or start this "
            f"repository again in {other.upper()}."
        ) from exc
    return status(root)


def export(root: Path, rev: str, into: Path) -> None:
    """The flow files of the project as they were at `rev`, written in the folder `into`."""
    there = git(root, "ls-tree", "--name-only", "-z", rev).out.split("\0")
    names = [n for n in ("wirefly.yaml", "flows", "subflows") if n in there]
    if not names:
        return
    with tempfile.TemporaryDirectory() as tmp:
        tar = Path(tmp) / "flows.tar"
        git(root, "archive", "--format=tar", "-o", str(tar), rev, "--", *names)
        try:
            with tarfile.open(tar) as t:
                t.extractall(into, filter="data")  # no link nor path out of the folder: it may come from a remote
        except (tarfile.TarError, OSError) as exc:
            raise GitError(f"the files of {rev} could not be read: {exc}") from exc


def fetch(root: Path) -> tuple[dict[str, Any], str, str]:
    """Learn the remote's commits, without bringing them. The status, the commit both sides share, the remote's last."""
    st = status(root)
    _ready_for_network(st)
    if not st["commits"]:
        raise GitError("commit first: there is nothing to compare the remote with")
    git(root, "fetch", "-q", "origin", timeout=NETWORK_TIMEOUT)
    remote = "@{upstream}" if git(root, "rev-parse", "-q", "--verify", "@{upstream}", check=False).code == 0 else f"origin/{st['branch']}"
    theirs = git(root, "rev-parse", "--verify", remote).out.strip()
    base = git(root, "merge-base", "HEAD", theirs, check=False).out.strip()
    if not base:
        raise GitError("the remote's history has nothing in common with this one")
    return status(root), base, theirs


def files_between(root: Path, a: str, b: str) -> list[dict[str, str]]:
    """The project's files that differ from one commit to another."""
    out = git(root, "diff", "--name-status", "--no-renames", "--relative", "-z", a, b, "--", ".").out.split("\0")
    kinds = {"A": "added", "D": "deleted"}
    return [{"path": path, "change": kinds.get(code, "modified")} for code, path in zip(out[::2], out[1::2], strict=False)]


def pull(root: Path) -> dict[str, Any]:
    """Bring the remote's commits (fast-forward only: no merge made on the server). The caller reloads the flows."""
    st = status(root)
    _ready_for_network(st)
    if st["changes"]:
        raise GitError("commit the changes first: a pull needs a clean project")
    if st["upstream"]:
        git(root, "pull", "--ff-only", "-q", timeout=NETWORK_TIMEOUT)
    else:
        branch = st["branch"]
        git(root, "fetch", "-q", "origin", timeout=NETWORK_TIMEOUT)
        git(root, "merge", "--ff-only", "-q", f"origin/{branch}")
        git(root, "branch", "--set-upstream-to", f"origin/{branch}", check=False)
    return status(root)
