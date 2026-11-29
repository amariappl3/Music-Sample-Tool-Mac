# YTMusic Tool (macOS): Quick Start

This guide gets the tool running from its source folder on a Mac and shows
the commands you use most. The full beginner guide, with a tutorial for each
part of the code, is in the Word/PDF guide. `python3 14.4.8_Mac.py help`
prints the built-in help, and `python3 14.4.8_Mac.py help <topic>` prints
one topic (for example `help playback`).

In this guide `{prog}` means the command you type. From the source folder
it is `python 14.4.8_Mac.py` once the virtual environment is active, so
`{prog} search "daft punk"` means `python 14.4.8_Mac.py search "daft punk"`.

Note: this copy was built and checked on Linux by simulating macOS. Its
macOS-only parts (Keychain, signatures, the private folder) have not yet been
run on a real Mac. Run the self-check in step 5 and report any `FAIL` line.

## 1. What you need

- Python 3.14. The locked libraries were made with Python 3.14.4. Install it
  from python.org or with Homebrew (`brew install python@3.14`).
- mpv, for playback: `brew install mpv`. The tool only runs mpv from trusted
  install folders (`/opt/homebrew/bin`, `/usr/local/bin`, `/usr/bin`).
- Optional, for specific features:
  - ffmpeg (`brew install ffmpeg`): needed to re-tag downloaded files.
  - fpcalc (`brew install chromaprint`): AcoustID checks.
  - gnupg (`brew install gnupg`): encrypted saved logins.

No administrator password is needed to run the tool itself.

## 2. Create the virtual environment

Run these in Terminal, in the folder that holds `14.4.8_Mac.py`:

    python3.14 -m venv .venv
    . .venv/bin/activate
    python -m pip install --upgrade pip

`.venv` is a private folder of Python libraries for this tool. Activate it
(`. .venv/bin/activate`) in every new Terminal window before you run the tool.

## 3. Install the locked libraries

    pip install --require-hashes -r requirements-macos.lock

`requirements-macos.lock` lists the exact version and file hash of every
library the tool uses on a Mac. `--require-hashes` makes pip refuse any file
that does not match its recorded hash. Do not edit the lock file by hand.

## 4. First commands

With the environment active:

    python 14.4.8_Mac.py search "daft punk around the world"
    python 14.4.8_Mac.py play "daft punk around the world"
    python 14.4.8_Mac.py queue add "daft punk one more time"
    python 14.4.8_Mac.py queue play
    python 14.4.8_Mac.py skip
    python 14.4.8_Mac.py pause
    python 14.4.8_Mac.py download "daft punk one more time" --format m4a

The window needs PySide6, which is in `requirements-macos.lock`:

    python 14.4.8_Mac.py gui

Saved logins on a Mac use the Keychain (macOS's built-in password store) and
encrypted cookie profiles, so the tool needs the Cryptodome library
(pycryptodomex), which is in the lock file.

## 5. Check that it works

Run the self-check from the source folder, with the environment active:

    python tests/stress_14_4_8.py --quick --offline

`--offline` replays saved YouTube answers, so it does not need a network.
Add `--network` to also check YouTube's live sign-in wording, `--only C,D`
to run just some sections, and `--log out.txt` to save the full report.

The self-check refuses to run as root, so run it as your normal user. A
`FAIL` line means something is wrong. Report it with the line from the report.

## 6. Updating

- **yt-dlp** (the YouTube download engine) changes often. Upgrade it inside
  the environment with `pip install -U yt-dlp`.
- **Other libraries** are pinned. To change one, edit `requirements.in`, then
  run `python tools/lock_dependencies.py` (online) to rewrite the lock file.
  Then run the step 3 install again and the self-check.

## 7. Developer tools (optional)

The developer tools (ruff, mypy, pip-audit) are kept in a separate lock so a
normal install stays small. To make their lock:

    python tools/lock_dev_tools.py OUTDIR

This writes `dev-macos.txt` (one file for Apple Silicon and Intel) and the
Linux files into OUTDIR. Install the Mac one with:

    pip install --require-hashes -r OUTDIR/dev-macos.txt

## 8. Where things are stored

- Your music library defaults to `~/Music/YTMusic`.
- Caches of recent answers (`resolved-*.json`) and refusal logs are kept in
  the tool's own folder, next to the code.
- Saved cookie profiles are encrypted. Treat them like a password.

## 9. Moving or removing the tool

To move it, copy the whole folder and create a new `.venv` in the new place
(steps 2 and 3), because a virtual environment stores absolute paths. To
remove it, delete the folder. The library folder (`~/Music/YTMusic`) is
separate: the tool does not delete it.

## 10. If something goes wrong

- `help troubleshooting` lists the common messages and what each means.
- A message that says a program was not found: install it (section 1).
- A message about a folder or library that another account could change: fix
  the folder's permissions, then start again. The tool refuses to run code
  another account could change, by design.
- Playback that stays silent: `help playback` explains the mpv checks.
