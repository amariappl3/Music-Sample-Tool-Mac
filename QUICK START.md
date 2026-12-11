# YTMusic Tool (macOS): Quick Start

This guide takes you from a fresh Mac to a working tool. The full beginner
guide, with a tutorial for each part of the code, is the Word/PDF guide.
`./ytmusic help` prints the built-in help, and `./ytmusic help <topic>` prints
one topic (for example `./ytmusic help playback`).

In this guide `./ytmusic` is the launcher in the package folder. Commands that
start with `python` run the program directly, without the launcher. Run
everything in Terminal (Applications > Utilities > Terminal).

Note: this copy is built on Linux, and its tests have also been run on a real
macOS machine (GitHub's hosted Apple Silicon Mac). Not covered there: the
Keychain's "allow access" question (it needs a person to click) and Intel Macs.
Run the self-check (step 4) and report any `FAIL` line.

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
| ffmpeg (with ffprobe) | writing tags into downloaded files, and the **Convert** tool (it stops with a clear message without them) | optional, recommended |
| chromaprint (fpcalc) | AcoustID checks of downloads (only when a key is set) | optional |
| gnupg (gpg) | protecting saved cookie profiles and logins (see `./ytmusic help cookies`) | optional, recommended |

The window (PySide6) and the libraries it needs come with the locked libraries
in step 3, so nothing else is needed for it. Saved logins and the Google Drive
sign-in on a Mac use the Keychain (macOS's built-in password store), so there is
nothing to install for them.

Two things to check:

- **mpv version.** Run `mpv --version`. The first line must say 0.42.0 or
  newer. The tool refuses older versions (CVE-2026-123095 is fixed from 0.42.0),
  and it needs a build with yt-dlp support. The install script checks this and
  tells you.
- **Python 3.14.** Check with `python3 --version`. Any other version, older or newer, is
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
    pip install --require-hashes -r requirements-macos.lock
    python -m pip check

`.venv` is the tool's private environment: a folder of Python libraries used
only by this tool. Activate it (`. .venv/bin/activate`) in every new Terminal
window before you run `python 15.4.1_Mac.py ...` directly. The launcher does
not need activation.

`pip check` should print `No broken requirements found.`

### Option 2: Install script (recommended)

    python3 install.py

Run it in the package folder, as your normal user. It does this, in order:

1. refuses to run as root;
2. checks the system programs from step 1, and prints the install command for
   anything missing (it never runs Homebrew itself);
3. finds Python 3.14 (re-running itself with it if your `python3` is another version);
4. creates `.venv`, or reuses it if it was built with Python 3.14;
5. installs `requirements-macos.lock` with `--require-hashes` (pip is not upgraded: the pip that
   comes with Python checks the hashes, so nothing unchecked is downloaded first);
6. checks that every installed library is at its locked version, and runs `pip check`;
7. makes `ytmusic` runnable.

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

This runs the offline self-check (`tests/stress_15_4_1.py --quick --offline`).
It replays saved YouTube answers, so it needs no network. Add `--only C,D` to
run some sections, or `--log out.txt` to save the report.
The Convert tests also need ffmpeg and ffprobe, and the one that plays tracks needs mpv; without them those
parts are skipped, not failed.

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
    ./ytmusic download --defer      # after "Requested format is not available": save the failed tracks for later
    ./ytmusic download --later      # a few hours on: queue them again
    ./ytmusic convert ~/Music/YTMusic/some-song.m4a --format mp3 --quality 192k
    ./ytmusic gui

---

## Updating the tool

The tool can check for and install its own updates:

    ./ytmusic update --check     # only reports; exit code 10 means an update is waiting
    ./ytmusic update --dry-run   # runs every check the install would run, then stops
    ./ytmusic update             # if a newer version is waiting, asks, then installs it

The window does the same: **File > Check for updates ...**, or the **Update** button on the status bar.

What an update does:

- It fetches only from the project's fixed address and branch (`main` of `https://github.com/amariappl3/Music-Sample-Tool-Mac.git`). Your `.git/config` is not used, so it cannot point the update somewhere else.
- It installs only a commit that is **signed by a key listed in `update-signers`** (the copy you already have, not the one being fetched), that is a **newer version** than yours, and that can be added to your copy as a fast-forward. Your own commits are never lost.
- It then runs `python3 install.py`. If that fails, the folder goes back to your old commit and the install runs again, so the libraries match the code.
- Close and reopen the window afterwards to use the new version. A player that is running keeps playing.

An update is refused, with one sentence saying why, when it runs as root, the package folder or anything in it can be changed by another account, `update-signers` is missing, you are not on `main`, a tracked file has changes you made by hand, another update is running, or the background downloader is running (stop it with `./ytmusic download --stop`). Nothing is changed when an update is refused.

**One-time step:** a copy made before this command existed has no `ytmusic update`. Update that copy once by hand, then use the command:

    cd <package folder>
    git status           # should show nothing you changed by hand
    git pull
    python3 install.py   # rechecks the libraries; safe to run again
    ./ytmusic selfcheck

- Your music library and saved logins are outside the repository (see `.gitignore`), so `git pull` does not touch them.
- If `git status` lists files you changed, save or commit them first, or `git pull` may refuse.
- The `updates/` folder has the notes for each version. `CHANGELOG.md` has the full change log.

## Updating the libraries


- **Libraries are pinned** in `requirements-macos.lock`, and yt-dlp is one of
  them. To update one, edit `requirements.in` if you want a specific change, then
  run `python tools/lock_dependencies.py` (online). It re-resolves the locked
  versions and their hashes. Then run step 3 again and the self-check.
  Do not upgrade a library by hand inside `.venv`: the self-check then reports the
  mismatch (H13), by design.
- To choose library versions for yourself only, use your own lock instead of editing
  `requirements.in` (section "Your own settings and lock file", below): a changed
  tracked file stops `./ytmusic update`.

## Step 6: Open the window (GUI)

The window uses the same tool and library folder as the commands. Start it from the package folder, in Terminal:

    ./ytmusic gui

- The window opens on your desktop. Run it from Terminal, not from a root shell.
- Only one window can be open at a time.
- **Play and the queue:** double-clicking a song, the **Play** button and `./ytmusic play` put the song into the queue as well, right after the track playing now (first when nothing is playing), so it plays next and shows on the **Queue** list. To only play it, tick **Only play it, do not add it to the queue** under **More options** (`play --no-queue`).
- **Convert audio files:** the **Convert** page (or `convert FILE --format mp3 --quality 192k`) re-encodes files or a folder (`--recursive`) into another format, beside the originals. **Keep** leaves each original; **Replace** deletes it only after the new file is checked, and asks first. Converting lossy to lossy loses a little quality each time, and nothing restores detail a file never had.
- **Copy an ID or a link:** right-click a search result, a queue track, or the heading of an album or playlist, then choose **Copy ID** or **Copy link**. With a row selected, `Ctrl+Shift+C` copies its ID and `Ctrl+Shift+L` its link (`Cmd` instead of `Ctrl` on a Mac). The ID is the plain YouTube ID (a playlist's own ID, without the `VL` that some pages add), and the link is rebuilt from it. A row whose ID is not usable shows a greyed line and copies nothing.
- Options: `--outdir FOLDER` (the library folder), `--auth FILE` (a YouTube Music auth file), `--no-tracker` (turns off the play tracker). `./ytmusic help overview` lists them all.
- If it will not open, the message names the missing part. A missing PySide6 means step 3 is not finished: run `python3 install.py` again.

## Uploading to Google Drive (optional)

The tool can copy audio files from your computer to your own Google Drive. It asks
Google for one permission, "drive.file": it can see and change **only the files it
uploads**, nothing else in your Drive. Your sign-in is kept only in the macOS
Keychain, never in a file. Full details: `./ytmusic help gdrive` and
[PRIVACY.md](PRIVACY.md).

1. **One-time setup: a Google client file.** Whoever runs the project's Google
   Cloud app creates an OAuth client of type **Desktop app** and downloads its
   JSON file. Save it, and make it private:

       mv ~/Downloads/client_secret_*.json ~/.config/ytmusic-cli/gdrive-client.json
       chmod 600 ~/.config/ytmusic-cli/gdrive-client.json

   Never put this file in the package folder or share it (git ignores it if you do).
2. **Sign in** (your browser opens; choose the account and allow the one permission):

       ./ytmusic gdrive login
       ./ytmusic gdrive status

   Or use **Sign in to Drive** on the window's **Logins** page.
3. **Upload.** The tool lists what it will send and asks first:

       ./ytmusic gdrive upload ~/Music/YTMusic/Artist/Album --recursive

   In the window: **Downloads** page, **Upload to Drive ...**. Uploads show in
   `./ytmusic transfer --status` and on the Downloads page.
4. **Sign out** when you like: `./ytmusic gdrive logout` (or **Sign out of Drive**).
   It revokes the tool's access at Google and deletes the sign-in here.

- **Only audio** (.m4a .mp3 .opus .flac .wav, checked by its contents), from your
  library unless you add `--allow-outside-library`. Links, hidden files, your
  settings and keys are always refused.
- **Nothing is deleted for good.** `--replace-remote` moves an earlier upload of
  the same name to Drive's trash; `--convert-to FORMAT --replace` moves the local
  original to the Trash (~/.Trash). Finder's Put Back does not work for files the
  tool moved: drag them back out of the Trash yourself. A file on another drive
  than your home folder is kept where it is, and the report says so.
- **"needs the Keychain"**: Drive upload keeps its sign-in in your login
  keychain. Run it in your own logged-in Mac session (not over SSH), with the
  keychain unlocked; if macOS asks whether the tool may use the keychain item,
  choose Always Allow.
- While the Google app is in **Testing** mode, Google ends each sign-in after 7
  days: `gdrive status` shows the date; run `gdrive login` again.

## Your own settings and lock file (optional)

Only for when you need something the defaults do not allow, such as an older mpv,
another Python or other library versions. README.md, "Your own settings and lock
file", explains each step and each message.

- **Do not edit `ytmusic_cli/constants.py`** or any other file git tracks. `./ytmusic update`
  refuses to run while one has changes, so you would have to undo your edit before every update.
- **What you can change** (all of it survives updates):
  - `~/.config/ytmusic-cli/overrides.toml`: `mpv_min_version` (default 0.42.0,
    lowest 0.34.0) and `python_version` (default 3.14, lowest 3.13). Nothing else.
  - your own lock: `requirements.local.in` and `requirements.local.lock` in the package folder.
  - environment variables: the list is in `./ytmusic help`, part "CONFIGURATION".
- **See what is changed:** `./ytmusic transfer --status` shows a `Customised:` line
  for each change, and for each setting it ignored, with the reason.

**Settings file.** Example: let the installer accept mpv 0.38.0.

    mkdir -p -m 700 ~/.config/ytmusic-cli
    printf 'mpv_min_version = "0.38.0"\n' > ~/.config/ytmusic-cli/overrides.toml
    chmod 600 ~/.config/ytmusic-cli/overrides.toml
    ./ytmusic transfer --status
    python3 install.py

The file must be private (`chmod 600`), or it is ignored. The tool still warns at
every start with an mpv older than 0.42.0. To undo: delete the file and run
`python3 install.py` again.

**Own lock, same Python (3.14).** Keep every library in the list; change only versions:

    cp requirements.in requirements.local.in
    .venv/bin/python -m pip install -r requirements.local.in
    .venv/bin/python tools/lock_dependencies.py --local
    chmod 600 requirements.local.lock
    python3 install.py

The installer says `[YOURS]   installing from YOUR lock requirements.local.lock`.
It refuses the lock until you run `chmod 600` on it.

**Own lock, another Python.** The lock must be made with that Python. Replace
`python3.13` with yours:

    cp requirements.in requirements.local.in
    OTHER_PYTHON=python3.13
    "$OTHER_PYTHON" -m venv ~/ytmusic-lock-env
    ~/ytmusic-lock-env/bin/python -m pip install -r requirements.local.in
    ~/ytmusic-lock-env/bin/python tools/lock_dependencies.py --local
    chmod 600 requirements.local.lock
    mkdir -p -m 700 ~/.config/ytmusic-cli
    printf 'python_version = "3.13"\n' >> ~/.config/ytmusic-cli/overrides.toml
    chmod 600 ~/.config/ytmusic-cli/overrides.toml
    python3 install.py --force
    rm -rf ~/ytmusic-lock-env

`--force` rebuilds `.venv`, which was built with Python 3.14.

**Later.** Check the libraries against your lock:

    YTMUSIC_LOCK_FILE="$PWD/requirements.local.lock" .venv/bin/python tools/lock_dependencies.py --check

When an update changes requirements.in, `./ytmusic transfer --status` and the
self-check say your lock is out of date: make it again. To go back to the
project's lock, delete `requirements.local.in` and `requirements.local.lock`,
remove any `python_version` line from overrides.toml, and run
`python3 install.py --force`.

## Developer tools (optional)

The developer tools (ruff, mypy, pip-audit) have their own lock, so a normal
install stays small. To make their lock:

    python tools/lock_dev_tools.py OUTDIR

This writes `dev-macos.txt` (one file for Apple Silicon and Intel) and the Linux
files into OUTDIR. Install the Mac one with:

    .venv/bin/python -m pip install --require-hashes -r OUTDIR/dev-macos.txt

To check that the guides and the help text still match the code (version numbers,
launcher and file names, commands, minimum versions, stale wording):

    python3 tools/check_docs.py

To change the version name (the launcher and test file names, the code, the README) for a new
release, commit your work first, then look at the plan before applying it:

    python3 tools/bump_version.py NEW_VERSION --dry-run
    python3 tools/bump_version.py NEW_VERSION

NEW_VERSION has three numbers, like 1.2.3. It never commits or pushes, and it puts everything
back if its own checks fail. Do the same in the Linux and the Mac copy.

## Where things are stored

- Your music library defaults to `~/Music/YTMusic`.
- Caches of recent answers (`resolved-*.json`) and refusal logs are kept in the
  tool's own folder, next to the code.
- Saved cookie profiles are encrypted. Treat them like a password.
- The Google Drive sign-in is kept only in the Keychain. The client file
  (`~/.config/ytmusic-cli/gdrive-client.json`) and the default Drive folder
  (`~/.config/ytmusic-cli/gdrive.json`) are private files in your settings folder.

## An app icon in Applications (optional, no developer account)

After step 3, run this from the package folder:

    python3 install.py --app

It writes `YouTube Music CLI.app` into `~/Applications`. Open it from Finder,
Spotlight or the Dock. It starts the window with the copy of the tool in this
folder, so an update with `git pull` and `python3 install.py` applies to the
app too.

- The app is made on your own Mac, so macOS normally opens it without asking.
  It is not signed with an Apple developer certificate. A copy sent to another
  Mac is treated as downloaded, and macOS then says it cannot verify the
  developer. There, open it with Control-click, then Open, or allow it in
  System Settings → Privacy & Security. Only do this for a copy you trust.
- If the app does not open, or you see the message about the package folder,
  read `~/Library/Logs/ytmusic-cli-app.log`.
- The app needs this folder to stay where it is. If you move it, run
  `python3 install.py --app` again from the new place.
- Remove it with `python3 install.py --remove-app`. Only a bundle this tool
  wrote is deleted; a bundle you made yourself with the same name is left alone.

## Moving or removing the tool

To move it, copy the whole folder and run step 3 again in the new place,
because `.venv` stores absolute paths. To remove it, delete the folder. The
library folder (`~/Music/YTMusic`) is separate: the tool does not delete it.

## If something goes wrong

- `./ytmusic help troubleshooting` lists common messages and what each means.
- A `MISSING` or `PROBLEM` line from the install script: fix that item in step 1.
- `ytmusic ... belongs to another account or can be changed by others; not running it.` The launcher
  refuses to run code another account could change. Make the folder yours (`chown -R $USER`) and
  remove write access for others (`chmod -R o-w`), then run it again.
- `Refusing to start: ... (part of a library folder) can be changed by another account.` A start-up file
  of the private environment (a `.pth` file or a sitecustomize file in `.venv`), or its folder, can be changed
  by others. The program is stopped before Python runs that file. Fix it the same way (`chmod -R o-w .venv`),
  and if you did not make that file yourself, delete the `.venv` folder and run step 3 again.
- `.venv` missing when you run `./ytmusic`: run step 3.
- A message about a folder or library that another account could change: fix the
  folder's permissions, then start again. The tool refuses to run code another
  account could change, by design.
- Playback that stays silent: `./ytmusic help playback` explains the mpv checks.
- A warning that the library index or the saved queue "could not be read, so it was NOT overwritten": the
  index file or queue file in your library folder is there but cannot be read. Nothing was
  changed. Fix its permissions and repeat the command. A warning that it "was damaged" means the file was cut
  off (a crash, a full disk): it was kept next to the new one with "damaged" in its name; copy back what you need.
