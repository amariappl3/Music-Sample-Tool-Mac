"""ytmusic_cli/help_text.py: the text of `help <topic>` (HELP_TOPICS) and how it is printed.

Overview: Beginner Guide, chapter "ytmusic_cli/help_text.py".
"""


import sys
from pathlib import Path
from typing import Optional

from .constants import PROG, __version__


# ============================================================================
# 3b. HELP TOPICS
# ============================================================================

HELP_TOPICS = {
    "overview": """\
YouTube Music CLI (version {version})

Search YouTube Music, stream or download tracks, and keep a persistent
play queue that survives restarts. Playback runs in a background mpv
process that later commands (skip, pause, queue ...) talk to.

FIRST START (a new install)
    In the folder that holds ytmusic and install.py, run once:

        python3 install.py

    It checks the programs this tool needs, builds the private environment
    in .venv, and installs the exact locked libraries. QUICK START.md has the
    manual steps and the programs to install first. Then run the tool from
    that folder:

        {prog} search "daft punk"
        {prog} gui

    The launcher, ytmusic, runs the same commands from the package folder
    and adds `./ytmusic selfcheck` (the offline self-check; tests/ comes with
    the package). No administrator password is needed to install the tool.

    Updating from git: `git pull` in that folder, then run install.py again
    if the lock file changed, then `./ytmusic selfcheck`.
    On Linux, `python3 install.py --desktop` adds the tool to your application
    menu (`--remove-desktop` removes it). QUICK START.md has every step.

THE WINDOW
    {prog} gui              opens the window (needs PySide6, which is in
                            requirements.lock).
    Pages, in the sidebar on the left (Ctrl+1 ... Ctrl+6):
      Listen                search (or paste a YouTube link: its tracks are
                            listed); play, add to the queue, download or open
                            a result; the queue (the track playing now in bold)
      Downloads             download a song, album, playlist or podcast (the format and
                            quality you would like: the saved default, or one
                            picked for the next download; "Make default");
                            watch the
                            background downloader; answer its questions (the
                            sidebar counts them); Upload to Drive (`gdrive upload`)
      Logins                `cookies status`; the default login; sign in with a
                            browser; log out; `cookies keep`; browsers owned by
                            you; the auth file; cookie profiles (import, folder,
                            remove); Google Drive sign-in (`gdrive login|logout`)
      Browse                song, album, artist, playlist, podcast, related and charts
                            as rows you can play, queue, download or open;
                            lyrics; suggestions (double-click one to search)
      Convert               change audio files (or a folder) to another format,
                            beside the originals or replacing them (the
                            `convert` command)
      Help                  every help topic, and what is terminal-only
    Login for this window   (sidebar) the login Play, Play queue and Download
                            use, like --cookies; anonymous first by default
    The player bar is at the bottom of every page: click or drag its bar to
    jump in the track. Search results show their kind, the title in bold,
    then artists, album, length and year, and the marks "In library" and
    "Unavailable". Double-click a song to play it (it also goes into the
    queue, right after the track playing now), an episode the same way, or
    an album, playlist, podcast or artist to open it (list what it holds;
    Back returns). For a whole album, playlist or podcast on show: Add all,
    Download all. A podcast asks which episodes go first (newest or oldest).
    Right-click a result, a queue track, or the heading of an album or
    playlist for Copy ID (the bare YouTube ID) or Copy link; Ctrl+Shift+C
    and Ctrl+Shift+L do the same for the selected row (Cmd on a Mac).
    Menus: File (Settings: library folder, tracker, auth file; kept in
    window.json, 0600), View (pages, the message log, Theme: light, dark or
    like your system, and an accent colour, lavender by default), Playback,
    Logins, Help (keyboard shortcuts). Space plays/pauses in the result and
    queue lists; Esc drops the jobs still waiting their turn.
    Every option of play, queue and download is under "More options" on
    its page. Terminal only: --json, --quiet, --no-keep-alive, download
    --wait and --parallel, gdrive upload --yes and --wait, queue list --watch.
    The window refuses to run as root, and only one window opens at a
    time. The commands below keep working as before; the window and the
    commands share the same queue, player, downloader and logins.

YOUR FILES AND NOTES
    Downloads go to ~/Music/YTMusic unless you choose another folder with
    --outdir. The queue and downloaded-file index live in that library.
    Settings, saved login profiles and notes live under
    ~/.config/ytmusic-cli. Notes are plain text in a private-permission
    file; do not put passwords, recovery codes or other secrets in notes.
    Saved account logins use the system keyring or password-protected
    encryption. Exported cookie files and ytmusicapi auth files are still
    sensitive: keep them private and remove them when no longer needed.
    Imported cookie profiles use AES-GCM with a random key wrapped by the
    shared AES-256 GPG password; the wrapped key and saved browser-login
    ciphertext are kept in macOS Keychain. The GUI asks once per session.
    Source exports and ytmusicapi auth files remain plaintext.

QUICK START
    {prog} search "daft punk around the world"
    {prog} play "daft punk around the world"
    {prog} queue add "daft punk one more time"
    {prog} queue play
    {prog} skip
    {prog} pause
    {prog} download "daft punk one more time" --format m4a

PLAYBACK
    `play` and `queue play` start (or reuse) a background mpv session
    and return the prompt immediately. Control it with:

        {prog} skip          advance
        {prog} pause         toggle pause / play
        {prog} skip --quit   stop and close

    Pass --no-keep-alive to `play` or `queue play` to block until
    playback ends (Ctrl-C stops it).

QUEUE SEMANTICS
    queue play         refreshes the connection to mpv (a dead or
                       frozen session is replaced), syncs mpv's
                       playlist to the queue, and verifies that mpv
                       actually started playing audio. Starts at
                       entry 1 unless you pass --start N.
    queue sync         identical to queue play.
    queue list --watch subscribes to mpv's playlist and reprints the
                       queue whenever it changes. Ctrl-C stops.
    queue clear        no prompt. deletes everything EXCEPT the track
                       currently playing in mpv, from the queue and
                       from mpv's playlist. That track stays as
                       entry 1. If nothing is playing, everything is
                       deleted and mpv's playlist is reset.
    queue clear --all  deletes everything, the playing track too, and
                       stops mpv. Use it for a truly empty queue.
    queue add          appends to the queue; if mpv is playing, the
                       new tracks are also appended to its playlist.
    queue remove N     removes entry N (and from mpv when in sync).
    queue shuffle      random order; the track playing now becomes entry
                       1 and keeps playing (mpv gets the same order).
    queue shuffle --undo
                       puts back your order from before the first
                       shuffle; tracks added since stay at the end.

    The queue persists across invocations.
    `skip` and `pause` are NOT queue commands: run `{prog} skip`,
    not `{prog} queue skip`.

    Replacing what is queued with something else:
        {prog} queue clear --all
        {prog} queue add LINK --kind album
        {prog} queue play

PLAYBACK-START VERIFICATION
    After `play` / `queue play` starts mpv, the tool checks that audio
    is actually flowing (mpv's audio-params/channel-count > 0). If it
    isn't, it waits 5 seconds and retries up to 3 times before
    reporting failure, with a diagnostic block on stderr (mpv state,
    yt-dlp's error, and what to try next). A frozen mpv is also
    detected by the socket ping and replaced once before the retry
    loop runs, so a wedged player cannot silently block the command.
    Each try waits up to 25 seconds for sound, but a track that mpv has
    already given up on is reported at once: a failed `play` usually
    reports in about 20 seconds, most of it the pauses between tries.

ALBUMS AND PARTIAL TRACK LISTS
    ytmusicapi sometimes returns an album's track rows without a
    videoId. The tool then backfills those rows from the album's own
    audio playlist, fetched once: a row is filled only when the match
    is unambiguous (same title and, when the playlist row carries one,
    the same track number; otherwise a title that matches exactly one
    playlist row). Ambiguous matches are skipped, not guessed. When
    fewer tracks resolve than the album's trackCount, the tool first
    looks in YOUR LIBRARY: a track you downloaded before is used
    when its record has the same album, the same title and one of the
    album's artists (no network, no login). Only what is still missing
    makes `download --kind album` and `queue add --kind album` print
        album '<title>' resolved N of M tracks; the rest have no video ID from YouTube Music
    on stderr, followed by a line saying why (for example, the album
    has no playlist, or its playlist could not be fetched).

    YOU then choose how to fill the gaps (--album-fill, or a menu when
    run in a terminal):
        playlist  use the album's own playlist as the whole track list
        loose     fill just the gaps from that playlist (similar titles,
                  then same position), with a preview before anything
                  is changed
        search    search YouTube Music for each missing track
        versions  fill the gaps from another release of the album
                  (clean / explicit / deluxe), matched by title
        none      keep only the tracks that resolved
    Outside a terminal, and with `download --yes`, the default is
    `none` plus a hint; set YTMUSIC_ALBUM_FILL=playlist (for example)
    to change it.
    Set YTMUSIC_DEBUG=1 to see, for each candidate search result in
    `--album-fill search`, why it was accepted or rejected.
    When YouTube marks some rows "unavailable" to the signed-out
    request, the tool says so and points at `--auth` and
    `--album-fill playlist`.
    A track filled in by `--album-fill` is tagged with the album's own
    track number for that position, not with the number it had on the
    playlist row it was matched against.

BACKGROUND DOWNLOADS
    `download` queues its tracks with a background downloader and
    returns at once. Follow it with `{prog} download --status`. Add
    --wait to download in this terminal instead, with a numbered
    progress line ([1/18] Title) per track. See `help download`.

QUERY SANITIZATION
    Punctuation, control characters, zero-width marks and bidi
    overrides are stripped or replaced with spaces before search.
    Apostrophes and hyphens inside words (don't, lo-fi) are kept.

CONFIGURATION (environment variables)
    MPV_YTDL_OPTIONS    YouTube client for mpv's yt-dlp (default: yt-dlp's
                        own choice). See `help playback`.
    YTMUSIC_STREAM_WAIT Seconds to pause before mpv opens a resolved
                        stream (default: automatic). See `help playback`.
    YTMUSIC_NO_PREFETCH Set to 1 to stop resolving upcoming tracks early.
    YTMUSIC_ALBUM_FILL  Default for --album-fill (ask, playlist, loose,
                        search, versions, none). See `help download`.
    MPV_YTDL_COOKIES    Login yt-dlp may use inside mpv (age-restricted
                        tracks): a browser, a saved profile or a cookie
                        file. See `help cookies`.
    MPV_AUDIO_DEVICE    Force a specific mpv audio device.
    ACOUSTID_API_KEY    AcoustID key. If unset, the tool reads the file
                        named by $YT_ACOUSTID_KEY_FILE (default:
                        Documents/Programming/Text Files/
                        metadata_AcoustID_APIKey.txt in your home).
    YTMUSIC_DEBUG       Show tracebacks and extra diagnostics.
    YTMUSIC_TRACE       Set to 1 to print each decision a run takes as
                        "[trace] function: decision". Safe to share: no
                        paths, links, titles or login data.
    YTMUSIC_NO_COOKIE_FALLBACK
                        Set to 1 so `download` never offers to retry a
                        403 or sign-in error (age check, bot check ...)
                        with your Firefox cookies (default: it asks).
    YT_TRACKER_STATE    Where the call-budget file lives (see `help tracker`).
    YTMUSIC_YTDLP_USER_CONFIG
                        Set to 1 to let yt-dlp read your yt-dlp config
                        and plugins (default: ignored). See `help security`.
    YTMUSIC_MPV_NO_CONFIG
                        Set to 1 to start mpv without your mpv.conf and
                        scripts.
    YTMUSIC_STRICT      1 = both protections on, 0 = both off.

CACHES
    The last-search cache expires after 14 days. A stale cache is
    ignored, and `--from-cache` / `--use-last` fall back to a fresh
    search with a one-line note. The `resolved-*` answer cache
    (mpv's yt-dlp) keeps its own 2-hour TTL, because YouTube stream
    URLs go stale in hours.

SECURITY NOTES
    - yt-dlp is invoked with "ignoreconfig": True, so a user config
      file cannot smuggle --exec or other dangerous flags in.
    - Downloads require yt-dlp >= 2026.06.09 (fixes --exec,
      --netrc-cmd, and file-write CVEs).
    - URLs containing newlines are rejected before reaching mpv, and so is
      a yt-dlp answer with a line break or control character in a field
      mpv reads (free text such as the description is not checked).
    - When mpv starts, a version below 0.42.0 is reported (playlist injection),
      and so is a version that cannot be read.
    - Queue/index files are re-validated on load.
    - yt-dlp ignores your yt-dlp config and plugins unless you allow
      them, and your browser login is used only when you say yes.
      See `{prog} help security`.

VERIFICATION
    Set ACOUSTID_API_KEY or point YT_ACOUSTID_KEY_FILE at a file
    containing the key. Get one at https://acoustid.org/api-key.
    The key file must be a regular file you own, inside your home
    folder or your private runtime folder (`echo $XDG_RUNTIME_DIR`),
    and not a symlink; it is made 0600. A key file in /tmp is ignored.
    With a key, the check also needs the pyacoustid library (installed with
    the tool) and the fpcalc program (Chromaprint). If a key is set but the check cannot
    run (no pyacoustid, no fpcalc, or the key is not a valid key), each
    download says so in a Note before it starts, and leaves the file as downloaded.
""",
    "commands": """\
COMMAND REFERENCE   (global options go BEFORE the command)

GLOBAL OPTIONS
    --json            structured output where supported
    --auth FILE       ytmusicapi browser auth file (needed for uploads)
    --no-tracker      skip the local call-budget check
    --outdir DIR      library root (default ~/Music/YTMusic)
    --version         print the version

READ-ONLY
    {prog} search QUERY... [--kind KIND] [--limit N]
    {prog} suggest QUERY...             autocomplete suggestions
    {prog} song|album|artist|playlist|podcast|lyrics|related ID_OR_URL
    {prog} charts [--country US]        ZZ = worldwide

PLAY
    {prog} play QUERY [--kind K] [--index N] [--video]
               [--use-last | --refresh | --from-cache]
               [--skip-current] [--pause-at-start] [--no-queue]
               [--no-keep-alive] [--cookies SOURCE]
    {prog} skip [--status | --quit]
    {prog} pause [--on | --off | --status]

QUEUE
    {prog} queue add TARGET [--kind song|album|playlist|podcast] [--index N]
                            [--limit N] [--order newest|oldest]
                            [--use-last | --refresh | --from-cache]
                            [--album-fill ask|playlist|loose|search|versions|none]
    {prog} queue list|show [--watch | --refusals]
    {prog} queue remove N | clear [--all] | shuffle [--undo]
    {prog} queue play|sync [--start N] [--no-clear] [--video]
                           [--no-keep-alive]
                           [--cookies SOURCE]

WINDOW
    {prog} gui                          open the window (needs PySide6)

DOWNLOAD
    {prog} download TARGET [--kind song|album|playlist|podcast] [--index N]
               [--format m4a|mp3|opus|flac|wav|best] [--quality Q]
               [--parallel N] [--video]
               [--limit N] [--skip-existing | --no-skip-existing] [--yes]
               [--wait] [-q | --quiet] [--cookies SOURCE]
               [--use-last | --refresh | --from-cache]
               [--album-fill ask|playlist|loose|search|versions|none]
    {prog} download --status     the background downloader, its waiting
                                 questions and the latest reports
    {prog} download --log JOB    the warnings a background job logged
                                 (kept 48 hours; job numbers are in --status)
    {prog} download --stop       end the background downloader
    {prog} download --defer      save the tracks YouTube's limit stopped for later
                                 (--hours N, default 6); then, after the wait:
    {prog} download --later      queue everything saved for later (--now: before
                                 the wait is over); --later-clear forgets it
    {prog} download --default-format FORMAT [--default-quality Q]
                                 the format (and quality) every later
                                 download uses (preferences: see FORMAT AND QUALITY)

CONVERT (files you already have, any audio file; download first, then change the file)
    {prog} convert FILE_OR_FOLDER ... --format mp3|m4a|opus|flac|wav
                                      [--quality Q] [--sample-rate R] [--channels CH]
                                      [--recursive] [--keep | --replace] [--yes]
    {prog} convert --default-mode keep|replace
                                      save the choice for every later run
        The file is decoded and encoded again (real re-encoding); the new file
        goes beside the original with the new ending, never over another file
        (a taken name becomes "name (2)"). Tags and cover art are kept. --keep
        (the default) leaves the original. --replace deletes it, but only
        after the new file is checked (right kind of audio, about the same
        length) and the library and queue point at the new file; in a script it
        needs --yes. A file already in that format is skipped (--replace
        re-encodes it in place). Folders: their audio files; --recursive adds
        subfolders. Links are never followed. Lossy to lossy loses a little
        quality each time, and nothing adds detail that was not there.
        --quality: a bitrate (m4a 64k-256k, mp3 64k-320k, opus 32k-160k) or a
        bit depth (flac, wav: 16bit, 24bit); without it, a balanced one.
        --sample-rate: auto (the file's own), 48k, 44.1k (CD, older players),
        or lower for smaller files: 32k, 22.05k (speech), 16k (phone); opus is
        always 48k. --channels: auto, stereo, or mono (one channel: smaller).
        Low settings are for small files on purpose: 22.05k or 16k mono suits
        speech; music loses its highs. A bitrate the encoder cannot give at that
        rate (mp3 below 32k: up to 160k; m4a: 6 x the rate per channel) is refused,
        not quietly lowered.
        Limits: a file over 4 GiB or longer than 12 hours is refused, one command
        takes at most 5000 files, and a folder is searched for at most 200,000
        entries. A link, a folder or any file that is not an ordinary file is
        never opened. Every file is locked while it is converted: a second
        `convert` (or the window) that meets it says "another conversion is
        already working on this file" and goes on with the next one. A stopped
        or killed run can leave a hidden file named .<12 hex>.converting.<format>
        beside the original; the next convert in that folder (or the library
        cleanup) removes it once it is an hour old and says so. Exit code 0 when
        every file was converted or skipped, 1 when any failed or was refused.
    The window has the same under Convert (Stop ends the running file at once
    and leaves no half-made file).

NOTES (your own notes on songs, episodes, albums, playlists, podcasts and artists)
    {prog} note TARGET                show the note on a link or ID
    {prog} note TARGET TEXT ...       save TEXT as its note
    {prog} note TARGET --clear        delete it
    {prog} note --list                every note, newest first
    {prog} note --copies none|file|tags|both
                                      archival copies with each downloaded
                                      song: a .note.txt, its comment tag
    {prog} note --export FILE.zip [TARGET ...] [--no-audio]
    {prog} note --import FILE.zip [--replace] [--no-audio]
                                      a bundle: the notes and their tracks

COOKIES (saved logins; see `help cookies`. Prints text only, never JSON)
    {prog} cookies [status]                  folder, profiles, defaults
    {prog} cookies import FILE [--name NAME] [--force]
                              [--for download|mpv|both]
    {prog} cookies use SOURCE [--for download|mpv|both]
    {prog} cookies choose [--for download|mpv|both]
    {prog} cookies folder [PATH | default]
    {prog} cookies remove NAME [--yes]
    {prog} cookies encrypt-old           encrypt profiles saved before
                                         14.4.0 (plain NAME.txt), then
                                         delete the plain copies
    {prog} cookies login                     sign in with a browser
    {prog} cookies logout NAME | --all [--yes]
    {prog} cookies keep [on | off | test]    let gpg-agent hold a password
                                             you typed for 15 minutes
    {prog} cookies user-browsers [on | off]  also offer browsers that are
                                             not checked (off by default)
    {prog} cookies auth [FILE | none]        the ytmusicapi auth file for
                                             album lookups

WHAT THE OPTIONS MEAN
    --kind            what to look for. search/play: songs, videos,
                      albums, artists, playlists, podcasts, episodes ... ;
                      queue add and download: song, album, playlist or
                      podcast (an episode is a song).
    --order O         (queue add, podcasts) newest or oldest episodes first.
                      Without it the window asks, the terminal asks, and a
                      script gets newest. "oldest" looks at the newest 500
                      episodes at most.
    --index N         use the Nth search result (1 = the first).
    --format F        (download) the audio format for this download only:
                      m4a, mp3, opus, flac, wav or best (what YouTube sends).
                      Without it: your saved default (m4a if none). flac and
                      wav are bigger, not better: YouTube's audio is already
                      compressed.
    --default-format F  (download) save F as the default for later downloads;
                      alone it only saves it.
    --quality Q       (download) for this download only: m4a 64k-256k,
                      mp3 64k-320k, opus 32k-160k; flac and wav 16bit or
                      24bit; auto (YouTube's own stream where it already is
                      the format). Without it: the quality saved for that
                      format, else a balance of sound and size (m4a 128k,
                      mp3 192k, opus 96k, flac/wav 16bit). Higher is bigger,
                      never better than YouTube's audio; lower saves space.
    --default-quality Q (download) save Q for the format in use (--format,
                      or your default); alone it only saves it.
    --limit N         how many results to fetch, or playlist tracks to take.
    --use-last        reuse the results of your last `search`.
    --from-cache      same, and --index must refer to that saved list.
    --refresh         ignore the saved list and search again.
    --video           show the picture too (default is audio only).
    --keep-alive      leave mpv running in the background (the default).
    --no-keep-alive   stay in the foreground until playback ends.
    --cookies SOURCE  a browser, a saved profile, a cookie file, or none,
                      for this run only. See `help cookies`.
    --cookies-from-browser BROWSER
                      let yt-dlp use that browser's YouTube login.
    --album-fill MODE how to fill album tracks YouTube gave no ID for.
    --skip-existing   (download, the default) ask what to do with a track
                      that is already in the library.
    --no-skip-existing  (download) download it again and replace it.
    --yes             (download) never ask and never park a question; see
                      `help download`. (cookies remove) delete without asking.
    --wait            (download) download in this terminal and wait.
    --status          (download) show the background downloader and answer
                      its waiting questions.
    --stop            (download) end the background downloader.
    --defer           (download) save the tracks YouTube's limit stopped (the
                      "Requested format is not available" error) for later.
    --hours N         (download --defer) wait N hours (0.25 to 168; default 6)
                      before --later queues them.
    --later           (download) queue what --defer saved, once its wait is over.
    --now             (download --later) queue it before the wait is over.
    --later-clear     (download) forget everything saved for later.
    --log JOB         (download) show the warnings a background job logged;
                      each log, and each report warning, is kept 48 hours.
    --parallel N      (download --wait) downloads at once in this terminal.
    -q, --quiet       (download --wait) hide the [i/N] progress lines.
    --name NAME       (cookies import) the profile name to save it under.
    --force           (cookies import) replace a profile with that name.
    --for WHERE       (cookies import/use/choose) download, mpv or both.

More detail: `{prog} help playback`, `help queue`, `help download`,
`help security`.
""",
    "update": """\
UPDATE

    {prog} update                check; if a new version is waiting, ask, then install it
    {prog} update --check        only report (exit 10 when an update is waiting)
    {prog} update --dry-run      run every check the install runs, then stop
    {prog} update --yes          install without asking (needed with --json,
                                 or when there is no terminal to ask in)

The window does the same: File > Check for updates ..., or the Update
button on the status bar.

WHERE UPDATES COME FROM
    One branch (main) of one fixed address, UPDATE_URL in
    ytmusic_cli/constants.py, over https. Your .git/config (its
    `origin`), ~/.gitconfig and /etc/gitconfig are not used, so they
    cannot point the update somewhere else.

WHAT IS INSTALLED
    Only a commit that is
      - signed by an ssh key listed in update-signers (the copy of that
        file you already have, never the one being fetched),
      - a newer version than yours (an older one is refused), and
      - a fast-forward of your copy (your own commits are never lost).
    New commits that keep the same version are not installed: an update
    is a new version.

SAFETY
    An update is refused, with one sentence saying why, when:
      - it runs as root
      - the package folder, a folder above it, or anything inside it
        (.git and its hooks included; inside a top-level .venv or venv
        folder only the folder itself is checked) is a link, belongs
        to another account, or can be changed by another account
      - update-signers is missing
      - you are not on main, or a tracked file has uncommitted changes
        (untracked files are fine)
      - another update is running, or the background downloader is
        running (stop it: {prog} download --stop)
    Everything is checked again just before the install, and the commit
    that was checked is the one installed: nothing is fetched twice.

WHAT IT DOES
    1. git merge --ff-only <the checked commit>
    2. confirm the folder is that commit, with the version offered
    3. python install.py (its output is shown as it runs)
    4. if install.py fails: put the folder back on your old commit and
       run install.py again, so the libraries match the code
    Then close and reopen the program (the window turns searching and
    downloading off until you do, so old and new code never mix).

    git is run from /usr/bin, /usr/local/bin or /opt/homebrew/bin, with hooks off, no
    submodules and no questions; each step has a time limit.

SIGNING A RELEASE (for whoever publishes updates)
    ssh-keygen -t ed25519 -f ~/.ssh/ytmusic-release
    Put one line in update-signers:
        you@example.com namespaces="git" <the contents of ~/.ssh/ytmusic-release.pub>
    Commit it, then sign each release commit:
        git -c gpg.format=ssh -c user.signingkey="$HOME/.ssh/ytmusic-release" commit -S ...

EXIT CODES
    0   up to date, installed, or cancelled
    2   refused (nothing was changed)
    3   failed (the message says what state the folder is in)
    10  an update is waiting (--check only)
    1   any other error, as for every command

See also: {prog} help overview (the Updating section).
""",
    "playback": """\
PLAYBACK

START
    {prog} play QUERY [--index N]
    {prog} queue play [--start N]

    `play` puts the track into the kept-alive session's playlist AND the
    stored queue, in the same place: right after the track playing now
    (first when nothing is playing, or when the track playing is not in
    the stored queue). If something is already playing, the new track
    plays after it and the tool prints "Another track is playing, so
    this one plays next" and "Saved queue: number N of M."; use `skip`
    to jump ahead. The track is added to the stored queue only once mpv
    has accepted it, so a track that fails to start never lands there. A
    track that is already in the queue is added again. If the queue
    cannot be saved the track still plays, and a warning says why.
    `play --no-queue` only plays: the track goes to the END of mpv's
    playlist and the stored queue is untouched (what `play` did before
    15.0.0). `play --no-keep-alive` uses a private mpv and never touches
    the queue. With `--json` the result is printed once the track has
    started, with "outcome", "queued_at", "queue_size" and "queue_problem".
    `queue play` replaces mpv's playlist with the stored queue.

    `play` checks the track it added, not just "is mpv making sound".
    If that track fails, only that track is retried; the rest of mpv's
    playlist is left alone.

    If the current mpv is frozen (a ping times out), `play` replaces
    it with a fresh one and then appends, so it never hangs for 25 s
    against a wedged player.

    --skip-current means "advance past the track that was playing
    when I ran the command." If nothing was playing, it does nothing
    and a note on stderr explains why.

CONTROL
    {prog} skip                       next track
    {prog} skip --status              is a session running?
    {prog} skip --quit                stop and close
    {prog} pause / --on / --off / --status

    These are top-level commands. There is no `queue skip` or
    `queue pause`; the queue commands only edit the stored list.

STALE OR FROZEN SESSION
    `queue play` tests the saved mpv session before using it. If mpv
    has died or stopped answering, it starts a fresh one and tells you.
    To force a restart yourself: `{prog} skip --quit`, then
    `{prog} queue play`.

PLAYBACK-START VERIFICATION
    After starting mpv, `play` and `queue play` poll mpv's audio-params
    to confirm that sound is actually flowing. If it isn't, the tool
    waits 5 seconds and retries, up to 3 times, before reporting
    failure with a diagnostic block on stderr (mpv state, yt-dlp's
    error, and what to try next). A frozen mpv is also replaced once
    before the retry loop, so a wedged player cannot silently hang
    the command. Each try waits up to 25 seconds for sound, but a track
    that mpv has already given up on is reported at once, so a failed
    `play` usually reports in about 20 seconds.

CACHED SEARCHES
    Add --from-cache to `play`/`download`/`queue add` so --index
    refers to the exact list a prior `search` produced. Without it, a
    stored list is reused only if query and kind match; add --refresh
    to force a fresh search.

    The cache expires after 14 days. A stale cache is ignored, and
    `--from-cache` / `--use-last` fall back to a fresh search when a
    query is available; with no query, they report that the cache has
    expired and ask you to run `search ...` first.

BLOCKING MODE
    Add --no-keep-alive to run mpv in the foreground. Works for both
    `play` and `queue play`; Ctrl-C stops playback. The blocking
    session is a private mpv: it never reuses, replaces, or shuts
    down the kept-alive one.

AUDIO DEVICE
    If mpv plays but you hear nothing:

        mpv --audio-device=help

    Then export the one you want:

        export MPV_AUDIO_DEVICE="pipewire/alsa_output.pci-...analog-stereo"

AGE-RESTRICTED / EXPLICIT TRACKS
    If tracks from an album (explicit ones especially) never start while
    others play fine, YouTube wants a signed-in session. When playback
    fails the tool asks yt-dlp why and prints "yt-dlp says: ...". Fix:

        {prog} skip --quit
        {prog} queue play --cookies firefox

    or save a default with `{prog} cookies choose` (see `help cookies`).
    Browsers that also work: brave, chrome, chromium, edge, opera, vivaldi.
    Be logged in to YouTube in that browser.

403 ERRORS FROM GOOGLEVIDEO
    "[ffmpeg] https: HTTP error 403 Forbidden" means YouTube's CDN
    is refusing the stream link. Two settings matter, and both are read
    only when mpv STARTS, so run `{prog} skip --quit` before changing them:

    1. Timing. YouTube refuses a link opened right after it was issued,
       so the tool pauses first (as long as yt-dlp says, else 5 s). To
       force a longer pause:

        export YTMUSIC_STREAM_WAIT=10

       Upcoming tracks are resolved in the background while the current
       one plays, so this pause is normally only felt on the first track
       (YTMUSIC_NO_PREFETCH=1 turns that off).

    2. Client. yt-dlp chooses the YouTube client itself (best kept that
       way: its choice is updated with yt-dlp). To force others, or to go
       back to yt-dlp's choice:

        export MPV_YTDL_OPTIONS="extractor-args=youtube:player_client=tv,web"
        export MPV_YTDL_OPTIONS=none

       The android and ios clients now need a PO token, and yt-dlp skips
       them with a login, so forcing one of them alone usually ends in
       "Requested format is not available".

    Known values: android, android_vr, ios, mweb, tv, tv_embedded,
    web, web_embedded, web_safari.

YT-DLP CONFIG, PLUGINS AND MPV SETTINGS
    yt-dlp does not read your yt-dlp config file or plugins when this
    tool runs it. If playback needs one of them (a proxy, a token
    plugin), allow them again, then restart mpv:

        export YTMUSIC_YTDLP_USER_CONFIG=1
        {prog} skip --quit

    mpv still reads your mpv.conf and scripts. To leave them out too:

        export YTMUSIC_MPV_NO_CONFIG=1

    See `{prog} help security` for the reasons.

QUOTING
    Wrap the whole query in double quotes whenever it contains an
    apostrophe, dollar sign, backtick, exclamation point, or ampersand.
""",
    "download": """\
download - save music to disk with yt-dlp, tagged from ytmusicapi metadata

    {prog} download TARGET [--kind song|album|playlist|podcast] [--format m4a]
    {prog} download --default-format mp3   the format for every later download
    {prog} download TARGET --format mp3 --quality 320k   this download only
    {prog} download --default-format flac --default-quality 16bit
    {prog} download --status          threads, waiting questions, reports
    {prog} download --stop            end the background downloader
    {prog} download --defer           save the tracks YouTube's limit stopped for later
    {prog} download --later           queue what was saved, once its wait is over
    {prog} download TARGET --wait     download here instead and wait

    TARGET is a search phrase, an ID, or a URL. Files are saved as
    <library>/<Artist>/<Album>/<title> [<id>].<ext>; podcast episodes as
    <library>/Podcasts/<Show>/<title> [<id>].<ext> (the show is the album tag,
    the host the artist tag). `--kind podcast` takes a whole show (--limit N
    episodes, newest first); an episode's own link or ID works as a song.

SAVE FOR LATER (when YouTube limits your connection)
    "Requested format is not available" (and HTTP 429) usually means YouTube
    is limiting your connection for a while; trying the same tracks again
    straight away only makes it longer. Instead:

        {prog} download --defer             save the tracks that failed that
                                            way (default wait: 6 hours)
        {prog} download --defer --hours 12  a longer wait
        {prog} download --later             queue them once the wait is over
        {prog} download --later --now       queue them right away
        {prog} download --later-clear       forget the saved tracks

    You run each command; nothing waits or retries by itself. --later says how
    long is left if you run it too early, and removes a track from the list
    only after the downloader accepted it. Add the same --outdir you used for
    the download. The list is the file .yt-later.json in the library folder,
    and `download --status` shows how many tracks are saved. The downloader
    holds the failed tracks only while it runs. When it quits by itself (10
    minutes after its work is done) it saves them for later on its own, with
    the default wait, and says so in `download --status`; `download --stop`
    does not (run --defer first). Use --cookies with --later to download with
    a login. The window's Downloads tab has the same three actions as buttons
    (Save failed for later, Queue saved downloads, Clear saved) and shows the
    same "Saved for later" line.

FORMAT AND QUALITY
    --format picks the file type you would like; --quality how it is encoded.
    Both are PREFERENCES, not guarantees: YouTube decides what it offers, and
    what you get can differ (a format YouTube does not have is converted; a
    quality cannot add detail the audio never had). That is what `convert` is
    for: change a file you already have, including its sample rate and
    channels (`{prog} convert FILE --format mp3 --quality 192k --sample-rate 44.1k`).
    The choices:
        m4a      64k 96k 128k* 160k 192k 256k, or auto
        mp3      64k 96k 128k 160k 192k* 256k 320k, or auto
        opus     32k 48k 64k 96k* 128k 160k, or auto
        flac     16bit* 24bit, or auto (24-bit)
        wav      16bit* 24bit, or auto (16-bit)
        best     auto only: whatever YouTube sends, not converted
    * the built-in default: a balance of sound and size. "auto" keeps
    YouTube's own stream where it already is the format (m4a, opus). A
    bitrate is always applied: when YouTube's stream is already AAC or
    Opus, the tool re-encodes it itself.
    `download` no longer takes --sample-rate or --channels (they say so and
    point to `convert`, never quietly ignored). Each format keeps its own
    saved quality (--default-quality, or Make default on the window's
    Downloads page). YouTube's audio is about
    128-160 kbps, compressed: a higher setting gives a bigger file, never
    more detail; a lower one saves space and loses a little.

BACKGROUND DOWNLOADS
    `download` hands its tracks to a small background downloader (it is
    started by your first download and ends after 10 idle minutes) and
    returns at once. Every track is its own queue entry:
      - download thread 1 takes a track if it is idle, else thread 2,
        else the track goes to the end of the shorter queue; with equal
        queues it is held until one gets shorter. The tracks of one
        album can download on both threads at once.
      - download thread 3 holds the tracks that need YOUR answer. The
        other threads park such a track there and go on with the next.
    A track is parked when it is already in your library (the numbered
    menu: 1 do nothing, 2 re-tag with YouTube's metadata, 3 enter custom
    metadata, 4 replace the track, and 5 use AcoustID's metadata when
    AcoustID can run), when YouTube wants a sign-in (retry with your
    Firefox login?), or when AcoustID names different tags than YouTube
    (the same numbered menu, so the numbers never change). Nothing is
    decided for you; an unanswered menu does nothing.
    While a question waits, the next command you run prints a one-line
    banner, and one desktop notification is sent if a desktop is
    available. Run `{prog} download --status` to see the threads, the
    waiting questions and the latest reports; in a terminal it asks the
    questions, and thread 3 carries out the answers (answered questions
    first, unanswered ones are skipped). Unanswered questions are
    dropped after 6 hours.
    After each answer you are asked whether to use it for EVERY question
    with the same problem (already in the library; AcoustID tags; a
    sign-in error of the same kind), now and later in this session.
    Thread 3 then answers those itself. If such a saved answer does not
    work for a track (a different problem comes up, or it fails), that
    track goes back to the end of the queue and waits for your own answer:
    saved answers are not tried on it again.
    `--status` is kept short: the last 3 jobs, one line each, and each
    kind of failure once, with a count (`{prog} --json download --status`
    shows everything). In a terminal it then asks the waiting questions
    one after another, checking before each one, so questions that come
    up while you answer are asked too and those your saved answer covers
    are skipped. The album length check is shown only when tracks are
    missing.
    --yes never asks and never parks: existing tracks are skipped, YouTube's
    tags are kept, and no browser login is used. --wait downloads in this
    terminal with the old prompts and the [i/N] progress lines.
    If an album has missing tracks and no menu could ask how to fill them
    (no terminal, or --yes), the next command prints a banner once;
    rerun with --album-fill (see below). Playlists have no such step.
    With YTMUSIC_TRACE=1 the downloader's trace goes to
    <runtime>/ytmusic-cli/downloader.trace.

ALBUMS AND PARTIAL TRACK LISTS
    ytmusicapi sometimes returns an album's track rows without a
    videoId. The tool then backfills those rows from the album's own
    audio playlist, fetched once: a row is filled only when the match
    is unambiguous (same title and, when the playlist row carries one,
    the same track number; otherwise a title that matches exactly one
    playlist row). Ambiguous matches are skipped, not guessed. When
    fewer tracks resolve than the album's trackCount, the tool first
    looks in YOUR LIBRARY: a track you downloaded before is used
    when its record has the same album, the same title and one of the
    album's artists (no network, no login). Only what is still missing
    makes `download --kind album` and `queue add --kind album` print
        album '<title>' resolved N of M tracks; the rest have no video ID from YouTube Music
    on stderr, followed by a line saying why (for example, the album
    has no playlist, or its playlist could not be fetched).

    YOU then choose how to fill the gaps (--album-fill, or a menu when
    run in a terminal):
        playlist  use the album's own playlist as the whole track list
        loose     fill just the gaps from that playlist (similar titles,
                  then same position), with a preview before anything
                  is changed
        search    search YouTube Music for each missing track
        versions  fill the gaps from another release of the album
                  (clean / explicit / deluxe), matched by title
        none      keep only the tracks that resolved
    Outside a terminal, and with `download --yes`, the default is
    `none` plus a hint; set YTMUSIC_ALBUM_FILL=playlist (for example)
    to change it.
    With YTMUSIC_DEBUG=1, `--album-fill search` prints, for each
    candidate result, the artist and title checks that were applied
    and whether the result was accepted.
    When YouTube marks some rows "unavailable" to the signed-out
    request, one line on stderr recommends `--auth` and
    `--album-fill playlist`.
    A track filled in by `--album-fill` is tagged with the album's own
    track number for that position, not with the number it had on the
    playlist row it was matched against.

TAGGING
    Titles keep their original punctuation in the file's tags. The
    filename uses a sanitized form. Tags are written with ffmpeg.
    Answer 2 (re-tag) in the "already downloaded" menu to rewrite the
    file's tags in place using the true metadata from ytmusicapi, not the
    filesystem-sanitized names, so a misclassified artist does not
    become literal "Unknown Artist" in the file.

ALREADY DOWNLOADED
    A track already in the library asks a numbered menu: 1 do nothing,
    2 re-tag with YouTube's metadata, 3 enter custom metadata, 4 replace
    the track, and 5 use AcoustID's metadata (5 appears only when AcoustID
    can run). An unanswered menu does nothing: the file is kept as it is.
    In the background that question is parked on thread 3 (see above);
    with --wait it is asked right away. --yes never asks: existing
    tracks are skipped and AcoustID mismatches leave each file as downloaded.
    --no-skip-existing re-downloads without asking and replaces the old
    file once the new one arrives. Piped (non-interactive) input with --wait
    answers "Do nothing" (the file is kept as it is). Five invalid answers in a row cancel a prompt
    with a one-line note.

SIDECAR
    Set ACOUSTID_API_KEY (or place the key in $YT_ACOUSTID_KEY_FILE;
    default Documents/Programming/Text Files/metadata_AcoustID_APIKey.txt
    under your home) to fingerprint the written file and compare
    artist, album, and title (case-insensitively). Mismatches ask for a
    choice (parked on thread 3 in the background; asked at once with
    --wait).

CACHED SEARCHES
    `download QUERY --index N` re-searches by default. Add
    --from-cache to make the index refer to a prior `search` list.
    The cache expires after 14 days; a stale cache is ignored and the
    tool re-searches with a one-line note (or, with no query, asks
    you to run `search ...` first).

COOKIES
    No login is used unless you choose one: `cookies choose` saves a
    default for download and/or mpv, and --cookies SOURCE picks one
    for a single run. Full guide: `help cookies`.
    If YouTube refuses a download (403) or asks for a sign-in (age
    check, bot check, members- or Premium-only, private video), the
    tool asks whether to retry with your Firefox cookies. In the
    background the question is parked on thread 3: retry for that track,
    or no. With --wait: yes for this track, yes for the rest of this
    run, or no. With --yes the answer is no. YTMUSIC_NO_COOKIE_FALLBACK=1
    turns the question off.

SECURITY
    Downloads require yt-dlp >= 2026.06.09. Older versions have
    known command-injection and file-write CVEs and are refused.

    yt-dlp is invoked with "ignoreconfig": True, so any user
    config file (~/.config/yt-dlp/config) is ignored. This prevents
    a config-level --exec from being exploited by malicious titles.
""",
    "queue": """\
queue - persistent editable queue backed by mpv's playlist

    {prog} queue add TARGET [--kind song|album|playlist|podcast] [--index N]
                            [--limit N] [--order newest|oldest]
    {prog} queue list [--watch]     numbered; '>' marks the playing track; a track
                                    whose stream link yt-dlp refused says so
    {prog} queue list --refusals    the saved log of refused stream links
    {prog} queue remove N           also removes it from a running mpv
    {prog} queue clear              no prompt; keeps the current track, in
                                    the stored queue AND in mpv's playlist
    {prog} queue clear --all        no prompt; removes everything and stops mpv
    {prog} queue shuffle            random order; the playing track first and
                                    still playing; mpv gets the same order
    {prog} queue shuffle --undo     back to your order from before shuffling
                                    (tracks added since stay at the end)
    {prog} queue play [--start N]   refreshes the mpv session; syncs playlist
    {prog} queue sync               alias for queue play (same options)

    `play` (and double-click or Play in the window) also puts the track into
    this queue, right after the one playing now (first when none is); see
    `help playback`. `play --no-queue` does not.

    Queue state lives in <library>/.yt-queue.json (default
    ~/Music/YTMusic). It persists across invocations and survives mpv
    dying. Downloaded tracks are played from disk; if a downloaded file
    is later deleted the entry falls back to streaming.

    --kind podcast   adds a show's episodes (up to --limit); a song ID
                     or search result that is an episode is added as a song.
    --order newest|oldest
                     for a podcast: which episodes go first. Without it you
                     are asked; with no one to ask (a script, --json) the
                     newest go first. Ignored for other kinds.
    --start N        begin at entry N (1-based); earlier entries stay
                     in the playlist.
    --no-clear       append to a running playlist instead of replacing.
    --no-keep-alive  block until the queue finishes, then close mpv.

--watch (queue list)
    Prints the queue, then subscribes to mpv's `playlist-pos` and
    `playlist-count` properties. Whenever they change, the queue is
    reprinted with the playing track marked '>'. Ctrl-C stops.
    If no mpv session is running, the queue is printed once and the
    command exits.

--refusals (queue list)
    When yt-dlp's safety check refuses a track's stream link, mpv skips the
    track. The queue list then shows "(skipped: ...)" after it. This option
    prints the saved log instead: when, which link, and the check's own
    reason. The log lives in the library folder (.yt-refusals.jsonl) and
    keeps the newest 200. Updating yt-dlp usually fixes a refusal.

ALBUMS AND PARTIAL TRACK LISTS
    `queue add --kind album` uses the same backfill described in
    `help download`, prints the same "resolved N of M tracks" line when
    tracks are missing, and offers the same --album-fill choices.

WHAT `queue clear` DOES IN EACH SITUATION
    A track is playing or paused   that one track is kept, as entry 1;
                                   everything else is removed.
    Nothing is playing (mpv idle)  everything is removed and mpv's
                                   leftover playlist is reset.
    No mpv session at all          everything is removed.
    You passed --all               everything is removed and mpv is
                                   stopped, whatever it was doing.

"AN OLD TRACK PLAYS BEFORE MY ALBUM"
    Plain `queue clear` kept the track that was playing, so it is
    still entry 1, and `queue play` starts at entry 1. Check with
    `{prog} queue list`, then pick one:

        {prog} queue clear --all      start over with an empty queue
        {prog} queue remove 1         drop just the leftover track
        {prog} queue play --start 2   keep it, but begin after it

SKIP AND PAUSE
    They are top-level commands (`{prog} skip`, `{prog} pause`), not
    queue subcommands.
""",
    "options": """\
GLOBAL OPTIONS (give them before the command, e.g. `{prog} --json search ...`;
most commands also accept --json/--auth after the command name)

    --json              Output structured JSON
    --auth FILE         ytmusicapi browser auth file (a regular file you
                        own, inside your home folder or your private
                        runtime folder, not in /tmp, not a symlink; its
                        permissions are made 0600)
    --no-tracker        Disable the budget tracker
    --outdir DIR        Local library root (default: ~/Music/YTMusic;
                        must be at least /home/<you>/<dir> deep)
    --version           Print the version and exit

See `{prog} help commands` for per-command options.
""",
    "tracker": """\
CALL BUDGET (yt_tracker.py)

The tracker is a LOCAL rate limiter, not a Google quota: it counts the
API calls made in the last 60 minutes and refuses new ones past a limit,
so a runaway loop can't get you throttled. It is used automatically when
yt_tracker.py sits next to this script (or in ./Subprocesses/).

    - searches: 100 per rolling hour (a refusal starts at 90)
    - everything else: 10,000 units per rolling hour
    - state is saved in ~/.local/state/yt_tracker/quota.json
      (override with $YT_TRACKER_STATE)
    - the window, a terminal and the downloader share one count: every
      request is counted just before it is made, a retry as much as the
      first try, and a request that failed stays counted

When a limit is hit the command fails with "call not made"; nothing was
sent to YouTube. Old calls age out after 60 minutes. Inspect or reset:

    python yt_tracker.py status
    python yt_tracker.py reset
    {prog} --no-tracker search ...      skip the check for one command

The tracker stores only the times of your calls. It never sees your
login and makes no network connections. If it cannot write its file it
says so (once) and counts in memory until the command ends.

"not loading .../yt_tracker.py" means the file or its folder is owned
by another user, or another account could change it. The tool then
runs untracked. Fix the permissions, for example:

    chmod go-w yt_tracker.py
""",
    "cookies": """\
COOKIES: SAVED LOGINS, CHOSEN FOR EACH JOB

Some YouTube tracks need a signed-in session (age-restricted ones, for
example). You can give the tool a login four ways. It never uses one
unless you choose it.

ANONYMOUS FIRST
    Searching, streaming and downloading run WITHOUT a login whenever
    YouTube allows it, even when you have saved one:
      - local files, and tracks added to a player that is already
        running, never open a login (no password is asked);
      - a stream or download that YouTube refuses with a sign-in error
        (age check, bot check, members-only ...) asks you, in a terminal
        or a window dialog, whether to retry with your saved login; only
        then is it opened (a saved keyring login asks its password);
      - a player restarted with your login keeps it until it closes
        (`{prog} skip --quit`); a background download uses it only for
        the track you answered for (or, if you say so, for every track
        with the same problem in that session).
    --cookies NAME uses a login from the start for one command;
    --cookies none never uses one, and does not ask.
    An error the tool does not recognise (YouTube may have reworded it)
    prints a loud "!! UNRECOGNISED ERROR" with what to do, and your saved
    login is still offered in case it was a sign-in error.

    a saved login     keyring:youtube       made by `cookies login` (below)
    a browser name    firefox, chrome ...   yt-dlp reads that browser
    a saved profile   work                  a cookies.txt you imported
    a file path       ~/Downloads/x.txt     any Netscape cookies.txt

SIGN IN WITH A BROWSER (easiest)
    {prog} cookies login

    You choose an installed browser. Firefox is recommended; Google
    Chrome is NOT recommended for privacy and security. A NEW, EMPTY
    browser profile opens at the Google sign-in page (your normal
    browser is not touched). Sign in with an account made just for this
    tool (a throwaway), wait until YouTube Music shows your account
    picture, then close the window. The tool reads the YouTube/Google
    cookies and deletes that profile. Then you choose:
      [1] use once   for your next download or play command; nothing kept
      [2] save       encrypted with a password you choose (gpg, AES-256),
                     stored in your Keychain, and offered for
                     downloads and playback when YouTube asks for a
                     sign-in (see ANONYMOUS FIRST)
      [3] clear      delete EVERY login this tool keeps, sign in again,
                     then choose [1] or [2]
    With no login saved, nothing is asked when a command starts. Only
    when YouTube refuses a stream with a sign-in error does playback (in
    a terminal or the window) ask whether to sign in now; answer [3]
    there to turn that question off. Downloads offer your Firefox login
    then, as before. The window can also sign in from its Logins page.

    Which browsers are offered: apps that macOS confirms are signed and
    accepted by Gatekeeper (see ON A MAC below), and other programs that
    root alone can change. Any other browser is listed as
    UNTRUSTED-BROWSER, because a program running as you could replace it
    and see the Google sign-in. To offer such browsers too, with a
    warning each time:
        {prog} cookies user-browsers on      (off turns it back off;
        {prog} cookies user-browsers         no argument shows it)

ALBUMS THAT HIDE TRACKS WHEN SIGNED OUT
    YouTube Music hides some albums' tracks from signed-out lookups (and
    some only from accounts without Premium). Album lookups stay signed
    out; tracks you downloaded before are taken from your library first;
    only when YouTube Music marks tracks of an album unavailable to that
    lookup, and some are still missing, are you asked whether to look it
    up again signed in (the result is kept only if it finds more tracks).
    Premium-only tracks stay hidden unless the saved login is Premium.
    The sign-in used is your SAVED LOGIN (`cookies login`, above): its
    cookies are turned into ytmusicapi's sign-in in memory, never written
    to a file, and a keyring login asks its password then. No separate
    browser.json is needed. Only with no saved login is an auth file used:
    {prog} cookies auth FILE     save one (made with `ytmusicapi browser`)
    {prog} cookies auth none     forget it
    {prog} cookies auth          show it
    --auth FILE on a command uses a file from the start instead.

    A SAVED LOGIN asks its password every time it is used, unless you turn on
    `cookies keep on` (off by default): then gpg-agent holds a password you
    have just typed for 15 minutes, and `cookies keep off` clears it at once.
    `cookies keep test` checks that gpg-agent can hold it on this computer.
    The password is never stored in a file. Without it the saved login cannot be read: not by
    you, another program, or an administrator (root) account. (Someone
    with root access can still watch what you type, so only trusted
    people should have admin rights on this computer.) An opened login
    lives only in your private temporary folder (see ON A MAC below) and is
    deleted when its command (or its background download) is done.
    Needs gpg (brew install gnupg); the saved login itself stays in the
    macOS Keychain.

        {prog} cookies status                what is used where
        {prog} cookies use keyring:NAME      use a saved login (add --for)
        {prog} cookies use none --for both   stop using any login
        {prog} cookies logout NAME           delete one saved login
        {prog} cookies logout --all          delete every login of this tool

WHERE A COOKIE FILE MAY BE
    Inside your home folder (e.g. ~/Downloads), or inside your private
    runtime folder: run `echo $XDG_RUNTIME_DIR` to see it (usually
    /run/user/1000). That folder is in memory, only you can open it, and
    it is emptied when you log out: a good place for a short-lived export.
    The shared /tmp folder is refused. If your browser saved the export
    to /tmp, move it first:
        mv /tmp/cookies.txt ~/Downloads/

STEP 1  Export cookies.txt
    While signed in to YouTube, export your cookies with a "Netscape
    cookies.txt" export from a cookie extension. The file must hold
    YouTube or Google cookies.

STEP 2  Import it
    {prog} cookies import ~/Downloads/cookies.txt --name work --for both

    The file is encrypted with AES-GCM and saved as a private .enc profile;
    its key, locked with your password (GPG), is stored in macOS Keychain.
    Your original file is not deleted. Delete it yourself when done.

STEP 3  Choose a default for each job
    {prog} cookies choose                   numbered menu
    {prog} cookies use work --for download
    {prog} cookies use none --for mpv

    download  the login offered when a `download` hits a sign-in error
    mpv       the login offered when `play`, `queue play` / `queue sync`
              (or the window) hits a sign-in error while streaming

ONE RUN ONLY
    {prog} download QUERY --cookies work    used from the start
    {prog} queue play --cookies firefox     used from the start, for streams
    {prog} play QUERY --cookies none        no login, and no question

    --cookies-from-browser still works for browsers.

THE COOKIE FOLDER
    {prog} cookies status                   folder, profiles, defaults
    {prog} cookies folder ~/Private/yt      use another folder
    {prog} cookies folder default           back to ~/.config/ytmusic-cli/cookies
    {prog} cookies remove work              delete a profile (asks first)

    The folder must be inside your home folder, owned by you, and not
    writable by other accounts. (Unlike a single file, the folder cannot
    be in the runtime folder: saved profiles would vanish at logout.)
    Profiles in an old folder are not moved.
    A saved cookies.txt profile uses AES-GCM as NAME.enc; its wrapped key is
    in Keychain. Old plaintext .txt profiles (saved before 14.4.0) are
    reported by `cookies status` and no longer used. This encrypts each
    with your password, checks that it opens to the same cookies, and only
    then overwrites and deletes the plain copy (one that fails is named and
    left as it was):
        {prog} cookies encrypt-old
    Each profile gets its own new password, typed twice to confirm; nothing
    is kept in memory afterwards.
    Saved profiles and logins need GPG (with Homebrew: brew install gnupg);
    the rest of the tool works without it.

WHAT HAPPENS TO THE COOKIES
    - Each download works on a private copy of the file, deleted when
      the download ends. yt-dlp may save new cookies into that copy;
      your saved profile is never rewritten that way.
    - Each mpv works on its own private copy, kept in that mpv's private
      folder (0700) and deleted with it when the mpv closes.
    - Before every use the file is checked again: inside your home or
      private runtime folder, a regular file, not a symlink, owned by
      you, at most 1 MB.
    - Cookie names and values are never printed.
""",
    "overrides": """\
overrides: keeping your own setup through updates

Two things can be customised, and only these two:

  ~/.config/ytmusic-cli/overrides.toml     (chmod 600; it changes safety limits)
      mpv_min_version = "0.38.0"     the oldest mpv install.py accepts (lowest allowed: 0.34.0)
      python_version  = "3.15"       the Python the environment is built with (lowest allowed: 3.13);
                                     needs your own lock, below

  your own lock: list the libraries you want in requirements.local.in, then run
      python tools/lock_dependencies.py --local
  It writes requirements.local.lock (every file still hash-pinned). install.py uses it instead of
  the project's lock; updates never change it, and warn when requirements.in changed under it.

An mpv older than 0.42.0 still warns at every start: 0.42.0 refuses control characters in playlist
entries (a security fix) and no setting switches that warning off.

Never configurable: hash pinning, refusing to run as root, the link and permission rules, the
allowed-hosts list, the secret rules.

Everything in force is listed as "Customised:" by `{prog} transfer --status`, `download --status` (and
--json), the window's Downloads page and the self-check, so a bug report shows it. A file that
is not private, a value below its lowest allowed value, or an unknown key is ignored WITH a sentence.
""",
    "transfer": """\
transfer: see and stop what the background downloader is doing

  {prog} transfer [--status]    the threads (downloads 1 to 3, Drive uploads on 4), uploads in
                                progress, waiting questions and the latest jobs
  {prog} transfer --log JOB     the warnings a job logged (kept 48 hours)
  {prog} transfer --stop        end the downloader (a file in progress finishes first)

Same as `{prog} download --status`, `--log` and `--stop`. See: help download, help gdrive.
""",
    "gdrive": """\
GDRIVE: SIGNING IN TO GOOGLE DRIVE

    {prog} gdrive status      who is signed in and when the sign-in lapses (the default)
    {prog} gdrive login       sign in with your browser
    {prog} gdrive logout      revoke the token at Google and delete it here (--yes skips the question)
    {prog} gdrive upload PATH...   upload audio files (or a folder) to your Drive
    {prog} gdrive folder [NAME|--clear]   show, set or forget the default Drive folder for uploads
                              (the window's Settings has the same field)
    {prog} transfer           status of downloads and uploads (also --log JOB, --stop)


UPLOADING
    {prog} gdrive upload ~/Music/YTMusic/Album --recursive
    Options: --remote-folder NAME_OR_ID   the Drive folder (a name, made if missing, or a folder ID;
                                          default: ytmusic-cli)
             --recursive                  also go into folders below a folder
             --allow-outside-library      allow files outside your library (every other check stays)
             --convert-to FORMAT          convert each file first (m4a, mp3, opus, flac, wav) and upload the
                                          converted one; --quality sets the bitrate or bit depth
             --keep / --replace           with --convert-to: keep the originals (default), or move them to
                                          the Trash (~/.Trash) once Drive's copy is verified (never deleted;
                                          kept if the Trash cannot take them or they are on another drive)
             --replace-remote             an earlier upload of the same name goes to Drive's trash once the
                                          new one is verified (otherwise the new one gets "(2)")
             --yes                        do not ask before sending
             --wait                       stay until it has finished
    It shows what will be sent and asks first. The background downloader then uploads ONE file at a time;
    while it does, download thread 2 waits (thread 1 keeps downloading). Follow it with `download --status`;
    the result and any reason a file was not uploaded are in the job report and `download --log JOB`.

WHEN FILES FAIL
    Files that failed for a reason that may pass (the network, Drive, the sign-in, a full Drive) are not
    given up on: the job asks ONE question, answered like a download question (`download --status` in a
    terminal, or the window's Downloads page): retry sends those files again as the same job; skip leaves
    them out. Sign in again or make room in Drive first if that was the reason. A file the checks refused
    is never asked about (it would be refused again). A file converted before its upload failed is retried
    from that copy, unless it changed. Unanswered for 6 hours, or when the downloader stops, the question
    is dropped and the files are reported as not uploaded. With --wait the command says so and exits 1.

IN THE WINDOW
    Downloads page > Upload to Drive ...: add files or a folder, pick the same options as above (each is
    named after its flag), then Check files. The window runs the same checks, shows the same lines and
    asks the same question; the job then appears on the Downloads page. Terminal only: --yes, --wait.

WHAT IS NEVER UPLOADED (checked before a single byte is sent, and again just before each file)
    * anything that is not audio: .m4a .mp3 .opus .flac .wav only, and the bytes must really be that audio
      (a renamed file is refused); a video stream is refused (a cover picture inside is fine); at most 12 hours
    * links (a symbolic link anywhere in the path), hidden files and folders, empty files, files others can write
    * anything in your settings, keyring, ssh or gpg folders, browser profiles, system folders or this
      program's own folder, even with --allow-outside-library
    * more than 2 GiB per file, 1000 files or 20 GiB per job: one over the limit refuses the whole job
    A file whose name is already in the Drive folder is uploaded as "name (2).ext" and you are told. Each
    upload is checked against Drive's size and MD5; a copy that does not match is moved to Drive's trash.
    Nothing is ever deleted for good, and your local files are never changed.
    Failures are retried (waits of 2, 4, 8, 16, 32 seconds); a full Drive or a lapsed sign-in is not retried.

ONE PERMISSION, NOTHING MORE
    The tool asks Google for "drive.file": it can see and change only files
    it creates itself. It cannot read the rest of your Drive. If Google ever
    grants anything else, the sign-in is refused, the token is revoked and
    nothing is saved.

WHAT YOU NEED
    1. The macOS Keychain (your login keychain, unlocked). The sign-in token
       is kept ONLY there; it is never written to a file. Run Drive commands in
       your own logged-in Mac session: over SSH the Keychain is usually locked.
       If macOS asks whether the tool may use the keychain item, choose Always
       Allow. The check runs before your browser opens, so you are told at once.
    2. A Google client-ID file (a one-time setup by whoever runs the project's
       Google Cloud app: an OAuth client of type "Desktop app"). Save it as
           ~/.config/ytmusic-cli/gdrive-client.json
       and make it private:  chmod 600 ~/.config/ytmusic-cli/gdrive-client.json
       It holds {"client_id": "...", "client_secret": "..."} (Google's own
       downloaded file works as it is). To keep it elsewhere, name it in
       ~/.config/ytmusic-cli/gdrive.json:  {"client_file": "/path/to/file"}
    3. While the app is in Google's "Testing" mode, your Google account must be
       listed as a test user, and Google ends each sign-in after 7 days:
       `gdrive status` shows the date, and you run `gdrive login` again. Google
       may show an "unverified app" screen; that is expected for Testing mode.

HOW THE SIGN-IN STAYS SAFE
    * The browser returns to an address on your own computer only
      (127.0.0.1, a random port) and only a reply carrying a secret one-time
      value is accepted. It waits 3 minutes, then gives up.
    * The tool only talks to Google's sign-in and Drive servers, over HTTPS,
      and never follows a redirect.
    * Tokens, codes and the client secret are hidden from every message, log
      and trace line, and are never placed in a child program's environment.

IF SOMETHING GOES WRONG
    "needs the Keychain"             unlock it, in your own session (see above)
    "client-ID file was not found"   step 2 above
    "can be read by other accounts"  chmod 600 the file
    "no longer valid"                run `{prog} gdrive login` again
    You can also revoke by hand: myaccount.google.com > Security >
    Third-party access, then remove this app.
""",
    "security": """\
SECURITY AND YOUR LOGIN

WHAT COUNTS AS A LOGIN HERE
    --auth FILE              a ytmusicapi browser-auth file. It holds your
                             Google session cookies in plain text.
    --cookies-from-browser   lets yt-dlp read a browser's YouTube cookies.
    MPV_YTDL_COOKIES         the same, for yt-dlp inside mpv.
    saved cookie files       a cookies.txt you imported or chose (see
                             `help cookies`), used one run at a time.

WHAT THE TOOL DOES TO PROTECT THEM
    - The auth file, the AcoustID key file and every cookie file must
      be regular files that you own, inside your home folder or your
      private runtime folder (`echo $XDG_RUNTIME_DIR`, usually
      /run/user/<uid>: in memory, only you can open it, emptied at
      logout). The shared /tmp folder is refused: every account can
      write there, and files saved there are often readable by all.
      Each file is made 0600 (only you can read it). A refused file is
      not touched.
    - The auth file's contents are never printed, logged, or handed to
      mpv or yt-dlp. They are sent to YouTube Music over HTTPS only.
    - Saved cookie files use AES-GCM; the random profile key is wrapped
      with GPG and stored in macOS Keychain. Encrypted files remain in the
      private cookie folder (0700; files 0600). Cookie values
      are never printed or logged. Each file is
      checked before every use. yt-dlp and mpv only get a private copy,
      deleted when they finish, so yt-dlp cannot rewrite the file you
      saved.
    - Your browser login is never used unless you allow it. After a
      403 or a sign-in error (age check, bot check, members- or
      Premium-only, private video), `download` asks:
          [1] Yes, for this track
          [2] Yes, for the rest of this run
          [3] No
      "Yes, for the rest of this run" covers all of those errors.
      The login is the Google account signed in to YouTube in the
      Firefox profile you used last.
      Without a terminal, or with --yes, the answer is No.
      YTMUSIC_NO_COOKIE_FALLBACK=1 turns the question off.
    - yt-dlp does not read your yt-dlp config file or plugins. Both
      can run code as you. YTMUSIC_YTDLP_USER_CONFIG=1 allows them.
    - A yt-dlp or mpv config folder that another account can change is
      never read. A warning names the path.
    - YTMUSIC_MPV_NO_CONFIG=1 starts mpv without your mpv.conf and
      scripts. YTMUSIC_STRICT=1 turns on every protection at once.
    - mpv is controlled through a socket in a private folder; the tool
      checks who owns it before connecting.
    - yt_tracker.py and the AcoustID key file are refused when another
      account owns them or could change them.

WHAT CONVERT DOES (so a stranger's file or a mistake cannot hurt you)
    - ffmpeg and ffprobe are started without a shell, from trusted folders,
      with a cleaned environment; the file is given as a plain local path
      (no network, no playlists, no other protocols), and every setting
      comes from a fixed table, never from the file's name or tags.
    - Hidden unfinished files are private (0600) and never placed over an
      existing file; a name that is taken becomes "name (2)".
    - The result must be the right kind of audio and about the same length
      before anything is replaced; Replace deletes the original last, never
      when the original changed meanwhile, and needs --yes in a script.
    - Links, folders and other special files are never opened; one file is
      worked on by one run at a time (a lock the system drops by itself, so
      a crash cannot leave a stale lock); size, length, file count and the
      output's size and length are capped, so a file that lies about its
      length cannot fill the disk.

WHAT NO TOOL CAN PROTECT
    - A program already running as you can read the auth file and can
      change this tool. Keep the auth file out of synced folders,
      backups you do not control, and git repositories.
    - Saved cookie files are as sensitive as the auth file: anyone who
      has one can sign in as you. Keep them out of synced folders.
    - The Python packages in the tool's private environment (ytmusicapi,
      yt-dlp ...) run with your full access. Update them through the lock file
      (`python tools/lock_dependencies.py`, then step 3 of QUICK START.md), not by
      editing their files.
    - Google sees every request. With --auth or browser cookies the
      activity is tied to your account, and using account cookies in
      an unofficial client can put that account at risk. A second
      account limits the damage.
    - AcoustID receives a fingerprint of each downloaded track and
      your IP address when a key is set.

QUICK SETTINGS
    Most protective:      export YTMUSIC_STRICT=1
    Never ask to use your Firefox login:
                          export YTMUSIC_NO_COOKIE_FALLBACK=1
    Allow yt-dlp config:  export YTMUSIC_YTDLP_USER_CONFIG=1
""",
    "mac": """\
ON A MAC (15.5.0_Mac; program version 15.5.0)

This Mac package is built on Linux, and its tests have also been run on a
real macOS machine (GitHub's hosted Apple Silicon Mac). Not covered there:
the Keychain's "allow access" question (it needs a person to click) and
Intel Macs. On your Mac, `python3 tests/stress_15_5_0.py --quick --offline` runs the stress suite, which includes tests/test_14_macos.py:
it checks macOS itself (Keychain, signatures, the private folder).
Report anything it says failed.

SET UP (one time)
    Set up the private environment as shown under FIRST START, then see
    QUICK START.md for the steps, updates and removal. Install the
    libraries from the lock file, not with Homebrew.

WHAT IS DIFFERENT ON A MAC
    Private folder   Linux keeps opened logins, mpv sockets and the window
                     lock in /run/user/<you>, in memory. A Mac has no such
                     folder; the tool uses macOS's private per-user temp
                     folder ($TMPDIR, /var/folders/...: only you, emptied at
                     reboot). It is ON DISK, so turn FileVault on (System
                     Settings > Privacy & Security); the tool warns once a
                     day while it is off. An opened login is deleted when
                     the run ends (the copy mpv uses: when that player
                     closes); one left by a crash is deleted at the start
                     of the next command.
    Saved logins     kept encrypted in your macOS Keychain (through the
                     keyring library). The tool refuses any keyring backend
                     that is not the real macOS Keychain. macOS may ask once
                     to allow access.
    Sign-in browser  apps in /Applications (or ~/Applications). The one
                     you pick starts only when macOS confirms its signature
                     (codesign) and Gatekeeper accepts it (spctl), checked
                     right before it starts (this can take a minute);
                     others need `{prog} cookies user-browsers on`.
                     QUIT the browser (Cmd+Q) when you are signed in:
                     closing its window does not end it on a Mac. Firefox is
                     recommended (Chromium browsers make macOS ask for
                     Keychain access to read their cookies).
    Lost mpv players found with the psutil library (Linux reads /proc).
                     Without psutil the tool says so, once a day.
    Notices          the downloader's questions appear as macOS
                     notifications.
    Socket check     Linux refuses a program of another account on the
                     other end of mpv's or the downloader's socket. On a Mac
                     this check only reports a warning; it does not refuse
                     a peer it cannot verify. The sockets are in your
                     private folder. Fail-closed Mac peer verification is
                     unfinished and needs a real-Mac test before it is safe
                     to enable.

NOT ON A MAC
    Windows is not supported. On Windows, run the Linux version in WSL2.
""",
    "troubleshooting": """\
TROUBLESHOOTING

"mpv is not playing audio"     see `help playback` (403 errors, audio device).
                               The tool retries the verification every 5 s
                               (3 tries) before failing, with a diagnostic
                               block printed to stderr.
"Budget ... call not made"     see `help tracker`.
"yt-dlp ... older than"        update the locked libraries (QUICK START.md, Updating), then
                               quit the player with `{prog} skip --quit`
                               and try again.
"retag failed"                 if ffmpeg is missing, install it with
                               Homebrew (`brew install ffmpeg`), then install
                               the locked libraries in your venv (QUICK START.md).
No results for a search        try a shorter query; suggestions are printed.
Stuck/orphaned mpv             `{prog} skip --quit`; stale ones are reaped
                               automatically on the next command.
                               `queue play` also replaces a session that
                               has died or stopped answering.
An old track plays first       plain `queue clear` keeps the playing track
                               as entry 1. Run `{prog} queue list`, then
                               `{prog} queue clear --all` (or `queue remove 1`).
"invalid choice: 'skip'"       skip/pause are not queue commands: run
                               `{prog} skip` or `{prog} pause`.
Queue and player disagree      `{prog} queue play` copies the stored queue
                               into mpv again. After `play` on an idle player
                               the saved queue holds more than mpv's one
                               track, until `queue play`.
"could not be added to the saved queue"
                               the track is playing, but the queue file could
                               not be written (the reason is in the message:
                               disk full, permissions). Fix that, then
                               `{prog} queue add` it.
"the library index ... could not be read, so it was NOT overwritten"
                               (or the same for the "saved queue") the file is
                               there but cannot be read (permissions, or it is
                               not a normal file). The new entry was not
                               saved and the file was not touched. Fix its
                               permissions, then repeat the command.
"... was damaged (it is not valid JSON)"
                               the file was cut off (a crash, a full disk). It
                               was kept in the library as
                               <name>.damaged-<date>-<id> and a new one was
                               started: copy back what you need from it.
"another conversion is already working on this file"
                               a second convert (or the window) met a file
                               that is being converted. Wait for the other
                               one, or run it again afterwards.
"bigger than 4 GiB" / "longer than 12 hours" / "not used, it is a link or not an ordinary file"
                               convert refuses these on purpose (see
                               `help commands`, CONVERT).
"the file changed while it was being looked at"
                               something else wrote to the file during the
                               convert; nothing was changed. Run it again
                               when the file is finished.
"this drive cannot lock files" the drive (some network shares) cannot lock; the
                               convert goes on, and two runs on one file would
                               not be noticed (a taken name becomes "name (2)").
.<hex>.converting.<format>     a hidden unfinished file from a stopped or
                               killed convert; removed by the next convert in
                               that folder once an hour old (the library
                               cleanup after six).
--skip-current did nothing     nothing was playing when the command started.
                               Start playback, then run `play --skip-current`
                               again.
Stale cache + no query         `--from-cache` / `--use-last` refuse to run
                               `search("")`; run `search QUERY` first, or
                               pass a target to the command.
"... was in your library, but  A downloaded file was deleted or moved. Its
  its file is gone"            record is removed (said once), so the track
                               streams again where YouTube Music allows it.
                               A moved file is not found again by itself:
                               download the track again.
"resolved N of M tracks"       YouTube Music gave no video ID for some album
                               tracks (often Premium-only), they are not in
                               your library, and the album's own playlist
                               could not identify them unambiguously. The N
                               that did resolve are downloaded / queued as
                               usual. A track you download later is used from
                               your library next time.
--album-fill search finds      Run with YTMUSIC_DEBUG=1 to see, for each
  nothing                       result, why it was rejected (artist check,
                               title check, album check, or score). If the
                               album rows are marked "unavailable", the
                               cause is YouTube, not the checks: try
                               `--auth FILE` or `--album-fill playlist`.
Wrong track number on a        The album's own number is used for the
  track filled by                position; a `--album-fill` replacement
  --album-fill                   inherits that number, not its own.
"Another track is playing,     `play` adds to the end of mpv's playlist.
  so this one is queued"       Run `{prog} skip` to jump to it.
Playback or a download broke   yt-dlp no longer reads your yt-dlp config or
  after moving to 12.1.1       plugins. If you rely on one, set
                               YTMUSIC_YTDLP_USER_CONFIG=1, then run
                               `{prog} skip --quit` and try again.
mpv ignores my mpv.conf        YTMUSIC_MPV_NO_CONFIG or YTMUSIC_STRICT is
                               set, or the tool warned that your mpv folder
                               can be changed by another account.
"YOUTUBE REFUSED THE           YouTube needs a login for this track (403,
  DOWNLOAD (403)", "YOUTUBE    age check, bot check, members- or Premium-
  WANTS TO CONFIRM YOUR AGE"   only, private). Answer 1 or 2 to retry with
  and similar headings         your Firefox login, 3 to skip. An age check
                               only passes if that account is accepted as
                               an adult. See `help security`.
"a network problem: a proxy    something between you and YouTube (a
  or firewall refused the      proxy, a firewall, a work or school network)
  connection (not YouTube)"    blocked it. A login cannot help, so none is
                               offered: check the connection, or try
                               another network.
"AcoustID key file ignored"    the key file is a symlink, not yours, not a
                               regular file, or outside your home and runtime
                               folders (e.g. in /tmp). The message names the
                               reason.
"... must be inside your home  a --auth, key or cookie file is in /tmp or
  folder"                      another shared place. Move it into your home
                               folder or into $XDG_RUNTIME_DIR.
"Cannot use the folder ..."    a settings or cache folder is missing, is a
                               file, or belongs to another user. The message
                               names the folder.
Odd behaviour / tracebacks     rerun with YTMUSIC_DEBUG=1.
A loop / keep-open setting     the tool's own mpv always runs with
  in mpv.conf is ignored       --keep-open=no --loop-file=no --loop-playlist=no,
                               because the queue and --no-keep-alive need
                               tracks to end (_mpv_common_args).
"... file not found: PATH"     the --auth, key or cookie file is not where
                               you said. Check the path with `ls -l PATH`.
Which path did it take?        rerun with YTMUSIC_TRACE=1: each [trace] line
                               names the function that decided, e.g.
                               "[trace] MpvSession.refresh: ... reusing it".

FINDING THE CODE BEHIND A MESSAGE
    Search the program for a few words of the message:
        rg -n "not playing audio" {prog_file}
    The top of the file also has a MESSAGE INDEX and a table WHERE THE
    TOOL KEEPS FILES (library, queue, cookies, mpv's private folder).

WHERE THINGS ARE STORED
    ~/Music/YTMusic (or --outdir)      tracks, .yt-queue.json, .yt-index.json,
                                       .yt-last-search.json, .yt-later.json
    ~/.config/ytmusic-cli/             cookies.json, cookies/ (saved profiles)
                                       notes.json (your notes; `note`)
    $XDG_RUNTIME_DIR/ytmusic-cli/      which mpv is running; download cookie
                                       copies (deleted after each download)
    $XDG_RUNTIME_DIR/ytmusic-cli/mpv/ytm-XXXX/  one running mpv: socket, mpv.log, its
                                       cookie copy (deleted when it closes)
    ~/.local/state/yt_tracker/         the call budget
""",
}


def _help_text(topic: Optional[str] = None) -> str:
    """The text of one help topic (default: overview), ready to show.

    "{version}" becomes the program version, "{prog}" in the text becomes the command name (constants.PROG): the
    file name run with python, for example "python 15.5.0_Mac.py".
    and "{prog_file}" just the file name. The overview ends with the list
    of topics. Called by: _print_help(), services.help_text() (the window).
    """
    key = topic or "overview"
    text = HELP_TOPICS.get(key, HELP_TOPICS["overview"])
    text = (text.replace("{prog_file}", Path(sys.argv[0]).name or "ytmusic_cli.py")
            .replace("{prog}", PROG).replace("{version}", __version__))
    if key == "overview":
        text += "\nTOPICS:  " + ", ".join(HELP_TOPICS)
    return text


def _print_help(topic: Optional[str] = None) -> None:
    """Print one help topic (default: overview). Called by: _run_command()."""
    print(_help_text(topic))
