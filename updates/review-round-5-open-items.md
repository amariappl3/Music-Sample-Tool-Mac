# Code review, round 5: status and scoring

Covers the ten review items for both packages (ytmusictool_linux/app and ytmusictool_mac/app).
Version: 14.4.4 (kept through rounds 5 to 8).

## Development history

- Round 4 review: released as 14.4.3 (review fixes). Notes: updates/14.4.3-review-fixes.md.
- Round 5 review (the ten items below), worked in rounds 6 to 10:
  - round 6: AcoustID notes, the lock, and the refused-answer reason (14.4.4);
  - round 7: background job warnings kept for 48 hours, `download --log JOB`, the Show logs window;
  - round 8: item 5 (keyring probe, Keychain retry, playback reason, sign-out, mpv check, trace, speed test).
  - round 9: a locked keyring stops with a clear message (5a); Ubuntu probe still to be run.
  - round 10: items 6 and 7 evaluated (for Linux testing); item 10 docstrings; item 14 (window constructors split); the shared answer list (`answers.py`); the custom-tag form; a 10-minute limit on the window's question wait; the numbered metadata menu; the gpg password note.
- Full list of changes: CHANGELOG.md. Release note: updates/14.4.4-refusal-reason-and-checks.md.

## Scoring

Each item scores 1 when done, 0.5 when partly done, and 0 when open. Item 5 is the average of its four
parts (5a to 5d), so it can take any value from 0 to 1.

| # | Item | Score | Status |
|---|------|-------|--------|
| 1 | Mac: never run on a real Mac | 0 | Open. Out of scope for this round, by request. |
| 2 | Background downloads discard their warnings | 1 | Done in round 7. |
| 3 | Beginner guide incomplete | 0 | Pinned by request until the codebase is settled (see item 16 note below). Needs tutorials for `job_notes.py`, the Show logs window and the round 10 modules. Versioning: the Linux guide still says 14.4.3 (the launcher is now named 14.4.4_Linux.py on Linux and 14.4.4_Mac.py on the Mac, and the test is stress_14_4_4.py); correct it with this item, since version naming may change. The Mac guide (YTMusic_CLI_Mac_Beginner_Guide.docx) already uses 14.4.4. |
| 4 | Broad exception handlers | 0 | Open. Audit not started. |
| 5 | Keyring, Mac, mpv, CVE refusal, stress items | 0.9 | See the breakdown below (average of 5a to 5d). |
| 6 | Waits with no time limit (download workers) | 0 | Evaluated in round 10, code unchanged, for Linux testing. Two untimed waits remain in `background.py`: the idle worker at line 385 (ended by `stop`, which notifies it) and the wait for another thread's download of the same track at line 426 (released in a `finally`). The GUI question wait is bounded (30 s slices, gives up after 600 s). Test to run on Linux: stop while a worker is idle; stop while a second track waits for the same video; a stuck window answers nothing for 10 minutes. |
| 7 | Complex, oversized functions | 0.5 | Partly done in round 10. The three window `__init__` functions (DownloadsPanel, MainWindow, LoginsPanel) are split into helper methods; the window and logins suites pass on Linux. Still open: 37 functions of 60 lines or more. The largest: `_build_parser` 281 lines (cli.py), `_cmd_download` 145 (commands_download.py), `_download_once` 129 (download.py). Split the rest only after the core suite runs on Linux (it cannot run in the sandbox), starting with `_build_parser` as a table, which changes no behaviour. |
| 8 | Duplicated logic and drift (Linux and Mac copies) | 0.8 | `tools/check_copies.py` (identical in both trees) checks the two copies: 111 of 111 checks pass. Run it as `python3 tools/check_copies.py <linux copy> <mac copy>`, from either tree. Genuine drift is fixed: the Mac fixture `tests/fixtures/youtube_live.json` (a public-handle recording, checked for private data), the Mac `__init__.py` line wrapping, and the Linux `tools/lock_dependencies.py` and `ytmusic_gui/launch.py` (now identical to the Mac versions; the lock name is chosen by platform). Every other difference is a recorded platform difference with its reason in the checker. The versions are named per OS: `14.4.4_Linux` and `14.4.4_Mac`, with launchers `14.4.4_Linux.py` and `14.4.4_Mac.py` (the checker reads them). |
| 9 | Two numbers from the Ubuntu run | 0 | Open. Needs the output of that run. |
| 10 | Minor readability | 0.5 | Partly done in round 10: stale behaviour docstrings corrected in both copies (`download.py` `answer`, `background.py` `_resolve_question`). A wider docstring audit is not done. |

Total: 2.9 of 10 (after round 7: 1.0; after round 8: 1.7; after round 9: 1.8; after round 10: 2.9). Item 5 is 0.875 exactly, shown as 0.9; the total uses 0.875.

Item 16 (the beginner guide) is pinned until the end, by request: its tutorials would have to be rewritten as the codebase changes. It is scored 0 and is not counted as open work for this round.

### Item 5 breakdown

| Part | Score | Status |
|------|-------|--------|
| 5a. Keyring delete and lookup (Ubuntu) | 0.5 | Probe run on Ubuntu: a locked keyring answers exit 1 with no text, the same as a missing login. The keyring's Locked flag (read with gdbus) tells them apart, and it was confirmed on that machine. Round 9 makes a locked keyring stop with a clear message, and an unreadable Locked flag stops loudly too. Scored 0.5 until the round 9 checks pass on Ubuntu. |
| 5b. Mac Keychain timeout, recheck, retry | 1 | Done. Limits: 100 s timeout, 5 s wait, 15 s recheck, 3 tries (6 minutes worst case). Not run on macOS. |
| 5c. Playback status line shows the reason | 1 | Done, in the terminal and both windows. |
| 5d. Smaller fixes | 1 | Done: login defaults kept, sign-out continues, mpv check not cached, trace lines, speed test, and (round 10) the silent fallback in `_gpg_cached_decrypt()` now prints why gpg-agent was not asked. |

## Checks on Ubuntu

From the app folder, after the round 7 and round 8 patches are applied:

    ruff check .
    python3 tests/test_14_notes.py
    python3 tests/test_14_job_logs.py
    python3 tests/test_14_logins.py
    python3 tests/test_14_fixes.py
    python3 tests/test_14_answers.py
    python3 tests/test_14_interrupts.py   (refuses to run as root: use a normal account)
    python3 tests/test_14_gui.py            (needs a screen, or QT_QPA_PLATFORM=offscreen)
    python3 tests/probe_keyring_14_4_4.py   (5a: interactive; writes probe-keyring-report.txt)

The probe asks you to lock the login keyring part way through (Passwords or Seahorse: right-click
"Login", choose Lock), then to press Enter. Paste `probe-keyring-report.txt` into the chat.
It needs `secret-tool` (`sudo apt install libsecret-tools`).
