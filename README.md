# YTMusic Tool

A command-line and window tool for searching, playing, queuing and downloading
from YouTube Music, and converting audio files you already have to another
format. Version 15.1.3. Runs on Linux and macOS.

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
- Everything works from the command line and from the window (`./ytmusic gui`).

## Where to read next

- **[QUICK START.md](QUICK START.md)**: start here. Prerequisites, both setup
  options, updates, and troubleshooting.
- `./ytmusic help`: the built-in help. `./ytmusic help <topic>` shows one topic.
- The beginner guide (Word or PDF): a tutorial for the code.

## Notes

- Do not run the tool or the install script with `sudo`. It refuses to run as root.
- The Mac package is built on Linux and has been tested on a real macOS machine
  (Apple Silicon, GitHub's hosted Mac), but not on Intel Macs or with a person
  answering the Keychain's "allow access" question. Please report any problem
  from `./ytmusic selfcheck` on your Mac.
