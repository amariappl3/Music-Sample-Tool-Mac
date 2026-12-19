"""ytmusic_cli/updates.py: checking for and applying an update from git.

Overview: Beginner Guide, chapter "ytmusic_cli/updates.py".

The one place updates are decided. The `update` command (cli._cmd_update) and the window's Update
button (through services.check_updates and services.apply_update) both call check() and then
apply_update(). Nothing here imports the window, prompts, or prints: every line goes to `log`.

How an update works:
  1. check() runs the safety gates (not root, the package folder safe, on the update branch, no
     changed tracked files), then fetches ONE branch from the fixed address in constants.py
     (UPDATE_URL, never .git/config's `origin`) into a private ref, and records that commit.
  2. The commit is offered only when it has a newer version, your copy is an ancestor of it (a
     fast-forward), and it is signed by a key in the signers file of the copy already installed:
     exactly one signature, an ssh one (an OpenPGP or X.509 signature is refused, never checked
     against your gpg keyring).
  3. apply_update() takes a lock, re-runs the gates, refuses while the background downloader is
     running, checks the signature again, fast-forwards to exactly the recorded commit (no second
     fetch), confirms HEAD is that commit with the version that was offered, and runs install.py.
     If install.py fails, the tree is put back to the commit it was on and install.py runs again.

Git is run by its full path (hardening._resolve_tool), with git's own environment variables
removed, the system and user git settings ignored, hooks and fsmonitor off, submodules off, and
only the one protocol the update address needs. Only an ssh signature is accepted: gpg and gpgsm
cannot run (they are set to /dev/null), so the user's own OpenPGP or X.509 keyring can never vouch
for an update. Every program run here has a timeout that is really enforced, and no input (it
cannot sit at a password prompt).

Outcomes: UpdateBlocked (a gate refused; nothing changed) and UpdateFailed (something broke) are
YTMusicWrapperError, so cli.main prints them cleanly. apply_update() returns 0 / 2 / 3.
"""

from __future__ import annotations

import contextlib
import fcntl
import os
import re
import signal
import stat
import subprocess  # nosec B404 - git, ssh-keygen and install.py only; list arguments, never a shell
import sys
import threading
import time
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Callable, Iterator, NamedTuple, Optional

from . import constants
from .constants import YTMusicWrapperError, _library_problem, _others_can_write
from .hardening import _resolve_tool, _safe_terminal_text

Log = Callable[[str], None]

#: Seconds. Each one is enforced: the program is killed when it runs over.
GIT_TIMEOUT = 30
FETCH_TIMEOUT = 120
INSTALL_TIMEOUT = 900  # install.py may build .venv from scratch

#: The private ref check() fetches into; apply_update() merges the commit recorded from it.
CANDIDATE_REF = "refs/ytmusic-update/candidate"

#: Lock file in the git folder, so the command and the window cannot update at the same time.
LOCK_NAME = "ytmusic-update.lock"

#: Freeze attack (review I1): someone who controls the network or the repository can keep serving an
#: old, validly signed release. check() warns when the newest SIGNED commit on the branch is older than
#: this many days, or when none of the newest _STALE_SEARCH commits is signed. Only a signed commit's date
#: counts: the signature covers it, so an unsigned commit with today's date cannot hide an old release.
STALE_AFTER_DAYS = 180
_STALE_SEARCH = 20

_VERSION_RE = re.compile(r"(\d+)\.(\d+)\.(\d+)")
_VERSION_LINE_RE = re.compile(r'^__version__\s*=\s*"([^"\n]+)"', re.M)
_SHA_RE = re.compile(r"\A[0-9a-f]{40}(?:[0-9a-f]{24})?\Z")


class UpdateError(YTMusicWrapperError):
    """Base class for anything that prevents or breaks an update."""


class UpdateBlocked(UpdateError):
    """A safety gate refused. Nothing was changed."""


class UpdateFailed(UpdateError):
    """A step failed or timed out. The message says what state the folder was left in."""


class Version(NamedTuple):
    """A release number, major.minor.patch. Tuples compare in the right order."""

    major: int
    minor: int
    patch: int

    def __str__(self) -> str:
        """The usual dotted form, for messages.

        Called by: Python's built-in str, through f-strings, wherever a Version is shown: _text, check,
        apply_update, _confirm_update and MainWindow._update_checked (no direct call).
        """
        return f"{self.major}.{self.minor}.{self.patch}"


def parse_version(text: str) -> Optional[Version]:
    """The first X.Y.Z in `text` ("14.4.9_Linux" -> 14.4.9; a fixed example, so a version bump leaves it alone), or None.

    Called by: _version_at().
    """
    match = _VERSION_RE.search(text)
    return Version(*map(int, match.groups())) if match else None


@dataclass(frozen=True)
class UpdateSource:
    """Where updates come from. The real one is default_source(); the tests make their own."""

    url: str
    branch: str
    signers_name: str

    @property
    def protocol(self) -> str:
        """The one git protocol this address needs ("https", or "file" for a local test repo).

        Called by: _Git.__init__().
        """
        if self.url.startswith("https://"):
            return "https"
        if self.url.startswith(("/", "file://")):
            return "file"
        raise UpdateBlocked(f"the update address must be https:// (got {self.url!r}).")


def default_source() -> UpdateSource:
    """The update address, branch and signers file named in constants.py.

    Called by: check().
    """
    return UpdateSource(constants.UPDATE_URL, constants.UPDATE_BRANCH, constants.UPDATE_SIGNERS_NAME)


@dataclass(frozen=True)
class UpdateStatus:
    """The result of check(). Frozen, so it can cross from a worker thread to the window.

    `behind` is True only when a newer, signed, fast-forward commit is waiting and no gate refused.
    """

    repo_dir: Path
    source: UpdateSource
    current: Optional[Version] = None
    latest: Optional[Version] = None
    behind: bool = False
    head: Optional[str] = None
    commit: Optional[str] = None
    blocked_reason: Optional[str] = None
    log: tuple[str, ...] = field(default_factory=tuple)
    signed_age_days: Optional[int] = None
    stale: Optional[str] = None

    def as_dict(self) -> dict[str, object]:
        """The status as JSON-ready data (`update --json`).

        Called by: cli._cmd_update().
        """
        return {"current": _text(self.current), "latest": _text(self.latest), "behind": self.behind,
                "head": self.head, "commit": self.commit, "blocked_reason": self.blocked_reason,
                "signed_age_days": self.signed_age_days, "stale": self.stale}


def _text(version: Optional[Version]) -> Optional[str]:
    """str(version), keeping None. Called by: as_dict()."""
    return None if version is None else str(version)


# ---------------------------------------------------------------------------
# Running programs
# ---------------------------------------------------------------------------

def _clean_env() -> dict[str, str]:
    """This process's environment for git: GIT_* removed, no prompts, only the repo's own settings.

    GIT_CONFIG_NOSYSTEM and GIT_CONFIG_GLOBAL=/dev/null drop /etc/gitconfig and ~/.gitconfig (an
    `insteadOf` there could change where the update comes from). .git/config is still read:
    _repo_problem() checks only that no other account can change it, not what it says.
    LC_ALL=C keeps git's messages in one language.
    Called by: __init__().
    """
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env.pop("SSH_ASKPASS", None)
    env.update(GIT_TERMINAL_PROMPT="0", GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
               LC_ALL="C")
    return env


def _run(argv: list[str], *, cwd: Path, timeout: float, log: Log,
         env: Optional[dict[str, str]] = None) -> int:
    """Run `argv` (no shell, no input), send each output line to `log`, return the exit code.

    The output is read on a thread, so the timeout counts from the start however quiet or chatty
    the program is; on timeout the program and its children (its own process group) are killed
    and UpdateFailed is raised. Lines are made safe to print (_safe_terminal_text): git passes
    on the server's "remote:" lines.
    Called by: stream(), _install().
    """
    log("$ " + " ".join(argv))
    try:
        proc = subprocess.Popen(  # nosec B603 - list argv, resolved program, no shell
            argv, cwd=str(cwd), env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, text=True, errors="replace", bufsize=1, start_new_session=True)
    except OSError as exc:
        raise UpdateFailed(f"could not start {argv[0]}: {exc}") from exc
    stdout = proc.stdout
    if stdout is None:                                  # cannot happen: PIPE was asked for
        raise UpdateFailed(f"no output pipe from {argv[0]}")

    def pump() -> None:
        """Reader thread: forward each line as it arrives.

        Called by: _run(), on its reader thread.
        """
        for line in stdout:
            log(_safe_terminal_text(line.rstrip("\n")))

    reader = threading.Thread(target=pump, name="update-output", daemon=True)
    reader.start()
    try:
        code = proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(proc.pid, signal.SIGKILL)
        proc.wait()
        raise UpdateFailed(f"{Path(argv[0]).name} took more than {timeout:.0f} s and was stopped") from None
    finally:
        reader.join(timeout=5)
    return code


class _Git:
    """git for one package folder: full path, clean environment, safe settings on every call."""

    def __init__(self, repo_dir: Path, source: UpdateSource) -> None:
        """Find git and ssh-keygen in trusted places, and build the settings every call gets.

        Raises UpdateBlocked when either program is not in a trusted place.

        Called by: check(), apply_update().
        """
        try:
            self.exe = _resolve_tool("git", constants._TRUSTED_GIT)
            keygen = _resolve_tool("ssh-keygen", constants._TRUSTED_SSH_KEYGEN)
        except YTMusicWrapperError as exc:
            raise UpdateBlocked(str(exc)) from exc
        self.repo = repo_dir
        self.env = _clean_env()
        settings = {
            "core.hooksPath": os.devnull, "core.fsmonitor": "false", "core.pager": "cat",
            "submodule.recurse": "false", "fetch.recurseSubmodules": "false",
            "protocol.allow": "never", f"protocol.{source.protocol}.allow": "always",
            "gpg.format": "ssh", "gpg.ssh.program": keygen,
            "gpg.ssh.allowedSignersFile": str(repo_dir / source.signers_name), "color.ui": "false",
            # gpg.format only picks how to SIGN: verify-commit picks the checker from the
            # signature itself, so an OpenPGP or X.509 signature would be checked by gpg/gpgsm
            # against the user's own keyring, never the signers file. Neither can run here
            # (/dev/null is not a program), and only a signer the signers file names (trust
            # "fully") passes; _signed_by_listed_key() also refuses any non-ssh signature.
            "gpg.program": os.devnull, "gpg.openpgp.program": os.devnull, "gpg.x509.program": os.devnull,
            "gpg.minTrustLevel": "fully",
        }
        self.prefix = [self.exe, "-C", str(repo_dir)]
        for key, value in settings.items():
            self.prefix += ["-c", f"{key}={value}"]

    def run(self, *args: str, timeout: float = GIT_TIMEOUT) -> subprocess.CompletedProcess[str]:
        """Run one git command and capture its output; a nonzero exit is returned, not raised.

        Raises UpdateFailed on a timeout or when git cannot start.

        Called by: _Git.out(), _Git.ok(), _version_at(), _commit(), _gates(), _signed_by_listed_key().
        """
        try:
            return subprocess.run(  # nosec B603 - list argv, resolved program, no shell
                [*self.prefix, *args], env=self.env, stdin=subprocess.DEVNULL,
                capture_output=True, text=True, errors="replace", timeout=timeout, check=False)
        except subprocess.TimeoutExpired as exc:
            raise UpdateFailed(f"git {args[0]} took more than {timeout:.0f} s and was stopped") from exc
        except OSError as exc:
            raise UpdateFailed(f"could not start git: {exc}") from exc

    def out(self, *args: str) -> str:
        """The output of a git command that must succeed; UpdateFailed, with git's reason, if not.

        Called by: _gates(), _update_lock().
        """
        done = self.run(*args)
        if done.returncode != 0:
            last = done.stderr.strip().splitlines()[-1:] or [""]
            raise UpdateFailed(f"git {args[0]} failed (exit {done.returncode}) {_safe_terminal_text(last[0])}".strip())
        return done.stdout.strip()

    def ok(self, *args: str) -> bool:
        """True when a yes/no git command (merge-base --is-ancestor, verify-commit) says yes.

        Called by: check(), _signed_by_listed_key().
        """
        return self.run(*args).returncode == 0

    def stream(self, *args: str, timeout: float, log: Log) -> int:
        """Run a long git command (fetch, merge, reset) with its output sent to `log` line by line.

        Called by: check(), _install(), _roll_back().
        """
        return _run([*self.prefix, *args], cwd=self.repo, timeout=timeout, log=log, env=self.env)


# ---------------------------------------------------------------------------
# Reading the repo
# ---------------------------------------------------------------------------

def _version_at(git: _Git, rev: str) -> Optional[Version]:
    """The version in constants.py at commit `rev`: read from git, never from the running program.

    Called by: check(), _install().
    """
    done = git.run("show", f"{rev}:ytmusic_cli/constants.py")
    if done.returncode != 0:
        return None
    match = _VERSION_LINE_RE.search(done.stdout)
    return parse_version(match.group(1)) if match else None


#: The first line of an ssh signature in a commit's gpgsig header.
_SSH_SIGNATURE_BEGIN = "-----BEGIN SSH SIGNATURE-----"


def _signature_headers(raw: str) -> list[tuple[str, str]]:
    """The (name, first line) of every signature header ("gpgsig", "gpgsig-sha256", ...) in a raw commit.

    `raw` is `git cat-file commit` output: header lines up to the first empty line, where a
    line starting with a space continues the header above it.
    Called by: _signed_by_listed_key().
    """
    found: list[tuple[str, str]] = []
    for line in raw.split("\n"):
        if not line:
            break
        if line.startswith(" "):
            continue
        name, _, value = line.partition(" ")
        if name.startswith("gpgsig"):
            found.append((name, value))
    return found


def _signed_by_listed_key(git: _Git, commit: str) -> bool:
    """True only when `commit` carries exactly one signature, an ssh one, from a key in the signers file.

    The header check comes first so an OpenPGP, X.509 or second (gpgsig-sha256) signature is
    refused whatever git would make of it; then verify-commit checks the ssh signature against
    the signers file with _Git's settings (other checkers off, trust "fully" required).
    Called by: check(), apply_update(), _newest_signed_age().
    """
    done = git.run("cat-file", "commit", commit)
    if done.returncode != 0:
        return False
    headers = _signature_headers(done.stdout)
    if headers != [("gpgsig", _SSH_SIGNATURE_BEGIN)]:
        return False
    return git.ok("verify-commit", commit)


def _newest_signed_age(git: _Git, rev: str, now: float) -> Optional[int]:
    """Whole days since the newest of the last _STALE_SEARCH first-parent commits of `rev` that a listed key
    signed; None when none of them is (or git cannot list them). A date in the future counts as 0 days.

    Called by: _staleness().
    """
    done = git.run("rev-list", "--first-parent", f"--max-count={_STALE_SEARCH}", rev, "--")
    if done.returncode != 0:
        return None
    for sha in done.stdout.split():
        if not _SHA_RE.match(sha) or not _signed_by_listed_key(git, sha):
            continue
        when = git.run("show", "-s", "--format=%ct", sha)
        stamp = when.stdout.strip()
        if when.returncode != 0 or not stamp.isdigit():
            return None
        return max(0, int((now - int(stamp)) // 86400))
    return None


def _staleness(git: _Git, rev: str, now: float) -> tuple[Optional[int], Optional[str]]:
    """(days since the newest signed release, a warning or None) for the fetched branch.

    Called by: check().
    """
    age = _newest_signed_age(git, rev, now)
    if age is None:
        return None, (f"none of the newest {_STALE_SEARCH} commits on the update branch is signed by a listed "
                      "key, so how old the latest release is cannot be checked. If this persists, the update "
                      "source may be frozen or replaced.")
    if age > STALE_AFTER_DAYS:
        return age, (f"the newest signed release is {age} days old. If you expected a newer one, your network "
                     "or the repository may be serving an old copy (a freeze attack); check the project page.")
    return age, None


def _commit(git: _Git, rev: str) -> Optional[str]:
    """The full commit id `rev` names, or None. Called by: check(), apply_update(), _install()."""
    done = git.run("rev-parse", "--verify", "--quiet", f"{rev}^{{commit}}")
    sha = done.stdout.strip()
    return sha if done.returncode == 0 and _SHA_RE.match(sha) else None


# ---------------------------------------------------------------------------
# Safety gates
# ---------------------------------------------------------------------------

# Python virtual environments at the top of the package folder. Their contents are not walked:
# every Linux venv holds links by design (lib64 -> lib, bin/python -> the system Python).
# install.py builds .venv; venv is the name `python3 -m venv venv` users often pick.
VENV_FOLDERS = (".venv", "venv")


def _venv_folder_problem(entry: Path) -> Optional[str]:
    """Why a top-level venv folder is unsafe, or None; its contents are not walked.

    The folder itself must be a real folder (not a link), owned by you or root and not
    writable by another account. Anything else by that name (a file, say) is judged in full
    by constants._library_problem(). Called by: _repo_problem().
    """
    try:
        st = entry.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISDIR(st.st_mode):
        found = _library_problem(entry)
        return None if found is None else f"{found[0]} {found[1]}"
    if st.st_uid not in (0, os.getuid()) or _others_can_write(st):
        return f"{entry} can be changed by another account"
    return None


def _repo_problem(repo_dir: Path) -> Optional[str]:
    """Why another account could change what the update runs, or None.

    Checks the package folder and every folder above it (lstat: a symlinked folder is refused),
    then every file and folder inside it, .git with its hooks and config included, by
    constants._library_problem()'s rule: owned by you or root, not a link, not writable by
    another account. The venv folders in VENV_FOLDERS, only at the top of the package folder,
    are the exception: the folder itself is checked but what is inside it is not (it holds
    links by design). A venv folder anywhere deeper is walked like everything else.
    Called by: _gates().
    """
    me = os.getuid()
    current = repo_dir
    while True:
        try:
            st = current.lstat()
        except OSError as exc:
            return f"cannot read {current}: {exc.strerror}"
        if stat.S_ISLNK(st.st_mode):
            return f"{current} is a symlink"
        if st.st_uid not in (0, me) or _others_can_write(st):
            return f"{current} can be changed by another account"
        if current == current.parent:
            break
        current = current.parent
    for entry in sorted(repo_dir.iterdir()):
        if entry.name in VENV_FOLDERS:
            why = _venv_folder_problem(entry)
            if why is not None:
                return why
            continue
        found = _library_problem(entry)
        if found is not None:
            return f"{found[0]} {found[1]}"
    return None


def _downloader_running() -> bool:
    """True when the background downloader answers on its socket. Called by: apply_update()."""
    from .downloader_client import _dl_connect   # local: only an update needs the client
    sock = _dl_connect()
    if sock is None:
        return False
    sock.close()
    return True


def _gates(git: _Git, source: UpdateSource) -> None:
    """Raise UpdateBlocked unless it is safe to update this folder now.

    Not root; the folder safe (_repo_problem); a signers file; on the update branch; no change to
    a tracked file (untracked files such as .DS_Store are fine: a fast-forward never overwrites
    one, git refuses instead).
    Called by: check(), apply_update().
    """
    if os.geteuid() == 0:
        raise UpdateBlocked("refusing to update as root; run as your normal account.")
    problem = _repo_problem(git.repo)
    if problem:
        raise UpdateBlocked(f"{problem}; refusing to update.")
    if not (git.repo / source.signers_name).is_file():
        raise UpdateBlocked(f"{source.signers_name} is missing, so no update can be checked as genuine "
                            "(see the 'update' help topic).")
    branch = git.run("symbolic-ref", "--quiet", "--short", "HEAD").stdout.strip()
    if branch != source.branch:
        raise UpdateBlocked(f"on branch {branch or '(none)'!r}, not {source.branch!r}; refusing to update.")
    changed = git.out("status", "--porcelain", "--untracked-files=no")
    if changed:
        # Name the files (git quotes odd characters, so a hostile name stays on one line): a bare "uncommitted
        # changes" sent a hosted runner's log nowhere. A changed file MODE counts too: install.py makes ytmusic
        # executable, which is a change when the repository recorded it as a plain file.
        names = [line.split(None, 1)[-1][:120] for line in changed.splitlines() if line.strip()]   # out() strips the first space
        shown = ", ".join(names[:5]) + (f" and {len(names) - 5} more" if len(names) > 5 else "")
        hint = (" (install.py made it executable; record that once with: git update-index --chmod=+x ytmusic, "
                "then commit)" if "ytmusic" in names else "")
        raise UpdateBlocked(f"tracked files have uncommitted changes ({shown}){hint}; commit or stash them first.")


@contextlib.contextmanager
def _update_lock(git: _Git) -> Iterator[None]:
    """Hold ytmusic-update.lock (flock) in the git folder for one update; UpdateBlocked if another holds it.

    The git folder is asked of git (in a worktree, .git is a file). The system drops a flock when
    the process ends, so a crash leaves no stale lock.
    Called by: apply_update().
    """
    path = Path(git.out("rev-parse", "--absolute-git-dir")) / LOCK_NAME
    try:
        fd = os.open(path, os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0) | os.O_CLOEXEC, 0o600)
    except OSError as exc:
        raise UpdateBlocked(f"cannot open the update lock {path}: {exc.strerror}") from exc
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise UpdateBlocked("another update is already running.") from None
        yield
    finally:
        os.close(fd)


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def check(repo_dir: Optional[Path] = None, *, log: Optional[Log] = None,
          source: Optional[UpdateSource] = None) -> UpdateStatus:
    """Find out whether a genuine, newer version is waiting. Changes only the private ref.

    `repo_dir` defaults to the folder this program runs from. A refusal is returned in
    blocked_reason (nothing is fetched when a local gate refuses); UpdateFailed is raised only
    when git itself breaks or times out.
    Called by: cli._cmd_update(), services.check_updates().
    """
    repo = (repo_dir or constants._HERE).resolve()
    src = source or default_source()
    lines: list[str] = []

    def say(line: str) -> None:
        """Keep the line for the status and pass it on.

        Called by: check(), and its inner done().
        """
        lines.append(line)
        if log is not None:
            log(line)

    def done(found: UpdateStatus, reason: Optional[str] = None) -> UpdateStatus:
        """`found` with the reason (if any) and every line so far.

        Called by: check(), at each place it returns.
        """
        if reason:
            say(f"blocked: {reason}")
        return replace(found, blocked_reason=reason, log=tuple(lines))

    found = UpdateStatus(repo, src)
    say(f"checking for updates to {repo}")
    try:
        git = _Git(repo, src)
        _gates(git, src)
    except UpdateBlocked as exc:
        return done(found, str(exc))
    head, current = _commit(git, "HEAD"), _version_at(git, "HEAD")
    found = replace(found, head=head, current=current)
    if head is None or current is None:
        return done(found, "cannot read this copy's commit or version.")
    say(f"this copy: {current} ({head[:12]})")

    if git.stream("fetch", "--no-tags", "--no-recurse-submodules", "--quiet", "--", src.url,
                  f"+refs/heads/{src.branch}:{CANDIDATE_REF}", timeout=FETCH_TIMEOUT, log=say) != 0:
        return done(found, f"could not fetch {src.branch} from {src.url}.")
    commit = _commit(git, CANDIDATE_REF)
    latest = _version_at(git, CANDIDATE_REF) if commit else None
    if commit is None or latest is None:
        return done(found, "the fetched branch has no readable version.")
    say(f"newest: {latest} ({commit[:12]})")
    found = replace(found, commit=commit, latest=latest)
    age, stale = _staleness(git, CANDIDATE_REF, time.time())
    found = replace(found, signed_age_days=age, stale=stale)
    if stale:
        say(f"warning: {stale}")

    if commit == head or git.ok("merge-base", "--is-ancestor", commit, head):
        say("up to date.")
        return done(found)
    if not git.ok("merge-base", "--is-ancestor", head, commit):
        return done(found, "this copy has commits the update does not, so it cannot be fast-forwarded.")
    if latest < current:
        return done(found, f"the newest commit says {latest}, older than {current}; refusing to go back.")
    if latest == current:
        say(f"newer commits exist, but still {current}; nothing is installed until a new version.")
        return done(found)
    if not _signed_by_listed_key(git, commit):
        return done(found, f"the newest commit is not signed by a key in {src.signers_name}; refusing it.")
    say(f"update available: {current} -> {latest} (signature checked)")
    return done(replace(found, behind=True))


def apply_update(status: UpdateStatus, *, log: Log, dry_run: bool = False) -> int:
    """Install the commit check() found. Returns 0 done, 2 refused (nothing changed), 3 failed.

    The caller has already asked the user. Under the lock every gate is checked again, the
    signature too, and exactly status.commit is merged (no new fetch), so what is installed is
    what was offered. `dry_run` stops after the checks.
    Called by: cli._cmd_update(), services.apply_update().
    """
    if status.blocked_reason is not None:
        log(f"cannot update: {status.blocked_reason}")
        return 2
    if not status.behind or status.commit is None:
        log(f"nothing to install ({status.current} is up to date).")
        return 0
    try:
        git = _Git(status.repo_dir, status.source)
        with _update_lock(git):
            _gates(git, status.source)
            if _downloader_running():
                raise UpdateBlocked("the background downloader is running; let it finish "
                                    f"(or stop it: {constants.PROG} download --stop) first.")
            if _commit(git, "HEAD") != status.head:
                raise UpdateBlocked("this copy changed since the check; check again.")
            if not _signed_by_listed_key(git, status.commit):
                raise UpdateBlocked("the commit to install is no longer signed by a known key.")
            log(f"installing {status.current} -> {status.latest} ({status.commit[:12]})")
            if dry_run:
                log("dry run: every check passed; would fast-forward and run install.py.")
                return 0
            return _install(git, status, log)
    except UpdateBlocked as exc:
        log(f"refusing to update: {exc}")
        return 2
    except UpdateFailed as exc:
        log(f"update failed: {exc}")
        return 3


def _install(git: _Git, status: UpdateStatus, log: Log) -> int:
    """Fast-forward to status.commit, confirm it, run install.py; put the tree back if that fails.

    Called by: apply_update().
    """
    commit, head = status.commit or "", status.head or ""
    if git.stream("merge", "--ff-only", "--no-edit", commit, timeout=GIT_TIMEOUT * 4, log=log) != 0:
        raise UpdateFailed("git could not fast-forward; nothing was changed.")
    if _commit(git, "HEAD") != commit or _version_at(git, "HEAD") != status.latest:
        _roll_back(git, head, log)
        raise UpdateFailed("after the merge the folder was not the commit that was checked; put back.")
    installer = [sys.executable, "-I", str(status.repo_dir / "install.py")]
    code = _run(installer, cwd=status.repo_dir, timeout=INSTALL_TIMEOUT, log=log)
    if code == 0:
        log(f"updated to {status.latest}. Close and reopen the program to use it.")
        return 0
    log(f"install.py exited {code}; putting the folder back to {status.current} ...")
    _roll_back(git, head, log)
    if _run(installer, cwd=status.repo_dir, timeout=INSTALL_TIMEOUT, log=log) != 0:
        raise UpdateFailed(f"install.py failed, and failed again on {status.current}; run "
                           "`python3 install.py` in the package folder.")
    raise UpdateFailed(f"install.py failed; the folder and its libraries are back on {status.current}.")


def _roll_back(git: _Git, head: str, log: Log) -> None:
    """Move the tree back to commit `head` (git reset --keep never drops a local change).

    Called by: _install().
    """
    if git.stream("reset", "--keep", head, timeout=GIT_TIMEOUT * 4, log=log) != 0:
        raise UpdateFailed(f"could not put the folder back; run `git reset --keep {head[:12]}` there.")
