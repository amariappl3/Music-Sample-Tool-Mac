"""
14.4.2 — YouTube Music CLI, split into modules. Hardened input, keep-alive
default, queue=mpv invariant enforced on every queue command, downloads run
in the background on their own threads.

HOW TO RUN (macOS package)
    For everyday use, start from the package folder with:
        ./ytmusic <command> ...
        ./ytmusic gui
    The launcher creates a private, verified environment before starting.
    For the first start, use: bash "Start YTMusic Tool.command".
    Developers can run python 14.4.2.py <command> ... from app/ after
    installing the pinned dependencies, but the safety checks refuse code
    or libraries that another account could change. Keep this file and the
    ytmusic_cli/ and ytmusic_gui/ folders together.

MODULE MAP (14.4.2)   (the window, ytmusic_gui, has its own map in its __init__.py)
    Each module holds one related job. Lower modules never import higher
    ones (one exception, marked where it happens). cli.py loads the modules
    of a command only when that command runs.

    file              sections   what it holds
    constants.py      top, 1     fixed limits/names; optional-library loaders
    macos.py          -          what differs on a Mac (14.1.3_Mac): the private
                                 temp folder, FileVault, the Keychain, app
                                 signatures, notifications
    hardening.py      3, 5       input checks, program paths, _trace, URLs
    help_text.py      3b         the `help <topic>` texts
    models.py         4          SearchResult, QueueEntry, AlbumResolution
    secret_files.py   2, 5b      --auth and AcoustID key files
    storage.py        5d, 5f, 9  locks, state folder, library, queue files
    ui.py             -          how messages and questions reach the user:
                                 the terminal, or the window (ytmusic_gui)
    mpv_cleanup.py    5e         stopping lost mpv players (every command)
    cookie_files.py   5c         saved cookie files, cookies.json, the
                                 private copies given to yt-dlp and mpv
    keyring_logins.py 5c-2       logins saved in the keyring, passwords,
                                 gpg-agent and `cookies keep`
    signin.py         5c-2       browser sign-in, the browser check,
                                 which login a command uses
    cookies_command.py 14b       the `cookies` command
    notes.py          -          your notes on songs, albums, playlists and
                                 artists (notes.json; 14.3.2)
    commands_notes.py -          the `note` command (14.3.2)
    note_copies.py    -          archival copies of song notes beside the
                                 music (.note.txt, comment tag; 14.4.1)
    notes_bundle.py   -          note bundles: export/import a .zip of notes
                                 and their tracks, read as untrusted (14.4.1)
    note_editors.py   -          opening a note in a text editor you choose
                                 (a fixed list of system programs; 14.4.1)
    tagging.py        7          AcoustID check, the tag and "already
                                 downloaded" questions, re-tagging
    login_errors.py   8          which errors a login can fix, the loud
                                 "unrecognised error" warning, the
                                 "retry with a login?" question
    download.py       6, 8       yt-dlp downloads, one track, --wait
    ytmusic_api.py    12         the YouTubeMusic class (network calls)
    downloader_state.py 8b       the downloader's state files, the banners
    downloader_client.py 8b      reaching the downloader: its socket, the
                                 saved reports, the question choices
    background.py     8b         the background downloader process
    playback.py       10, 11     mpv control, look-ahead, playback
    commands_player.py 14        `skip`, `pause`
    commands_queue.py  14        `queue`, album filling
    commands_download.py 14      `download`, --status, --stop
    services.py       -          the shared core the window uses: search,
                                 play, the player and the queue, as data
    cli.py            13, 15     argparse and main()

    The change log below records older versions; its section numbers and
    filenames are historical. Some old entries mention requirements.in
    and requirements.lock; those files are not part of this package. Use
    the package launcher and current lock files in launcher/lock/ instead.
    Search the current modules with: rg -n "words" ytmusic_cli/

HOW TO READ THIS FILE
    Everything you need to understand this program is inside this file:
    this header, the comments, the docstrings, and the `help` topics
    (HELP_TOPICS, section 3b). The file reads top to bottom; each section
    starts with a banner line of "=" signs (search for "# 5c." etc.):

         (top)  loading yt_tracker.py   the optional call-budget helper
        1.  Constants                   every limit and fixed name
        2.  AcoustID key lookup         find the key for tag checking
        3.  Hardening helpers           clean and check outside input,
                                        find mpv/yt-dlp/ffmpeg, build
                                        mpv's yt-dlp options
        3b. Help topics                 the text of `help <topic>`
        4.  Data containers             SearchResult, QueueEntry,
                                        AlbumResolution
        5.  URL helpers                 IDs <-> YouTube links
        5b. Secret files                where --auth, the AcoustID key
                                        and cookie files may live
        5c. Saved cookie files          profiles, defaults, private copies
        5d. Retries, locks, state       retry rules, file locks, the
                                        private state folder, the record
                                        of which mpv is "ours"
        5e. Stray mpv cleanup           find and stop forgotten players
        5f. Library and album matching  file names, library folder, album
                                        title matching, yt-dlp listing
        6.  yt-dlp postprocessors       steps yt-dlp runs on a download
        7.  Sidecar                     AcoustID fingerprint check
        8.  Download                    one track with yt-dlp, the login
                                        question (403, age check ...),
                                        many tracks at once (--wait)
        8b. Background downloader       the session process, download
                                        threads 1 to 3, one queue entry
                                        per track, parked questions, the
                                        two banners, the desktop notice
        9.  Persistent state            library index, last search, queue
        10. MPV control                 MpvSession: talk to mpv; look-ahead
        11. Foreground playback         --no-keep-alive for `play`
        12. ytmusicapi wrapper          YouTubeMusic: every network call
        13. Argparse plumbing           options and their checks
        14. Command handlers            skip, pause, queue, download ...
        14b. Cookies command            `cookies status|import|use|...`
        15. main()                      where every run starts

    To follow a command, start at main() (the last function) and follow
    the calls; the table "WHERE EACH COMMAND IS HANDLED" below tells you
    which function to jump to. To find the code behind a message you saw,
    use the MESSAGE INDEX below, or search this file for a few words of
    the message (e.g. `rg -n "not playing audio" ytmusic_cli/`). To watch
    the decisions of a real run as they happen, set YTMUSIC_TRACE=1 (see
    FOLLOWING A RUN LIVE below).

    Reading conventions used in this file:
        _name            a leading underscore means "internal helper".
        NAME_IN_CAPS     a constant, set once in section 1.
        ..._locked()     the caller must already hold the lock.
        Optional[X]      the value is an X or None.
        "Called by:"     in a docstring: the functions that call this one,
                         i.e. where to look next when reading backwards.
        YTMusicWrapperError
                         the one error type the program expects. main()
                         prints it as "Error: <message>" and exits with 1.

WHERE EACH COMMAND IS HANDLED
    Every run starts in main() (section 15). main() parses the command
    line with _build_parser() (section 13), prepares the run
    (_prepare_run), then _run_command() hands over like this:

    command              handler            what the handler uses
    -------------------  -----------------  ---------------------------------
    help                 _run_command()     _print_help() -> HELP_TOPICS
    search               _cmd_search()      YouTubeMusic.search()
    play                 _cmd_play()        YouTubeMusic.search_or_reuse(),
                                            MpvSession.refresh(),
                                            MpvSession.append_and_verify();
                                            with --no-keep-alive: play_with_mpv()
    skip                 _cmd_skip()        MpvSession.reconnect() / skip() / quit()
    pause                _cmd_pause()       MpvSession.pause_on() / pause_off()
    queue add            _cmd_queue()       _queue_cmd_add() -> queue_add():
                                            _resolve_queue_target(), PersistentQueue.add()
    queue list | show    _cmd_queue()       _queue_cmd_list() -> _print_queue_list();
                                            with --watch: _watch_queue()
    queue remove         _cmd_queue()       _queue_cmd_remove() -> PersistentQueue.remove()
    queue clear          _cmd_queue()       _queue_cmd_clear() -> PersistentQueue.clear()
                                            / replace_all(); _print_clear_result()
    queue shuffle        _cmd_queue()       _queue_cmd_shuffle() -> queue_shuffle():
                                            PersistentQueue.shuffle() / undo_shuffle(),
                                            _reorder_mpv() -> MpvSession.move()
    queue play | sync    _cmd_queue()       _queue_cmd_play() -> start_queue_with_login():
                                            _refresh_targets(),
                                            MpvSession.replace_playlist(),
                                            _verify_after_start()
    download             _cmd_download()    YouTubeMusic.resolve_album_report(),
                                            _complete_album(), _build_tasks(),
                                            _queue_download() -> _dl_request()
                                            -> DownloaderSession.add_job() ->
                                            _download_track() -> _download_to_staging()
                                            -> _download_one() -> _run_ytdlp()
    download --wait      _cmd_download()    download_tracks() -> _download_track()
    download --status    _cmd_download_status()  _dl_request(), _load_reports(),
                                            _ask_waiting_questions()
    download --stop      _cmd_download_stop()    _dl_request()
    _downloader (internal)  _internal_mode()  _downloader_main(); started by
                                            _dl_start_session(), never by you
    song album artist    _run_youtube_command()  YouTubeMusic.get_song() ...
    playlist related                        (one get_* method per command)
    lyrics               _run_youtube_command()  YouTubeMusic.get_lyrics()
    suggest              _run_youtube_command()  YouTubeMusic.suggestions()
    charts               _run_youtube_command()  YouTubeMusic.get_charts()
    cookies [ACTION]     _cmd_cookies()     _cookies_status() / _cookies_import() /
                                            _cookies_use() / _cookies_choose() /
                                            _cookies_folder() / _cookies_remove()
    cookies login        _cmd_cookies()     _cookies_login() -> _signin_flow() ->
                                            _choose_signin_browser(),
                                            _run_signin_browser(), _save_keyring_login()
    cookies logout       _cmd_cookies()     _cookies_logout() -> _delete_keyring_login()
                                            or _clear_all_logins()
    cookies auth         _cmd_cookies()     _cookies_auth() -> _store_auth_file()
    (start of download)  _run_command()     _prepare_login() -> _resolve_login()
                                            (--cookies / "use once"; nothing is asked)
    (play, queue play|sync, the window)
                         play_target() /    _stream_login() (a new mpv that
                         start_queue_with_  streams only), then after a sign-in
                         login()            error _login_after_sign_in_error()
                                            -> _open_login() (a saved login), or
                                            _offer_signin_after_error() (none saved)
    (an album lookup)    _album_report()    resolve_album_report() signed out; missing
                                            tracks from your library (_fill_from_library,
                                            LibraryIndex.album_entries); after still
                                            hidden tracks, if you say yes: your saved
                                            login (_ytmusic_login_headers, in memory),
                                            else your auth file (_album_login)
    (a download's sign-in error)
                         _download_one()    _ask_cookie_fallback(), _fallback_login();
                         _ask_waiting_      background: the "login" answer carries
                         questions()        the opened saved login
    _prefetch (internal) _internal_mode()   _prefetch_loop(); started by
                                            _spawn_prefetcher(), never by you

WHERE EACH OPTION IS USED
    Options are DEFINED in section 13 and READ in sections 14 and 15.

    option                     defined by                read by
    -------------------------  ------------------------  ----------------------------
    --version                  _build_parser             argparse prints __version__
    --json                     _add_output_opts          main(): use_json, passed to
                                                         every handler
    --auth FILE                _add_output_opts          main() checks it with
                                                         sanitize_and_validate_auth_path();
                                                         YouTubeMusic.__init__ uses it
    --no-tracker               _build_parser             YouTubeMusic.__init__ ->
                                                         YouTubeMusic._call()
    --outdir DIR               _add_library_opts         library_root_from_arg()
    --kind KIND                _kind_arg (search, play)  YouTubeMusic.search();
                               _queue_kind_arg           _resolve_queue_target();
                               _download_kind_arg        _cmd_download()
    --index N                  _index_arg                picks results[N-1] in _cmd_play()
                                                         (play), _resolve_queue_target(),
                                                         _cmd_download()
    --limit N                  _limit_arg                search(), resolve_playlist()
    --use-last --refresh       _add_search_reuse_opts    YouTubeMusic.search_or_reuse()
    --from-cache
    --video                    play, queue play          _mpv_common_args() (leaves
                                                         out --no-video)
                               download                  _run_ytdlp() (keep_video)
    --skip-current             play                      play_target(); _report_kept_alive_play()
    --pause-at-start           play                      play_target(); _report_kept_alive_play()
    --keep-alive (default)     _add_keepalive_opts       _cmd_play(): play_target();
    --no-keep-alive                                      _cmd_play(): play_private();
                                                         _queue_cmd_play(): foreground mpv
                                                         + _block_until_idle()
    --cookies SOURCE           _add_mpv_cookie_opt       _prepare_login() keeps it; a new
    --cookies-from-browser     (play, queue play)        mpv that streams gets it as
                                                         MPV_YTDL_COOKIES (_mpv_login_env),
                                                         read by _mpv_cookie_entry()
    --cookies SOURCE           _build_parser             _build_tasks() ->
    --cookies-from-browser     (download)                _download_to_staging() -> _run_ytdlp()
                                                         via _cookie_copy()
    cookies status|import|...  _cmd_cookies()            _cookies_status() and the
                                                         other _cookies_* actions
    --name --force --for       cookies import            _cookies_import()
    --for                      cookies use | choose      _cookies_use(), _cookies_choose()
    --yes                      cookies remove            _cookies_remove()
    NAME --all --yes           cookies logout            _cookies_logout()
    --album-fill MODE          _add_album_fill_opt       _album_fill_mode() ->
                                                         _complete_album()
    --start N  --no-clear      _add_queue_play_opts      _queue_cmd_play() -> queue_start()
    --watch                    queue list                _watch_queue()
    --all                      queue clear               _queue_cmd_clear() -> queue_clear()
    --undo                     queue shuffle             queue_shuffle(undo=True)
    --format                   download                  _build_tasks() -> _download_track()
    --parallel                 download                  download_tracks() (--wait only)
    --skip-existing (default)  download                  _settle_existing_track()
    --no-skip-existing         download                  _download_track() (replaces the file)
    --yes                      download                  _queue_download() (mode "yes");
                                                         download_tracks() (--wait)
    -q / --quiet               download                  download_tracks() (--wait only)
    --wait                     download                  _cmd_download(): download_tracks()
                                                         instead of _queue_download()
    --status  --stop           download                  _cmd_download_status(),
                                                         _cmd_download_stop()
    --status --quit            skip                      _cmd_skip()
    --on --off --status        pause                     _cmd_pause()
    --country                  charts                    YouTubeMusic.get_charts()

WHERE EACH ENVIRONMENT VARIABLE IS READ
    MPV_YTDL_OPTIONS            _ytdl_options_arg(), _validate_mpv_ytdl_options(),
                                _probe_stream_error()
    MPV_YTDL_COOKIES            _mpv_cookie_entry() (via _ytdl_options_arg()),
                                _ytdlp_flat_playlist(), _probe_stream_error()
    MPV_AUDIO_DEVICE            _mpv_common_args()
    YTMUSIC_STREAM_WAIT         _stream_wait_seconds()
    YTMUSIC_NO_PREFETCH         _spawn_prefetcher()
    YTMUSIC_ALBUM_FILL          _album_fill_mode()
    YTMUSIC_NO_COOKIE_FALLBACK  _download_one()
    YTMUSIC_STRICT              _isolation_settings()
    YTMUSIC_YTDLP_USER_CONFIG   _isolation_settings()
    YTMUSIC_MPV_NO_CONFIG       _isolation_settings()
    YTMUSIC_DEBUG               main() and several diagnostics
    YTMUSIC_TRACE               _trace() (the step log; see FOLLOWING A RUN LIVE)
    DISPLAY, WAYLAND_DISPLAY,
    DBUS_SESSION_BUS_ADDRESS    _desktop_notice() (any one of them: a desktop is there)
    ACOUSTID_API_KEY            _resolve_acoustid_key()
    YT_ACOUSTID_KEY_FILE        _resolve_acoustid_key()
    YT_TRACKER_STATE            yt_tracker.py (not this file)
    XDG_RUNTIME_DIR             _private_state_dir(), _private_runtime_dir()
    TMPDIR (a Mac)              macos.user_temp_dir(): the private per-user
                                temp folder, used where Linux has XDG_RUNTIME_DIR
    XDG_CONFIG_HOME, MPV_HOME   _config_locations()
    XDG_CONFIG_HOME             _config_dir(): cookies.json and the cookie folder
    Set BY this program (not by you):
    YTDLP_NO_PLUGINS            _ytdlp_isolated() sets it to 1; yt-dlp reads it
    FPCALC                      _harden_acoustid() points it at a trusted
                                fpcalc; the acoustid library reads it
    YTMUSIC_CLI_KEEPALIVE       MpvSession._open_persistent_now() tags each mpv
                                with it; _reap_orphan_mpv() reads it

WHERE THE TOOL KEEPS FILES
    <library>  = --outdir, default ~/Music/YTMusic
    <runtime>  = your private runtime folder, $XDG_RUNTIME_DIR, usually
                 /run/user/<uid> (in memory, emptied at logout); on a Mac
                 the private per-user temp folder $TMPDIR (/var/folders/...,
                 only you, emptied at reboot, but on disk); when there is
                 none, ~/.cache is used for the "ytmusic-cli" folder
    <config>   = $XDG_CONFIG_HOME, usually ~/.config

    <library>/<Artist>/<Album>/...   downloaded tracks          download_tracks()
    <library>/.yt-index.json         video ID -> file           LibraryIndex
    <library>/.yt-queue.json         the stored queue           PersistentQueue
    <library>/.yt-last-search.json   last `search` results      LastSearchCache
    <library>/*.lock                 locks for the three above  _file_lock()
    <library>/.yt-staging-*/         unfinished downloads       _new_staging_dir()
    <config>/ytmusic-cli/cookies.json   cookie folder + defaults  _load_cookie_config()
    <config>/ytmusic-cli/cookies/    saved cookie profiles      _cookie_folder()
    <runtime>/ytmusic-cli/last-socket   which mpv is "ours"     _write_last_socket()
    <runtime>/ytmusic-cli/mpv-start.lock
                                     one copy starts mpv at a
                                     time                       _mpv_start_lock()
    <runtime>/ytmusic-cli/downloader.sock
                                     the background downloader's
                                     private socket (0600)      _dl_connect()
    <runtime>/ytmusic-cli/downloader.lock
                                     one copy starts the
                                     downloader at a time       _dl_start_session()
    <runtime>/ytmusic-cli/download-attention
                                     the fixed banner sentence,
                                     read-only (0400), present
                                     while a question waits     _notice_set()
    <runtime>/ytmusic-cli/download-albumfill
                                     the album-fill banner, shown
                                     once and then removed      _notice_set()
    <runtime>/ytmusic-cli/download-reports.json
                                     what the last 20 downloads
                                     did                        _save_report()
    <runtime>/ytmusic-cli/downloader.trace
                                     the downloader's trace
                                     (YTMUSIC_TRACE=1 only)     _downloader_main()
    <runtime>/ytmusic-cli/unlocked/use-*.txt
                                     an opened login (in memory),
                                     deleted after its command  _write_unlocked()
    <runtime>/ytmusic-cli/unlocked/once.txt
                                     a "use once" sign-in for
                                     the next command (30 min)  _signin_flow()
    ~/.local/share/ytmusic-cli/signin/profile-*/  (snap browsers:
    ~/snap/<browser>/common/ytmusic-cli-signin/profile-*/)
                                     the sign-in window's empty
                                     profile, deleted when it
                                     closes                     _run_signin_browser()
    your desktop keyring             saved logins, ENCRYPTED
                                     with your password         _save_keyring_login()
    <runtime>/ytmusic-cli/cookies/run-*.txt
                                     one download's cookie copy,
                                     deleted when it finishes   _cookie_copy()
    $XDG_RUNTIME_DIR/ytmusic-cli/mpv/ytm-XXXX/  one mpv's private folder (0700), deleted
                                     when that mpv closes:      open_persistent()
        mpv.sock                       the control socket
        mpv.log                        mpv's log (read for error hints)
        yt-dlp                         the launcher mpv runs    _ytdlp_for_mpv()
        resolved-*.json, ytdl-args.json  look-ahead answers     _prefetch_loop()
        mpv-cookies.txt                this mpv's cookie copy   _mpv_cookie_entry()
    ~/.local/state/yt_tracker/quota.json   call budget          yt_tracker.py

WHERE A SECRET FILE MAY LIVE (--auth, AcoustID key, cookie files)
    Inside your home folder, or inside your private runtime folder
    (`echo $XDG_RUNTIME_DIR` shows it). Never in the shared /tmp folder.
    The file must be yours and not a symlink; it is made 0600.
    Code: _validate_private_file() and _secret_roots(), section 5b.

FOLLOWING A RUN LIVE (YTMUSIC_TRACE=1)
    Run any command with YTMUSIC_TRACE=1 to see each decision it takes:
        YTMUSIC_TRACE=1 python 14.4.2.py queue play
        [trace] main: command: queue play
        [trace] _cookie_default: saved mpv default: saved profile
        [trace] MpvSession.refresh: the kept-alive mpv answered: reusing it
        [trace] queue_start: replacing mpv's playlist with the queue
    The word after [trace] is the function to read in this file. Trace
    lines go to stderr and change nothing else. They never contain a path,
    a link, an ID, a title, a profile name or a cookie value; _trace()
    replaces any message with "/", "\\" or "http" in it by "(detail
    withheld)". Code: _trace() and _login_kind(). The background downloader
    has no terminal: with YTMUSIC_TRACE=1 its trace goes to
    <runtime>/ytmusic-cli/downloader.trace (private, emptied at each start),
    e.g. `tail -f` it while a download runs. For more detail on one
    problem, YTMUSIC_DEBUG=1 adds [debug] lines and full tracebacks (those
    CAN show paths and titles).

MESSAGE INDEX (what printed a line you saw)
    A line starting with ...        comes from
    Error: <message>                main(): a YTMusicWrapperError raised
                                    somewhere; search for the message text
    Unexpected error (<Type>)       main(): a Python error nobody expected;
                                    rerun with YTMUSIC_DEBUG=1 for details
    Warning: not loading .../yt_tracker.py, could not load ...
                                    _load_tracker()
    Warning: AcoustID key file ignored
                                    _resolve_acoustid_key()
    Warning: MPV_YTDL_OPTIONS names unknown ...
                                    _validate_mpv_ytdl_options()
    Warning: MPV_YTDL_OPTIONS ignored
                                    _ytdl_options_arg()
    Warning: MPV_YTDL_COOKIES ignored
                                    _mpv_cookie_entry()
    Warning: MPV_AUDIO_DEVICE=...   _mpv_common_args()
    Warning: ... can be changed by another account
                                    _ytdlp_isolated(), _mpv_no_config()
    Warning: mpv X is vulnerable to CVE-2026-123095
                                    _check_mpv_version()
    Warning: mpv will use ... older than ...
                                    _warn_if_ytdlp_old()
    Warning: yt-dlp ... is older than the known-safe minimum
                                    _check_ytdlp_version()
    Warning: library folder ... is  library_root_from_arg()
    Warning: failed to persist ...  LibraryIndex / LastSearchCache /
                                    PersistentQueue ._save_locked() / save()
    Warning: waited 30 s for another copy of the tool
                                    _mpv_start_lock()
    Warning: saved cookie settings ignored
                                    _cookie_default()
    Warning: ... cookies.json is unreadable
                                    _load_cookie_config()
    Warning: YTMUSIC_ALBUM_FILL=... _album_fill_mode()
    Warning: mpv did not answer     _print_clear_result() (queue clear)
    Note: --cookies applies when mpv starts
                                    play_kept_alive()
    Note: the previous mpv session was gone
                                    play_kept_alive() (play), queue_start() (queue play)
    Note: no fresh cached search    YouTubeMusic.search_or_reuse()
    Note: --no-clear ..., Note: that track is still entry 1
                                    queue_start(), _print_clear_result()
    [playback] attempt N/3 ...      MpvSession.append_and_verify(),
                                    MpvSession.verify_or_retry_playing()
    mpv state: / yt-dlp says: / mpv accepted the queue but is not playing
                                    _playback_failed_hint()
    [login] ..., or a heading like  _ask_cookie_fallback(), _download_one()
      YOUTUBE WANTS TO CONFIRM      (which errors: _LOGIN_ERRORS)
      YOUR AGE
    !! UNRECOGNISED ERROR ...       _warn_unrecognised() (sorting: _classify_error)
    [i/N] <title>                   download_tracks() (--wait only)
    TRACK ALREADY DOWNLOADED        _prompt_redownload_action_locked() (--wait only)
    METADATA CONFLICT DETECTED      _prompt_conflict_resolution_locked() (--wait only)
    [sidecar] ...                   _sidecar_fingerprint_lookup(), _check_tags_with_acoustid()
    Queued job N: ...               _queue_download()
    album length check: ...         _album_check_note(), shown by _queue_download()
                                    and by _cmd_download_status()
    You have a download issue ...   _show_notice_banners(): a question waits on
                                    thread 3; answer with `download --status`
    An album you queued or downloaded is missing tracks ...
                                    _show_notice_banners(): set by _complete_album()
                                    when no menu could ask; shown once
    A DOWNLOAD NEEDS YOUR ANSWER    _ask_waiting_questions()
    No more questions waiting.      _ask_waiting_questions()
    N failed: <reason> (...)        _print_recent_jobs(), reason from _short_error()
    Use this answer for every question with the same problem ...
                                    _ask_waiting_questions() (saved answers)
    Saved answer: ...               _cmd_download_status()
    Background downloader: running  _cmd_download_status()
    Stopping. Dropped ...           _cmd_download_stop()
    The background downloader could not be started / refused the download
                                    _queue_download()
    album '...' resolved N of M tracks
                                    AlbumResolution.shortfall_message()
    album playlist: ... / How should the missing album tracks be filled?
                                    _complete_album(), _prompt_album_fill()
    [network] SSL EOF detected, [tracker] ...
                                    YouTubeMusic._call()
    Budget ... call not made        YouTubeMusic._call() (yt_tracker refused)
    [debug] ...                     only with YTMUSIC_DEBUG=1; search the text
    [trace] <function>: ...         only with YTMUSIC_TRACE=1; that function


REQUIREMENTS
    Python 3.9+, on Linux (primary target) or macOS (14.1.3_Mac: full support,
    tested by simulation; see help mac).
    Python packages : ytmusicapi (required); yt-dlp (download);
                      pyacoustid (optional, tag verification);
                      on a Mac also psutil and keyring.
    System programs : mpv (playback), ffmpeg (tagging), gpg (saved logins),
                      libchromaprint-tools / fpcalc (optional). On a Mac
                      from Homebrew: brew install mpv ffmpeg gnupg chromaprint
    Optional sibling: yt_tracker.py, a local call-budget limiter. It is
                      looked up in ./Subprocesses/ and then next to this
                      script. Without it the CLI simply runs untracked.
    Windows is not supported (fcntl, Unix sockets and Unix permissions are
    used throughout); on Windows, run the Linux version in WSL2.

BEHAVIOR NOTES
    download           Queues the tracks with the background downloader
                       (section 8b) and returns at once. Every track is its
                       own queue entry. Thread 1 takes a track if it is idle,
                       else thread 2, else the shorter queue (equal queues:
                       the track is held until one is shorter). A track that
                       needs your answer (already in the library, a sign-in
                       error, AcoustID tags that differ) is parked on thread 3
                       and the other threads carry on. The next command you
                       run prints a banner; `download --status` asks the
                       questions. --wait downloads in this terminal instead
                       (asks right there); --yes never asks and never parks.
    play               Reuses the kept-alive mpv if it is HEALTHY
                       (answers a ping), otherwise replaces it with a
                       fresh mpv, then APPENDS the track and plays.
                       Does NOT touch the stored queue. If another
                       track is already playing, the new one waits
                       behind it and the tool says so.
    queue play         Refreshes the connection to mpv first: the saved
                       socket is tested with a real request, and a
                       session that is gone or not answering is
                       replaced by a fresh mpv. Then it syncs mpv's
                       playlist to the persistent queue, and verifies
                       that mpv is actually playing audio (via
                       audio-params) before reporting success. With
                       --no-keep-alive it then blocks until the queue
                       finishes. It ALWAYS starts at entry 1 unless you
                       pass --start N.
    queue sync         Alias for `queue play` (same options).
    queue list         Add --watch to stay subscribed: prints the queue
                       whenever mpv's playlist changes, using mpv's
                       property-observer (no polling, no extra pings).
    queue clear        No prompt. Deletes every queue entry EXCEPT the
                       track mpv is currently playing (works for both
                       remote URLs and local files in the library), and
                       clears mpv's own playlist the same way. The kept
                       track stays in the queue as entry 1.
                       If NOTHING is playing (mpv idle, or no session),
                       the whole queue is deleted and mpv's leftover
                       playlist is reset, so nothing stale survives.
    queue clear --all  Deletes EVERY entry, including the playing one,
                       and stops mpv (it stays open, idle and empty).
                       Use this when you want a truly empty queue.
    queue add          Appends to the queue; if mpv is running, the
                       new entries are also appended to its playlist.
    queue remove       Removes entry N; also from a running mpv when its
                       playlist mirrors the queue.
    queue shuffle      Puts the queue in a random order. The track
                       playing becomes entry 1 and keeps playing; mpv's
                       playlist gets the same order (playlist-move) when
                       it mirrors the queue, else only the queue changes.
                       --undo puts back the order from before the FIRST
                       shuffle (kept in the queue file as before_shuffle);
                       tracks added since stay at the end.

    The queue survives `skip --quit`, mpv crashes, and reboots.

CONFIGURATION
    MPV_YTDL_OPTIONS   Optional yt-dlp client override for mpv, e.g.
                       "extractor-args=youtube:player_client=ios,web".
                       Default: the android client. Set it to "none" for
                       yt-dlp's own client choice. Only extractor-args for
                       the YouTube extractor are accepted; anything else
                       (exec, plugin-dirs, proxy...) is ignored with a warning.
    YTMUSIC_STREAM_WAIT
                       Seconds to pause after yt-dlp resolves a stream and
                       before mpv opens it (0 = off, max 30). Unset = auto:
                       exactly as long as yt-dlp says, else 5.
                       YouTube refuses links that are used too soon.
    YTMUSIC_NO_PREFETCH
                       Set to 1 to stop resolving upcoming tracks in the
                       background.
    MPV_YTDL_COOKIES   Login yt-dlp may use inside mpv (age-restricted
                       tracks): a browser, saved profile or cookie file.
    MPV_AUDIO_DEVICE   Force a specific mpv audio device (validated
                       against a conservative character set).
    ACOUSTID_API_KEY   AcoustID key. If unset, the tool reads
                       $YT_ACOUSTID_KEY_FILE (default: the file
                       under Documents/Programming/Text Files).
    YTMUSIC_DEBUG      Show tracebacks and extra diagnostics.
    YTMUSIC_TRACE      Print "[trace] function: decision" for each step,
                       so a run can be followed in the code. No paths,
                       links, titles or login data are printed.
    YTMUSIC_NO_COOKIE_FALLBACK
                       Set to 1 so `download` never offers to retry a
                       403 or sign-in error (age or bot check, members-
                       or Premium-only, private video) with your Firefox
                       cookies. (By default it asks first; it never uses
                       them unasked.)
    YT_TRACKER_STATE   Where yt_tracker.py keeps its budget file.
    YTMUSIC_ALBUM_FILL Default for --album-fill (ask, playlist, loose,
                       search, versions, none).
    YTMUSIC_YTDLP_USER_CONFIG
                       Set to 1 to let yt-dlp read YOUR yt-dlp config
                       file and plugins. Default: both are ignored, for
                       playback and for downloads.
    YTMUSIC_MPV_NO_CONFIG
                       Set to 1 to start mpv with --no-config, so your
                       mpv.conf and mpv scripts are not loaded.
    YTMUSIC_STRICT     1 = both of the above protections on.
                       0 = both off. Unset = the defaults above.

SECURITY NOTES
    - yt-dlp is invoked with "ignoreconfig": True, so a user config
      file cannot smuggle --exec or other dangerous flags in.
    - _MIN_YTDLP_VERSION is pinned at 2026.06.09, the first release
      that covers --exec injection (GHSA-69qj-pvh9-c5wg),
      --netrc-cmd injection (CVE-2026-26331), file-write bypass
      (CVE-2026-50023), and the aria2c file-write bug.
    - _mpv_safe_url rejects any URL containing newline characters,
      closing the CVE-2026-123095 ytdl_hook injection vector even on
      an unpatched mpv.
    - Downloads reject any final extension that isn't a known audio
      container, as defense-in-depth against future yt-dlp file-write
      regressions.
    - On startup we warn if mpv is older than 0.42.0, which is the
      first release that fixes CVE-2026-123095.
    - Queue targets and library-index paths loaded from disk are
      re-validated, so a hand-edited state file cannot make the tool
      play arbitrary mpv schemes or delete files outside the library.
      The same now holds for the last-search cache.
    - Everything handed to mpv passes one gate (_mpv_safe_url): a
      YouTube https link, or an existing audio file. Nothing else.
    - yt-dlp is started for mpv without the current directory on
      Python's import path, and mpv itself runs from its private
      0700 directory.
    - The "which mpv is ours" record lives in a private per-user
      directory, not at a guessable name in /tmp.
    - yt-dlp never reads your yt-dlp config file or plugins, in mpv
      or in `download`, unless you set YTMUSIC_YTDLP_USER_CONFIG=1.
      A config or plugin file is code that runs as you.
    - mpv reads your own mpv.conf and scripts by default. If another
      account could change that folder, or you set
      YTMUSIC_MPV_NO_CONFIG=1, mpv is started with --no-config.
    - Your browser login is never used unless you allow it (see
      `help security`).
    - Secret files (--auth, the AcoustID key, cookie files) are accepted
      only inside your home folder or your private runtime folder, never
      in the shared /tmp folder (_validate_private_file).
    - NOT covered: a program already running as YOU can read the auth
      file and change this tool. No check inside the tool can stop that.

CHANGES IN 13.0.0 (over 12.2.1) — split into modules; gpg-agent holds the
password; root-owned browsers only; faster start
    - CHG  The program is split into the ytmusic_cli package (13 modules,
           see MODULE MAP above). 13.0.0.py only checks the package and
           calls cli.main(). Every command, option and help topic of 12.2.1
           is unchanged; 430 of 431 top-level functions/classes are
           identical in code (checked by syntax tree).
    - SEC  13.0.0.py refuses to start if ytmusic_cli/, its .py files or
           its __pycache__ could be changed by another account, or are
           symlinks.
    - SEC  `cookies keep on` no longer keeps the opened login (the cookies)
           in a file for 15 minutes. A correct password is handed to this
           tool's OWN gpg-agent (~/.local/share/ytmusic-cli/gnupg,
           default-/max-cache-ttl 900), which holds it at most 15 minutes;
           opened logins are deleted when each command ends. Your ~/.gnupg
           is never used. The password goes to gpg-agent through a pipe,
           never a command line. `cookies keep off`, `cookies logout` and
           deleting a login stop that gpg-agent (it forgets everything).
           Left-over 12.2.1 keep-*.txt files are deleted.
    - NEW  `cookies keep test`: checks step by step that gpg-agent holding
           the password works on this computer (throw-away folder, 3 s).
    - SEC  Sign-in browsers: the program and EVERY folder on the way to it
           (all symlinks followed, and the program a launcher script runs)
           must be owned by root and not writable by others. Then nothing
           running as you can swap it between the check and the start; it
           is checked again right before starting. The browser starts
           without LD_*, BASH_ENV, GTK_MODULES and similar variables, with
           a PATH of root-owned folders only.
    - NEW  A refused browser is listed as UNTRUSTED-BROWSER with the reason
           (error class UntrustedProgramError). `cookies user-browsers on`
           (off by default) allows browsers owned by you, with a warning
           every time; `cookies status` shows the setting.
    - SEC  mpv's private ytm-* folders are made in
           $XDG_RUNTIME_DIR/ytmusic-cli/mpv (only you can list it), not
           /tmp. A socket of an mpv started by 12.2.1 in /tmp still works.
    - FIX  A failure to switch the acoustid library to HTTPS was hidden;
           now no fingerprint is sent and a warning says why.
    - FIX  Silent fallbacks now leave a trace line (YTMUSIC_TRACE=1): the
           yt-dlp check of mpv's launcher, the version check of yt-dlp's
           options, yt_tracker's start-up check, mpv not taking "quit".
    - FIX  Error messages no longer print control or text-direction
           characters raw (an --auth file named with U+202E could reorder
           what the terminal shows): they appear as \\uNNNN / \\xNN codes
           (_safe_terminal_text). Found by stress_14_1_1.py check B6.
    - FIX  A blank --outdir ("" or only spaces) is an error now; it used to
           mean the current folder. Found by stress check B10.
    - PERF ytmusicapi, yt-dlp and acoustid are imported only by the
           commands that use them (yt-dlp alone takes a large part of a
           second). The code is no longer recompiled on every run (Python
           caches modules, not the file you start). Measured here: 85-95 ms
           per start instead of 140-160 ms, before counting those imports.

CHANGES IN 14.4.2 (over 14.4.1) — lower sample rates and mono, for small files on purpose
    - NEW  --sample-rate / --default-sample-rate also take 32k, 22.05k and
           16k (m4a, mp3, flac, wav; opus stays at 48 kHz). The window's
           sample-rate box offers them too.
    - NEW  --channels / --default-channels: auto (as sent), stereo or mono
           (every format but best), saved per format like the quality; a
           Channels box on the Downloads page. m4a and opus with a channel
           choice are re-encoded by the tool itself, as with a bitrate.
    - SEC  Settings that cannot make the file asked for are refused, never
           lowered quietly by ffmpeg: below 32 kHz mp3 goes up to 160k; m4a
           (AAC) up to 6 x the rate per channel (16k mono: 96k). The check
           (constants.encoding_problem) runs on the command line, in the
           window, in the background downloader and again just before
           yt-dlp runs, and the message names the limit.
    - CHG  Saving a quality, rate or channels that no longer fits the other
           saved settings of that format says so at once (Note: ...), instead
           of every later download being refused without warning.
    - CHG  Downloads go to the background downloader as "add4" (a 14.4.1
           downloader still running is named, with what to do).
    - TST  test_14_core section 24 (tables, limits, plans, the background
           downloader's checks, saved defaults, the clash note); the window's
           Channels box; real conversions checked with ffprobe (rate and
           channel count of each format, the refused pairing).
    - FIX  Mac: `help` described 14.3.2's quality choices and lacked the
           sample-rate and notes-bundle lines (missed in 14.4.1); its Mac
           page wrongly said tests/test_14_macos.py is not in the package
           (the launcher selfcheck runs it and checks macOS itself).
    - CHG  14.4.1.py is now 14.4.2.py; tests/stress_14_4_1.py and
           tests/test_14_4_1.py are now tests/stress_14_4_2.py and
           tests/test_14_4_2.py.

CHANGES IN 14.4.1 (over 14.4.0) — quality and sample rate; notes: pop-out, outside editor, archival copies, bundles; review of 14.4.0
    - NEW  More quality choices, always applied: m4a 64k-256k, mp3 64k-320k,
           opus 32k-160k, flac/wav 16bit or 24bit. The built-in default is a
           balance of sound and size (m4a 128k, mp3 192k, opus 96k, flac and
           wav 16bit); "auto" keeps YouTube's stream. When YouTube's stream
           is already AAC or Opus, the tool re-encodes it itself
           (download._reencode), since yt-dlp would copy it and ignore the
           bitrate. --sample-rate / --default-sample-rate: auto (as sent,
           48 kHz), 44.1k or 48k; opus is always 48 kHz. Downloads go to the
           background downloader as "add3" (a 14.3.x downloader is named).
    - NEW  Notes box: opening an album, playlist or artist shows that list's
           note; "Each track" notes the tracks one by one. A note growing past
           600 characters opens a pop-out editor (also on request). "Open in
           text editor" hands a private copy to a plain editor you choose the
           first time (fixed list of installed system programs; change it in
           Settings); its saves come back into the note, never over a version
           changed somewhere else, also after you clicked another item or
           closed the window.
    - NEW  Archival copies of song notes (off until chosen; note --copies or
           Settings): a .note.txt beside the downloaded song and/or the note
           in its comment tag, kept in step on save and on download.
    - NEW  Export/import bundles: note --export FILE.zip [TARGET ...],
           note --import FILE.zip [--replace] [--no-audio], and File > Export
           notes / Import notes: every note plus its songs' tracks. A bundle
           is read as untrusted: only named audio members, checked names,
           folders made one at a time and never through a link, sizes counted
           as read, damaged or password-protected zips refused with a message,
           a bad note or track skipped and named.
    - FIX  14.4.0 refused a tool in a group-writable folder anywhere on its
           path, which is Ubuntu's normal setup (private group, umask 002): the
           tool's own ffmpeg/mpv/gpg could be refused; a Mac's
           admin-group Homebrew folders count as safe too. One rule now
           (_others_can_write: a group private to you is fine; root is not
           "another account"), also in the entry file.
    - FIX  Album-lookup sign-in read an encrypted .enc profile's raw bytes and said
           the login had expired; every use now decrypts (_cookie_file_bytes).
    - SEC  pycryptodomex (the AES-GCM of saved profiles) is loaded through the
           same library check as every other library (constants._aes), with a
           clear message if it is missing instead of a crash.
    - NEW  cookies encrypt-old (and Logins > Encrypt older profiles): plain
           NAME.txt profiles from before 14.4.0 are encrypted, proved to open
           to the same cookies, then overwritten and deleted (a failed one
           discards its new Keychain key).
    - CHG  The launcher no longer refuses to start without GPG or secret-tool:
           it notes what is missing once per start, and saved logins / saved
           profiles give the install command when used. PATH is not changed.
           The launcher also removes __pycache__ folders that running Python
           directly left in app/.
    - FIX  Without a terminal, the password message names what it is for (14.4.0
           said "a saved login" also when importing a cookie profile).
    - TST  12.1.10's test_cookies_1210.py and test_trace_1210.py (broken by
           14.4.0's encrypted profiles) are retired; their checks run, brought
           up to date, as tests/test_14_profiles.py and tests/test_14_trace.py.
    - CHG  14.4.0.py is now 14.4.1.py; tests/stress_14_4_0.py and
           tests/test_14_4_0.py are now tests/stress_14_4_1.py and
           tests/test_14_4_1.py.

CHANGES IN 14.4.0 (over 14.3.2) — encrypted cookie profiles and shared session password
    - SEC  Imported cookie profiles use AES-GCM. Each random profile key is
           wrapped by the shared AES-256 GPG password and stored in macOS
           Keychain; encrypted NAME.enc data stays in the private folder.
           New saved browser logins use the same password; encrypted login
           data stays in Keychain. The GUI holds the
           password in memory only until the window closes. Terminal commands
           ask when needed. No password is written to config files or logs.
    - SEC  Existing plaintext NAME.txt profiles remain untouched and are
           called out by `cookies status`. Re-import them under the same name,
           then remove the old plaintext file. Temporary copies are private
           and removed when their job ends.
    - REQ  GNU Privacy Guard (GPG) is required and checked by the launcher;
           install it with Homebrew. Keep it current with `brew upgrade gnupg`.

CHANGES IN 14.3.2 (over 14.3.1) — download quality; notes on songs, albums, playlists and artists
    - MAC  The package has not been run on a real Mac. Mac socket peer
           verification remains warning-only; tests/test_14_macos.py is
           not included, so this protection is unfinished and needs a
           real-Mac test before it can refuse an unverified peer.
    - NEW  Download quality (--quality Q, for one download; --default-quality Q
           saves it for the format in use). mp3: 128k, 192k, 256k, 320k; flac
           and wav: 16bit or 24bit; every format: auto (what downloads did
           before). Each format keeps its own saved quality (cookies.json,
           "download_quality"). Checked everywhere: the parser, the command,
           services, the background downloader (_task_from_dict) and just
           before yt-dlp runs; checked in real files by tests/test_14_youtube.py.
           m4a and opus have only auto: yt-dlp copies a stream that is already
           AAC or Opus and would ignore a bitrate, silently.
    - NEW  The window's Downloads page has a Quality box beside Format; Make
           default saves the format and/or the quality picked.
    - CHG  Downloads are sent to the background downloader as "add2" (with the
           quality). A downloader started by 14.3.1 or older answers "unknown
           request", and the tool says to stop it (download --stop) and try
           again, instead of downloading at the wrong quality.
    - NEW  Notes: your own plain-text note on a song, album, playlist or
           artist, named by its link or ID (notes.py; notes.json in the
           settings folder, 0600, written atomically under a lock, size
           limits; a damaged or linked file is never overwritten). The
           window's sidebar has a Notes box: one click on a row (a result, a
           list's track, a queue entry) shows its note, typing saves it; it
           can also be on the whole list shown. A note saved elsewhere since it
           was shown is never replaced (NoteChanged). In a terminal: `note
           TARGET [TEXT ...]`, `note TARGET --clear`, `note --list`. Reading
           and saving need no connection; only an album link in its playlist
           form (OLAK5uy_...) asks YouTube Music for the album's own ID.
    - CHG  services._link_kind is now notes.link_kind (one classifier for Open
           and notes).
    - FIX  At exit, a command that had opened a login no longer makes its
           logins folder again just to remove its list from it (an empty
           folder was left behind, e.g. by every `launcher selfcheck` in /tmp).
    - CHG  14.3.1.py is now 14.3.2.py; tests/stress_14_3_1.py and
           tests/test_14_3_1.py are now tests/stress_14_3_2.py and
           tests/test_14_3_2.py.

CHANGES IN 14.3.1 (over 14.3.0) — links in the search box; Browse as lists; the download format
    - NEW  The window's search box takes a YouTube or YouTube Music link (or
           ID) as well as words: a playlist's or album's tracks, a song, or
           an artist's page are listed as rows (services.open_link). The
           link check is the terminal's own (youtube.com, music.youtube.com,
           youtu.be only).
    - NEW  Open (and double-click) on an album, playlist or artist lists what
           it holds; Back returns to the list before. Add all and Download all
           act on the whole album or playlist on show (one queue add or one
           download of its link). CHG: double-clicking an album or playlist
           used to add it to the queue.
    - CHG  The Browse page shows song, album, artist, playlist, related and
           charts answers as rows with the same buttons (a shared
           ResultsView, results_view.py); lyrics stay text; suggestions are a
           list (double-click one to search for it). "Show the raw answer"
           gives the terminal's JSON text as before.
    - NEW  flac and wav can be downloaded (--format flac|wav). They are
           bigger, not better: YouTube's audio is already compressed.
    - NEW  A saved default format: `download --default-format FORMAT` (kept in
           the settings file, cookies.json). --format is for one download.
           `download --status` names the default. The window's Downloads page
           shows "Default (...)"; a picked format is used for the next
           download only; "Make default" saves it.
    - FIX  A damaged answer whose "artists" field is not a list no longer
           crashes reading a result (found by the damaged-answer test).
    - CHG  14.3.0.py is now 14.3.1.py; tests/stress_14_3_0.py and
           tests/test_14_3_0.py are now tests/stress_14_3_1.py and
           tests/test_14_3_1.py.

CHANGES IN 14.3.0 (over 14.2.2) — queue shuffle; a quiet window; the packaged tool
    - NEW  `queue shuffle` puts the queue in a random order: the track
           playing becomes entry 1 and keeps playing, and mpv's playlist
           gets the same order. `queue shuffle --undo` puts back your order
           from before the first shuffle (tracks added since stay at the
           end). The window's Queue page has Shuffle and Undo shuffle.
    - CHG  The window keeps the terminal quiet: Qt's own notes and warnings
           go to the trace (YTMUSIC_TRACE=1); real errors still print.
           `gui` no longer prints the download-question and album banners
           (the window shows its questions; the album notice now waits for
           the next terminal command instead of being used up unseen).
    - NEW  The packaged tool (ytmusictool_linux / ytmusictool_mac): a
           launcher builds a private runtime (Python, mpv, ffmpeg and the
           libraries, every file checked by SHA-256), keeps yt-dlp up to
           date and offers other updates. `tools/lock_dependencies.py
           --check` (self-check H13) compares with the launcher's record of
           what it installed when YTMUSIC_LOCK_FILE names one.
    - CHG  14.2.2.py is now 14.3.0.py; tests/stress_14_2_2.py and
           tests/test_14_2_2.py are now tests/stress_14_3_0.py and
           tests/test_14_3_0.py.

CHANGES IN 14.2.2 (over 14.2.1) — clearer code; everything works as before
    - CHG  The four largest functions are split into named steps, so each
           can be read on its own: cli.main (its 5 steps: _internal_mode,
           _announce_command, _prepare_run, _run_command, error handling),
           _cmd_queue (one function per subcommand), _download_track (4
           steps: _settle_existing_track, _download_to_staging,
           _move_into_library, _check_tags_with_acoustid) and
           YouTubeMusic.resolve_album_report (3 steps:
           _album_report_from_page, _read_album_playlist, _fill_strictly).
           Cyclomatic complexity 88 / 44 / 52 / 56 -> at most 17 per function.
    - TEST Every command prints and does exactly what it did: old and new
           code were run side by side over 3,150 command lines and
           situations, 15,360 download cases and 30,000 album pages, with
           identical results, calls and printed text.
    - DOC  About 90 "Called by" notes that named the wrong caller are
           corrected (checked by syntax tree), and the module guide names
           the new functions. With YTMUSIC_TRACE=1, a download's trace
           lines name the step they come from.
    - SEC  On a Mac, the check of who is on the other end of mpv's and the
           downloader's socket now asks macOS (LOCAL_PEERCRED,
           macos.peer_uid) in "shadow" mode: another account gives a
           warning, not yet a refusal. tests/test_14_macos.py section 9
           confirms on a real Mac that macOS's answer is read correctly;
           after that, the check will refuse, as on Linux (stage 3).
    - FIX  `help mac` named an old stress test (stress_14_1_3.py).
    - CHG  14.2.1.py is now 14.2.2.py; tests/stress_14_2_1.py and
           tests/test_14_2_1.py are now tests/stress_14_2_2.py and
           tests/test_14_2_2.py.

CHANGES IN 14.2.1 (over 14.2.0) — audit fixes; offline YouTube tests
    - FIX  A damaged or unexpected answer from YouTube Music (a list where a
           page was expected, a missing field) crashed with a Python error.
           Every answer's shape is now checked, and a clean error says what
           was expected (ytmusic_api._expect, _rows). Links are shown only
           for valid IDs.
    - FIX  An unreadable AcoustID answer marked a good download as failed.
           Now it is skipped with a note and the tags stay as they are
           (tagging._sidecar_fingerprint_lookup).
    - FIX  A bug in one of the window's result handlers was printed only to
           a terminal the window may not have. Now it is also reported in
           the window's log (workers.JobRunner).
    - FIX  A proxy or firewall refusing the connection ("Tunnel connection
           failed: 403 Forbidden") was sorted as YouTube asking for a
           sign-in, so a login was offered for a network problem, and the
           stress check H15 passed without reaching YouTube. Such refusals
           are now a network problem (login_errors._NETWORK_FIRST), and H15
           warns "could not reach YouTube".
    - SEC  No assert in the program's code (python -O removes them):
           explicit checks in ytmusic_api._call and the queue panel.
    - SEC  SHA-1 for Google's sign-in header says usedforsecurity=False (it
           signs nothing of ours; FIPS-mode Pythons allow it).
    - PERF Finding the playing track's file: 112 ms -> under 1 ms at 5,000
           downloads (LibraryIndex.lookup_by_path compares the stored path
           first; LibraryIndex.shared keeps one index per library). The
           change stamp includes the file's inode, so a save on a
           coarse-clock drive (FAT/exFAT) is still noticed.
    - PERF The queue list and the download questions are redrawn only when
           they change (35 ms at 1,000 tracks, every 3 s), and keep their
           scroll position (it jumped to the top).
    - TEST tests/test_14_youtube.py (106 checks): recorded answers replayed
           offline through search, albums, playlists, lyrics, charts,
           retries, AcoustID tagging and downloading; 2,400 damaged answers
           must give a result or a clean error.
    - NEW  tools/record_fixtures.py records fresh, anonymous answers
           (tests/fixtures/youtube_live.json). After 60 days the tests ask
           for a refresh (stress check U5 shows WARN).
    - TEST test_14_core sections 14-15, test_14_gui section 14; the Stop
           downloader check (U3) no longer races; test_14_logins stays
           offline.
    - DOC  macos.py: notes for checking who is on the other end of a
           socket on macOS (LOCAL_PEERCRED). Planned, not implemented.
    - CHG  14.2.0.py is now 14.2.1.py; tests/stress_14_2_0.py and
           tests/test_14_2_0.py are now tests/stress_14_2_1.py and
           tests/test_14_2_1.py.

CHANGES IN 14.2.0 (over 14.1.3 and 14.1.3_Mac) — a redesigned window
    - NEW  A sidebar with five pages (Listen, Downloads, Logins, Browse,
           Help) replaces the tabs; menus File, View, Playback, Logins and
           Help; keyboard shortcuts (Help > Keyboard shortcuts).
    - NEW  Themes (ytmusic_gui/theme.py): light, dark or like your system,
           and an accent colour: lavender (default), blue, teal, rose or
           amber, chosen in View > Theme and kept in window.json. Every
           pair meets WCAG AA contrast (4.5:1).
    - CHG  One login for the window, in the sidebar, used by Play, Play
           queue and Download (it replaces the three per-action login lists
           under "More options"). Anonymous first stays the default.
    - NEW  The message log can be hidden (View > Show message log, kept in
           window.json); problems that arrive meanwhile are counted on the
           status bar's Log button, so none is missed.
    - NEW  Search results on two lines: kind, title in bold, then artists,
           album, length and year in the full text colour; marks for
           "In library" (services.in_library) and "Unavailable".
    - NEW  The player bar: drawn icons that follow the theme, a larger
           Play/Pause, and a bar you can click or drag to jump in the track
           (services.player_seek, MpvSession.seek_to: checked input, kept
           inside the track, mpv's answer checked).
    - NEW  Esc drops the jobs still waiting their turn; a running search or
           lookup has its result ignored; a running play, add or download
           always finishes; each dropped job says so (workers.JobRunner).
    - NEW  Hints in empty lists, tooltips on every icon button, the track
           playing now in bold in the queue.
    - CHG  14.1.3.py is now 14.2.0.py; tests/stress_14_1_3.py and
           tests/test_14_1_3.py are now tests/stress_14_2_0.py and
           tests/test_14_2_0.py.
    - TEST test_14_gui.py section 13 (43 new checks: 89 -> 132).
    - MAC  The Mac folder gets the same changes (14.2.0_Mac; program
           version 14.2.0). Fusion looks the same on macOS; Ctrl in the
           shortcuts is the Command key there.

CHANGES IN 14.1.3_Mac (over 14.1.3; the program still says 14.1.3) — a Mac
    The Mac version is its own folder, 14.1.3_Mac. Linux behaves exactly
    as 14.1.3 (every command's output is unchanged). All Mac-only code is
    in macos.py. Built on Linux and checked there by simulating a Mac;
    not yet run on a real Mac (tests/test_14_macos.py checks macOS itself).
    - NEW  Private folder: macOS's per-user temp folder ($TMPDIR, only a
           real 0700 folder of yours) instead of $XDG_RUNTIME_DIR, for
           state, mpv sockets, the window lock and opened logins. It is on
           disk: FileVault off is said once a day.
    - NEW  Saved logins in the macOS Keychain (keyring library), still
           gpg-encrypted; a keyring backend that is not the Keychain is
           refused.
    - NEW  The orphan reaper finds lost mpv players with psutil where there
           is no /proc; same rules as Linux. Without psutil: said once a day.
    - NEW  Sign-in browsers from /Applications, trusted when codesign and
           Gatekeeper (spctl) accept them, checked again right before start;
           DYLD_* removed like LD_*; "Quit with Cmd+Q".
    - NEW  Homebrew paths and `brew install` hints; macOS notifications
           (text passed only as data); help mac.
    - CHG  requirements.in: psutil and keyring for a Mac only (markers);
           the lock tool honours markers and writes requirements-macos.lock
           on a Mac. stress: F1 and U5 adapted for a Mac; U4 runs
           tests/test_14_macos.py.

CHANGES IN 14.1.3 (over 14.1.2) — no silent library clean-up
    - FIX  A library record whose file was deleted or moved was removed
           without a word. Now a warning names the track, its album and
           the old path, once (LibraryIndex.lookup, _say_record_removed).
    - CHG  14.1.2.py is now 14.1.3.py; tests/stress_14_1_2.py and
           tests/test_14_1_2.py are now tests/stress_14_1_3.py and
           tests/test_14_1_3.py.
    - TEST test_14_core.py section 13.

CHANGES IN 14.1.2 (over 14.1.1) — album tracks from your library
    - FIX  An album track YouTube Music gives no video ID for (Premium-only,
           or hidden signed out) was dropped even when you had downloaded
           it: local files were found only by video ID. Now the library is
           checked first (_fill_from_library): same album, same title,
           one of the album's artists, file still inside your library.
           No network, no login. Queue add and download, in the terminal
           and the window.
    - CHG  The "resolved N of M" line and the signed-in offer count only
           the tracks still missing after that.
    - CHG  14.1.1.py is now 14.1.2.py; tests/stress_14_1_1.py and
           tests/test_14_1_1.py are now tests/stress_14_1_2.py and
           tests/test_14_1_2.py.
    - TEST test_14_core.py section 12.

CHANGES IN 14.1.1 (over 14.1.0) — a type-check fix
    - FIX  stress check A34 (mypy) failed with PySide6's real types:
           queue_panel.py and logins_panel.py reused the loop variable
           `widget` for a second loop holding wider widgets. The second
           loop now uses `row_widget`. The window behaves exactly as before.
    - CHG  14.1.0.py is now 14.1.1.py; tests/stress_14_1_0.py and
           tests/test_14_1_0.py are now tests/stress_14_1_1.py and
           tests/test_14_1_1.py.

CHANGES IN 14.1.0 (over 14.0.1) — every option in the window; one sign-in for everything
    - NEW  Album lookups use your saved browser login. When YouTube Music
           hides an album's tracks from a signed-out lookup, the signed-in
           retry now uses the login `cookies login` saved (asking its
           password): its YouTube cookies become ytmusicapi's sign-in in
           memory (signin._ytmusic_login_headers), never written to a file
           or the trace; unsafe cookies are dropped so none can add a
           header. No browser.json is needed; `cookies auth FILE` is used
           only when no login is saved. A browser name is never read.
    - NEW  The window offers every option of the commands it covers, under
           "More options": play (--video, --skip-current, --pause-at-start,
           --cookies), queue add (TARGET, --kind, --index, --limit,
           --album-fill), queue play (--no-clear, --video, --cookies),
           download (--index, --limit, --album-fill, --video,
           --no-skip-existing, --yes, --cookies), search --limit, and the
           last search (--use-last / --from-cache). The Logins tab adds
           cookies import, folder and remove. New tabs: Browse (song, album,
           artist, playlist, lyrics, related, suggest, charts) and Help
           (every topic). A Settings menu keeps --outdir, --no-tracker and
           --auth in window.json (0600). Terminal only, on purpose: --json,
           --quiet, --no-keep-alive, download --wait/--parallel, --watch.
    - SEC  The window refuses root/sudo; only one window at a time (a
           flock'd lock file, 0600, no symlinks); password boxes cannot be
           copied or dragged; typed and pasted text is length-limited and
           cleaned; no links or HTML anywhere (a test reads the code for
           it); the logins a window opened are deleted when it closes, and
           every process lists its opened logins (.owner-<pid>.list) so the
           next window start deletes those of a run that crashed.
    - FIX  Warnings the window could cause (library, queue and cache files,
           mpv and yt-dlp settings, the tracker, playback retries, the
           AcoustID key, album filling) went to the terminal only; they go
           through get_ui() now, so the window's log shows them too. The
           terminal shows the same text as before.
    - CHG  14.0.1.py is now 14.1.0.py; tests/stress_14_0_1.py and
           tests/test_14_0_1.py are now tests/stress_14_1_0.py and
           tests/test_14_1_0.py.
    - TEST test_14_gui.py sections 9-12, test_14_core.py section 11,
           test_14_logins.py sections 12-13 (ytmusicapi's own acceptance of
           the in-memory sign-in is checked where ytmusicapi is installed).

CHANGES IN 14.0.1 (over 14.0.0) — downloads and logins in the window
    - NEW  The window has three tabs. Listen: search and the queue as
           before, plus a Download button for a result. Downloads: queue
           a song, album or playlist with the background downloader, watch
           it, answer its waiting questions (once, or for every question
           with the same problem), stop it. Logins: what `cookies status`
           shows; choose the default login; sign in with a browser; log
           out one login or all; `cookies keep` and its test; browsers
           owned by you; the auth file for album lookups. A browser
           sign-in runs on its own thread, so searching keeps working.
    - SEC  Anonymous first, fully: with no saved login, nothing is asked
           when a command starts. "Sign in now?" is asked only after
           YouTube refuses a stream with a sign-in error (in a terminal or
           the window; never with --json or --yes); answer [3] to turn it
           off. Downloads offer the Firefox login then, as before.
    - NEW  `cookies auth FILE|none`: a ytmusicapi auth file (browser.json)
           for album lookups. Albums are looked up signed out; only when
           YouTube Music marks tracks of an album unavailable to that
           lookup are you asked whether to look it up again signed in, and
           the signed-in result is kept only if it finds more tracks (then
           the gaps are searched signed in too). Meant for albums like "4
           Your Eyez Only", where 9 of 10 tracks were hidden from a
           signed-out lookup.
    - CHG  download.py (1,291 lines) and background.py (1,293) were split:
           tagging.py, login_errors.py and downloader_client.py. Code
           moved, not changed; both are now well under the 1,300-line
           limit (773 and 1,060 lines).
    - CHG  The sign-in and `cookies` code shows its messages and menus
           through get_ui() (say, the new pick() menu, can_show_menus()),
           so the window can run it; the terminal shows the same text.
           `download` and `download --status` share their steps with the
           window (_collect_download, _send_download, _send_answer,
           _status_lines, ...); their output is unchanged.
    - CHG  14.0.0.py is now 14.0.1.py; tests/stress_13_0_0.py and
           tests/test_13_0_0.py are now tests/stress_14_0_1.py and
           tests/test_14_0_1.py.
    - TEST H15 (--network) asks yt-dlp, with its default clients and no
           login, about 3 age-restricted videos (CANARY_URLS); one
           recognised sign-in error passes. test_14_logins.py sections
           9-11, test_14_core.py sections 8-9 and test_14_gui.py sections
           7-8 cover the new behaviour and the two tabs.

CHANGES IN 14.0.0 (over 13.1.0) — a window (PySide6) on a shared core
    - NEW  `gui`: a window for search, play, the player and the queue
           (ytmusic_gui, PySide6-Essentials). The commands work as before;
           the window and the commands share one queue, player and logins.
    - CHG  The shared core: ui.py (every message and question goes through
           get_ui(); the terminal is TerminalUI, the window QtUI) and
           services.py (search, play, the player and the queue as functions
           that return data). `play`, `skip`, `pause` and `queue` now print
           what those functions return: same words, exit codes and mpv
           calls as 13.1.0 (60 scenarios compared with a simulated mpv).
    - SEC  Anonymous first. A saved login (cookies login [2], cookies use,
           cookies choose) is no longer used up front: searching,
           streaming and downloading start without a login, and the saved
           login is offered only after YouTube answers with a sign-in error
           (age check, bot check, members-only ...): `play` and `queue
           play|sync` (and the window, in a dialog) ask whether to restart
           the player with it; `download --wait` asks whether to retry
           with it (password at most once per run); a background download
           parks its "login" question as before, and answering it in a
           terminal opens the saved login there and hands only the opened
           copy to the downloader. With no saved login, the Firefox login
           is offered as before. --cookies NAME still uses a login from
           the start; --cookies none never uses one and never asks.
    - SEC  Local files, and tracks added to a player that is already
           running, never open a login, so they never ask a password: a
           login is opened only for a NEW mpv that will stream
           (commands_player._stream_login). An opened login is deleted as
           soon as the new mpv has its own copy.
    - SEC  14.0.0.py also checks the ytmusic_gui folder at start, and
           PySide6 is checked like every library before it loads. The
           window shows text from YouTube only as plain text (Qt reads text
           that looks like HTML as formatting otherwise).
    - SEC  Warnings about an old yt-dlp, a vulnerable mpv and an ignored
           MPV_YTDL_COOKIES reach the window too (through get_ui()).
    - NEW  MpvSession.media_title(), progress() and back(), for the window.
    - SEC  A new .venv comes with whatever pip Python shipped, which can
           have known holes (pip-audit found 12 in pip 25.1.1). Upgrade it
           first: python -m pip install --upgrade pip (the setup script,
           requirements.in and the help's INSTALL now say so). Stress
           H14 (pip-audit) now runs on every run that can reach pypi.org
           (the one network use allowed without --network; --offline
           skips it), and names this fix when pip is the only package
           flagged.
    - FIX  A download or stream error the tool did not recognise used to
           fail quietly as "a login cannot help", so a sign-in message
           YouTube reworded would never offer your login. Every error is
           now sorted (_classify_error): a sign-in error (_LOGIN_ERRORS),
           one a login cannot fix (_OTHER_ERRORS, or the tool's own
           message, _ToolMessage), or UNRECOGNISED. An unrecognised one,
           including a crash inside yt-dlp, prints a loud "!!" warning
           with the error and the fix (update yt-dlp, else add the
           wording to a table), once per wording per run; the track's
           failure is tagged [unrecognised error: update yt-dlp]; and
           your saved login is still offered, in case it was a reworded
           sign-in message ("for the rest of this run" does not cover
           these: each is asked).
    - TEST tests/test_14_logins.py: the anonymous-first rules for play,
           queue play, --no-keep-alive, download --wait, the background
           downloader and download --status (stress U2), and real error
           wordings that must keep sorting right (section 8). With
           --network, stress H15 asks yt-dlp (its default clients, no
           login) about 3 age-restricted videos (CANARY_URLS): one
           recognised sign-in error passes, any unrecognised error FAILs,
           and none refused WARNs, naming the videos to replace. The old trace
           suite now expects _stream_login where a local queue used to
           reach _mpv_cookie_entry (local files get no login any more).
    - TEST tests/test_14_core.py (27 checks) and tests/test_14_gui.py
           (37 checks, needs PySide6; runs without a screen); stress
           section U runs both and checks the window's start-up rules.
    - NOT YET  Downloads, `cookies` and browser sign-in in the window
           (next round); the download questions still ask in the terminal.

CHANGES IN 13.1.0 (over 13.0.0) — under git; checked libraries; smaller modules
    - NEW  The project folder is a git repository. Each change below is
           its own commit, so `git log` lists them and `git show <id>`
           shows one. 13.0.0 as it was is tagged before-improvements.
    - CHG  The program file is 13.1.0.py (was 13.0.0.py). Commands and
           options are unchanged; only the name you run differs.
    - FIX  Errors that cleanup code ignores on purpose (mpv
           already gone, a closed connection, a closed output
           pipe) now leave a trace line with YTMUSIC_TRACE=1
           instead of vanishing: 10 places in cli, commands,
           hardening and playback. The one left is inside _trace
           itself.
    - SEC  Libraries are checked like the program's own code:
           right before ytmusicapi, yt-dlp or acoustid is first
           loaded (also for mpv's yt-dlp launcher), every file of
           it and of the libraries it runs (requests, urllib3,
           websockets, ...) must be owned by you or root and not
           writable by another account, else a clean 'Refusing to
           load' error. 13.1.0.py also checks your library folders
           and their .pth files at start, since Python runs .pth
           files. Commands that never load yt-dlp do not pay for
           checking its files.
    - CHG  logins.py (2,069 lines) is split into cookie_files.py,
           keyring_logins.py, signin.py and cookies_command.py;
           commands.py into commands_player.py, commands_queue.py
           and commands_download.py. Code is moved, not changed:
           438 of 439 top-level functions and constants are
           identical (one import line moved). The module map at
           the top shows what is where. Tests find the modules by
           themselves.
    - PERF A command loads only its own code: cli.py imports the
           download, playback, background-downloader, YouTube
           Music client and command modules inside main(), in the
           branch of the command that uses them. Stray-mpv cleanup
           (5e) moved to mpv_cleanup.py and the downloader's
           banners to downloader_state.py, because every command
           runs those. concurrent.futures (and with it logging)
           loads only for parallel downloads. Measured: --version,
           help and cookies status start 13-14% faster, queue list
           8%, download --status 5%.
    - PERF yt_tracker.py (the call budget) is loaded the first
           time a command talks to YouTube Music, not when the
           program starts, and not at all with --no-tracker. It
           imports logging and json, which cost every other
           command a few milliseconds.
    - NEW  pyproject.toml holds settings for two code checkers,
           ruff (mistakes such as names used but never defined, or
           imports defined twice) and mypy (every call passes the
           right kinds of values). The code passes both.
           stress_14_1_1.py runs them when installed (pip install
           ruff mypy), plus its own check that every call to the
           program's functions fits that function's parameters.
    - DOC  Every top-level function and method now says who calls
           it (Called by / Used by / Read by), 98% of all
           functions: 21 class methods and helpers that did not
           are filled in from the code.
    - SEC  Pinned libraries: requirements.in lists what the tool
           needs; tools/lock_dependencies.py (run once, online)
           writes requirements.lock with the exact version and
           file hash of every library in your .venv that the tool
           runs. pip install --require-hashes -r requirements.lock
           then refuses any file that differs. --check (offline)
           and stress_14_1_1.py report when what is installed
           drifts from the lock; with --network the stress test
           also runs pip-audit when installed.
    - CHG  All tests are in one tests/ folder:
           tests/stress_14_1_1.py, tests/test_14_1_1.py and the
           adapter; the older suites in tests/legacy;
           test_cookies_129.py, replaced by test_cookies_1210.py,
           is kept in tests/legacy/retired and no longer run. Run
           from the project folder: python tests/stress_14_1_1.py

CHANGES IN 12.2.1 (over 12.2.0) — sign in with a browser; logins saved encrypted
    - NEW  `cookies login`: choose an installed browser (Firefox recommended,
           Chrome warned against); a NEW, EMPTY profile opens at the Google
           sign-in page; when you close it, the YouTube/Google cookies are
           read (yt-dlp's reader) and the profile is deleted. Then: [1] use
           once, [2] save, [3] clear every login of this tool and sign in
           again (then [1] or [2]). Section 5c-2.
    - NEW  Saved logins are encrypted with a password you choose (gpg,
           AES-256, slow password check) and stored in the desktop keyring
           (secret-tool). The password is asked every time, never stored, and
           gpg-agent is told not to remember it. Use one with
           --cookies keyring:NAME or `cookies use keyring:NAME`.
    - NEW  An opened login lives only in $XDG_RUNTIME_DIR (memory) and is
           deleted when its command ends; the background downloader deletes
           the ones handed to it once no track or question needs them.
    - NEW  download / play / queue play|sync with no login ask, in a
           terminal, whether to sign in ([3] turns the question off).
    - NEW  `cookies logout NAME | --all`; `cookies status` lists saved
           logins; `cookies choose` offers them.
    - CHG  The login for a command is now chosen in one place,
           _prepare_login(), inside main()'s error handling.
    - FIX  `cookies login`: Ubuntu's /usr/bin/firefox launcher (a snap) is
           now recognized, so its sign-in profile goes where snap Firefox can
           write it (_is_snap_program). If the browser exits without opening
           the profile (e.g. a stuck Firefox already running), the tool says
           so and asks you to close it, instead of "could not find cookies".
    - CHG  A browser installed both ways (a .deb and a snap) is listed twice,
           as "(installed package)" and "(snap package)", and you choose.
           Logout cleans left-over sign-in profiles in every such folder.
    - NEW  `cookies keep on|off` (off by default; `cookies keep` shows it). On,
           a saved login's password is asked once per 15 minutes instead of
           every time; the opened login stays in the in-memory folder for
           those 15 minutes, then is deleted, as is it on `cookies logout`.
           Anyone running as you can read it during that time.
    - NEW  Mullvad Browser (installed package) is a sign-in browser choice.
           It is a Firefox build, so its cookies are read with the Firefox
           reader. Not yet tested with a real sign-in.

CHANGES IN 12.2.0 (over 12.1.11) — background downloads on three threads
    - NEW  `download` returns at once. The first one starts a small helper
           process, the SESSION (this file run as `_downloader`, section
           8b); later ones talk to it over a private socket. A command that
           exits would take its threads with it, which is why the threads
           live in the session. It ends by itself after 10 idle minutes.
           `download --wait` keeps the 12.1.11 behaviour (download here,
           ask here); `--yes` never asks and never parks a question.
    - NEW  Three download threads. Each track is its own queue entry.
           Threads 1 and 2 take new tracks: thread 1 if idle, else thread 2
           if idle, else the end of the shorter queue; with equal queues
           the track is held until one is shorter. Tracks of one album can
           download on both threads at once.
    - NEW  Thread 3 is the question queue. A track that needs an answer
           (already in the library: replace / re-tag / skip; a sign-in
           error: retry with the browser login or not; AcoustID tags that
           differ: keep YouTube's or use AcoustID's) is added to the END of
           thread 3's queue and the other threads go on. Thread 3 carries
           out the first ANSWERED question, skipping unanswered ones.
           Unanswered questions are dropped after 6 hours.
    - NEW  A banner on the next command. While a question waits, every
           command prints one fixed sentence on stderr. It comes from a
           file in your private state folder that is made read-only (0400),
           written under a lock, and ignored unless it holds exactly that
           sentence. One desktop notification (notify-send) is sent per
           batch of questions, only when a desktop session is reachable and
           notify-send sits in a trusted place.
    - NEW  `download --status` shows the threads, the jobs, the waiting
           questions and the latest reports, and in a terminal asks the
           questions. `download --stop` ends the session (a track in
           progress finishes first).
    - NEW  Album length check. `download --kind album` sends the track count
           YouTube Music lists; the session compares it with the tracks it
           was given and says so in the "Queued" message and the report.
    - NEW  Album-fill banner. When an album needs --album-fill but no menu
           could ask (no terminal, or --yes), the next command prints one
           fixed sentence, once. Applies to `queue add` for albums too.
    - CHG  download_tracks() was split. The per-track work is now
           _download_track(), run in mode "ask", "yes" or "park"; TrackTask
           carries one track's data and Question carries a parked question.
           download_tracks() remains for --wait. Its output is unchanged.
    - CHG  _trace() writes to downloader.trace inside the session.
    - NEW  Saved answers. `download --status` asks, after each answer,
           whether to use it for every question with the same problem
           (_question_signature). Thread 3 fills those in itself. When a
           saved answer does not work for a track, the track goes back to
           the end of thread 3's queue, marked "manual": no saved answer is
           tried on it again; it waits for your own answer (for a failed
           track: retry the same answer, or give up).
    - NEW  A short `download --status`: one report per job (answered
           questions are added to their job), the last 3 jobs, each kind
           of failure once with a count. Questions are asked one after
           another, checked fresh before each one: later ones are asked
           too, ones your saved answer covers are skipped, and they no
           longer keep the banner on.
    - SEC  Hardening pass over the downloader:
           * a track sent to the session must carry exactly the link
             song_url() makes from its video ID; all numbers are range
             checked; True/False is never taken as a question number;
           * a socket message must arrive within 10 seconds in total, and
             at most 5000 tracks may wait at once;
           * the reports file is rebuilt field by field when read, so a
             damaged file cannot crash --status or print control codes;
           * a crash inside one track or one request never stops a thread
             or the session; the job still gets its report;
           * a session that is stopping parks no new questions, and the
             end of an old session can no longer switch off a newer
             session's banner; a stale banner is cleared at start;
           * _file_lock() no longer retries without O_NOFOLLOW.
    - FIX  Replacing a track keeps the old file (as a hidden backup) until
           the new one is in place, so a failed move loses nothing.
    - FIX  The same track queued twice is downloaded once (the second
           copy waits, then sees it is already in the library).
    - FIX  The library index is re-read when another copy of the tool
           changed it, so the long-lived session sees new downloads.
    - FIX  YTMUSIC_NO_COOKIE_FALLBACK=0 now means off, like other switches.
    - FIX  Unanswered questions expire by a clock that cannot jump, and
           the banner file is no longer rewritten every 30 seconds.
    - Not changed: playback, the queue, cookies, tagging, --album-fill.
    - Playlists have no fill step, so they get no album-fill banner.

CHANGES IN 12.1.11 (over 12.1.10) — one kept-alive mpv; the login question for more errors
    - FIX  The "retry with your Firefox login?" question (same three
           answers) now also appears for the other errors a login can fix,
           not only for a 403: age check ("Sign in to confirm your age"),
           bot check, members-only, Music Premium-only, private video, and
           yt-dlp's general "Use --cookies-from-browser or --cookies"
           sign-in errors. The list is _LOGIN_ERRORS; _login_problem()
           matches it. "Yes, for the rest of this run" now covers all of
           them, so an age-restricted track later in an album is retried
           without asking again. Errors a login cannot fix (blocked in your
           country, removed) still fail without a question. The question
           names the reason and says which login it means; the messages
           start with [login] instead of [403].
    - FIX  Two copies of the tool starting the kept-alive mpv at the same
           moment (e.g. `play` in two terminals with no player running)
           could start two players; one of them played on, untracked,
           until a later run closed it. Starting the kept-alive mpv is now
           one locked step (_mpv_start_lock): "is a player running? if
           not, start one and record it". A second copy waits for the
           first, then reuses its player. The wait is at most 30 s; after
           that the tool warns and goes ahead. The lock is a small file,
           mpv-start.lock, in your private state folder; the system frees
           it if the copy holding it stops for any reason.
           Foreground (--no-keep-alive) players do not take the lock: each
           one is private anyway.

CHANGES IN 12.1.10 (over 12.1.9) — review fixes
    - FIX  mpv's copy of a cookie file now lives in that mpv's own private
           folder and is deleted when the mpv closes. Before, one shared
           copy stayed in the cache folder after mpv quit, even after the
           login was switched to `none`, and two mpv sessions could
           overwrite each other's copy.
    - FIX  `queue play --no-keep-alive --cookies ...` no longer shuts down
           the kept-alive mpv. The blocking player is a separate mpv.
    - FIX  `play --cookies ...` while mpv is already running now says that
           the running mpv keeps its login (it applies when mpv starts).
           Before, the option was ignored without a word.
    - SEC  One rule for every secret file (cookie files, --auth, the
           AcoustID key file): it must be inside your home folder or your
           private runtime folder ($XDG_RUNTIME_DIR, e.g. /run/user/1000).
           The shared /tmp folder is refused for all three. Before, /tmp was
           accepted. The location is checked before anything is changed, so
           a refused file keeps its permissions.
    - FIX  A settings folder that cannot be used (for example a file where
           ~/.config/ytmusic-cli should be) gives a one-line warning
           instead of a traceback from `play`.
    - FIX  Ctrl-D at the `cookies choose` or `cookies remove` question
           cancels cleanly instead of "Unexpected error (EOFError)".
    - DOC  Annotations and help reviewed against the code: every
           "Called by:" line is checked, the header now has a reading
           guide for every section, a table of where files are kept, and
           a MESSAGE INDEX (printed line -> function). `help commands` now
           covers `cookies`; `help troubleshooting` lists where files are.
    - NEW  YTMUSIC_TRACE=1 prints "[trace] function: decision" at about
           30 decision points (command, mpv reused/started, login kind,
           playlist replaced/appended, album fill mode, retries ...). It
           never prints paths, links, IDs, titles or login data, and it
           changes nothing else. See FOLLOWING A RUN LIVE above.
    - FIX  mpv started by the tool always gets --keep-open=no, --loop-file=no
           and --loop-playlist=no. With keep-open or a loop setting in your
           mpv.conf, `queue play --no-keep-alive` never returned and queued
           tracks never started (found by real_env_check --audio).
    - FIX  A missing --auth, key or cookie file now says "file not found"
           and shows the path you gave, instead of "could not be resolved".
    - DEL  Unused code: the Ollama leftovers (they printed a warning when
           YT_OLLAMA_MODEL was set oddly, for a feature that no longer
           exists), _acoustid_key_hint, YouTubeMusic.resolve_album,
           _ensure_healthy_or_replace, the pre-12.0.4 /tmp/ytm-last.sock
           fallback, two album-report fields nothing read, and two unused
           parameters of _sidecar_verify.

CHANGES IN 12.1.9 (over 12.1.1) — saved cookie files
    - NEW  `cookies` command: import a cookies.txt export into a cookie
           folder as a named profile, choose the default login for
           download and/or mpv from a numbered menu, pick the folder,
           list profiles, or remove one. See `help cookies`.
    - NEW  --cookies SOURCE on download, play, queue play and queue sync:
           a browser, a saved profile, a cookie file, or none, for one run.
    - SEC  A cookie file is checked before every use: regular file, not a
           symlink, owned by you, under your home folder, at most 1 MB,
           Netscape cookies.txt format, and it must hold YouTube or Google
           cookies. Its permissions are set to 0600. The cookie folder
           must be yours and not writable by other accounts.
    - SEC  yt-dlp always works on a private temporary copy of a cookie
           file, so it cannot rewrite the file you saved. Names and cookie
           values are never printed.
    - DOC  Every new function has a docstring. The top of the file, the
           command and environment maps and the help text cover the new
           options.

CHANGES IN 12.1.1 (over 12.1.0) — config hardening and annotations
    - SEC  yt-dlp no longer reads your yt-dlp config file or plugins,
           in mpv or in `download`. Either one can run code as you.
           YTMUSIC_YTDLP_USER_CONFIG=1 turns them back on.
    - SEC  New YTMUSIC_MPV_NO_CONFIG=1 starts mpv with --no-config.
           YTMUSIC_STRICT=1 turns both protections on, 0 both off.
    - SEC  A yt-dlp or mpv config folder that another account can
           change is never read, whatever the settings say; a warning
           names the path.
    - DOC  Every function now has a docstring, the top of the file
           maps commands, options and environment variables to the
           functions that handle them, and `help security` is new.
    - DOC  Help updated: `help commands` lists every option and what
           it means; `help playback`, `tracker` and `troubleshooting`
           cover the new messages and settings.

CHANGES IN 12.1.0 (over 12.0.5) — credentials are opt-in
    - SEC  `download` no longer uses your Firefox cookies on its own
           after a 403. It asks first, with three answers: yes for
           this track, yes for the rest of this run, or no. Outside a
           terminal, and with --yes, the answer is no and a hint names
           --cookies-from-browser. YTMUSIC_NO_COOKIE_FALLBACK=1 still
           turns the question off.
    - SEC  yt_tracker.py is no longer loaded when it, or its folder, is
           writable by a group that other accounts belong to. A group
           that only you belong to (the Ubuntu default) is accepted.
    - SEC  The AcoustID key file now gets the same checks as --auth: a
           regular file, not a symlink, owned by you, under your home
           or the temp folder; its permissions are tightened to 0600.
           A file that fails is ignored with a warning.

CHANGES IN 12.0.5 (over 12.0.4)
    - FIX  `play` no longer reports success because an OLDER track is
           still playing. It now checks the entry it appended: that
           entry is playing, or it is queued behind the track that is
           playing (and says so), or it failed.
    - FIX  A failed `play` no longer replaces mpv's playlist. The retry
           restarts only the appended entry; tracks already in mpv's
           playlist stay there.
    - FIX  `--no-keep-alive` playback no longer stalls about 3 s on
           exit. The finished mpv was an unreaped child (a zombie), so
           the exit wait always ran to its timeout. The wait now reaps
           the child.
    - FIX  The mpv version check also reads `mpv 0.37.0` (no "v"), the
           form some distribution builds print. Before, those builds
           never got the CVE-2026-123095 warning.

CHANGES IN 12.0.4 (over 12.0.3)
    - FIX  `queue play --no-keep-alive` no longer loses its mpv to a
           concurrent command. That path used to start its session with
           the same environment tag as the kept-alive player ("1"), so
           the orphan reaper in the next CLI invocation would kill it
           while it was still blocking. It now starts its own FOREGROUND
           session (tag `fg-<pid>`) via `MpvSession.open_persistent(...,
           foreground=True)`, never touches the kept-alive record, and
           cleans up with the same quit / wait / SIGTERM fallback as
           `play_with_mpv`.
    - DIAG `find_album_track` (the search step of `--album-fill search`)
           now explains every accept/reject under YTMUSIC_DEBUG=1: the
           query it sent, each result's artist and title normalized
           forms, and which check dropped it. Nothing it does changes a
           decision; a run without YTMUSIC_DEBUG behaves identically to
           12.0.3.
    - FIX  `--album-fill search` stops at the first search failure
           (network, timeout, budget), not only at a budget refusal.
           `find_album_track` already retried internally; if the retries
           are exhausted, the next row would fail for the same reason,
           so continuing only wastes calls.
    - NEW  When `--album-fill search` fills zero of the missing tracks
           and the album has an audio playlist, one line is printed to
           stderr naming `--album-fill playlist` as the working path.
    - NEW  When YouTube Music marks album rows `isAvailable=False` for
           this request, one line on stderr recommends `--auth` and
           `--album-fill playlist`, both of which often fill those rows.
    - FIX  Album track numbers now come from the album position, not
           from the matched playlist row's own number. A resolved slot
           at album position `i` is tagged with the album's own
           `trackNumber` when `get_album` reported one, otherwise with
           `i + 1` (its album position). The `track_number_map` handed
           to the tagging step is the same map, so a
           `--album-fill search` or `--album-fill loose` replacement
           inherits the album's number for that position, not the
           matched playlist row's number. No two resolved slots share a
           number.

CHANGES IN 12.0.3 (over 12.0.2) — albums with missing video IDs
    - FIX  `--kind album` no longer silently loses tracks when
           ytmusicapi's `get_album` returns rows without a `videoId`.
           Rows that have one are used as-is. If any row lacks one and
           the album has an `audioPlaylistId`, that playlist is fetched
           ONCE and each missing row is looked up in it by
             (a) title (case-folded, punctuation-normalized) AND
                 `trackNumber`, when the playlist row carries one, or
             (b) a title that matches exactly one playlist row.
    - Guard 1  Ambiguity is not guessed. A title matching more than one
           playlist row with no `trackNumber` to tell them apart stays
           missing. So does a unique title whose playlist row carries a
           DIFFERENT track number, a video ID already used by another
           row, and one playlist row claimed by several album rows.
    - Guard 2  Partial results are reported. When `trackCount` is known
           and fewer tracks resolved, `download --kind album` and
           `queue add --kind album` print to stderr:
             album '<title>' resolved N of M tracks; the rest have no
             video ID from YouTube Music
           and carry on with the N they did resolve (tracks already in
           the library are still skipped/retagged as before).
    - NEW  When an album still has gaps after strict matching, the tool
           says WHY (no audioPlaylistId / playlist fetch failed / how many
           playlist rows carry a video ID) and lets YOU choose how to fill
           them, from a menu in a terminal or with --album-fill:
             playlist  use the album's own playlist as the track list
                       (what YouTube Music plays for the album)
             loose     fill only the gaps from that playlist: similar
                       titles, then same position; previewed first
             search    search YouTube Music for each missing track
                       (title + artist, preferring the same album)
             none      keep only what strict matching resolved
             versions  fill the gaps from another release of the album
                       (clean / explicit / deluxe), matched by title
           Default `ask`: the menu in a terminal; outside a terminal (or
           `download --yes`) it keeps the strict result and prints how to
           rerun. YTMUSIC_ALBUM_FILL sets a permanent default.
    - FIX  The album playlist is read three ways, in turn: get_playlist;
           then get_watch_playlist(playlistId=...), the list YouTube Music
           plays for the album; then yt-dlp's flat playlist listing.
           Some ytmusicapi releases cannot parse album (OLAK5uy_...)
           playlists with get_playlist ("Unable to find 'contents' ...
           secondaryContents"), which left nothing to fill from.
    - FIX  `--album-fill search` says why each track was not found
           (search error, no results, or the closest result it rejected),
           accepts a near-identical title by the same artist, and stops
           at the first budget refusal instead of failing nine times.
    - NEW  Rows YouTube Music marks unavailable to a signed-out request
           are counted, with a hint that --auth often fixes them.
    - Merged from a parallel 12.0.2 draft: the backfill idea and the
           help text. Not merged: that draft's reversions of every
           12.0.2 fix listed below.

CHANGES IN 12.0.2 (over 12.0.1) — review: errors, lint, hardening
    - FIX  `play --no-keep-alive` took over the kept-alive mpv session
           (replacing its playlist) and, when the track ended, quit that
           session and deleted its folder. It now always starts its own
           private mpv and never touches the kept-alive one or its
           socket record.
    - FIX  Look-ahead (prefetch) did nothing on real mpv: 12.0.1 asked
           mpv for `playlist/N/playlist-path`, which is the playlist FILE
           an entry came from and is unavailable for entries added with
           `loadfile`. It asks for `playlist/N/filename` again (the full
           URL or path, as handed to loadfile).
    - FIX  The orphan reaper could kill a foreground (--no-keep-alive)
           mpv that was still in use, once it was 15 s old, if any other
           command ran meanwhile. Foreground players are now tagged with
           their owner's PID and are only reaped once that owner is gone.
    - FIX  Custom track number at the AcoustID prompt: a Unicode digit
           such as "²" passed isdigit() and then crashed int().
    - SEC  A last-search cache stamped in the future no longer escapes
           the 14-day expiry.
    - LINT f-string without placeholders; unused `needs_mpv_check`;
           silent `except: pass` around queue reconciliation now reports
           under YTMUSIC_DEBUG.
    - DOC  `_remove_socket_dir` docstring described behaviour the code
           does not have; help said the mpv CVE check runs "on startup".

CHANGES IN 12.0.1 (over 12.0.0)
    - FIX  `--from-cache` (and `--use-last`) with a stale cache and no
           query no longer cascades into `search("")` and prints
           "Search query is empty after sanitization". It now reports
           that the cache has expired and asks for a query.
    - FIX  `--no-keep-alive` foreground playback no longer leaks the
           mpv process. The previous code closed the IPC socket before
           sending `quit`, so mpv was orphaned while its private
           ytm-* directory was removed. Now: quit, wait for exit,
           then remove the directory; SIGTERM as a fallback when the
           socket is already gone.
    - FIX  `play --skip-current` "nothing to skip" note now goes to
           stderr (it was diagnostic information printed on stdout).
    - FIX  The two interactive prompts can no longer loop forever on
           empty or repeatedly invalid input. Five consecutive invalid
           answers, or the first empty line, cancel the prompt with a
           one-line explanation. This eliminates the "Choice [1/2/3]:
           Please enter 1, 2, or 3." flood.
    - CHG  The mpv-version warning and the yt-dlp-version warning now
           fire only when the tool is about to spawn mpv or run yt-dlp
           for a download. `queue list`, `queue remove`, `queue clear`
           and `queue add` no longer fork a `mpv --version` subprocess
           or print a CVE-2026-123095 warning they have no business
           printing.

CHANGES IN 12.0.0 (over 11.6.11)
    - See the 12.0.0 header. `play` now pings/replaces a frozen mpv,
      `queue list --watch` exists, `--skip-current` is consistent,
      playback-start verification retries, `download` retag uses true
      metadata, last-search cache expires after 14 days, `play` does
      not overwrite the last-search cache, and the tracker commit
      failure path no longer leaks a reservation.

CHANGES IN 11.6.10 (over 11.6.9) — shorter gaps between streamed songs
    - NEW  Look-ahead. While a track plays, a small background helper
           resolves the NEXT TWO queue entries with yt-dlp and keeps the
           answers in mpv's private folder.
    - CHG  The pause before mpv opens a stream is now exact when yt-dlp
           says when the link becomes valid ("available_at").
    - Not used: mpv's own --prefetch-playlist.
"""

__version__ = "14.4.2"
