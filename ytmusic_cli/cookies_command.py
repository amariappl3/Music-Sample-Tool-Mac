"""ytmusic_cli/cookies_command.py: the `cookies` command (section 14b).

Overview: Beginner Guide, chapter "ytmusic_cli/cookies_command.py".
"""


import argparse
import os
import secrets
import shutil
import sys
import time
from pathlib import Path
from typing import Optional

from .constants import (
    _BROWSERS, _COOKIE_CONTEXTS, _COOKIE_MAX_BYTES, _PROFILE_NAME_RE, PROG, YTMusicWrapperError,
)
from .ui import get_ui
from .hardening import _clamp_text, _ensure_private_dir, _read_small_file
from .macos import user_temp_dir
from .cookie_files import (
    _atomic_write_private, _checked_cookie_file, _checked_cookie_folder, _contexts_for,
    _cookie_defaults, _cookie_folder, _cookie_question, _describe_cookie_text, _keyring_names,
    _KEYRING_PREFIX, _legacy_profiles, _list_profiles, _load_cookie_config, _saved_auth_file, _save_cookie_config,
    _store_auth_file, _store_cookie_default,
)
from .keyring_logins import (
    _agent_hold_password, _delete_keyring_login, _forget_kept_passwords, _gpg, _GPG_AGENT_CONF,
    _gpg_cached_decrypt, _keep_saved_login_enabled, _KEEP_SECONDS, _saved_login_salt,
    _stop_tool_agent, _tool_gnupg_home, _unlocked_dir,
)
from .signin import _clear_all_logins, _signin_flow, _user_browsers_allowed


# ============================================================================
# 14b. COOKIES COMMAND
# ============================================================================
# `cookies` manages saved login files. Nothing here starts a download or mpv.



def _cmd_cookies(args: argparse.Namespace, use_json: bool) -> int:
    """Run `cookies` and its action (status when none is given). Called by: _run_module_command()."""
    actions = {
        "status": _cookies_status,
        "import": _cookies_import,
        "use": _cookies_use,
        "choose": _cookies_choose,
        "folder": _cookies_folder,
        "remove": _cookies_remove,
        "login": _cookies_login,
        "logout": _cookies_logout,
        "user-browsers": _cookies_user_browsers,
        "keep": _cookies_keep,
        "auth": _cookies_auth,
        "encrypt-old": _cookies_encrypt_old,
    }
    action = getattr(args, "cookies_cmd", None) or "status"
    return actions[action](args)


def _cookies_status(args: argparse.Namespace) -> int:
    """Print the cookie folder, each saved profile, and the defaults. Never prints cookie values.

    Called by: _cmd_cookies().
    """
    for line in _cookies_status_lines():
        get_ui().say(line)
    return 0


def _cookies_status_lines() -> list[str]:
    """The lines of `cookies status`: folder, profiles, saved logins, defaults, settings.

    Never a cookie value or a password.
    Called by: _cookies_status(), services.login_overview().
    """
    lines: list[str] = []
    folder = _cookie_folder(create=False)
    lines.append(f"Cookie folder: {folder}")
    names = _list_profiles(folder)
    if not names:
        lines.append(f"Saved profiles: none yet. Add one with: {PROG} cookies import FILE")
    else:
        lines.append("Saved profiles:")
        for name in names:
            lines.append(f"  {name:<20} AES-GCM encrypted; Keychain key")
    legacy = _legacy_profiles(folder)
    if legacy:
        lines.append("WARNING: older unencrypted profiles are not used any more: " + ", ".join(legacy))
        lines.append(f"Encrypt them (then the plain copies are deleted): {PROG} cookies encrypt-old")
    cfg = _load_cookie_config()
    saved = _keyring_names(cfg)
    lines.append("Saved logins (keyring, encrypted): " + (", ".join(saved) if saved else
          f"none yet. Sign in with: {PROG} cookies login"))
    defaults = _cookie_defaults(cfg)
    for context in _COOKIE_CONTEXTS:
        value = defaults.get(context)
        text = value if isinstance(value, str) else None
        lines.append(f"Default for {context:<9}: {_describe_cookie_text(text)}")
    lines.append("Sign-in browsers owned by you (not root): " + ("allowed, with a warning (cookies user-browsers)"
          if _user_browsers_allowed() else "not allowed (root-owned browsers only)"))
    lines.append("Password handling: asked when a saved login or profile needs it; never written to a file. "
          + ("gpg-agent terminal keep is on for up to 15 minutes." if _keep_saved_login_enabled()
             else f"gpg-agent terminal keep is off (set {PROG} cookies keep on to change)."))
    if cfg.get("ask_signin", True) is False:
        lines.append("The \"sign in now?\" question after a sign-in error is off "
                     f"({PROG} cookies login still works, and turns it back on).")
    auth = _saved_auth_file()
    lines.append("Auth file for album lookups: " + (
        f"{auth} (offered only when YouTube Music hides album tracks from a signed-out lookup)"
        if auth else f"none (set one with: {PROG} cookies auth FILE)"))
    lines.append("Browsers you can use: " + ", ".join(_BROWSERS))
    lines.append("Anonymous first: a default above is used only when YouTube asks for a sign-in "
          "and you say yes (--cookies NAME uses one from the start).")
    lines.append("Nothing is read from a browser or a file until a command needs it.")
    lines.append("Downloads and mpv get private copies of a cookie file, deleted when they finish.")
    return lines


def _cookies_import(args: argparse.Namespace) -> int:
    """Encrypt a checked cookies.txt file into NAME.enc and store its wrapped key in Keychain.

    Your original file is left alone. Called by: _cmd_cookies(), services.login_import().
    """
    folder = _cookie_folder(create=True)
    source, total, ours = _checked_cookie_file(args.path, "Cookie file")
    name = args.name or Path(source).stem
    if not _PROFILE_NAME_RE.match(name):
        raise YTMusicWrapperError(
            "Profile names use 1-40 letters, digits, _ or -. Pick one with --name."
        )
    if name.lower() in _BROWSERS:
        raise YTMusicWrapperError(f"'{name}' is a browser name. Pick another with --name.")
    data = _read_small_file(Path(source), _COOKIE_MAX_BYTES, require_owner=True)
    if data is None:
        raise YTMusicWrapperError("The cookie file could not be read again for the import.")
    dest = folder / f"{name}.enc"
    if os.path.lexists(dest) and not args.force:
        raise YTMusicWrapperError(
            f"A profile named '{name}' already exists. Add --force to replace it."
        )
    from .keyring_logins import _cookie_profile_key_id, _discard_cookie_profile_key, _seal_cookie_profile
    previous = _read_small_file(dest, _COOKIE_MAX_BYTES * 2, require_owner=True) if dest.exists() else None
    previous_key = _cookie_profile_key_id(previous or b"")
    sealed = _seal_cookie_profile(data, name)
    new_key = _cookie_profile_key_id(sealed)
    try:
        _atomic_write_private(dest, sealed)
    except Exception:
        _discard_cookie_profile_key(name, new_key)
        raise
    if previous_key:
        _discard_cookie_profile_key(name, previous_key)
    get_ui().say(f"Saved profile '{name}' in {folder}: {total} cookies, "
          f"{ours} for YouTube/Google.")
    get_ui().say("Your original file was not deleted. Delete it yourself once you no longer need it.")
    if args.use_for:
        get_ui().say(_store_cookie_default(name, _contexts_for(args.use_for)))
    return 0


def _wipe_and_delete(path: Path) -> None:
    """Overwrite a plain cookie file with zeros, then delete it.

    Best effort: on SSDs and copy-on-write file systems the old blocks can
    survive until reused, so this lowers, not removes, the chance of the
    cookies being read back from the disk. Called by: _encrypt_old_profile().
    """
    fd = os.open(path, os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0))
    try:
        size = os.fstat(fd).st_size
        os.write(fd, bytes(size))
        os.fsync(fd)
    finally:
        os.close(fd)
    path.unlink()


def _encrypt_old_profile(folder: Path, name: str) -> None:
    """Encrypt one NAME.txt profile into NAME.enc, prove it opens, then wipe and delete NAME.txt.

    Nothing is deleted unless the encrypted profile was written and opened
    back to exactly the same cookies. Raises YTMusicWrapperError with what
    went wrong (the .txt is then left as it was).
    Called by: _cookies_encrypt_old().
    """
    plain = folder / f"{name}.txt"
    dest = folder / f"{name}.enc"
    if os.path.lexists(dest):
        raise YTMusicWrapperError(f"an encrypted profile '{name}' already exists; the .txt was left "
                                  f"as it is (delete it yourself if it is the same login)")
    source, _total, _ours = _checked_cookie_file(str(plain), f"Profile '{name}'")
    data = _read_small_file(Path(source), _COOKIE_MAX_BYTES, require_owner=True)
    if data is None:
        raise YTMusicWrapperError("it could not be read")
    from .keyring_logins import (
        _cookie_profile_key_id, _discard_cookie_profile_key, _hold_typed_password, _open_cookie_profile,
        _seal_cookie_profile)
    # One password for this profile's seal and its check-open; each profile asks for its own, and none is kept.
    with _hold_typed_password():
        sealed = _seal_cookie_profile(data, name)
        key_id = _cookie_profile_key_id(sealed)
        try:
            if _open_cookie_profile(sealed, name) != data:
                raise YTMusicWrapperError("the encrypted copy did not open to the same cookies")
            _atomic_write_private(dest, sealed)
        except Exception:
            _discard_cookie_profile_key(name, key_id)
            raise
    _wipe_and_delete(plain)


def _cookies_encrypt_old(args: argparse.Namespace) -> int:
    """`cookies encrypt-old`: encrypt every older plain NAME.txt profile with your password.

    encrypts saved profiles and stopped using the plain ones. This
    keeps your old profiles: each is checked, encrypted, proved to open to
    the same cookies, and only then is the plain copy overwritten and
    deleted. Profiles that fail are named and left as they were. Each profile
    gets its own new password (typed twice to confirm); none is kept afterwards.
    Returns 0 when every one was done, else 1. Called by: _cmd_cookies(), services.login_encrypt_old().
    """
    folder = _cookie_folder(create=False)
    legacy = _legacy_profiles(folder)
    if not legacy:
        get_ui().say("There are no older unencrypted profiles.")
        return 0
    failed = 0
    for name in legacy:
        try:
            _encrypt_old_profile(folder, name)
        except (OSError, YTMusicWrapperError) as exc:
            failed += 1
            get_ui().say(f"'{name}' not encrypted: {_clamp_text(str(exc), 300)}", error=True)
            continue
        get_ui().say(f"'{name}' is encrypted now; its plain copy was overwritten and deleted.")
    return 1 if failed else 0


def _cookies_use(args: argparse.Namespace) -> int:
    """Set (or with `none`, clear) the default login for download, mpv or both.

    Called by: _cmd_cookies().
    """
    get_ui().say(_store_cookie_default(args.source, _contexts_for(args.use_for)))
    return 0


def _cookies_choose(args: argparse.Namespace) -> int:
    """Pick a login from a numbered menu and save it as a default. Needs a terminal.

    Called by: _cmd_cookies().
    """
    if not sys.stdin.isatty():
        raise YTMusicWrapperError(
            f"`cookies choose` needs a terminal. Use `{PROG} cookies use SOURCE` instead."
        )
    options: list[tuple[str, Optional[str]]] = [*_login_options(),
                                                ("a cookies.txt file (you type its path)", None)]
    get_ui().say("Choose a login:")
    for number, (label, _text) in enumerate(options, 1):
        get_ui().say(f"  {number:>2}) {label}")
    raw = _cookie_question(f"Number [1-{len(options)}]: ")
    if not raw.isdigit() or not 1 <= int(raw) <= len(options):
        raise YTMusicWrapperError("That is not a number from the list.")
    _label, text = options[int(raw) - 1]
    if text is None:
        text = _cookie_question("Path to a cookies.txt file: ")
    choice = args.use_for
    if choice is None:
        answer = _cookie_question("Use it for: [1] download  [2] mpv (playback)  [3] both [3]: ") or "3"
        choice = {"1": "download", "2": "mpv", "3": "both"}.get(answer)
        if choice is None:
            raise YTMusicWrapperError("Answer 1, 2 or 3.")
    get_ui().say(_store_cookie_default(text, _contexts_for(choice)))
    return 0


def _login_options() -> list[tuple[str, str]]:
    """Every login you can choose: (label, what to store), "none" first.

    Saved keyring logins, saved cookie profiles, then browsers.
    Called by: _cookies_choose(), services.login_choices().
    """
    options: list[tuple[str, str]] = [("none (no login)", "none")]
    for name in _keyring_names(_load_cookie_config()):
        options.append((f"saved login '{name}' (keyring)", _KEYRING_PREFIX + name))
    for name in _list_profiles(_cookie_folder(create=False)):
        options.append((f"saved profile '{name}'", name))
    for browser in _BROWSERS:
        options.append((f"browser: {browser}", browser))
    return options


def _cookies_folder(args: argparse.Namespace) -> int:
    """Show, set, or reset (`default`) the folder where saved profiles live.

    Profiles in the old folder are not moved. Called by: _cmd_cookies(), services.login_folder().
    """
    cfg = _load_cookie_config()
    if args.path is None:
        folder = _cookie_folder(create=False)
        kind = "set by you" if cfg.get("folder") else "default"
        get_ui().say(f"Cookie folder ({kind}): {folder}")
        if not folder.is_dir():
            get_ui().say("  (not created yet; `cookies import` creates it)")
        return 0
    if args.path.strip().lower() == "default":
        cfg.pop("folder", None)
        _save_cookie_config(cfg)
        get_ui().say(f"Cookie folder reset to the default: {_cookie_folder(create=False)}")
        return 0
    folder = _checked_cookie_folder(args.path, create=True)
    cfg["folder"] = str(folder)
    _save_cookie_config(cfg)
    get_ui().say(f"Cookie folder set to {folder}.")
    get_ui().say("Profiles in the previous folder were not moved. Copy any you want here.")
    return 0


def _cookies_remove(args: argparse.Namespace) -> int:
    """Delete one saved profile (asks first unless --yes). Clears defaults that used it.

    Called by: _cmd_cookies(), services.login_remove_profile().
    """
    name = args.name
    if not _PROFILE_NAME_RE.match(name):
        raise YTMusicWrapperError("Profile names use 1-40 letters, digits, _ or -.")
    folder = _cookie_folder(create=False)
    path = folder / f"{name}.enc"
    if not os.path.lexists(path):
        raise YTMusicWrapperError(f"No saved profile named '{name}' in {folder}.")
    if not args.yes:
        if not sys.stdin.isatty():
            raise YTMusicWrapperError("Add --yes to delete without a question.")
        answer = _cookie_question(f"Delete the saved cookie profile '{name}'? [y/N] ").lower()
        if answer not in ("y", "yes"):
            get_ui().say("Kept.")
            return 0
    if path.suffix == ".enc":
        from .keyring_logins import _cookie_profile_key_id, _discard_cookie_profile_key
        data = _read_small_file(path, _COOKIE_MAX_BYTES * 2, require_owner=True) or b""
        _discard_cookie_profile_key(name, _cookie_profile_key_id(data))
    path.unlink()
    cfg = _load_cookie_config()
    defaults = _cookie_defaults(cfg)
    cleared = [context for context, value in defaults.items() if value == name]
    for context in cleared:
        defaults.pop(context)
    cfg["defaults"] = defaults
    _save_cookie_config(cfg)
    message = f"Deleted '{name}'."
    if cleared:
        message += f" It was the default for {', '.join(cleared)}; those are now off."
    get_ui().say(message)
    return 0


def _cookies_login(args: argparse.Namespace) -> int:
    """`cookies login`: sign in with a browser; use the login once, save it, or clear all first.

    Needs a terminal (or the window). It also turns the "sign in now?"
    question back on.
    Called by: _cmd_cookies(), services.login_signin() (the window).
    """
    if not get_ui().can_show_menus():
        raise YTMusicWrapperError("`cookies login` needs a terminal.")
    _signin_flow(for_command=False)
    cfg = _load_cookie_config()
    if cfg.pop("ask_signin", None) is not None:
        _save_cookie_config(cfg)
    return 0


def _cookies_keep(args: argparse.Namespace) -> int:
    """`cookies keep [on|off|test]`: let gpg-agent hold a saved login's password for 15 minutes.

    Off by default. With no argument, shows the setting. `off` also makes
    gpg-agent forget every held password at once. `test` runs
    _keep_self_test() and returns 1 if any step failed.
    Called by: _cmd_cookies(), services.login_keep().
    """
    state = getattr(args, "state", None)
    if state == "test":
        return _keep_self_test()
    if state is None:
        get_ui().say("gpg-agent holds a saved login's password for 15 minutes: "
              + ("on" if _keep_saved_login_enabled() else "off (the password is asked every time)"))
        return 0
    cfg = _load_cookie_config()
    cfg["keep_saved_login"] = state == "on"
    _save_cookie_config(cfg)
    if state == "off":
        _forget_kept_passwords()
        get_ui().say("Off: a saved login's password is asked every time; gpg-agent forgot any it held.")
    else:
        home = _tool_gnupg_home()
        get_ui().say("On: after a saved login's password is typed, this tool's own gpg-agent holds it\n"
              f"in memory for up to 15 minutes (settings: {home}/gpg-agent.conf).\n"
              "Opened logins are still deleted when each command ends. Any program running as\n"
              "you could ask that gpg-agent for the password during those 15 minutes.\n"
              f"Check it works here with: {PROG} cookies keep test")
    return 0


def _cookies_auth(args: argparse.Namespace) -> int:
    """`cookies auth [FILE|none]`: show, save or forget the ytmusicapi auth file for album lookups.

    Made with `ytmusicapi browser` (signed in to an account made just for
    this tool). Anonymous first: album lookups start signed out; this file
    is offered only when YouTube Music hides tracks from that lookup.
    --auth FILE on a command still uses a file from the start.
    Called by: _cmd_cookies().
    """
    path = getattr(args, "path", None)
    if path is None:
        auth = _saved_auth_file()
        get_ui().say("Auth file for album lookups: " + (auth or "none"))
        return 0
    get_ui().say(_store_auth_file(path))
    return 0


def _keep_self_test() -> int:
    """`cookies keep test`: check, step by step, that gpg-agent holding passwords works here.

    Uses a throw-away gpg folder in the in-memory runtime folder with a
    3-second limit, a made-up text and a random password, so your saved
    logins, keyring and real gpg-agent are not touched. Steps:
      1. encrypt a test text the way a saved login is encrypted
      2. read its salt (needed to file the password)
      3. before handing the password over, a decrypt must FAIL
      4. hand the password to gpg-agent
      5. now a decrypt without any password must SUCCEED
      6. after the time limit, a decrypt must FAIL again
      7. a wrong password handed over must NOT decrypt
      8. this tool's real gpg-agent.conf has the 15-minute limit
    Prints PASS/FAIL per step; returns 0 if all passed, else 1.
    Called by: _cookies_keep(), services.login_keep_test().
    """
    results: list[tuple[str, bool, str]] = []
    def check(label: str, ok: bool, detail: str = "") -> bool:
        """Record and print one step's PASS/FAIL; return `ok`.

        Called by: _keep_self_test(), once for each numbered step of the self-test.
        """
        results.append((label, ok, detail))
        get_ui().say(f"  [{'PASS' if ok else 'FAIL'}] {label}" + (f" ({detail})" if detail else ""))
        return ok
    get_ui().say("Checking that gpg-agent can hold a saved login's password (about 6 seconds) ...")
    test_ttl = 3
    # gpg-agent's socket lives in this folder; a Unix socket path may be at most ~104 characters on a
    # Mac, and macOS's temp folder alone is ~50, so the folder name is short and a long parent is replaced.
    parent = _unlocked_dir()
    if len(str(parent)) + len("/kt-xxxxxx/S.gpg-agent.browser") > 100:
        parent = user_temp_dir() or parent
    test_home = _ensure_private_dir(parent / f"kt-{secrets.token_hex(3)}")
    try:
        conf = _GPG_AGENT_CONF.replace(f"cache-ttl {_KEEP_SECONDS}".encode(),
                                       f"cache-ttl {test_ttl}".encode())
        _atomic_write_private(test_home / "gpg-agent.conf", conf)
        password = secrets.token_urlsafe(18)
        plain = b"ytmusic-cli keep self-test " + secrets.token_hex(8).encode()
        sealed = _gpg(["--symmetric", "--armor", "--cipher-algo", "AES256", "--s2k-mode", "3",
                       "--s2k-digest-algo", "SHA512", "--s2k-count", "65011712", "--output", "-"],
                      plain, password, home=test_home)
        if check("1. encrypt a test text", sealed.returncode == 0 and bool(sealed.stdout)):
            salt = _saved_login_salt(sealed.stdout, home=test_home)
            if check("2. read its salt", salt is not None) and salt is not None:
                check("3. nothing held yet: decrypt fails",
                      _gpg_cached_decrypt(sealed.stdout, home=test_home)[0] is None)
                check("4. hand the password to gpg-agent",
                      _agent_hold_password(salt, password, home=test_home))
                check("5. decrypt without a password works",
                      _gpg_cached_decrypt(sealed.stdout, home=test_home)[0] == plain)
                time.sleep(test_ttl + 1.5)
                check(f"6. after the time limit ({test_ttl}s here) decrypt fails",
                      _gpg_cached_decrypt(sealed.stdout, home=test_home)[0] is None)
                _agent_hold_password(salt, password + "x", home=test_home)
                check("7. a wrong password held does not decrypt",
                      _gpg_cached_decrypt(sealed.stdout, home=test_home)[0] is None)
        try:
            real_conf = (_tool_gnupg_home() / "gpg-agent.conf").read_bytes()
        except (OSError, YTMusicWrapperError) as exc:
            real_conf, why = b"", str(exc)
        else:
            why = ""
        check("8. this tool's gpg-agent.conf has the 15-minute limit",
              real_conf == _GPG_AGENT_CONF, why)
    except YTMusicWrapperError as exc:
        check("the test could run", False, str(exc))
    finally:
        _stop_tool_agent(test_home)
        shutil.rmtree(test_home, ignore_errors=True)
    failed = [label for label, ok, _ in results if not ok]
    if failed:
        get_ui().say(f"{len(failed)} step(s) FAILED. Keep `cookies keep off` until this passes.")
        return 1
    get_ui().say("All steps passed: `cookies keep on` works on this computer.")
    return 0


def _cookies_user_browsers(args: argparse.Namespace) -> int:
    """`cookies user-browsers [on|off]`: allow sign-in browsers owned by you, not root (off by default).

    Off, only browsers whose program and folders root alone can change are
    offered (others are listed as UNTRUSTED-BROWSER). On, programs owned by
    you are offered too, with a warning each time. With no argument, shows it.
    Called by: _cmd_cookies(), services.login_user_browsers().
    """
    state = getattr(args, "state", None)
    if state is None:
        get_ui().say("Sign-in browsers owned by you (not root): "
              + ("allowed, with a warning" if _user_browsers_allowed() else "not allowed"))
        return 0
    cfg = _load_cookie_config()
    cfg["allow_user_browsers"] = state == "on"
    _save_cookie_config(cfg)
    if state == "on":
        get_ui().say("On: browsers installed as you (for example in your home folder) are offered.\n"
              "WARNING: any program running as you could replace such a browser and see the\n"
              "Google sign-in. Browsers that pass Apple's signature check (for example in /Applications) do not have this risk.")
    else:
        get_ui().say("Off: only browsers that root alone can change are offered.")
    return 0


def _cookies_logout(args: argparse.Namespace) -> int:
    """`cookies logout NAME` deletes a saved login; `--all` deletes every login this tool keeps.

    Asks first unless --yes. Your normal browsers' logins are never touched.
    Called by: _cmd_cookies(), services.login_logout().
    """
    if bool(args.all) == bool(args.name):
        raise YTMusicWrapperError("Give a saved login's name, or --all (not both).")
    if args.all:
        what = "EVERY login this tool keeps (saved logins, cookie profiles, opened logins)"
    elif args.name not in _keyring_names(_load_cookie_config()):
        raise YTMusicWrapperError(f"No saved login named '{args.name}'. See `{PROG} cookies status`.")
    else:
        what = f"the saved login '{args.name}'"
    if not args.yes:
        if not sys.stdin.isatty():
            raise YTMusicWrapperError("Add --yes to delete without a question.")
        if _cookie_question(f"Delete {what}? [y/N] ").lower() not in ("y", "yes"):
            get_ui().say("Kept.")
            return 0
    if args.all:
        removed = _clear_all_logins()
        get_ui().say("Deleted: " + (", ".join(removed) if removed else "nothing was saved") + ".")
    else:
        _delete_keyring_login(args.name)
        get_ui().say(f"Deleted the saved login '{args.name}'. Defaults that used it are now off.")
    get_ui().say("Your normal browsers' own logins were not touched.")
    return 0
