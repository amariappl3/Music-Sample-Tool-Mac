"""tests/test_keychain_secrets.py: the named-secret API on a Mac (the Keychain), 15.4.1. No network.

keyring_logins.save_secret / load_secret / delete_secret keep a secret (the Drive
sign-in token) in the Keychain on a Mac, under "secret:<name>", base64-encoded.
Checks: the round trip; nothing reaches a file; a secret never lands on a saved
login's name; a missing entry is None but a Keychain error is an error (never
"no secret"); damaged entries are refused; delete forgets the value for
redaction; a keyring library that would not use the Keychain stops every call
before anything is stored. Runs on any system: IS_MAC is switched on and the
Keychain is a stand-in dictionary.

Run: python tests/test_keychain_secrets.py   (prints PASS/FAIL lines; exit 1 on a failure)
"""
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(tempfile.mkdtemp(prefix="t-kcsecret-"))
(ROOT / "home").mkdir()
(ROOT / "run").mkdir(mode=0o700)
os.environ.update(HOME=str(ROOT / "home"), XDG_RUNTIME_DIR=str(ROOT / "run"), YTMUSIC_NO_PREFETCH="1")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ytmusic_cli import hardening, keyring_logins as kl, macos  # noqa: E402
from ytmusic_cli.constants import _PROFILE_NAME_RE, YTMusicWrapperError  # noqa: E402

fails: list[str] = []


def check(name, cond, detail=""):
    """Print PASS/FAIL for one check and remember the failures."""
    print(("PASS " if cond else "FAIL ") + name + (f"  [{detail}]" if detail and not cond else ""))
    if not cond:
        fails.append(name)


def raises(fn, *args):
    """The YTMusicWrapperError `fn(*args)` raised, or None."""
    try:
        fn(*args)
    except YTMusicWrapperError as exc:
        return exc
    return None


KEYCHAIN: dict = {}
BROKEN = {"on": False}


def store(name, value):
    """Stand-in keychain_store: refuses when BROKEN is on, like a locked Keychain."""
    if BROKEN["on"]:
        raise YTMusicWrapperError("The Keychain did not take the login: KeyringLocked; nothing was saved.")
    KEYCHAIN[name] = bytes(value)


def lookup(name):
    """Stand-in keychain_lookup."""
    if BROKEN["on"]:
        raise YTMusicWrapperError("The Keychain could not be read: KeyringLocked (is it locked?).")
    return KEYCHAIN.get(name)


def delete(name):
    """Stand-in keychain_delete."""
    if BROKEN["on"]:
        raise YTMusicWrapperError("The Keychain could not delete the login: KeyringLocked.")
    return KEYCHAIN.pop(name, None) is not None


kl.IS_MAC = True
kl.keychain_store, kl.keychain_lookup, kl.keychain_delete = store, lookup, delete
macos.keychain_backend_ok = lambda: (True, "")
kl._secret_tool = lambda *a, **k: (_ for _ in ()).throw(AssertionError("secret-tool must not run on a Mac"))

TOKEN = b'{"refresh_token": "1//refresh-token-value-0123456789", "access_token": "ya29.access-0123456789"}'

# ---------------------------------------------------------------- the round trip
kl.save_secret("gdrive", TOKEN)
check("1a the secret is kept under secret:<name>, base64-encoded (never the raw text)",
      list(KEYCHAIN) == ["secret:gdrive"] and TOKEN not in KEYCHAIN["secret:gdrive"]
      and KEYCHAIN["secret:gdrive"] == __import__("base64").b64encode(TOKEN), str(KEYCHAIN))
check("1b load_secret returns the same bytes", kl.load_secret("gdrive") == TOKEN)
check("1c the token's long fields are hidden in trace text from now on",
      "refresh-token-value" not in hardening.redact_secrets("x 1//refresh-token-value-0123456789 y"))
check("1d no file under HOME or the runtime folder holds the token",
      not any(TOKEN[20:40] in p.read_bytes() for p in ROOT.rglob("*") if p.is_file()))
check("1e a missing secret is None", kl.load_secret("nothing-here") is None)
check("1f a secret never uses a saved login's Keychain name (logins have no colon)",
      all(":" in key for key in KEYCHAIN) and not _PROFILE_NAME_RE.match("secret:gdrive"))

# ---------------------------------------------------------------- errors are errors
BROKEN["on"] = True
err = raises(kl.load_secret, "gdrive")
check("2a a Keychain that cannot be read is an ERROR, never 'no secret'", err is not None and "Keychain" in str(err), str(err))
err = raises(kl.save_secret, "gdrive", b"new")
check("2b a refused save says nothing was kept", err is not None and "did not keep" in str(err), str(err))
err = raises(kl.delete_secret, "gdrive")
check("2c a refused delete says it may still be stored", err is not None and "may still be stored" in str(err), str(err))
BROKEN["on"] = False
check("2d ... and after those errors the stored secret is unchanged", kl.load_secret("gdrive") == TOKEN)
KEYCHAIN["secret:damaged"] = b"not base64 !!!"
check("2e a damaged entry is refused, not used", "damaged" in str(raises(kl.load_secret, "damaged")))
KEYCHAIN["secret:huge"] = b"A" * (kl._NAMED_SECRET_MAX_BYTES * 2)
check("2f an oversized entry is refused, not used", "larger than allowed" in str(raises(kl.load_secret, "huge")))
check("2g a bad secret name is refused before the Keychain is touched",
      raises(kl.save_secret, "../x", b"v") is not None and "secret:../x" not in KEYCHAIN)

# ---------------------------------------------------------------- delete
kl.delete_secret("gdrive")
check("3a delete_secret removes it", "secret:gdrive" not in KEYCHAIN and kl.load_secret("gdrive") is None)
check("3b deleting a secret that is already gone succeeds", raises(kl.delete_secret, "gdrive") is None)

# ---------------------------------------------------------------- no Keychain, no secret
macos.keychain_backend_ok = lambda: (False, "keyring would use 'PlaintextKeyring', not the macOS Keychain")
before = dict(KEYCHAIN)
err = raises(kl.save_secret, "gdrive", TOKEN)
check("4a a keyring library that is not the Keychain stops the save, and says why",
      err is not None and "needs the Keychain" in str(err) and "PlaintextKeyring" in str(err) and KEYCHAIN == before, str(err))
check("4b ... and the same for load and delete", raises(kl.load_secret, "gdrive") is not None
      and raises(kl.delete_secret, "gdrive") is not None)
check("4c the message never sends a Mac user to apt or secret-tool",
      "apt" not in str(err) and "secret-tool" not in str(err), str(err))
macos.keychain_backend_ok = lambda: (True, "")
check("4d _require_keyring_tools passes once the backend is the Keychain (no secret-tool needed)",
      raises(kl._require_keyring_tools) is None)

# ---------------------------------------------------------------- the lock, as on a Mac (no XDG_RUNTIME_DIR)
# Every token refresh holds secret_lock(); a Mac has no XDG_RUNTIME_DIR, so its lock lives in the private
# per-user temp folder (macos.user_temp_dir, $TMPDIR under /var/folders), else ~/.cache/ytmusic-cli.
os.environ.pop("XDG_RUNTIME_DIR", None)
mac_tmp = ROOT / "var-folders-T"
mac_tmp.mkdir(mode=0o700)
real_user_temp = hardening.user_temp_dir
hardening.user_temp_dir = lambda: mac_tmp
hardening._private_state_dir.cache_clear()   # found once per process
try:
    with kl.secret_lock("gdrive"):
        held = sorted(p.name for p in mac_tmp.rglob(".secret-*.lock"))
    err = None
except YTMusicWrapperError as exc:
    held, err = [], exc
check("5a without XDG_RUNTIME_DIR the lock works, in the Mac's private temp folder",
      err is None and held == [".secret-gdrive.lock"], f"{err} {held}")
hardening.user_temp_dir = lambda: None
hardening._private_state_dir.cache_clear()
try:
    with kl.secret_lock("gdrive"):
        pass
    err = None
except YTMusicWrapperError as exc:
    err = exc
check("5b ... and with no usable temp folder either, it falls back to ~/.cache (still a lock, never a failure)",
      err is None and (ROOT / "home" / ".cache" / "ytmusic-cli" / ".secret-gdrive.lock").is_file(), str(err))
hardening.user_temp_dir = real_user_temp
hardening._private_state_dir.cache_clear()

print(f"{len(fails)} FAILED: " + "; ".join(fails) if fails else "all passed")
sys.exit(1 if fails else 0)
