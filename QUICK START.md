# YTMusic Tool (macOS): Quick Start

This guide takes you from a fresh Mac to a working tool. The full beginner
guide, with a tutorial for each part of the code, is the Word/PDF guide.
`./ytmusic help` prints the built-in help, and `./ytmusic help <topic>` prints
one topic (for example `./ytmusic help playback`).

In this guide `./ytmusic` is the launcher in the package folder. Commands that
start with `python` run the program directly, without the launcher. Run
everything in Terminal (Applications > Utilities > Terminal).

Note: this copy was built and checked on Linux by simulating macOS. Its
macOS-only parts (Keychain, signatures, the private folder) have not yet been
run on a real Mac. Run the self-check (step 4) and report any `FAIL` line.

## The short version

If you just want it running (macOS, with Homebrew):

1. Install the programs in step 1: `brew install python@3.14 mpv ffmpeg chromaprint gnupg`
2. In this folder: `python3 install.py`
3. Run: `./ytmusic search "daft punk"` or `./ytmusic gui`

The rest of this guide explains each step and what to do when something stops.

The steps are numbered. Steps 1, 2, 4 and 5 are the same for both setup
options. Step 3 is where the locked libraries are installed, and it has two
options: a manual self setup (option 1) or the install script (option 2).

---

## Step 1: Install the system programs

Install Homebrew first if you do not have it (https://brew.sh). Then run:

    brew install python@3.14 mpv ffmpeg chromaprint gnupg

Python 3.14 can also come from the python.org installer instead; use either.

What each one does:

| Program | Needed for | Required? |
|---|---|---|
| mpv, version 0.42.0 or newer, with yt-dlp support | playing music (the tool stops without it) | **yes** |
| Python 3.14 | the private environment (the locked libraries were built with it) | **yes** |
| ffmpeg | writing tags into downloaded files | optional, recommended |
| chromaprint (fpcalc) | AcoustID checks of downloads (only when a key is set) | optional |
| gnupg (gpg) | protecting saved cookie profiles and logins (see `./ytmusic help cookies`) | optional, recommended |

The window (PySide6) and the libraries it needs come with the locked libraries
in step 3, so nothing else is needed for it. Saved logins on a Mac use the
Keychain (macOS's built-in password store), so there is nothing to install for
them.

Two things to check:

- **mpv version.** Run `mpv --version`. The first line must say 0.42.0 or
  newer. The tool refuses older versions (CVE-2026-123095 is fixed from 0.42.0),
  and it needs a build with yt-dlp support. The install script checks this and
  tells you.
- **Python 3.14.** Check with `python3 --version`. A different version is
  refused, because the locked libraries were built with Python 3.14. If you have
  no Python 3.14, install it with `brew install python@3.14` or from python.org.

You can check all of this at any time with `python3 install.py --check` (step 3).

---

## Step 2: Get the package folder

Keep the whole folder together. It includes `tests/` (the self-check, which
travels with the package) and `tools/` (the lock-file tools).

If the launcher will not run, make it runnable with `chmod +x ytmusic` in the
folder, or run it as `sh ytmusic ...`. The install script sets the permission
for you.

Do not run anything with `sudo` from this folder. The tool refuses to run as
root.

---

## Step 3: Install the locked libraries

The locked libraries are listed in `requirements-macos.lock` with the exact
version and file hash of each one. Installing from that file means pip refuses
any file whose hash does not match, so a changed or swapped download is caught.

Choose one option.

### Option 1: Self setup (manual)

Run these in Terminal, in the package folder:

    python3.14 -m venv .venv
    . .venv/bin/activate
    python -m pip install --upgrade pip
    pip install --require-hashes -r requirements-macos.lock
    python -m pip check

`.venv` is the tool's private environment: a folder of Python libraries used
only by this tool. Activate it (`. .venv/bin/activate`) in every new Terminal
window before you run `python 14.4.8_Mac.py ...` directly. The launcher does
not need activation.

`pip check` should print `No broken requirements found.`

### Option 2: Install script (recommended)

    python3 install.py

Run it in the package folder, as your normal user. It does this, in order:

1. refuses to run as root;
2. checks the system programs from step 1, and prints the install command for
   anything missing (it never runs Homebrew itself);
3. finds Python 3.14 (re-running itself with it if your `python3` is older);
4. creates `.venv`, or reuses it if it was built with Python 3.14;
5. upgrades pip inside `.venv`;
6. installs `requirements-macos.lock` with `--require-hashes`;
7. checks that every installed library is at its locked version, and runs `pip check`;
8. makes `ytmusic` runnable.

It is safe to run again. Options:

    python3 install.py --check       report what is missing; change nothing
    python3 install.py --force       delete .venv and build it again
    python3 install.py --selfcheck   also run the self-check at the end

If it stops with a `MISSING` or `PROBLEM` line, fix that item (step 1) and run
it again. If a run stops part way, running it again picks up from there.

---

## Step 4: Check the install

From the package folder:

    ./ytmusic selfcheck

This runs the offline self-check (`tests/stress_14_4_8.py --quick --offline`).
It replays saved YouTube answers, so it needs no network. Add `--only C,D` to
run some sections, or `--log out.txt` to save the report.

What to expect: every line `PASS`. Some lines are `SKIP`, which is normal:
`H14` (pip-audit is a developer tool, see the developer tools section) and
`H15` (needs `--network`).

A `FAIL` line means something is wrong. Report it with the line from the report.

---

## Step 5: First commands

From the package folder:

    ./ytmusic search "daft punk around the world"
    ./ytmusic play "daft punk around the world"
    ./ytmusic queue add "daft punk one more time"
    ./ytmusic queue play
    ./ytmusic skip
    ./ytmusic pause
    ./ytmusic download "daft punk one more time" --format m4a
    ./ytmusic gui

---

## Updating

- **Libraries are pinned** in `requirements-macos.lock`, and yt-dlp is one of
  them. To update one, edit `requirements.in` if you want a specific change, then
  run `python tools/lock_dependencies.py` (online). It re-resolves the locked
  versions and their hashes. Then run step 3 again and the self-check.
  Do not upgrade a library by hand inside `.venv`: the self-check then reports the
  mismatch (H13), by design.

## Developer tools (optional)

The developer tools (ruff, mypy, pip-audit) have their own lock, so a normal
install stays small. To make their lock:

    python tools/lock_dev_tools.py OUTDIR

This writes `dev-macos.txt` (one file for Apple Silicon and Intel) and the Linux
files into OUTDIR. Install the Mac one with:

    .venv/bin/python -m pip install --require-hashes -r OUTDIR/dev-macos.txt

## Where things are stored

- Your music library defaults to `~/Music/YTMusic`.
- Caches of recent answers (`resolved-*.json`) and refusal logs are kept in the
  tool's own folder, next to the code.
- Saved cookie profiles are encrypted. Treat them like a password.

## Moving or removing the tool

To move it, copy the whole folder and run step 3 again in the new place,
because `.venv` stores absolute paths. To remove it, delete the folder. The
library folder (`~/Music/YTMusic`) is separate: the tool does not delete it.

## If something goes wrong

- `./ytmusic help troubleshooting` lists common messages and what each means.
- A `MISSING` or `PROBLEM` line from the install script: fix that item in step 1.
- `.venv` missing when you run `./ytmusic`: run step 3.
- A message about a folder or library that another account could change: fix the
  folder's permissions, then start again. The tool refuses to run code another
  account could change, by design.
- Playback that stays silent: `./ytmusic help playback` explains the mpv checks.
