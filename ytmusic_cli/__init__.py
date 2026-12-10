"""
15.4.1 — YouTube Music CLI, split into modules. Hardened input, keep-alive
default, queue=mpv invariant enforced on every queue command, downloads run
in the background on their own threads.

MODULE MAP (15.4.1)   (the window, ytmusic_gui, has its own map in its __init__.py)
    Each module holds one related job. Lower modules never import higher
    ones (one exception, marked where it happens). cli.py loads the modules
    of a command only when that command runs.

    file              sections   what it holds
    constants.py      top, 1     fixed limits/names; optional-library loaders
    macos.py          -          what differs on a Mac: the private
                                 temp folder, FileVault, the Keychain, app
                                 signatures, notifications
    hardening.py      3, 5       input checks, program paths, _trace, URLs
    tool_commands.py  3          how yt-dlp and mpv are started safely: trusted
                                 programs, no outside config files, their options
    ytdl_launcher.py  3          the program mpv runs instead of plain yt-dlp (read as text by
                                 tool_commands and saved into mpv's private folder; never imported)
    help_text.py      3b         the `help <topic>` texts
    models.py         4          SearchResult, QueueEntry, AlbumResolution
    secret_files.py   2, 5b      --auth and AcoustID key files
    storage.py        5d, 5f, 9  locks, state folder, library, queue files
    state_files.py    9          saving the index, queue and last search safely (flushed, never over a file that cannot be read)
    ui.py             -          how messages and questions reach the user:
                                 the terminal, or the window (ytmusic_gui)
    mpv_cleanup.py    5e         stopping lost mpv players (every command)
    refusal_log.py    -          refused yt-dlp answers: the per-track record, the saved
                                 log, and the sentence `queue list` shows
    cookie_files.py   5c         saved cookie files, cookies.json, the
                                 private copies given to yt-dlp and mpv
    keyring_logins.py 5c-2       logins saved in the keyring, passwords,
                                 gpg-agent and `cookies keep`
    signin.py         5c-2       browser sign-in, the browser check,
                                 which login a command uses
    commands_gdrive.py -         the `gdrive` command (sign in, upload, folder, files)
    gdrive_auth.py    -          Google sign-in (drive.file only), tokens in the keyring, default folder
    gdrive_client.py  -          the Google Drive web calls (Google hosts only, resumable upload)
    gdrive_files.py   -          which files may be uploaded (audio only, no links, library only)
    gdrive_queue.py   -          the upload jobs: caps, convert first, replace, verify
    local_trash.py    -          moving a file to the desktop Trash (never a permanent delete)
    overrides.py      -          overrides.toml: the two settings you may lower, always reported
    cookies_command.py 14b       the `cookies` command
    notes.py          -          your notes on songs, albums, playlists and
                                 artists (notes.json)
    commands_notes.py -          the `note` command
    note_copies.py    -          archival copies of song notes beside the
                                 music (.note.txt, comment tag)
    notes_bundle.py   -          note bundles: export/import a .zip of notes
                                 and their tracks, read as untrusted
    note_editors.py   -          opening a note in a text editor you choose
                                 (a fixed list of system programs)
    tagging.py        7          AcoustID check, the tag and "already
                                 downloaded" questions, re-tagging
    login_errors.py   8          which errors a login can fix, the loud
                                 "unrecognised error" warning, the
                                 "retry with a login?" question
    download_types.py 8          the small data containers of a download run
    ytdlp_run.py      6, 8       running yt-dlp and ffmpeg, the yt-dlp and mpv version checks
    library_moves.py  8          moving a file into the library, its undo, the sweep of leftovers
    download.py       8          one track, download_tracks, --wait
    ytmusic_api.py    12         the YouTubeMusic class (network calls)
    downloader_state.py 8b       the downloader's state files, the banners
    downloader_client.py 8b      reaching the downloader: its socket, the
                                 saved reports, the question choices
    answers.py        -          the numbered answers to a download question: one
                                 list for the terminal, the window and the downloader
    later.py          8b         downloads saved for later (`download --defer`, `--later`)
    job_notes.py      8b         warnings of background jobs: the job log and
                                 its 48-hour report notes
    download_requests.py 8b      checking a `download` request from the socket, and the job
                                 (_Batch) it becomes
    background.py     8b         the background downloader process
    playback.py       10, 11     mpv control, look-ahead, playback
    commands_player.py 14        `skip`, `pause`
    commands_album.py  14        album lookup and filling the gaps in an album
    commands_queue.py  14        `queue`
    commands_download.py 14      `download`, --status, --stop
    convert.py        -          changing audio files to another format (ffprobe checks,
                                 ffmpeg re-encodes, Keep / Replace)
    commands_convert.py 14       `convert`
    updates.py        -          checking for and installing a new version: the fixed
                                 address, signed commits, the safety gates (git only)
    commands_update.py -         the `update` command
    services.py       -          the shared core the window uses: search,
                                 play, the player and the queue, as data
    cli.py            13, 15     argparse and main()

    The change log is in CHANGELOG.md next to the entry file; its section
    numbers and filenames are historical.
    Search the current modules with:
        rg -n "words" ytmusic_cli/

Overview: Beginner Guide, chapter "ytmusic_cli/__init__.py".
"""

# The version is written once, in constants.py (the update check and the bump tool read it there); this
# name only passes it on, so `ytmusic_cli.__version__` can never differ from the one the program prints.
from .constants import __version__

__all__ = ["__version__"]
