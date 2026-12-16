"""tests/test_updates.py: the update engine (ytmusic_cli/updates.py) and the `update` command.

Run as your normal account (not root), from the project folder:
    python tests/test_updates.py

Plain script in the tests/test_14_speed.py style: one PASS/FAIL line per check, exit 0 only if
every check passed. Each run builds, inside the project folder (not /tmp: the update refuses a
folder other accounts can change), a "server" (a bare repo), a release folder that commits to it
with ssh-signed commits, and an installed copy cloned from it. Nothing real is fetched or changed.
Needs git and ssh-keygen in /usr/bin or /usr/local/bin.

Checks:
  1. the module never imports the window
  2. versions: parsing and order
  3. the gates: changed tracked file, untracked file, wrong branch, world-writable folder,
     top-level venv/.venv links let through but deeper ones, the venv folder itself, and any
     other symlink still refused, missing signers file
  4. check(): up to date; a newer signed version; unsigned, unknown key, OpenPGP key, older version, same
     version, diverged copy, a forged OpenPGP signature header; .git/config's origin and GIT_* variables
     are ignored
  5. apply_update(): installs exactly the commit that was checked even after the server moved on;
     a planted hook is not run; dry run, the lock, a running downloader and a changed copy refuse;
     a failing install.py is rolled back
  6. timeouts are enforced for a silent and for a chatty program
  7. the `update` command: exit codes, --json, no terminal
"""
import argparse
import contextlib
import fcntl
import io
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if not (ROOT / "ytmusic_cli").is_dir():
    sys.exit(f"{ROOT} does not hold ytmusic_cli/")
if os.getuid() == 0:
    sys.exit("Run this as your normal account, not root (the ownership check needs it).")
sys.path.insert(0, str(ROOT))

SCRATCH = Path(tempfile.mkdtemp(prefix=".tupd-", dir=ROOT)).resolve()
GPG_HOMES: list[Path] = []   # short-lived keyrings made by make_pgp_key; stopped and removed at the end
RESULTS: list[bool] = []
GIT = ["git", "-c", "user.email=t@e.st", "-c", "user.name=T", "-c", "init.defaultBranch=main",
       "-c", "gpg.format=ssh", "-c", "commit.gpgsign=false"]


def check(label: str, ok: bool, detail: object = "") -> None:
    """Print PASS/FAIL for one check and record it."""
    RESULTS.append(bool(ok))
    print(f"  {'PASS' if ok else 'FAIL'}  {label}" + (f"  ({detail})" if detail and not ok else ""))


def git(cwd: Path, *args: str) -> str:
    """Run a test-side git command (with the normal environment) and return its output."""
    return subprocess.run([*GIT, *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def make_key(name: str) -> Path:
    """A fresh ed25519 key pair in the scratch folder; returns the private key's path."""
    key = SCRATCH / name
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", name, "-f", str(key)], check=True)
    return key


GOOD_KEY = make_key("good")
OTHER_KEY = make_key("other")
SIGNERS = f"release@test namespaces=\"git\" {(SCRATCH / 'good.pub').read_text().split(' ')[0]} " \
          f"{(SCRATCH / 'good.pub').read_text().split(' ')[1]}\n"
SERVER = SCRATCH / "server.git"
RELEASE = SCRATCH / "release"
INSTALL_PY = """import pathlib, sys
here = pathlib.Path(__file__).resolve().parent
runs = here / "install-runs"
runs.write_text(runs.read_text() + "x" if runs.exists() else "x")
code = here / "install-exit"
sys.exit(int(code.read_text()) if code.exists() else 0)
"""


def make_pgp_key() -> str | None:
    """A fresh OpenPGP key in a scratch keyring (GNUPGHOME set to it); its fingerprint, or None without gpg."""
    if shutil.which("gpg") is None:
        return None
    # A SHORT folder under /tmp, not inside SCRATCH: gpg-agent puts its sockets in GNUPGHOME, and a socket path
    # over about 100 characters does not work (a Mac runner's checkout path is already over half of that).
    home = Path(tempfile.mkdtemp(prefix="g", dir="/tmp"))
    GPG_HOMES.append(home)
    os.environ["GNUPGHOME"] = str(home)
    command = ["gpg", "--batch", "-q", "--passphrase", "", "--quick-gen-key", "Other <o@th.er>",
               "ed25519", "sign", "never"]
    for attempt in (1, 2):   # a cold gpg-agent can be slow to start on a busy machine; one more try is cheap
        made = subprocess.run(command, capture_output=True, text=True, timeout=120)
        if made.returncode == 0:
            break
        subprocess.run(["gpgconf", "--kill", "all"], capture_output=True, timeout=30)
    else:   # say what gpg said: a bare exit status hid the cause once (review: no silent errors)
        raise RuntimeError(f"gpg could not make the throw-away key (exit {made.returncode}, GNUPGHOME {home}): "
                           f"{made.stderr.strip()[-600:]}")
    listing = subprocess.run(["gpg", "--list-keys", "--with-colons"], check=True, capture_output=True,
                             text=True).stdout
    return next(line.split(":")[9] for line in listing.splitlines() if line.startswith("fpr:"))


def release(version: str, *, key: Path | str | None = GOOD_KEY, note: str = "") -> str:
    """Commit `version` in the release folder, push it, return its id.

    `key`: a Path signs with that ssh key, a str with that OpenPGP fingerprint, None leaves it unsigned.
    """
    (RELEASE / "ytmusic_cli" / "constants.py").write_text(f'__version__ = "{version}_Linux"\n# {note}\n')
    git(RELEASE, "add", ".")
    if isinstance(key, str):
        sign = ["-c", "gpg.format=openpgp", "-c", f"user.signingkey={key}", "commit", "-S"]
    else:
        sign = ["-c", f"user.signingkey={key}", "commit", "-S"] if key else ["commit"]
    git(RELEASE, *sign, "-qm", f"release {version} {note}")
    git(RELEASE, "push", "-q", str(SERVER), "HEAD:main")
    return git(RELEASE, "rev-parse", "HEAD")


def fresh_copy(name: str = "copy") -> Path:
    """An installed copy cloned from the server, as a user would have it."""
    copy = SCRATCH / name
    if copy.exists():
        shutil.rmtree(copy)
    git(SCRATCH, "clone", "-q", str(SERVER), str(copy))
    return copy


def copy_at(rev: str, name: str = "copy") -> Path:
    """A fresh copy moved back to commit `rev` (an installed copy that is behind)."""
    copy = fresh_copy(name)
    git(copy, "reset", "-q", "--hard", rev)
    return copy


def head(repo: Path) -> str:
    """The copy's current commit."""
    return git(repo, "rev-parse", "HEAD")


try:
    print("1. the update module does not import the window")
    before = set(sys.modules)
    from ytmusic_cli import updates
    loaded = set(sys.modules) - before
    gui = [m for m in loaded if m.split(".")[0] in ("PySide6", "shiboken6", "ytmusic_gui")]
    check("ytmusic_cli.updates loads no PySide6, shiboken6 or ytmusic_gui", not gui, ", ".join(gui))
    check("updates.py names no ytmusic_gui module (it is copied as-is to the Mac)",
          "ytmusic_gui" not in (ROOT / "ytmusic_cli" / "updates.py").read_text())

    print("2. versions")
    v = updates.parse_version
    check("14.4.9_Linux reads as 14.4.9", v("14.4.9_Linux") == (14, 4, 9))
    check("garbage is None", v("not a version") is None)
    check("1.2.10 > 1.2.9 (numbers, not text)", v("1.2.10") > v("1.2.9"))
    check("<= and >= work", v("1.2.3") <= v("1.2.3") and v("1.3.0") >= v("1.2.9"))

    # The server, the release folder and the first release.
    git(SCRATCH, "init", "-q", "--bare", str(SERVER))
    (RELEASE / "ytmusic_cli").mkdir(parents=True)
    (RELEASE / "update-signers").write_text(SIGNERS)
    (RELEASE / "install.py").write_text(INSTALL_PY)
    (RELEASE / ".gitignore").write_text("install-runs\ninstall-exit\n")
    git(RELEASE, "init", "-q")
    first = release("15.0.2")
    SOURCE = updates.UpdateSource(str(SERVER), "main", "update-signers")
    updates._downloader_running = lambda: False   # a downloader running on this machine must not matter

    def status_of(copy: Path) -> "updates.UpdateStatus":
        """check() on `copy` against the test server."""
        return updates.check(copy, source=SOURCE)

    print("3. the gates")
    copy = fresh_copy()
    (copy / "ytmusic_cli" / "constants.py").write_text('__version__ = "15.4.5_Linux"\n# edited\n')
    s = status_of(copy)
    check("a changed tracked file blocks", s.blocked_reason is not None and "uncommitted" in s.blocked_reason,
          s.blocked_reason)
    check("... and names the file, so a log says what to commit", "ytmusic_cli/constants.py" in (s.blocked_reason or ""),
          s.blocked_reason)
    copy = fresh_copy()
    (copy / "install.py").chmod(0o755)   # a changed MODE only (what install.py does to the launcher)
    s = status_of(copy)
    check("a file mode changed on its own blocks too, naming the file",
          s.blocked_reason is not None and "install.py" in s.blocked_reason, s.blocked_reason)
    copy = fresh_copy()
    (copy / ".DS_Store").write_text("finder\n")
    s = status_of(copy)
    check("an untracked file does not block", s.blocked_reason is None, s.blocked_reason)
    git(copy, "checkout", "-q", "-b", "feature")
    s = status_of(copy)
    check("the wrong branch blocks", s.blocked_reason is not None and "'main'" in s.blocked_reason, s.blocked_reason)
    copy = fresh_copy()
    (copy / "ytmusic_cli").chmod(0o777)
    s = status_of(copy)
    check("a folder others can write blocks, and is named",
          s.blocked_reason is not None and "another account" in s.blocked_reason
          and str(copy / "ytmusic_cli") in s.blocked_reason, s.blocked_reason)
    (copy / "ytmusic_cli").chmod(0o755)
    (copy / ".git" / "hooks").chmod(0o777)
    s = status_of(copy)
    check("a .git folder others can write blocks", s.blocked_reason is not None and ".git" in s.blocked_reason,
          s.blocked_reason)
    # Python venvs hold links by design (lib64 -> lib); only top-level venv/.venv are let through.
    def make_venv(where: Path) -> Path:
        """A minimal venv-like folder at `where` with the standard lib64 -> lib link."""
        (where / "lib").mkdir(parents=True)
        (where / "lib64").symlink_to("lib")
        return where
    for name in ("venv", ".venv"):
        copy = fresh_copy()
        make_venv(copy / name)
        s = status_of(copy)
        check(f"a top-level {name}/ with its lib64 link does not block", s.blocked_reason is None, s.blocked_reason)
    copy = fresh_copy()
    make_venv(copy / "ytmusic_cli" / "venv")
    s = status_of(copy)
    check("a venv/ deeper in the tree is walked: its link blocks",
          s.blocked_reason is not None and "symlink" in s.blocked_reason
          and str(copy / "ytmusic_cli" / "venv" / "lib64") in s.blocked_reason, s.blocked_reason)
    copy = fresh_copy()
    make_venv(copy / "venv")
    (copy / "ytmusic_cli" / "planted.py").symlink_to(copy / "install.py")
    s = status_of(copy)
    check("a symlink elsewhere still blocks next to a venv/, and is named",
          s.blocked_reason is not None and "symlink" in s.blocked_reason
          and "planted.py" in s.blocked_reason, s.blocked_reason)
    copy = fresh_copy()
    (copy / "launcher.py").symlink_to(copy / "install.py")
    s = status_of(copy)
    check("a symlinked file at the top of the folder still blocks",
          s.blocked_reason is not None and "symlink" in s.blocked_reason and "launcher.py" in s.blocked_reason,
          s.blocked_reason)
    copy = fresh_copy()
    make_venv(SCRATCH / "elsewhere-venv")
    (copy / "venv").symlink_to(SCRATCH / "elsewhere-venv")
    s = status_of(copy)
    check("a venv that is itself a symlink blocks", s.blocked_reason is not None and "symlink" in s.blocked_reason
          and str(copy / "venv") in s.blocked_reason, s.blocked_reason)
    shutil.rmtree(SCRATCH / "elsewhere-venv")
    copy = fresh_copy()
    make_venv(copy / "venv").chmod(0o777)
    s = status_of(copy)
    check("a venv/ folder others can write blocks", s.blocked_reason is not None and "another account" in s.blocked_reason
          and str(copy / "venv") in s.blocked_reason, s.blocked_reason)
    (copy / "venv").chmod(0o755)
    copy = fresh_copy()
    (copy / "venv").write_text("not a folder\n")
    (copy / "venv").chmod(0o666)
    s = status_of(copy)
    check("a file named venv is judged in full (others can write it: blocks)",
          s.blocked_reason is not None and "another account" in s.blocked_reason, s.blocked_reason)
    copy = fresh_copy()
    (copy / "update-signers").unlink()
    s = status_of(copy)
    check("a missing signers file blocks", s.blocked_reason is not None and "update-signers" in s.blocked_reason,
          s.blocked_reason)
    check("a local refusal fetches nothing", not any("fetch" in line for line in s.log), s.log)

    print("4. check()")
    copy = fresh_copy()
    s = status_of(copy)
    check("up to date: not behind, not blocked", not s.behind and s.blocked_reason is None, s)
    newer = release("15.0.3")
    s = status_of(copy)
    check("a newer signed version is offered", s.behind and s.blocked_reason is None and s.commit == newer, s)
    check("current and latest come from git", (s.current, s.latest) == ((15, 0, 2), (15, 0, 3)), s)
    git(copy, "remote", "set-url", "origin", str(SCRATCH / "nowhere"))
    os.environ["GIT_DIR"] = str(SCRATCH / "nowhere")
    try:
        s = status_of(copy)
    finally:
        del os.environ["GIT_DIR"]
    check("origin in .git/config and GIT_DIR in the environment are ignored", s.behind and s.commit == newer, s)

    release("15.0.4", key=None)
    s = status_of(copy_at(first))
    check("an unsigned newest commit is refused", not s.behind and s.blocked_reason is not None
          and "not signed" in s.blocked_reason, s.blocked_reason)
    release("15.0.5", key=OTHER_KEY)
    s = status_of(copy_at(first))
    check("a commit signed by an unknown key is refused", not s.behind and s.blocked_reason is not None
          and "not signed" in s.blocked_reason, s.blocked_reason)
    pgp = make_pgp_key()
    if pgp is None:
        print("  SKIP  OpenPGP-signed commit (no gpg)")
    else:
        pgp_commit = release("15.0.5", key=pgp, note="openpgp")
        plain = subprocess.run(["git", "-c", "gpg.format=ssh", "-c",
                                f"gpg.ssh.allowedSignersFile={SCRATCH / 'nowhere'}", "verify-commit", pgp_commit],
                               cwd=RELEASE, capture_output=True)
        check("(setup) plain verify-commit accepts the OpenPGP commit, so the next check means something",
              plain.returncode == 0, plain.stderr)
        s = status_of(copy_at(first))
        check("a commit signed by an OpenPGP key in your own keyring is refused",
              not s.behind and s.blocked_reason is not None and "not signed" in s.blocked_reason, s.blocked_reason)
    heads = updates._signature_headers
    check("signature headers: one ssh gpgsig is read",
          heads("tree t\ngpgsig -----BEGIN SSH SIGNATURE-----\n abc\n -----END SSH SIGNATURE-----\n\nmsg")
          == [("gpgsig", "-----BEGIN SSH SIGNATURE-----")])
    check("signature headers: a gpgsig-sha256 and a PGP one are both seen",
          heads("tree t\ngpgsig -----BEGIN SSH SIGNATURE-----\n a\ngpgsig-sha256 -----BEGIN PGP SIGNATURE-----\n"
                " b\n\ngpgsig in the message") == [("gpgsig", "-----BEGIN SSH SIGNATURE-----"),
                                                    ("gpgsig-sha256", "-----BEGIN PGP SIGNATURE-----")])
    # A commit whose signature header is OpenPGP must be refused before git (and gpg) are asked.
    signed = release("15.0.5", note="to forge")
    raw = git(RELEASE, "cat-file", "commit", signed)
    pgp = raw.replace("-----BEGIN SSH SIGNATURE-----", "-----BEGIN PGP SIGNATURE-----", 1)
    forged = subprocess.run([*GIT, "hash-object", "-t", "commit", "-w", "--stdin"], cwd=RELEASE, input=pgp + "\n",
                            check=True, capture_output=True, text=True).stdout.strip()
    git(RELEASE, "push", "-q", "-f", str(SERVER), f"{forged}:refs/heads/main")
    s = status_of(copy_at(first))
    check("a commit with an OpenPGP signature header is refused", not s.behind and s.blocked_reason is not None
          and "not signed" in s.blocked_reason, s.blocked_reason)
    check("the updater's git cannot start gpg or gpgsm",
          all(f"{key}={os.devnull}" in updates._Git(copy, SOURCE).prefix
              for key in ("gpg.program", "gpg.openpgp.program", "gpg.x509.program")))
    git(RELEASE, "reset", "-q", "--hard", signed)
    git(RELEASE, "push", "-q", "-f", str(SERVER), "HEAD:main")
    ahead = fresh_copy()
    release("15.0.1", note="rollback")
    s = status_of(ahead)
    check("an older version is refused", s.blocked_reason is not None and "older" in s.blocked_reason,
          s.blocked_reason)
    ahead = fresh_copy()
    release("15.0.1", note="same version")
    s = status_of(ahead)
    check("new commits with the same version: up to date, not blocked", not s.behind and s.blocked_reason is None, s)
    release("15.0.6")
    git(ahead, "commit", "-q", "--allow-empty", "-m", "local work")
    s = status_of(ahead)
    check("a copy with its own commits is refused (no fast-forward)", s.blocked_reason is not None
          and "fast-forward" in s.blocked_reason, s.blocked_reason)

    print("5. apply_update()")
    copy = copy_at(first)
    s = status_of(copy)
    lines: list[str] = []
    check("dry run: exits 0", updates.apply_update(s, log=lines.append, dry_run=True) == 0, lines)
    check("dry run: changes nothing", head(copy) == first and not (copy / "install-runs").exists())

    held = os.open(copy / ".git" / updates.LOCK_NAME, os.O_RDWR | os.O_CREAT, 0o600)
    fcntl.flock(held, fcntl.LOCK_EX)
    try:
        code = updates.apply_update(s, log=lines.append)
    finally:
        os.close(held)
    check("a second update at the same time is refused (2)", code == 2 and head(copy) == first, code)
    updates._downloader_running = lambda: True
    code = updates.apply_update(s, log=lines.append)
    updates._downloader_running = lambda: False
    check("a running downloader refuses (2)", code == 2 and head(copy) == first, code)

    release("15.0.7")                                         # the server moves on after the check
    hook = copy / ".git" / "hooks" / "post-merge"
    hook.write_text(f"#!/bin/sh\ntouch {SCRATCH / 'hook-ran'}\n")
    hook.chmod(0o700)
    lines.clear()
    code = updates.apply_update(s, log=lines.append)
    check("install: exits 0", code == 0, "\n".join(lines[-8:]))
    check("install: exactly the checked commit, not the server's newer one", head(copy) == s.commit,
          (head(copy), s.commit))
    check("install: install.py ran once", (copy / "install-runs").read_text() == "x")
    check("install: the planted post-merge hook did not run", not (SCRATCH / "hook-ran").exists())
    check("install: the same status cannot be applied twice (2)", updates.apply_update(s, log=lines.append) == 2)

    copy = copy_at(first, "copy2")
    s = status_of(copy)
    git(copy, "commit", "-q", "--allow-empty", "-m", "moved after the check")
    check("a copy that changed after the check is refused (2)", updates.apply_update(s, log=lines.append) == 2)

    copy = copy_at(first, "copy3")
    s = status_of(copy)
    (copy / "install-exit").write_text("1")
    lines.clear()
    code = updates.apply_update(s, log=lines.append)
    check("a failing install.py: exits 3", code == 3, code)
    check("a failing install.py: the folder is back on the old commit", head(copy) == first)
    check("a failing install.py: install.py ran again to restore the libraries",
          (copy / "install-runs").read_text() == "xx")

    print("6. timeouts")
    for label, program in (("silent", "import time; time.sleep(30)"),
                           ("chatty", "import time\nwhile True: print('x', flush=True); time.sleep(0.01)")):
        started = time.monotonic()
        try:
            updates._run([sys.executable, "-c", program], cwd=SCRATCH, timeout=1, log=lambda _l: None)
            stopped = False
        except updates.UpdateFailed:
            stopped = True
        check(f"a {label} program is stopped at its timeout", stopped and time.monotonic() - started < 8,
              f"{time.monotonic() - started:.1f} s")

    print("6b. a file deleted while the repository is checked")
    # Found on a Mac CI run: git's background maintenance removed .git/objects/maintenance.lock between the
    # walk listing it and reading it, and the whole update check crashed. What is gone is skipped now.
    import types
    from ytmusic_cli import constants as ytm_constants
    walk = SCRATCH / "walk"
    (walk / "sub").mkdir(parents=True)
    for name in ("gone.lock", "kept.txt"):
        (walk / name).write_text("x")
    (walk / "sub" / "inner.txt").write_text("x")
    real_os = ytm_constants.os

    def walk_with(gone_names, refuse_names=()):
        """_library_problem(walk) while entries named in gone_names vanish after being listed."""
        def lstat(path, *a, **k):
            if Path(path).name in gone_names:
                raise FileNotFoundError(2, "No such file or directory", str(path))
            if Path(path).name in refuse_names:
                raise PermissionError(13, "Permission denied", str(path))
            return real_os.lstat(path, *a, **k)

        def scandir(path):
            if Path(path).name in gone_names:
                raise FileNotFoundError(2, "No such file or directory", str(path))
            return real_os.scandir(path)
        ytm_constants.os = types.SimpleNamespace(getuid=real_os.getuid, lstat=lstat, scandir=scandir)
        try:
            return ytm_constants._library_problem(walk), None
        except OSError as exc:
            return None, exc
        finally:
            ytm_constants.os = real_os
    found, err = walk_with({"gone.lock"})
    check("a file that vanishes during the walk is skipped, not a crash", found is None and err is None, err)
    found, err = walk_with({"sub"})
    check("a folder that vanishes during the walk is skipped, not a crash", found is None and err is None, err)
    found, err = walk_with({"walk"})
    check("a folder that is gone before the walk starts: nothing to judge, no crash", found is None and err is None, err)
    (walk / "sub" / "inner.txt").chmod(0o666)   # in a subfolder: walked after every top-level entry
    found, err = walk_with({"gone.lock"})
    check("... and the walk still goes on: a file others can write after the vanished one is still found",
          found is not None and found[0].name == "inner.txt" and "another account" in found[1], found or err)
    (walk / "sub" / "inner.txt").chmod(0o600)
    found, err = walk_with(set(), refuse_names={"kept.txt"})
    check("any other error reading an entry is still raised (only 'it is gone' is skipped)",
          isinstance(err, PermissionError), err)

    print("7. the `update` command")
    from ytmusic_cli import commands_update
    from ytmusic_cli.constants import YTMusicWrapperError

    def run_cmd(status: "updates.UpdateStatus", *, apply_code: int = 0, json: bool = False,
                tty: bool = True, **flags: bool) -> tuple[object, str, int]:
        """Run _cmd_update with check/apply replaced; returns (exit code or error, stdout, apply calls)."""
        calls = {"n": 0}

        def fake_apply(_status, *, log, dry_run=False):  # noqa: ARG001
            calls["n"] += 1
            return apply_code
        args = argparse.Namespace(**{"check": False, "dry_run": False, "yes": False, **flags})
        saved = (updates.check, updates.apply_update, sys.stdin, commands_update._confirm_update)
        updates.check = lambda **_kw: status
        updates.apply_update = fake_apply
        sys.stdin = io.StringIO("") if not tty else sys.stdin
        if tty:
            commands_update._confirm_update = lambda _s, yes: True
        out = io.StringIO()
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
                result: object = commands_update._cmd_update(args, json)
        except YTMusicWrapperError as exc:
            result = exc
        finally:
            updates.check, updates.apply_update, sys.stdin, commands_update._confirm_update = saved
        return result, out.getvalue(), calls["n"]

    base = updates.UpdateStatus(SCRATCH, SOURCE, current=(15, 0, 2), latest=(15, 0, 3), head="a" * 40,
                                commit="b" * 40, behind=True)
    import dataclasses
    blocked = dataclasses.replace(base, behind=False, blocked_reason="a gate")
    current = dataclasses.replace(base, behind=False)
    check("--check, update waiting: exit 10, nothing installed", run_cmd(base, check=True)[::2] == (10, 0))
    check("--check, up to date: exit 0", run_cmd(current, check=True)[0] == 0)
    check("blocked: exit 2", run_cmd(blocked)[0] == 2)
    check("install ok: exit 0", run_cmd(base)[::2] == (0, 1))
    check("install failed: exit 3", run_cmd(base, apply_code=3)[0] == 3)
    result, out, calls = run_cmd(base, json=True, check=True)
    import json as _json
    check("--json --check: one JSON object on stdout, exit 10",
          result == 10 and _json.loads(out)["exit"] == 10 and calls == 0, out)
    check("--json without --check/--yes is an error, not a prompt",
          isinstance(run_cmd(base, json=True)[0], YTMusicWrapperError))
    check("no terminal and no --yes: an error that names --yes, nothing installed",
          isinstance(run_cmd(base, tty=False)[0], YTMusicWrapperError) and run_cmd(base, tty=False)[2] == 0)
    check("no terminal with --yes: installs", run_cmd(base, tty=False, yes=True)[::2] == (0, 1))

finally:
    for _home in GPG_HOMES:   # stop the agent first, or it keeps running on a folder that is gone
        subprocess.run(["gpgconf", "--kill", "all"], capture_output=True, env={**os.environ, "GNUPGHOME": str(_home)})
        shutil.rmtree(_home, ignore_errors=True)
    shutil.rmtree(SCRATCH, ignore_errors=True)

print()
if all(RESULTS):
    print(f"ALL {len(RESULTS)} CHECKS PASSED")
else:
    print(f"{RESULTS.count(False)} OF {len(RESULTS)} CHECKS FAILED")
    sys.exit(1)
