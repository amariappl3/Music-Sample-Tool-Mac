# YTMusic Tool

A command-line and window tool for searching, playing, queuing and downloading
from YouTube Music. Version 15.0.0. Runs on Linux and macOS.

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

To update a git copy: `git pull`, then `python3 install.py`.

Prefer to do it by hand? QUICK START.md has the manual setup as option 1.

## Where to read next

- **[QUICK START.md](QUICK START.md)**: start here. Prerequisites, both setup
  options, updates, and troubleshooting.
- `./ytmusic help`: the built-in help. `./ytmusic help <topic>` shows one topic.
- The beginner guide (Word or PDF): a tutorial for the code.

## Notes

- Do not run the tool or the install script with `sudo`. It refuses to run as root.
- The Mac package has been checked on Linux only. Please report any problem
  from `./ytmusic selfcheck` on a real Mac.
