"""tests/test_14_keychain_retry.py: Mac Keychain timeout, recheck and retry (ytmusic_cli/macos.py). No Mac needed.

Each check names what it guards against. A FAIL means that problem is back.
  1. an answer in time is used at once, with no retry;
  2. a late answer (after the timeout, within the wait) is used, not retried;
  3. a Keychain that never answers, but whose change is in place, counts as done;
  4. a Keychain that never answers and whose change is NOT in place is retried
     exactly _KEYCHAIN_ATTEMPTS times, then a boxed failure is printed and
     YTMusicWrapperError is raised (never a silent success);
  5. a delete that never answers but whose login is gone counts as done (True);
  6. a read that never answers once, then answers, returns the value.

Uses a fake keyring and tiny time limits; it never touches a real Keychain.
Run: python tests/test_14_keychain_retry.py   (exit 1 on a failure)
"""
import contextlib
import io
import sys
import time
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

# A stand-in "keyring" package (the real one is not needed): only the error classes are used.
_errors = types.ModuleType("keyring.errors")
class KeyringError(Exception):
    """Stand-in for keyring.errors.KeyringError."""
class PasswordDeleteError(KeyringError):
    """Stand-in for keyring.errors.PasswordDeleteError."""
_errors.KeyringError, _errors.PasswordDeleteError = KeyringError, PasswordDeleteError
_pkg = types.ModuleType("keyring")
_pkg.errors = _errors
sys.modules.setdefault("keyring", _pkg)
sys.modules.setdefault("keyring.errors", _errors)

from ytmusic_cli import macos  # noqa: E402
from ytmusic_cli.constants import YTMusicWrapperError  # noqa: E402

FAILS: list[str] = []


def check(label: str, ok: bool, detail: str = "") -> None:
    """Print one PASS/FAIL line and remember failures."""
    print(("PASS " if ok else "FAIL ") + label + (f"  [{detail}]" if detail and not ok else ""))
    if not ok:
        FAILS.append(label)


class FakeKeyring:
    """A dict-backed stand-in for the keyring module. `hang` makes the next calls block."""

    def __init__(self) -> None:
        self.data: dict[str, str] = {}
        self.calls = {"set": 0, "get": 0, "delete": 0}
        self.hang_calls = 0          # how many of the next calls block before answering
        self.hang_for = 0.0          # how long a blocked call waits (seconds)

    def _maybe_hang(self) -> None:
        if self.hang_calls > 0:
            self.hang_calls -= 1
            time.sleep(self.hang_for)

    def set_password(self, service: str, key: str, value: str) -> None:
        self.calls["set"] += 1
        self._maybe_hang()
        self.data[key] = value

    def get_password(self, service: str, key: str):
        self.calls["get"] += 1
        self._maybe_hang()
        return self.data.get(key)

    def delete_password(self, service: str, key: str) -> None:
        self.calls["delete"] += 1
        self._maybe_hang()
        if key not in self.data:
            from keyring.errors import PasswordDeleteError
            raise PasswordDeleteError("missing")
        del self.data[key]


def install(fake: FakeKeyring) -> None:
    """Point the module at the fake keyring with tiny time limits, and pretend a Mac."""
    macos.keychain_backend_ok = lambda: (True, "")
    macos._keychain = lambda: fake
    macos._KEYCHAIN_TIMEOUT = 0.2
    macos._KEYCHAIN_RECHECK_WAIT = 0.1
    macos._KEYCHAIN_RECHECK_TIMEOUT = 0.5
    macos._KEYCHAIN_ATTEMPTS = 3


def quietly(fn):
    """Run fn with stderr captured; return (result or exception, captured text)."""
    buf = io.StringIO()
    try:
        with contextlib.redirect_stderr(buf):
            result = fn()
    except Exception as exc:  # the test wants to see what was raised
        result = exc
    return result, buf.getvalue()


def main() -> int:
    """Run every group; return 0 when all pass."""
    # 1. normal answer
    fake = FakeKeyring(); install(fake)
    res, err = quietly(lambda: macos.keychain_store("a", b"TEXT1"))
    check("1 answer in time: stored, no retry", res is None and fake.calls["set"] == 1 and not err,
          f"res={res!r} calls={fake.calls}")

    # 2. late answer: blocks longer than the timeout but less than timeout + wait
    fake = FakeKeyring(); install(fake)
    fake.hang_calls, fake.hang_for = 1, 0.25
    res, err = quietly(lambda: macos.keychain_store("b", b"TEXT2"))
    check("2 late answer used, not retried", not isinstance(res, Exception) and fake.calls["set"] == 1,
          f"res={res!r} calls={fake.calls}")

    # 3. never answers, but the change is in place -> done
    fake = FakeKeyring(); install(fake)
    fake.hang_calls, fake.hang_for = 1, 3.0    # only the store stalls; the recheck read answers
    fake.data["login:c"] = "TEXT3"            # the store did happen
    res, err = quietly(lambda: macos.keychain_store("c", b"TEXT3"))
    check("3 no answer but change in place: counted as done",
          not isinstance(res, Exception) and "change is in place" in err,
          f"res={res!r} err={err[:120]!r}")

    # 4. never answers, change not in place -> 3 tries, boxed failure, raise
    fake = FakeKeyring(); install(fake)
    fake.hang_calls, fake.hang_for = 99, 1.0
    res, err = quietly(lambda: macos.keychain_store("d", b"TEXT4"))
    check("4a gives up after exactly 3 tries", fake.calls["set"] == 3, f"set calls={fake.calls['set']}")
    check("4b raises YTMusicWrapperError", isinstance(res, YTMusicWrapperError), f"res={res!r}")
    check("4c failure box printed", "KEYCHAIN FAILED" in err and "+-" in err and "Nothing was changed" in err,
          err[-200:])

    # 5. delete never answers, login gone -> True
    fake = FakeKeyring(); install(fake)
    fake.hang_calls, fake.hang_for = 1, 3.0    # only the delete stalls; the recheck read answers
    res, err = quietly(lambda: macos.keychain_delete("e"))
    check("5 delete: no answer but login gone -> True", res is True, f"res={res!r} err={err[:100]!r}")

    # 6. read never answers once, then answers
    fake = FakeKeyring(); install(fake)
    fake.data["login:f"] = "TEXT6"
    fake.hang_calls, fake.hang_for = 1, 1.0
    res, err = quietly(lambda: macos.keychain_lookup("f"))
    check("6 read retried after one timeout, value returned",
          res == b"TEXT6" and fake.calls["get"] == 2, f"res={res!r} calls={fake.calls}")

    print(f"\n{'ALL PASSED' if not FAILS else str(len(FAILS)) + ' FAILED'}")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
