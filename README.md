# YTMusic Tool

A command-line and window tool for searching, playing, queuing and downloading
from YouTube Music, and converting audio files you already have to another
format. Version 15.4.6. Runs on Linux and macOS.

## Quick install

You need Python 3.14 and mpv 0.42.0 or newer. Full details are in
[QUICK START.md](QUICK START.md), step 1.

1. Open a terminal in this folder.
2. Run the install script (it does not need administrator rights):

       python3 install.py

3. Try it:

       ./ytmusic search "daft punk"
       ./ytmusic gui

4. Check the install:

       ./ytmusic selfcheck

Open the window (needs a desktop session): `./ytmusic gui`.

For an app icon in ~/Applications, run `python3 install.py --app` (QUICK START.md has the details).

To update: `./ytmusic update --check` reports whether a new version is waiting, and `./ytmusic update` installs it after asking. The window has an Update button. QUICK START.md, "Updating the tool", has the details and the one-time step for an older copy.

Prefer to do it by hand? QUICK START.md has the manual setup as option 1.

## What it does

- Search, browse, play and queue songs, albums and playlists. Playing a song
  also puts it in the saved queue, right after the track playing now.
- Download them in the format and quality you would like (YouTube decides what
  it offers, so these are preferences).
- **Convert** audio files or whole folders to mp3, m4a, opus, flac or wav, with
  the bitrate, sample rate and channels you choose. It needs ffmpeg.
- **Upload to Google Drive** (optional): copy audio files you choose
  to your own Drive (`./ytmusic gdrive upload`, or **Upload to Drive** on the
  window's Downloads page). It can see only the files it uploads. Setup:
  QUICK START.md, "Uploading to Google Drive".
- Everything works from the command line and from the window (`./ytmusic gui`).

## Where to read next

- **[QUICK START.md](QUICK START.md)**: start here. Prerequisites, both setup
  options, updates, and troubleshooting.
- `./ytmusic help`: the built-in help. `./ytmusic help <topic>` shows one topic.
- The beginner guide (Word or PDF): a tutorial for the code.
- **[TERMS.md](TERMS.md)** and **[PRIVACY.md](PRIVACY.md)**: the terms of use (use only material you have
  the right to use) and the privacy policy, including what the upload feature can and cannot access.

## Your own settings and lock file (optional)

Most people never need this section. It explains what you can change, where to
change it, and how to check that the tool sees your change.
The steps were run on Linux; the commands are the same on a Mac.

**Do not edit `ytmusic_cli/constants.py`** (or any other file that git tracks)
to change a limit or a name. `./ytmusic update` refuses to run while a tracked
file has changes, and `git pull` refuses too when that file changed upstream, so
you would have to undo your edit before every update.
These are the places meant for your own setup. All of them survive updates:

| What you can change | Where | How |
|---|---|---|
| The oldest mpv the installer accepts, and the Python it builds with | `~/.config/ytmusic-cli/overrides.toml` | "Your settings file", below |
| The versions of the libraries the tool uses | `requirements.local.in` and `requirements.local.lock`, in this folder | "Your own lock file", below |
| Playback, download and logging switches (`YTMUSIC_...`, `MPV_...`) | environment variables | `./ytmusic help`, part "CONFIGURATION" |

Some things are never configurable, whatever you set: hash pinning, refusing to
run as root, the link and permission rules, the allowed-hosts list and the
secret rules.

To see everything you have changed, run:

```bash
./ytmusic transfer --status
```

Each change is a line that starts with `Customised:`. The window's Downloads
page and the self-check show the same lines. No such line means nothing is
changed. `./ytmusic help overrides` has a short summary of this section.

### Your settings file (overrides.toml)

The file holds two settings, and nothing else:

- `mpv_min_version`: the oldest mpv that `install.py` accepts. The default is
  0.42.0, and the lowest you can set is 0.34.0. With an mpv older than 0.42.0
  the tool still warns at every start, because older mpv does not refuse
  control characters in playlist entries. No setting turns that warning off.
- `python_version`: the Python that `install.py` builds the tool's environment
  with. The default is 3.14, and the lowest you can set is 3.13. It also needs
  your own lock file, made with that Python (see "Another Python", below).
  Without one, `install.py` stops and changes nothing.

1. Make the settings folder, private to you:

   ```bash
   mkdir -p -m 700 ~/.config/ytmusic-cli
   ```

   If you set `XDG_CONFIG_HOME`, use `$XDG_CONFIG_HOME/ytmusic-cli` instead,
   here and in the steps below.

2. Write the file. This example lets the installer accept mpv 0.38.0. Both
   values are written in quotes:

   ```bash
   printf 'mpv_min_version = "0.38.0"\n' > ~/.config/ytmusic-cli/overrides.toml
   ```

3. Make the file private. The tool ignores it otherwise, because it lowers a
   safety limit:

   ```bash
   chmod 600 ~/.config/ytmusic-cli/overrides.toml
   ```

   It must also be an ordinary file (not a link), yours, and at most 4 KB.

4. Check that the tool reads it:

   ```bash
   ./ytmusic transfer --status
   ```

   You should see `Customised: mpv minimum set to 0.38.0 (default 0.42.0); ...`.
   A problem is named on the same kind of line, and only that part is ignored:

   - `overrides.toml must be private (chmod 600), because it changes safety limits; ignored.`
   - `mpv_min_version 0.30.0 is below the lowest allowed 0.34.0; ignored.`
   - `unknown key 'colour'; only mpv_min_version and python_version are allowed; ignored.`

5. Run the installer, which is where these settings take effect:

   ```bash
   python3 install.py
   ```

   It prints `[YOURS]   mpv minimum 0.38.0 (overrides.toml)`. An ignored setting
   is printed as `[ignored]` with its reason.

To undo: delete the file, then run `python3 install.py` again.

### Your own lock file

`install.py` installs the exact library versions in `requirements-macos.lock`, checked by
their hashes. To use other versions, or a Python other than 3.14, make a lock of
your own. git ignores it, updates never change it, and hashes are still
required, so pip refuses any file that differs from the one you locked.

**Other library versions, same Python (3.14):**

1. Copy the list of libraries the tool needs, then edit the copy:

   ```bash
   cp requirements.in requirements.local.in
   ```

   Keep every library that is in requirements.in; change only the versions.

2. Install those versions in the tool's environment (needs the internet):

   ```bash
   .venv/bin/python -m pip install -r requirements.local.in
   ```

3. Lock what is now installed (needs the internet: each package is
   downloaded once to record its hash). This writes `requirements.local.lock`:

   ```bash
   .venv/bin/python tools/lock_dependencies.py --local
   ```

4. Make the lock yours alone. The file is written with your usual permissions,
   which often let your group change it, and the installer refuses such a lock
   (`requirements.local.lock can be changed by other users (chmod go-w it), so it was NOT used.`).
   It also refuses a link, or a lock that belongs to someone else:

   ```bash
   chmod 600 requirements.local.lock
   ```

5. Install from it:

   ```bash
   python3 install.py
   ```

   The installer says `[YOURS]   installing from YOUR lock requirements.local.lock`
   and ends its check with `[ok] all 20 locked libraries are installed at the locked versions`
   (the number depends on your list).

**Another Python (3.13, or one newer than 3.14):**

A lock must be made with the Python that will use it, so build a temporary
environment with that Python first. The example uses `python3.13`; put the name
or full path of your Python in the first line.

1. Make `requirements.local.in` as in step 1 above.

2. Build the temporary environment and install the libraries in it (needs the
   internet):

   ```bash
   OTHER_PYTHON=python3.13
   ```

   ```bash
   "$OTHER_PYTHON" -m venv ~/ytmusic-lock-env
   ```

   ```bash
   ~/ytmusic-lock-env/bin/python -m pip install -r requirements.local.in
   ```

3. Lock with that Python. Run it from this folder; it writes
   `requirements.local.lock` here, not in the temporary environment:

   ```bash
   ~/ytmusic-lock-env/bin/python tools/lock_dependencies.py --local
   ```

   ```bash
   chmod 600 requirements.local.lock
   ```

4. Ask for that Python in your settings file (make the folder and the file as in
   "Your settings file" above; `>>` keeps a setting that is already there):

   ```bash
   printf 'python_version = "3.13"\n' >> ~/.config/ytmusic-cli/overrides.toml
   ```

   ```bash
   chmod 600 ~/.config/ytmusic-cli/overrides.toml
   ```

5. Rebuild the tool's environment with that Python. `--force` is needed because
   `.venv` was built with Python 3.14; without it the installer stops with
   `.venv was built with Python 3.14, not 3.13. Run again with --force to rebuild it.`

   ```bash
   python3 install.py --force
   ```

   It prints `[YOURS]   Python 3.13 (overrides.toml)` and the `[YOURS]` lock line.

6. Delete the temporary environment; it is no longer needed:

   ```bash
   rm -rf ~/ytmusic-lock-env
   ```

**Afterwards:**

- To check that the installed libraries still match your lock:

  ```bash
  YTMUSIC_LOCK_FILE="$PWD/requirements.local.lock" .venv/bin/python tools/lock_dependencies.py --check
  ```

  It says `OK: all 20 locked libraries are installed in exactly the locked versions.`

- When an update changes requirements.in, `./ytmusic transfer --status` and the
  self-check say your lock is out of date (`requirements.in has CHANGED since it
  was made`). Make it again: the steps above, from step 1.

- To go back to the project's lock: delete `requirements.local.in` and
  `requirements.local.lock`, remove the `python_version` line from your settings
  file if you added one, then rebuild:

  ```bash
  python3 install.py --force
  ```

## Notes

- Do not run the tool or the install script with `sudo`. It refuses to run as root.
- The Mac package is built on Linux and has been tested on a real macOS machine
  (Apple Silicon, GitHub's hosted Mac), but not on Intel Macs or with a person
  answering the Keychain's "allow access" question. Please report any problem
  from `./ytmusic selfcheck` on your Mac.
- Updates: a signed update is offered even when the newest signed release is old. A warning says so
  (after 180 days), and nothing is refused. A frozen or replaced update source is therefore flagged,
  not blocked. This is a deliberate choice; check the project page if the warning appears.
