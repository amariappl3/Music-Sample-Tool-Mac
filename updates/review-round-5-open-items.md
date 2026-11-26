# Code review, round 5: status and scoring

Covers the ten review items for both packages (ytmusictool_linux/app and ytmusictool_mac/app).
Version: 14.4.4 (kept through rounds 5 to 8).

## Development history

- Round 4 review: released as 14.4.3 (review fixes). Notes: updates/14.4.3-review-fixes.md.
- Round 5 review (the ten items below), worked in rounds 6 to 8:
  - round 6: AcoustID notes, the lock, and the refused-answer reason (14.4.4);
  - round 7: background job warnings kept for 48 hours, `download --log JOB`, the Show logs window;
  - round 8: item 5 (keyring probe, Keychain retry, playback reason, sign-out, mpv check, trace, speed test).
- Full list of changes: CHANGELOG.md. Release note: updates/14.4.4-refusal-reason-and-checks.md.

## Scoring

Each item scores 1 when done, 0.5 when partly done, and 0 when open. Item 5 is the average of its four
parts (5a to 5d), so it can take any value from 0 to 1.

| # | Item | Score | Status |
|---|------|-------|--------|
| 1 | Mac: never run on a real Mac | 0 | Open. Out of scope for this round, by request. |
| 2 | Background downloads discard their warnings | 1 | Done in round 7. |
| 3 | Beginner guide incomplete | 0 | Open. Needs chapters for `job_notes.py` and the Show logs window. |
| 4 | Broad exception handlers | 0 | Open. Audit not started. |
| 5 | Keyring, Mac, mpv, CVE refusal, stress items | 0.7 | See the breakdown below. |
| 6 | Waits with no time limit (download workers) | 0 | Open. |
| 7 | Complex, oversized functions | 0 | Open. |
| 8 | Duplicated logic and drift (Linux and Mac copies) | 0 | Open. |
| 9 | Two numbers from the Ubuntu run | 0 | Open. Needs the output of that run. |
| 10 | Minor readability | 0 | Open. |

Total: 1.7 of 10 (after round 7: 1.0; after round 8: 1.7).

### Item 5 breakdown

| Part | Score | Status |
|------|-------|--------|
| 5a. Keyring delete (Ubuntu) | 0 | Probe written. The fix waits for your probe report. |
| 5b. Mac Keychain timeout, recheck, retry | 1 | Done. Limits: 100 s timeout, 5 s wait, 15 s recheck, 3 tries (6 minutes worst case). Not run on macOS. |
| 5c. Playback status line shows the reason | 1 | Done, in the terminal and both windows. |
| 5d. Smaller fixes (5 of 6 parts done) | 0.8 | Done: login defaults kept, sign-out continues, mpv check not cached, trace lines, speed test. Open: the silent fallback in `_gpg_cached_decrypt()`. |

## Checks on Ubuntu

From the app folder, after the round 7 and round 8 patches are applied:

    ruff check .
    python3 tests/test_14_notes.py
    python3 tests/test_14_job_logs.py
    python3 tests/test_14_logins.py
    python3 tests/test_14_fixes.py
    python3 tests/test_14_gui.py            (needs a screen, or QT_QPA_PLATFORM=offscreen)
    python3 tests/probe_keyring_14_4_4.py   (5a: interactive; writes probe-keyring-report.txt)

The probe asks you to lock the login keyring part way through (Passwords or Seahorse: right-click
"Login", choose Lock), then to press Enter. Paste `probe-keyring-report.txt` into the chat.
It needs `secret-tool` (`sudo apt install libsecret-tools`).
