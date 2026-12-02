# Code review: YTMusic Tool 15.0.0 (Mac copy)

Reviewed 2026-12-01 at commit `5dd040b`. This review is read-only: no project files were changed and nothing was installed or run.
It combines three parallel reviews (security, code quality, architecture). The main claims of each were checked against the source before going in.

## Checks run

| Check | Result |
|---|---|
| `ruff check .` | **Not run.** ruff is not installed (no venv in the repo, not on PATH). |
| `mypy .` | **Not run.** mypy is not installed. |
| `pytest -q` | **Not run.** pytest is not installed, and the tests are standalone scripts, not pytest suites. They also need Python 3.14 (this machine has 3.12) and create a `.t13-XXXX` folder inside the project, so running them would not have been read-only. |

The review is therefore static only: the code was read, and import graphs and annotation counts were built with `ast`.

---

## Tier 1: Bugs and security issues

### Security

**S1. Medium: code can be planted in the project folder and run before the start-up check.** `15.0.0_Mac.py:9`, `15.0.0_Mac.py:144-149`, `ytmusic:51-52`, `ytmusic:82`
- **The gap:**
  - `_check_package()` checks `ytmusic_cli/`, `ytmusic_gui/` and site-packages, but never `_PROJECT` itself.
  - Python puts the script's folder first on `sys.path`, and line 9 (`from pathlib import Path`) runs before any check. A `pathlib.py`, `fnmatch.py` and so on placed in the project folder is therefore imported first.
  - The `ytmusic` launcher refuses a folder only if anyone at all can write to it (`-perm -o+w`). It does not refuse a folder that a group can write to.
  - On macOS every account shares the `staff` group. A project folder unpacked under `/Users/Shared`, or created with umask 002, can be written by every other account.
  - The `.app` from `install.py --app` and a direct `python3 15.0.0_Mac.py` take the same route.
- **Impact:** another local account's code runs as you, with access to your Keychain items and cookies.
- **Fix:**
  - Start the entry with `-I` (or `-P`) in the launcher and the `.app` stub.
  - Have the entry check `_PROJECT` and its parent folders with `_problem()` (which already has the shared-group rule) before importing anything outside the frozen modules.
  - Apply the same group rule in the launcher.

**S2. Medium: a typed password is kept for as long as the process runs, and it is reused for new logins.** `ytmusic_cli/keyring_logins.py:65`, `:349-350`, `:363`, `:372-373`, `:670`
- **The gap:**
  - `_ask_password()` stores the password in `_SESSION_PASSWORD` and returns it on every later call.
  - It is cleared only at exit or after a wrong password (`_clear_session_password`). `_forget_kept_passwords()` (`:670`) does not clear it, and neither do `cookies logout` or `keep off`.
  - In the long-running window (the GUI calls through `services`), one unlock silently unlocks every saved login and cookie profile until the window closes. That contradicts "keep off: asked every time".
  - `_ask_new_password()` also returns the cached value. A new saved login or cookie import made later in the same window is sealed with the old password, and the user is never asked to choose one.
- **Fix:**
  - Clear the cache once each unlock or seal finishes (keep it only within one CLI command).
  - Never let `_ask_new_password` use the cache.
  - Clear the cache in `_forget_kept_passwords()`.

**S3. Low: two ffmpeg calls lack the input protection that `convert.py` uses.** `ytmusic_cli/download.py:275-276`, `ytmusic_cli/tagging.py:413-421`
- `convert.py:329` and `convert.py:407` pass `-protocol_whitelist file`. The encode-after-download step and `_retag_existing` pass a plain `-i str(path)`.
- Retagging runs on library files, which can come from an imported notes bundle. A crafted "audio" file that ffmpeg reads as a playlist-type input could make ffmpeg open other protocols or local files.
- **Fix:** add `-protocol_whitelist file` and a `file:` prefix to both commands.

**S4. Low: on macOS the socket peer check only warns.** `ytmusic_cli/hardening.py:236-240`, `:254-273`
- `_peer_credentials_ok()` always returns True on a Mac; a peer from another account only produces a warning.
- This is low because the sockets live in 0700 folders. It is staged as a "shadow" check, but it is what this Mac copy ships.
- **Fix:** refuse when `peer_uid() not in (None, os.getuid())`.

**S5. Low: pip is upgraded without a hash check.** `install.py:386-388`
- `pip install --upgrade pip` runs before the hash-locked install, without `--require-hashes`.
- A hostile index (or `PIP_INDEX_URL`) gets code execution through pip itself, and then enforces the lock's hash checks with that untrusted pip.
- **Fix:** pin pip with a hash in the lock, or drop the upgrade.

**Worth testing on a real Mac (fails safe):** `_safe_executable` refuses symlinked programs (`hardening.py:366-373`). Homebrew's `/opt/homebrew/bin/{mpv,ffmpeg,gpg}` are symlinks into the Cellar, so a typical Homebrew Mac may report mpv or ffmpeg as missing.

### Correctness

**B1. `download --stop` leaves job reports saying "N waiting for an answer" for good.** `ytmusic_cli/background.py:918`
- `stop()` clears `self.questions` but never sends `_report(job_id, parked=-1, …)` for them. `_drop_old_questions_locked` (`:664-677`) does send it.
- `download --status` (`commands_download.py:597-598`, `:662`) then keeps counting questions that no longer exist. SIGTERM goes through `stop()` too, so it has the same effect.
- **Fix:** collect the cleared questions under the lock, then report `parked=-1` with a "downloader stopped" failure after releasing it.

**B2. `download --wait --parallel N` can download the same video twice at once.** `ytmusic_cli/download.py:1219-1250` and `ytmusic_cli/ytmusic_api.py:1004-1031`
- `resolve_playlist()` does not remove duplicate video IDs, and YouTube playlists often list a track twice. (Album rows are de-duplicated.)
- `download_tracks` sends every task to a thread pool that shares one `staging` folder, with no guard per video ID. The background downloader has that guard (`active_ids`).
- Two threads then write the same `Title [id].*` and `.part` paths, giving "move failed", "produced no file", or a stray "(2)" copy.
- **Fix:** de-duplicate by video ID in `download_tracks` or in `resolve_playlist`.

**B3. A private mpv (`--no-keep-alive`) keeps playing after Ctrl-C or an error.** `ytmusic_cli/commands_queue.py:720-722`, `:733-778`
- In the `block=True` path, `except BaseException: session.close(); raise` closes only the socket.
- mpv was started in its own session, so SIGINT never reaches it. The atexit reaper spares an `fg-<pid>` mpv while its owner (this process) is alive.
- `start_queue_with_login` also leaks `result.session` if the login retry raises, for example Ctrl-C at the password prompt.
- **Fix:** call `_end_private_mpv(session)` (`:781`) in the `block` branch, and wrap the retry in the same handler.

**B4. Stopping the downloader can let two threads download the same video.** `ytmusic_cli/background.py:415-419`
- The loop `while vid in self.active_ids and not self.stopping: wait()` exits once stopping is set. The thread then goes on to `active_ids.add(vid)` while another thread still owns `vid`.
- Both threads then move files into the library, and the first `finally` discards `vid` while the second is still running.
- **Fix:** after the wait, `if vid in self.active_ids: return False, "stopped", None`.

**B5. Every test suite with 256 failures reports success.** `tests/test_14_answers.py:132`, `tests/test_14_core.py:1543`, `tests/test_14_gui.py:1482`, `tests/test_14_logins.py:1039`, `tests/test_14_macos.py:605`, `tests/test_14_youtube.py:1105`
- These suites end with `sys.exit(FAILURES)`, and exit codes are taken modulo 256.
- `stress_15_0_0.py` and the self-check read only the exit code, so 256 failures (or 512) read as a pass.
- **Fix:** `sys.exit(1 if FAILURES else 0)`.

**B6. File I/O and osascript run while the downloader's lock is held.** `ytmusic_cli/background.py:664-677`, `:680-695`
- `_drop_old_questions_locked` calls `_report()` (flock plus an atomic write) while holding `self.cond`.
- `_next_answered_question` calls `_sync_attention()` (more writes, and possibly osascript with a 10 s timeout) while holding it too.
- Every download thread and the socket loop stall meanwhile, so status requests can hit their 5 s timeout.
- **Fix:** collect the expired questions under the lock, then report and sync after releasing it.

**B7. Smaller items**
- `ytmusic_cli/storage.py:23-25`: `sys.exit()` runs at import time when `fcntl` is missing, so merely importing a library module can end the process. Raise `YTMusicWrapperError` and let the entry point exit.
- `ytmusic_cli/playback.py` `_probe_stream_error`: `subprocess.run(text=True)` has no `errors=`. yt-dlp stderr that is not valid UTF-8 raises `UnicodeDecodeError`, which the handler does not catch. Add `encoding="utf-8", errors="replace"`.
- `ytmusic_cli/playback.py:132-133`: when the mpv reply buffer passes 1 MiB it is cleared mid-line, so the next parse fails with "Malformed mpv reply" instead of resynchronising. Drop up to and including the next `\n`.
- `ytmusic_cli/playback.py`, `MpvSession._stderr_pipe`: never closed. The mpv and prefetcher `Popen` objects are dropped without `wait()`, which leaks one fd per start in the long-running GUI and raises `ResourceWarning` on 3.14.
- `ytmusic_cli/commands_queue.py:476-484`, `queue_add`: if `append` fails partway, `appended_live` reports 0 although some tracks already reached mpv.
- `ytmusic_cli/cli.py:833-853`: the SIGTERM handler that raises `SystemExit` is also installed for `gui`. Under Qt it fires inside a slot and may skip `closeEvent` cleanup. Medium confidence; not run.

---

## Tier 2: Maintainability

**Structure**
- **Two copies of the same tool.**
  - `tools/check_copies.py:39-80` allows about 25 files to differ between the Mac and Linux copies. Five core modules (`secret_files`, `storage`, `playback`, `tagging`, `help_text`, `:63-67`) are marked `"to be recorded"`, so nobody has explained why they differ.
  - The Mac-side differences are mostly additions that already branch at run time (`tagging.py:101-106`, `playback.py`'s `/proc` fallback, `storage.py:199-232` `_say_once_a_day`). `note_editors.py` is identical in both copies and branches on `IS_MAC`, which shows one tree would work.
  - Every fix is made twice (`bump_version.py:15`: "Run it in each copy").
  - **Recommendation:** make `"to be recorded"` fail `check_copies` now, and merge into one tree behind a small platform facade later.
- **Platform checks are scattered.**
  - There are 11 raw `sys.platform` checks and about 25 `IS_MAC` uses across 11 modules.
  - `IS_MAC` is defined twice (`macos.py:20`, `note_editors.py:20`).
  - The lock-file name is worked out in two places (`ytmusic_gui/launch.py:15`, `tagging.py:102`).
- **The GUI bypasses its own API.**
  - `services.py:1` calls itself "everything a front end may call", and it has no `__all__`.
  - The GUI also imports 26 private names straight from CLI modules. Examples:
    - `ytmusic_gui/main_window.py:19` (`_delete_unlocked_copies`)
    - `ytmusic_gui/settings.py:17-18` (`_atomic_write_private`, `_config_dir`, `_read_small_file`)
    - `ytmusic_gui/launch.py:11-12`
  - **Recommendation:** add `__all__`, give these 26 names public wrappers in `services`, and add an import check to the stress test.
- **Hidden import cycles.** There are none at module top level, but three are held together by imports inside functions:
  - `constants → ui → hardening → macos → constants` (`constants.py:868,880`)
  - `cookie_files ↔ keyring_logins`
  - `commands_player ↔ commands_queue`
- **`constants.py` (881 lines) is not constants.**
  - It holds library loaders, trust checks, the `yt_tracker` loader, validation, exception classes, and a roughly 300-line Python program embedded as a string (`:555-720`) that ruff and mypy cannot see. It is also the most-imported module, and it depends on `ui`.
  - **Recommendation:** split it into leaf data plus small modules, and ship the mpv launcher as a real `.py` file.
- **Long functions.** `cli.py:392` `_build_parser` is 307 lines. Others: `commands_queue.queue_start` (86), `background._downloader_main` (76), `download.py:710` (77).
- **Version in file names.**
  - The version appears as `15.0.0_Mac.py`, `_ENTRY_NAME` (`constants.py:199`), `test_15_0_0.py` and `stress_15_0_0.py` (48 mentions), and every release renames files across 19 files (`bump_version.py:20-22`).
  - A file name that starts with a digit cannot be imported, so tests have to start subprocesses.
  - **Recommendation:** use a stable `main.py` / `__main__.py` and keep one version source.
- **Global mutable state.** There are module-level globals in about 10 places, for example `login_errors.py:32`, `hardening.py:262`, `storage.py:122`, `ui.py:151`, `convert.py:533`. Several are written from GUI worker threads with no lock.

**Error handling**
- There is one good exception root, `YTMusicWrapperError` (`constants.py:858`), but 39 broad `except Exception` handlers.
- 25 of them carry `# noqa: BLE001`, but ruff selects only `E9,F`. The suppressions are inert, and unmarked broad handlers get through: `cookies_command.py:150,205`, `ytmusic_api.py:318,402`.
- `downloader_client._save_report` suppresses `OSError`, so a report lost to a full disk disappears without even a `_trace`.

**Type hints on public functions**
- These are good: an `ast` count found 598 public functions with 5 missing annotations: `cli.py:244`, `download.py:69`, `download.py:86`, `ytmusic_gui/job_logs.py:109`, `ytmusic_gui/job_logs.py:114`.
- mypy is lenient: global `ignore_missing_imports`, no `check_untyped_defs`, and `tests/` is excluded.

**Tests**
- There are 41 hand-made `check()`/`FAILURES` harnesses with module globals, 21 `sys.path` hacks, and no fixtures or isolation. The stress runner sees only exit codes and stdout.
- Files are named by release (`test_14_*`), not by module, so you cannot tell what covers a module.
- No test references `commands_convert`, `commands_notes`, `downloader_state`, `browse_panel`, `help_panel`, `logins_panel` or `log_panel`.
- Nothing exercises B1–B4: a stop with questions waiting, duplicate IDs with `--parallel`, or Ctrl-C during `--no-keep-alive`.
- 8 test files write inside the project folder instead of a temp folder.
- The docstring at `tests/test_15_0_0.py:12-13` still describes the Linux setup ("gpg in /usr/bin, Ubuntu has them").
- **Recommendation:** run the existing checks under pytest. Their plain `assert` style ports cheaply, and a `ui` fixture can wrap `set_ui`.

**Dependency hygiene and packaging**
- `pyproject.toml` has no `[project]` table, so there is no `requires-python`, no dependency list and no scripts entry. Neither ruff nor mypy is told the target is Python 3.14.
- `requirements.in` and `install.py:69` refer to a Linux `requirements.lock` that this copy does not have.
- ruff's `extend-exclude` lists folders that do not exist here (`OldYTMusicAppV`, `Security & Testing_old`).
- There is no CI (no `.github/`), so locks, lint and tests run only when someone runs them by hand.
- The hash-locked install (`--require-hashes`, about 630 hashes) is good. Only the pip bootstrap (S5) sits outside it.

---

## Tier 3: Style inconsistencies within the repo

- **`Optional[X]` and `X | None`.** About 361 against about 10, sometimes in one signature (`ytmusic_gui/queue_panel.py:38`, `ytmusic_gui/search_panel.py:42`). Pick one.
- **`from __future__ import annotations`** appears in only 11 files (install.py, tools, `refusal_log.py`, some tests). It does nothing on 3.14.
- **Four output channels.** `print(file=sys.stderr)`, `get_ui().say`, `note()` and `_trace` are used side by side:
  - `commands_queue.py`: 36 `print` against 4 `say`
  - `login_errors.py`: 16 `print`
  - `download.py:530`

  A `print` in core code is lost when the window is started from Finder.
- **Paths.** `os.path` appears in 11 modules while the rest use `pathlib`. The fd-level `O_NOFOLLOW` code has a reason; `LibraryIndex.shared`'s `os.path.abspath` does not.
- **Library index.** `commands_queue.py:617` (`queue_clear`) and `queue_start` build a fresh `LibraryIndex(root)`, while sibling functions use `LibraryIndex.shared(root)` and its cache.
- **Helper placement.** `_is_transient` (network retry classification) lives in `storage.py:47` but is used by `ytmusic_api`.

---

## Top 5 fixes

1. **Close the planted-code gap at start-up (S1).**
   - Run the entry with `python -I` from the launcher and the `.app`.
   - Check `_PROJECT` and its parent folders with the shared-group rule before importing anything else.
   - Make the launcher refuse group-writable folders too.
2. **Stop keeping the typed password for the whole process (S2).**
   - Clear `_SESSION_PASSWORD` after each unlock or seal and in `_forget_kept_passwords()`.
   - Never reuse it in `_ask_new_password()`.
3. **Fix the downloader and playback bugs (B1–B4, B6).**
   - De-duplicate playlist video IDs before parallel downloads.
   - Report `parked=-1` when stopping.
   - Return early in `_run_track` if `vid` is still active.
   - Use `_end_private_mpv` on Ctrl-C.
   - Do file I/O outside `self.cond`.
   - Add a regression test for each.
4. **Make test and lint results trustworthy (B5, Tier 2).**
   - Use `sys.exit(1 if FAILURES else 0)` in the six suites.
   - Enable ruff `BLE`/`B`/`RUF100` so the `noqa` comments mean something, and set the 3.14 target for ruff and mypy.
   - Run the suites under pytest in CI.
5. **Stop the two copies drifting.**
   - Make `"to be recorded"` fail `tools/check_copies.py`.
   - Give `services.py` an `__all__` and route the GUI's 26 private imports through it.
   - Add `-protocol_whitelist file` to the two remaining ffmpeg calls (S3).
