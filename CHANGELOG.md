# Change log: YouTube Music CLI, Mac version (ytmusic_cli)

Moved here from the docstring of `ytmusic_cli/__init__.py` in 14.4.2, so that file stays a
short guide to the code. Section numbers and file names in older entries are historical.
Some old entries mention requirements.in and requirements.lock; the package's own lock
files are in launcher/lock/. Indented text below is shown exactly as it was written.

## CHANGES IN 13.0.0 (over 12.2.1) — split into modules; gpg-agent holds the password; root-owned browsers only; faster start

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
           what the terminal shows): they appear as \uNNNN / \xNN codes
           (_safe_terminal_text). Found by stress_14_1_1.py check B6.
    - FIX  A blank --outdir ("" or only spaces) is an error now; it used to
           mean the current folder. Found by stress check B10.
    - PERF ytmusicapi, yt-dlp and acoustid are imported only by the
           commands that use them (yt-dlp alone takes a large part of a
           second). The code is no longer recompiled on every run (Python
           caches modules, not the file you start). Measured here: 85-95 ms
           per start instead of 140-160 ms, before counting those imports.

## CHANGES SINCE 15.1.2 (not yet released) — review fixes: every open security item; podcast limit, download --order, wording, tests

    - FIX  The window now matches the command line in two places found by an audit. (1) Downloading a podcast in
           the window can pick "Newest first" or "Oldest first (from episode 1)" (new box on the Downloads tab, used
           only for podcasts, like `download --order`); services.start_download takes `order` and refuses an unknown
           order, or an order for a song, album or playlist. (2) File > Import notes also asks whether to bring the
           bundle's tracks in (No = notes only, like `note --import --no-audio`). New tests/test_15_1_2_sync.py (stress
           test U list) and checks in tests/test_14_gui.py.
    - NEW  The window's Downloads tab has the saved-for-later actions too: "Save failed for later", "Queue saved
           downloads" (asks first when the wait is not over, then queues with --now) and "Clear saved" (asks first), and
           its status text shows the same "Saved for later" line. The command and the window now run the same code
           (commands_download._defer_request / _run_later; services.save_for_later, queue_saved_for_later,
           clear_saved_for_later, saved_for_later; DownloadStatus.deferrable). Eight window checks in
           tests/test_14_gui.py and a section 7 in tests/test_15_1_2_later.py.
    - NEW  Downloads saved for later. When YouTube limits your connection, downloads fail with "Requested format
           is not available" (or HTTP 429), and trying again at once only makes it worse. `download --defer
           [--hours N]` moves every track that failed that way (and every waiting "failed" question about
           one) into a list in the library folder (.yt-later.json) with a wait of N hours (0.25 to 168,
           default 6). `download --later` queues the whole list once the wait is over; before that it queues
           nothing and says how long is left (`--now` queues anyway). `download --later-clear` empties it.
           Nothing waits or retries by itself: you run the commands. The list is checked on every read like a
           download job (valid video IDs, links that match them, at most 1000 tracks, a time within one week,
           no login kept), is written atomically under a lock, refuses a symlink, keeps a damaged file aside
           and refuses it instead of treating it as empty; tracks leave the list only after the downloader
           accepted them. `download --status` shows how many are saved and when they are ready, and how many
           failed tracks `--defer` could save. When the downloader ends BY ITSELF (10 idle minutes) it saves
           the tracks the limit stopped (and expired unanswered "failed" questions about it) for later with the
           default wait, and writes a note in a report of its own ("saved for later") so `download --status`
           shows it, or says loudly that saving failed; `download --stop` and a killed process do not save
           (run `--defer` first). New module ytmusic_cli/later.py; new tests/test_15_1_2_later.py (stress test U list).

    - FIX  "Requested format is not available" no longer sends you to "update yt-dlp" first. YouTube answers a
           connection it is limiting (HTTP 429, "not a bot") by hiding the audio formats, and yt-dlp then reports
           this error. The playback hint and `download --status` now name that cause first; the status line also
           states a likely cause instead of only saying a saved answer "did not work". Four new checks
           (tests/test_14_logins.py, section 16).
    - FIX  `update` now names the tracked files that block it ("uncommitted changes (ytmusic, ...)"), and
           says how to record the launcher's executable bit. A file MODE change counts as a change, and
           install.py makes `ytmusic` executable; a hosted runner's log said only "uncommitted changes".
    - FIX  tests/test_updates.py: the throw-away OpenPGP key is made in a short folder under /tmp (a
           gpg-agent socket path over ~100 characters fails), is tried twice, shows gpg's own message on
           failure (it showed only an exit status), and the agent is stopped at the end. Two new checks.
    - FIX  tests/legacy/test_ytm_12_0_4.py (Linux copy): looks for the 15.1.2 warning wording, as the Mac copy does.
    - FIX  stress test G8: macOS adds __CF_USER_TEXT_ENCODING to every process itself; it is no longer counted as
           a variable leaked to the yt-dlp children.
    - CI   stress-mac.yml shortened: the diagnostic steps (mpv start timing, Keychain probe, gpg probe, hang
           diagnosis, tool listing) are gone, the Homebrew output is quiet, and the update check also prints
           `git status` so a blocked check says why.
    - SEC  The update signature check: gpg and gpgsm are replaced by /usr/bin/false with
           minTrustLevel=fully, and _Git.signed_by_known_key() refuses any signature header
           that is not SSH before running verify-commit. Two new checks in tests/test_updates.py.
    - FIX  The launcher `ytmusic` is executable (100755) in the index again.
    - FIX  Podcasts: bare MPED... IDs are recognised even with no digit or "_"; the episode prefix
           is stripped in one place (episode_video_id), so song, lyrics, related, queue and download
           all accept them. A single episode, from a link or from search, is saved under
           Podcasts/<show>/ with the real show name (episode_show), and open_link shows that show.
           The /podcast/ check looks only at a link's path, and podcast note keys drop MPSP.
    - FIX  The sweep restores backups on drives without hard links (exclusive rename fallback).
    - FIX  `podcast ID --limit N` (get_podcast) shows at most N episodes. ytmusicapi treats
           `limit` as a minimum and sent the whole first page.
    - NEW  `download --order newest|oldest` for `--kind podcast` (default newest), passed to
           resolve_podcast. Downloads of podcasts were always newest first before this.
    - FIX  `--order` with any other download kind is an error ("applies only to --kind podcast")
           instead of being ignored.
    - FIX  "Result #N is a album" / "a artist" now reads "an album" / "an artist".
    - SEC  (review L2) The look-ahead helper and the background downloader start Python with -I -S, as the
           launcher starts the program: no PYTHON* variable, no user site folder, and no .pth or
           sitecustomize file runs before the entry file has checked it. Every yt-dlp the tool starts
           (mpv's launcher script, the launcher's own yt-dlp child, the stream-error probe) runs with -I
           and only a short list of environment variables (PATH, HOME, language, TMPDIR, XDG folders,
           certificates, proxies, LC_*; constants._YTDLP_ENV_KEYS = ytdl_launcher.CHILD_ENV_KEYS).
           LD_*, DYLD_*, NODE_OPTIONS, BASH_ENV and the rest no longer reach it. Not -S for yt-dlp:
           with -c there is no entry file to check the start-up files, and yt-dlp is in those folders.
           The look-ahead helper had been kept on -P since 15.0.2 after a flaky speed test; -I -S
           starts as fast as -P (about 100 ms either way), and the speed test now runs without it.
    - SEC  (review L1) Look-ahead answers kept on disk (resolved-*.json) hold no cookies: every
           "cookies" field and Cookie header is taken out before saving (ytdl_launcher.without_cookies).
           With a login in use they last 30 minutes instead of 2 hours, and an answer dated in the
           future is never used. mpv-cookies.txt is unchanged: yt-dlp reads it for every track, and it
           is deleted with mpv's private folder.
    - SEC  (review L4) ffmpeg reads a library file only with the expected demuxers (-format_whitelist
           mov,matroska,ogg,mp3,flac,wav) when it re-tags it, writes a note into it, or re-encodes a
           download. A file that only claims to be audio, an ffconcat or HLS playlist named .m4a, is
           refused instead of followed. `convert` runs ffprobe with a whitelist of the formats it
           accepts, then gives ffmpeg exactly the demuxer ffprobe named.
    - SEC  (review L5) The launcher (`ytmusic`) refuses a .venv/bin that another account could change
           (it only warned), and follows .venv/bin/python to the real program: every link on the way
           must be yours or root's, and the program and its folder must be yours or root's and not
           writable by everyone. A group with other members that can write them gets a warning
           (Homebrew often makes its folders writable by the "admin" group).
    - SEC  (review I1) `update --check` and the window warn when the newest signed release on the
           update branch is more than 180 days old, or when none of its newest 20 commits is signed:
           someone controlling the network or the repository could keep serving an old, validly
           signed release (a freeze attack). Only a signed commit's date counts, so an unsigned commit
           dated today cannot hide an old release. `update --json` gives signed_age_days and stale.
    - CHG  (review I9) The code no longer cites "CVE-2026-123095", which could not be found in any CVE
           list. The messages describe the problem instead (mpv before 0.42.0 does not refuse control
           characters in ytdl_hook playlist entries). Skipping "description" in the launcher's answer
           check was checked against mpv's ytdl_hook.lua: it is only a tag, length-prefixed on the EDL
           path and set with mp.set_property otherwise; chapters never come from it.
    - SEC  (review I3) The Mac refuses a socket connection when macOS (LOCAL_PEERCRED) names another
           account on the other end of the mpv or downloader socket, and says so once per run. It only
           warned before. When macOS gives no answer the connection is allowed with a trace line, as
           every socket is in a folder only you can open (hardening._mac_peer_check).
    - SEC  (review L3) stress-mac.yml installs ruff, mypy and pip-audit from the committed
           requirements-dev-macos.lock with --require-hashes. It used to build the lock during the run,
           which only checked the downloaded files against themselves.
    - FIX  stress-mac.yml ran tests/stress_15_1_0.py, which no longer exists; it runs stress_15_1_2.py.
    - FIX  The window's popups for downloads, logins and sign-in (a download's question, Log out, Remove a
           profile, the sign-in and password prompts, Custom metadata) open 560 px wide and never larger than
           80 % of the screen. The question was one unwrapped line, so a long one (a track title, YouTube's
           reason, the login's name) opened a dialog over 2,000 px wide. The text now wraps, can be selected
           and copied, and scrolls past 40 % of the screen's height; long choices wrap too, and a list shows
           at most 8 of them before it scrolls (common.dialog_text, choice_list, fit_dialog).
    - TEST The stress test (tests/stress_15_1_2.py) checks this round's security fixes under load and with
           hostile input: C16-C19 fuzz what is kept of a yt-dlp answer (no cookie survives, at any depth),
           the 30-minute lifetime with a login, and the demuxer name ffmpeg is pinned to; G9-G12 run many
           yt-dlp children at once through the launcher's real code (each isolated, none sees a variable
           off the list) and the account check on a socket (the Mac refuses every other account, root
           included); H16-H25 run the `ytmusic` launcher against link chains, missing links and files or
           folders anyone can write, ffmpeg against real files and against playlists and streams posing as
           audio, and check the committed dev-tool lock and that stress-mac.yml installs from it. Its
           overview no longer lists test_14_desktop.py (Linux only) or "the mpv CVE guard". Offline and
           quick, 224 checks pass.
    - TEST tests/legacy/test_ytm_12_0_4.py recognises the mpv version warning by its advice ("Upgrade to
           mpv 0.42.0"), which both the old and the new wording share, not by the CVE number that was removed.
    - CHG  tools/lock_dev_tools.py and requirements-dev.in name the committed lock files (they named a
           launcher/lock/ folder and a `ytmusic launcher dev-tools` command that do not exist).
           tools/check_copies.py lists the new platform-only lock files.
    - TEST tests/test_15_1_2_review.py (46 checks; both stress runners run it) covers the podcast and
           wording fixes above and each security fix: the -I/-S flags and the short environment (run for real
           through the launcher), cookie-free kept answers and their lifetime, the ffmpeg whitelist
           (on real files when ffmpeg is installed), the launcher's Python checks (run with sh), and
           the stale-update warning, and that the popups above fit a
           1366 x 768 and an 800 x 600 screen (skipped without PySide6). test_14_fixes, test_14_state_safety and test_14_install expect
           the new flags and wording.
    - TEST test_14_macos.py section 11 expects another account to be refused.

## CHANGES IN 15.5.0 (over 15.4.6) — Settings Apply/Revert for overrides.toml; security review fixes

    - NEW  Settings dialog: Apply saves the oldest mpv and the Python
           version to overrides.toml. The new file is checked by the same
           loader before it replaces the old one, so a refused value never
           removes what was there. A Python version needs a local lock.
           Revert deletes overrides.toml. The local lock is never changed,
           so it is the list that comes back after an update.
    - SEC  Mac peer check: a socket is refused when macOS gives no answer.
           The self-check (G12) expects the same refusal.
    - SEC  Hook: a git commit is refused unless signing is on, the commit
           email is a GitHub no-reply address, and the command does not
           turn signing off. A git commit run inside sh -c, bash -c or eval
           is refused too. Squash merges of PRs (gh pr merge --squash,
           merge_method=squash) are refused.
    - FIX  The sign-in browser warning names Apple's signature check, not
           apt, snap or opt.
    - FIX  .DS_Store is no longer tracked (Finder rewrote it, which made
           the updater refuse a changed tracked file) and is ignored.
    - HELP The README says the stale-update warning is deliberate.
    - TEST tests/test_venv_folder.py: nothing runs a program from a
           top-level venv/ (the updater exempts its contents).
    - TOOL check_copies records the reason for each drift item and passes
           in full.

## CHANGES IN 15.4.6 (over 15.4.5) — faster first track, faster failure report, faster sign-in (from Linux 15.4.5)

- CHG   Release 15.4.6 is signed with the release key.

- CHG   A new mpv starts while the yt-dlp launcher is tested, instead of after; the test is now the whole
        wait (on Linux: the first mpv of a run answered in 0.33 to 0.47 s instead of 0.71 to 0.85 s, and a
        local track sounded 0.50 to 0.57 s into `play` instead of 0.78 to 0.96 s). If the test fails, that
        mpv is stopped and one with the yt-dlp program started, as before.
- CHG   The launcher is written with --ignore-config --no-plugin-dirs at once; the version its test
        prints decides whether that yt-dlp knows --no-plugin-dirs (yt-dlp 2025.03.21 and later). Only an
        older one makes the tool load yt-dlp's option parser (0.15 to 0.25 s), as every start did before.
        yt-dlp answers --version before it checks the other options, so the test alone could not tell.
- CHG   A track that fails is reported as soon as mpv has left it, not after 25 s per attempt (`play`,
        `play --no-keep-alive`, `queue play`): about 21 s instead of 89 s for three attempts, offline.
- CHG   The launcher hands a stream link to mpv at once when YouTube asks for no wait (yt-dlp's own
        rule); a wait it asks for (an ad) is kept, plus half a second, as before.
- CHG   Sign-in: yt-dlp's cookie reader is loaded while the browser window is open, so reading the
        login after you close it takes milliseconds instead of about 0.2 s.
- TEST  tests/test_speed_floor.py (run by the stress test in section J) checks each change and times each
        step against its floor, measured on the spot (Python loading yt-dlp).

## CHANGES IN 15.4.5 (over 15.4.4) — faster sign-in on a Mac

- CHG   Apple's signature checks (codesign, spctl) run once per sign-in, right before the chosen browser
        starts, instead of also when the menu is built. The menu opens at once and the wait is halved. A
        line now says the check is running. The flags are unchanged and no verdict is remembered.
- CHG   An app that fails the checks is therefore listed in the menu, and refused when picked (before,
        with `cookies user-browsers off`, it was left out with the reason).
- HELP  `help` for the Mac says when the checks run.

## CHANGES IN 15.4.4 (over 15.4.3) — playback works again (yt-dlp chooses the YouTube client); an update from a folder with a venv/ inside is no longer refused

- FIX   Streaming failed with "Requested format is not available" (three "did not start playing"
        retries, then mpv's error). mpv's yt-dlp was always told to use the android client
        (MPV_YTDL_OPTIONS default `player_client=android`). Current yt-dlp drops every android
        format that has no PO token, and skips that client altogether when a login is used, so
        nothing was left to play. The default is now `none`: yt-dlp picks its own clients, as it
        already did for downloads. MPV_YTDL_OPTIONS still forces a client when set.
- CHG   The playback failure hint says when MPV_YTDL_OPTIONS forces a client and how to undo it,
        and that yt-dlp only uses deno as its JavaScript runtime on its own. `help playback` and the
        MPV_YTDL_OPTIONS line in `help` describe the new default.
- TEST  tests/test_15_4_4_review.py section 12 checks the default, the raw options mpv gets and the hint.
- FIX   The update check let a top-level `.venv/` through its symlink check but not `venv/`, the name
        `python3 -m venv venv` gives, so a copy with one was refused ("venv/lib64 is a symlink";
        every Linux venv links lib64 to lib). Now `venv/` and `.venv/` at the top of the package
        folder are let through; what is inside them is not walked.
- SEC   The venv folder itself is still checked: a `venv/` or `.venv/` that is a symlink, belongs to
        another account or can be changed by one is refused (a `.venv` like that used to be skipped).
        A venv folder deeper in the tree, and every other link, is still refused.
- HELP  `help update` and the updates guide say which folders are excepted.
- TEST  test_updates.py section 3: eight checks for the venv rule (top-level let through, deeper
        refused, links elsewhere refused, a symlinked or writable venv refused).

## CHANGES IN 15.4.3 (over 15.4.2) — two test fixes for real Macs, no change to the program

- TEST  The live Keychain checks (test_14_macos.py section 9) run with your real home folder. With the
        test's throw-away HOME, macOS could not find the login Keychain: a write failed
        (PasswordSetError -60008) or a call hung.
- TEST  test_14_install.py 7n5 is a SKIP, not a failure, when this machine's own Python has folders
        others can change (the python.org Mac installer): the launcher is right to refuse there.

## CHANGES IN 15.4.2 (over 15.4.1) — installing from your own lock file, a guide to your own settings, a test race

    - FIX  Installing from your own lock (requirements.local.lock) failed when a library spells its version
           with a leading zero. The lock held yt-dlp's own spelling, 2026.12.06; `pip list` says 2026.12.6;
           install.py compared the two as text and stopped ("[MISMATCH] yt-dlp: locked 2026.12.06, installed
           2026.12.6"). install.py now compares versions in PEP 440's normal form (standard library only), and
           tools/lock_dependencies.py writes them as pip spells them and compares them as versions in --check.
           The project's own lock would have failed the same way the next time it was made with such a yt-dlp.
    - CHG  After `python tools/lock_dependencies.py --local` the tool names the next steps (chmod 600, then
           python3 install.py) instead of a plain pip command that skips install.py's checks.
    - HELP README.md and QUICK START.md: a new section, "Your own settings and lock file": what you can change
           (the two settings in overrides.toml, your own lock, environment variables) and why
           ytmusic_cli/constants.py is not the place; each step with the message it prints; how to make a lock
           for another Python (a temporary environment with that Python, then install.py --force); how to
           check the lock, when to make it again, and how to undo it.
    - TEST test_14_install 3d-3g and test_overrides 4: one release spelled two ways matches, another release is
           still reported, 21 spellings agree with pip's own library. Each check fails when its fix is removed.
           test_gdrive_auth 4k waits for the fake browser's replies (a slow CI Mac stopped the suite after 4j
           with no traceback), and a crash in its section 4 now shows its traceback.
           test_gdrive_retry 6q answered its upload questions at random, so it could skip them all before
           its 18 scripted failures were used and then fail after 20 s (2 runs in 5 here); it now
           answers retry while failures are left, then skip, so both answers still race.

## CHANGES IN 15.4.1 (over 15.1.3) — Google Drive upload on the Mac (Keychain), user overrides, secret redaction, a skip that could leave mpv silent, notes fix, faster commands

    The Mac copy catches up with the Linux copy's 15.4.0 and 15.4.1 (there was no Mac 15.4.0).

    - NEW  Google Drive upload. `gdrive login` / `status` / `logout` sign in with your own OAuth client
           (~/.config/ytmusic-cli/gdrive-client.json, private) and the drive.file permission only: the tool
           sees only files it uploaded. `gdrive upload PATH...` (--recursive, --remote-folder, --convert-to,
           --keep/--replace, --replace-remote, --allow-outside-library, --yes, --wait) and `gdrive folder`.
           Uploads run on downloader thread 4, one file at a time, resumable and checked by size and MD5.
    - NEW  The sign-in token is kept ONLY in the macOS Keychain (login keychain), as "secret:gdrive"
           under the same service as saved logins and through the same time-limited Keychain calls. No
           Keychain (a keyring library that would not use it, or a locked Keychain over SSH) means no
           Drive, never a file; the check runs before the browser opens.
    - NEW  `transfer` (--status / --log JOB / --stop): the same as `download --status/--log/--stop`, named
           for both directions; uploads show beside downloads there and on the window's Downloads page.
    - NEW  The window: a Google Drive row on the Logins page, a default Drive folder field in Settings,
           and Upload to Drive ... on the Downloads page (the same checks, list and question as the
           command; --yes and --wait stay terminal-only).
    - NEW  Failed uploads ask "retry or skip?" when the reason may pass (network, Drive, sign-in, a full
           Drive): one question per job, answered like a download question. Refused and stopped files are
           never asked about; the question is dropped after 6 hours or at a stop.
    - NEW  PRIVACY.md and TERMS.md: the privacy policy (with the upload feature's required disclosure)
           and the terms of use.
    - NEW  ~/.config/ytmusic-cli/overrides.toml and a local lock (requirements.local.in/.lock) for your
           own setup; every override in effect is reported by `download --status` and the self-check.
    - SEC  Upload guards (gdrive_files.py): links refused, only audio confirmed by ffprobe, file count and
           size capped, library-only unless allowed, and private folders refused even with
           --allow-outside-library. On a Mac that list adds ~/Library (Keychains, browser profiles,
           cookies, Mail), ~/.Trash, /System, /private/etc and /Library/Keychains.
    - SEC  `--replace` moves originals to the Trash (~/.Trash), never deletes them. A file on another drive
           than your home folder is kept (and the report says so); macOS's Put Back does not apply to
           files the tool moved.
    - SEC  .gitignore keeps gdrive-client.json and client_secret*.json out of the repository.
    - SEC  Trace output, job logs and reports redact secrets; tests/test_secrets_redaction.py plants fake
           secrets and scans every output for them. Tokens never travel over the downloader's socket.
    - FIX  Skipping a track in its first ~50 ms could leave mpv on the next track without playing it.
           skip() and back() now let the current track play 0.1 s first, waiting at most 0.25 s.
    - FIX  Notes: a change made elsewhere in the same millisecond as your last save went unnoticed, so a
           save could replace it. Each save's stamp is now at least 1 ms after the note's last one.
    - FIX  tools/bump_version.py renames suffixed test files (test_X_Y_Z_sync.py) with their mentions.
    - FIX  tools/check_copies.py compares only the files git counts.
    - CHG  Faster commands: the ./ytmusic launcher checks its paths together (fewer helper programs), the
           queue's library folder is resolved once per read, and later.py is loaded only for --hours.
    - CHG  ytmusic_cli/download_requests.py: the checks of a socket request moved out of background.py.
    - CHG  The saved-login help now says the Keychain (it said "desktop keyring").
    - CHG  Every function has type annotations; ruff and mypy are clean.
    - TEST Offline Drive suites against an in-memory FakeDrive (test_gdrive_auth/files/upload/replace/
           window/retry), test_overrides and test_secrets_redaction, all run by the self-check; the same
           files as the Linux copy. tests/test_keychain_secrets.py (Mac only) checks the Keychain branch
           of the named-secret API with a stand-in Keychain; test_gdrive_replace checks the Mac Trash.
           A real Drive sign-in and upload on a Mac have not been run by these tests.

## CHANGES IN 15.1.3 (over 15.1.2) — a version bump only: no code change

    - CHG  The version number went from 15.1.2 to 15.1.3 and nothing else changed: the launcher
           (15.1.3_Mac.py), tests/stress_15_1_3.py and tests/test_15_1_3*.py were renamed, and the version
           text in the docs, install.py, pyproject.toml, requirements.in and the check tools was updated.
           The only edits in ytmusic_cli/ are the version strings and the test names quoted in comments.

## CHANGES IN 15.1.2 (over 15.1.1) — the Linux copy's review fixes: no-overwrite restores, --json never asks

    - SEC  Putting a file back never overwrites one that took its name in the meantime. 15.1.1 fixed the
           sweep's backup restore only, and its last resort (no exclusive rename on the drive) still checked
           the name and then renamed. Now the sweep, the undo of a download (library_moves._put_back) and a
           notes-bundle import all move with state_files._move_no_replace: renamex_np RENAME_EXCL on a Mac
           (renameat2 RENAME_NOREPLACE on Linux), else a hard link, else an O_EXCL placeholder. The new file stays.
    - SEC  The update signature check from 15.1.1 is the shared one (updates._signed_by_listed_key): any
           gpgsig* header other than one ssh signature is refused, and gpg.program, gpg.openpgp.program and
           gpg.x509.program are /dev/null.
    - FIX  `queue add --kind podcast --json` no longer shows the "which episodes first" menu (nor the album
           gaps menu) at a terminal: --json never asks, as documented.
    - FIX  Trace lines (YTMUSIC_TRACE) for note copies and the episode show lookup name the kind and a count,
           never an ID or file name.
    - HELP `help queue` lists --kind podcast and --order. Stale docstrings, "Called by" lines and window
           tooltips now name podcasts and episodes; the shortcuts list says double-click opens an album.
           parse_version's docstring example is a fixed version, so a version bump no longer breaks it.
    - TEST An OpenPGP-signed release (a real key in your keyring) is refused; every no-overwrite step is
           tested with a file racing for the name; episode IDs without digits, searched episodes, --json.

## CHANGES IN 15.1.1 (over 15.1.0) — review fixes: update signatures are ssh-only; podcast episodes by ID and show

    - SEC  An update had to be signed by a key in update-signers, but git chose how
           to check a signature from the signature itself: an OpenPGP or X.509
           signature was checked by gpg/gpgsm against your own keyring, and a key
           merely imported there (trust unknown) passed. The update's git now runs
           with gpg.program and gpg.x509.program set to /usr/bin/false and
           gpg.minTrustLevel=fully, and a commit whose signature header is not an
           ssh signature is refused before git is asked (_Git.signed_by_known_key).
    - FIX  The `ytmusic` launcher is executable in git again (15.1.0 committed it
           as 644, so a fresh clone said "Permission denied").
    - FIX  An episode ID (MPED + an 11-character video ID) with no digit or "_" in
           it, about 1 in 8, was taken as search words by `queue add`, `download`
           and the window's search box. Episode and MPSP podcast IDs are now always
           read as IDs.
    - FIX  `song`, `lyrics`, `related` and the window's Browse lookup accept an
           MPED... episode ID: the prefix is removed in one place
           (hardening.episode_video_id / extract_video_id) instead of by each caller.
    - FIX  A single episode downloaded as a song was filed under the channel's name
           (the page's "author"), not the show's, so one show could end up in two
           folders. The show is now looked up from the episode's page
           (YouTubeMusic.episode_show), the same album `download --kind podcast`
           gives it; the window's episode view names the show the same way.
    - FIX  `search --kind episodes` then `download --use-last` (or --from-cache)
           saved the episode as a song; it now goes under Podcasts/<show>/.
    - FIX  The leftover sweep restored a backup with a hard link only, which fails on
           drives without hard links (exFAT, FAT32, many SMB shares): the track
           stayed hidden and every sweep failed again. It now falls back to an
           exclusive rename (renamex_np RENAME_EXCL on a Mac), still never
           overwriting a file that took the name since.
    - FIX  A note's link counts as a podcast only when its path is /podcast/...
           (a "/podcast/" in a query or fragment no longer does), and a podcast's
           note key drops the MPSP prefix, as its docstring said, so one show has
           one key.
    - TEST tests/test_updates.py: a commit with an OpenPGP signature header is
           refused, and the update's git cannot start gpg or gpgsm.

## CHANGES IN 15.1.0 (over 15.0.2) — podcasts and episodes

    - NEW  Podcasts and episodes work like songs and albums. `search --kind
           podcasts|episodes`, and a podcast page link (music.youtube.com/podcast/...)
           or an MPSP.../MPED... ID, are understood. `podcast ID_OR_URL` lists a
           show and its episodes; the window's Listen and Browse pages show them,
           play an episode, and open a podcast like an album.
    - NEW  `queue add --kind podcast` and `download --kind podcast` take a whole show.
           `queue add` asks which episodes go first (newest or oldest; the window
           asks with a dialog); `--order newest|oldest` answers it, and with no one
           to ask (a script, --json) the newest go first, with a note on stderr.
           "oldest" looks at the newest 500 episodes at most.
    - NEW  Downloaded episodes are saved as <library>/Podcasts/<Show>/<title> [<id>].<ext>;
           the show is the album tag, the host the artist tag. The folder name is
           fixed in the program, never taken from YouTube's data. An episode's
           own link or ID downloaded as a song goes there too.
    - NEW  Copy ID / Copy link work for podcasts and episodes, and notes can be
           written on both (an episode's note is its song note). `mpv` cannot stream a
           whole podcast, so `play` points to `queue add --kind podcast`.
    - CHG  Queue and download kinds are now song, album, playlist, podcast. An older
           version that reads a "podcast" note drops it when it saves.

## CHANGES IN 15.0.2 (over 15.0.1) — hardening from the second review: input checks, file reads, Mac Keychain and links, threads

    - SEC  Input checks that matched a trailing new line are fixed (a `$` in a pattern
           also matches before a final new line); they now use `\Z`, so text with a
           line break at the end is refused. Applied in 13 places.
    - SEC  Process checks: a process number of 0 or less is never signalled, and a
           number too large for the system is treated as gone, not raised as an error.
    - SEC  Cookie files over 1 MB are refused, as the copied profile limit already was.
    - SEC  Private files are opened without following links and without blocking
           (O_NOFOLLOW, O_NONBLOCK); only regular files are accepted, and the mode is set
           to 0600 on the open file itself.
    - SEC  On a Mac the Keychain backend must be exactly the macOS backend module; a
           module that only starts with that name is refused.
    - SEC  On a Mac a system tool reached through a link is accepted only when the link
           belongs to root; a link made by another account is refused.
    - FIX  Ctrl-C during parallel downloads cancels the tracks still waiting in the queue
           (the pool stops taking new work).
    - FIX  Terminal notes from a background job are cleaned of secrets before they print.
    - FIX  Leftover index temporary files (.yt-index-*.json) from an interrupted run are
           removed at start-up, the same as the other temporary files.
    - CHG  REVIEW.md is listed in .gitignore; it holds local review notes, not program code.
    - CHG  Docstrings for the keyring and gpg helpers now say what they actually do
           (the password is held only for one unlock or seal).
    - TEST Regression tests for each item above in tests/test_14_review_fixes.py, and a
           fix to the test that copies the project (a symlink loop in a scratch folder no
           longer stops the copy; links are copied, not followed).
    - CHG  download.py (1,358 lines, over the 1,300-line limit) was split into four
           modules. Code is moved, not changed: all 49 functions and classes are
           identical in code (checked by syntax tree).
             download.py        the per-track steps and download_tracks
             ytdlp_run.py       running yt-dlp, ffmpeg and the version checks
             library_moves.py   moving files into the library, and undoing a move
             download_types.py  TrackTask, Question and the result tuples
           Importers (cli, services, convert, commands_download, background, ytmusic_api,
           playback) and the module map in __init__.py were updated; the tests that
           replace a name now replace it in the module that uses it. No command, option
           or message changed.
    - CHG  Every function in the command-line package and the window (875 and 382 on
           Mac) now has a "Called by:" line that names a real caller, checked by the
           self-check. Six unused SearchPanel methods were removed.
    - FIX  An index or saved queue that cannot be read is never written over. Before,
           `.yt-index.json` (or `.yt-queue.json`) that was too big (over 10 MB), cut off by a
           crash or hit by a passing read error was treated as empty, and the next download
           saved a file with ONE entry: 300 tracks became 1, with no warning. Now a file that
           exists but cannot be read is left exactly as it is and the change is reported as not
           saved; a file that is not valid JSON is kept as <name>.damaged-<time>-<pid> and a
           new one is started, with a warning that names the kept file. The index may now be
           64 MB (about 240,000 tracks).
    - FIX  The leftover sweep judged a replace-backup by its modification time, which a rename
           keeps: the backup of a month-old track looked a month old the moment it was made, so
           a second copy of the tool could put it back (duplicate files) or delete it while a
           Replace was still in progress. It now uses the later of the modification and the
           change time.
    - FIX  `.owner-<pid>.list` files left by a crashed process (opened logins) were never swept
           when the number was 0, too large for the system, or had since been given to another
           program. Both cases are swept now, and each list records when its process started,
           so a reused number is told apart from the real owner.
    - SEC  install.py passes --only-binary=:all: to pip. The lock file's libraries all have
           wheels; pip can no longer build one from source and fetch unhashed build tools on
           the way.
    - CHG  `pytest tests/` no longer crashes: tests/conftest.py starts each test_*.py as its
           own program and passes when it exits 0.
    - CHG  Two "Called by" lines on __str__ (models.py, updates.py) named callers that do not
           mention it; the stress check caught this.
    - FIX  A refused start-up check (a folder another account can change) or Ctrl-C during
           it ended in a traceback; it now prints one line (exit 1) or "Cancelled." (exit 130),
           like every other error.
    - FIX  A login question left waiting for a track that a finished download had meanwhile
           put in the library stopped that track with "internal error: no such answer"; the
           file is now kept.
    - FIX  Convert in Replace mode left the library index and the saved queue pointing at the
           deleted original when the folder was reached through a link or in another letter
           case (APFS). The entries are now found by the file itself and keep their own
           spelling.
    - CHG  The library index, the saved queue and the last-search file are written by one
           shared routine that also flushes the file and its folder to disk before the swap,
           so a power cut cannot bring back an empty file (which was then read as "no
           downloads"). A failed write leaves no temporary file.
    - SEC  Mac: decrypting a saved login for yt-dlp or mpv now says (once a
           day) that the copy is on disk and FileVault is off or cannot be
           checked, as the keyring login already did; before, this path was
           silent. The comments and the "WHAT IS DIFFERENT ON A MAC" help
           no longer claim the copy never reaches a disk. Opened logins
           that a crashed run left behind are deleted at the start of every
           command, not only when the window opens; the sweep makes no
           folder and prints nothing when there is nothing to sweep.
    - CHG  tools/check_copies.py ignores REVIEW.md (a git-ignored scratch file
           that only one copy has); it was listed as a difference between
           copies, which failed when only one copy had it.
    - DOC  updates/staged-mac-ram-disk-for-logins.md: the idea of keeping
           opened logins on a RAM disk on a Mac (so they never reach the
           disk), what must be tested on a real Mac first, and the stricter
           option held in reserve. Not built; the FileVault warning stays.
    - SEC  Python's own start-up files (.pth, sitecustomize.* and
           usercustomize.* in the private environment's site-packages) can
           no longer run before the program's checks. The launcher starts
           Python with -I -S (isolated; no site-packages, no start-up
           files yet). The entry file then checks every site-packages
           folder Python would add (the environment's, the user's if
           enabled, the system's if pyvenv.cfg says so) and those files:
           one that others can change is REFUSED, by name, before it ran.
           Only then does it call site.main(), which adds the folders and
           runs the files. Before, this was only a warning from the launcher
           (.venv/bin still is). `./ytmusic selfcheck`, which must start
           Python normally, refuses those files in the shell first, and
           refuses a tests/ folder (or self-check script) that others can
           change, as it does for the entry file.
    - SEC  mpv's yt-dlp launcher now gives the real yt-dlp 90 seconds (constants._YTDLP_RESOLVE_TIMEOUT) to
           answer for one link. After that it kills yt-dlp AND everything yt-dlp started (it runs in its own
           process group, so a JavaScript helper does not stay behind), prints one line on stderr that mpv's log
           shows, and exits 124 with no output. Before, a yt-dlp that stalled kept mpv, or the look-ahead
           helper, waiting for ever. Ctrl-C or a signal while it waits stops the group too.
    - CHG  The launcher moved from a 214-line string in constants.py to a real file, ytmusic_cli/ytdl_launcher.py,
           so ruff and mypy check it (mypy found one wrong type in it at once) and every function has a
           description and "Called by" line. tool_commands._ytdl_launcher_source() reads the file and fills in
           its five SET-BY-LOADER lines; a missing or doubled line, or an unreadable file, stops with an
           error instead of using a launcher with the wrong settings. The program mpv runs is the same.
    - FIX  The call budget (Subprocesses/yt_tracker.py) is now counted under the file lock, BEFORE the call.
           record_endpoint_call takes the lock, reads the file afresh and writes the call in at once; commit
           only forgets that it could be taken back, and abort removes it. Before, each program checked only
           the file as it was and its own in-flight calls, so the window, a terminal and the downloader could
           all pass the check at 89 of the 90 allowed searches (in the new test, twelve programs starting at 80 searches
           all passed; now exactly 10 do, the 90-search limit). A program that dies mid-call leaves the call counted, the safe side.
    - FIX  Budget file problems are no longer silent. A file that cannot be written or read is said on stderr
           (once per cause, not before every call), and while it cannot be written the calls are counted in
           memory instead of being erased by the next read of the older file (before: the count stayed at 1
           however many calls were made). The "budget" numbers now include calls other programs have in flight.
    - SEC  The call budget is stricter. Every request is counted, a retry as much as the first try (up to 3
           per call; before, one reservation covered all three), and a request that failed, or that Ctrl-C
           stopped, stays counted because YouTube may have received it (before, it was given back). A retry
           the budget refuses is not made, and its error names the failure that caused it. The safety buffer
           is 90% of each limit instead of 95% (the hard limit is unchanged; 90 searches per hour, not 95).
    - SEC  The leftover sweep (library_moves.sweep_leftovers) only touches what you own: an old .yt-staging-*
           folder, retag copy, index temp file or backup made by another account is left, and the log says so.
           Putting a backup back no longer checks the name and then overwrites: it hard-links the backup to the
           original name, which fails if a new file took that name in between (the new file stays; the backup is
           deleted). A file system without hard links leaves the backup and says "could not clean up".
    - SEC  A notes bundle can no longer name a track path with a hidden part (".x") or one of the tool's own
           temporary names (.yt-staging-*, backups, *.retag.* and *.notetag.* copies), on export or import.
    - SEC  One job's login can no longer reach another job's mpv, or be deleted under it (window: several jobs run
           at once). The login handed to a new mpv is held for the thread that starts it (cookie_files._login_setting),
           not put into the process environment, where another job could read it or put back a stale value. The opened-login
           files are deleted at the end of a job only if that job's thread opened them (the window closing still deletes all).
           A typed password (`cookies encrypt-old`) is handed only to the thread that holds it, another thread cannot wipe
           it, and a second holder waits for the first.
    - SEC  The Python programs started around mpv (yt-dlp's launcher script, our own yt-dlp calls, the launcher
           program's yt-dlp child) start with -P, as the look-ahead helper does: with -c Python would otherwise put
           the current folder first on the search path. `./ytmusic selfcheck` starts the stress script with -P too.
    - FIX  A kept-alive mpv that is still starting is no longer stopped by another command's cleanup. A new mpv
           may take up to 20 s to make its socket (a first start on a Mac), and until then it is not yet remembered
           as the live session, so its age was its only protection, and that was 15 s. The age floor is now the
           socket wait plus 10 s (30 s), worked out from one named number (_MPV_SOCKET_WAIT) so the two cannot drift
           apart. A truly stray mpv now lingers 30 s before it is stopped instead of 15 s.
    - CHG  The version is written once. ytmusic_cli/__init__.py imports __version__ from constants.py (it held
           its own copy), and constants._ENTRY_NAME is f"{__version__}.py" (it was a third copy). tools/
           bump_version.py checks both rules after a bump, so a hand edit cannot make `ytmusic_cli.__version__`
           differ from what --version prints.
    - NEW  tests/test_14_tracker.py: twelve programs and twelve threads at once against one budget file, the
           limits, a file that cannot be written, and a damaged file.
    - SEC  The background downloader starts Python with -I, so no PYTHON*
           variable and no user folder can steer it. The look-ahead helper
           keeps -P: given -I as well, the speed test's "skip: the next
           track is playing" check failed in 2 of 7 runs on one laptop
           (and in none without the helper), so it was put back until the
           cause is understood.
    - SEC  The optional tracker's __pycache__ folder is checked like the
           tracker file: byte-code that others can change stops it loading.
    - SEC  A library that is a namespace package (jaraco) had no files of its
           own and was skipped by the library check; every folder of it is
           checked now.
    - SEC  Mac: keyring (with jaraco and more_itertools) and psutil are
           checked before they are first loaded, like the other libraries.
           A psutil that others can change is not used, and this is said
           once a day.
    - CHG  The safe-save routines (flushed atomic write, the "never write
           over a file that could not be read" rule, the same-file test)
           moved from storage.py to the new module state_files.py, so no
           module is over 1,300 lines (the Mac storage.py had grown to
           1,327; the stress check R4 warned). Nothing else changed.
    - CHG  The stress test runs tests/test_14_state_safety.py (section U);
           the Linux copy's section U was still labelled 15.0.1.
    - TEST tests/test_14_state_safety.py (new): an unreadable or damaged index and queue, a
           45,000-entry index, a backup made by a rename, and the sweep of lists left by
           process 0, an impossible process and a reused process number. test_14_interrupts.py
           now makes its old and recent leftovers a moment apart (a test cannot set a change
           time); test_14_logins.py allows the start= line in an owner list.
           It also covers the library, launcher, helper-flag and tracker
           checks, the start-up sweep of opened logins, the Mac FileVault
           warning, the start-up errors, the parked login answer, Convert
           Replace through a link, and the flushed writes.

## CHANGES IN 15.0.1 (over 15.0.0) — fixes from the code review: login copies, Python 3.14 only, queue and downloader state, child processes

- SEC  An opened (decrypted) login is only copied into the private folder ($XDG_RUNTIME_DIR, or the
      per-user temp folder on a Mac). Without one (ssh, cron) the command is refused with a clear message instead of
      falling back to ~/.cache. A plain cookies.txt may still be copied there (it is already plain text).
      Copies are named run-<pid>-<hex>.txt; those of dead processes (and old-format ones over an hour old) are
      deleted before a new copy is made and by `cookies logout`.
- SEC  The launcher starts Python with -P and checks .venv/pyvenv.cfg like the other files it runs; the entry file
      adds its folder to the END of sys.path, so a file planted in the current folder is never imported first.
      The launcher also refuses a package that a GROUP with other members can write to (your own private group,
      which Ubuntu gives every user, is fine); with no `getent` to find out (a Mac) a group-writable file is refused.
- SEC  The temporary files ffmpeg writes (retag, note tags) get unpredictable names and ffmpeg is told never to
      overwrite (-n), so a link planted at a guessable name is never written through.
- SEC  Two downloads of one title that finish together can no longer replace each other: the target name is
      reserved with O_EXCL (Title.m4a, Title (2).m4a, ...).
- CHG  Installer: Python 3.14 only (the version the lock was built with) and any Mac CPU (the CPU check applies to Linux only); a .venv built with another Python is refused; pip is no longer upgraded (the pip that comes with
      Python checks the hashes). requirements.lock was regenerated from a clean 3.14 environment (same pins).
- FIX  `queue remove` in the window removes the track you selected, and edits mpv's playlist only when it holds
      exactly the queue it removed from. `Play queue` after an added track follows the refreshed links. A queue
      refresh matches by video ID, not position.
- FIX  A download job report that could not be written is kept and retried, and `download --status` warns about it.
      `download --stop` with questions waiting reports them as dropped, not as parked.
- FIX  Child processes (the downloader, the look-ahead helper) are collected when they end, mpv's stderr pipe and the
      stale-socket probe are closed, a tracker that fails in an unexpected way is reported (the call is not made), a
      tracker file missing required names is not loaded, the list of opened logins is guarded against threads,
      closing the window waits for its background jobs, and a job that raises SystemExit no longer leaves the window busy.
- FIX  Mac: Homebrew's programs (mpv, ffmpeg, gpg ...) are links into its Cellar, and the tool refused every link, so it
      could not find gpg at all. A link is now accepted when it is ours or root's, the folders on the way to it are safe
      (nobody else can repoint it), and the file it leads to passes the full rule. Found by the first run on GitHub's Macs.
- CHG  Tests: bare `assert` statements in the harness became must(), so `python -O` cannot skip them.
      tests/test_14_review_fixes.py covers all of the above.

## CHANGES IN 15.0.0 (over 14.4.9) — right-click Copy ID / Copy link, the format converter, the version helper

- NEW  Right-click Copy ID / Copy link on every search or browse result, queue track, and the heading of an
      album or playlist (ytmusic_gui/copy_menu.py). Ctrl+Shift+C / Ctrl+Shift+L do the same for the selected row.
- SEC  Only an ID of the right shape for its kind is copied (letters, digits, - and _, checked with fullmatch, so a
      line break, hidden character or look-alike letter is refused); the link is built from the ID, never taken from
      the row; the clipboard is read back, and every failure is reported, never silent. A playlist's VL prefix is
      dropped. tests/test_14_copy.py (81 checks) covers this with real Qt.
- NEW  Convert: `convert FILE_OR_FOLDER ... --format F [--quality Q] [--sample-rate R] [--channels C] [--recursive]
      [--keep | --replace] [--default-mode keep|replace] [--yes]` and a Convert page in the window (ytmusic_cli/convert.py,
      commands_convert.py, ytmusic_gui/convert_panel.py). The new file goes beside the original; Replace deletes the
      original only after the new file is checked (right codec, about the same length) and moves the library, queue and
      note along with it. Keep / Replace is a saved choice (default Keep); the window and a script both ask before
      Replace (a script needs --yes). Runs on its own background runner, so the queue and player are never held up.
- SEC  Converting never uses a shell; ffmpeg and ffprobe come from trusted folders with a safe environment, files are
      opened as file: paths only (no network, no playlists), every option comes from a fixed table, work happens in a
      private temp file that is renamed into place (never over an existing file), limits apply to size, length and
      file count, and links are never followed. tests/test_14_convert.py and test_14_convert_gui.py cover it.
- CHG  Downloads: format and quality are described as preferences, not guarantees (YouTube decides what it
      offers). `download` no longer takes --sample-rate, --channels, --default-sample-rate or --default-channels,
      and the Downloads page has one quality box (not three): they live on Convert, which changes a file you
      already have. The old options still parse and are refused with a sentence that names `convert`. Saved 14.x
      sample-rate/channel settings are ignored. `download --default-quality` and Make default are unchanged.
- SEC  Convert hardening: ffmpeg is capped on output length (-t) and size (-fs), so a file that lies about its
      length cannot fill the disk; a source that changes while it is looked at is not converted; links to folders
      are reported; one folder argument stops after 200,000 entries. A reaper deletes unfinished `.<hex>.converting.<fmt>`
      files (exact name, ordinary file, yours, not written to for an hour) before converting in that folder, and the
      library cleanup does the same after 6 hours; every deletion is reported.
- CHG  Playing a song now puts it in the saved queue too (window double-click and Play button, and
      `play`): right after the track playing now in mpv's playlist and in the queue alike, so it plays next
      and shows on the Queue page; first when nothing is playing or the track playing is not in the queue.
      A repeat is added again. The track is added only once mpv accepted it; a queue that cannot be saved is
      reported (the track still plays). `play --no-queue` keeps the old play-only behavior; `--json` gains
      outcome, queued_at, queue_size, queue_problem (printed after the track started).
      The window has the same choice under Play in "More options" (only play, do not add it to the queue).
      tests/test_14_play_queue.py (real mpv) covers it.
- SEC  Convert takes a lock on the file it works on (flock on the file itself, so there is no lock file to
      go stale): a second `convert`, or the window, meeting the same file skips it with a sentence instead of
      racing it. The system drops the lock when a process ends, even if it is killed. A drive that cannot lock
      is reported once and the conversion goes on.
- CHG  Cleanup of older-version compatibility: the downloader takes one request, `add2`, and a track must carry
      `audio_quality`; the old answer words "skip", "retag" and "keep" are gone (use "nothing" and "youtube").
      A downloader still running from before the update says so and asks for `download --stop`.
- FIX  A mistyped `~name` (a user that does not exist) in --outdir, a cookie folder, an auth/key file or a file
      given to `convert` crashed with a traceback (RuntimeError from Path.expanduser); it is now a sentence
      (hardening._expand_user). A file name ending in a newline could match the temporary-name pattern (`$`); it now
      needs an exact match.
- NEW  tests/test_14_convert_harden.py (89 checks: reaper, caps, swapped files, hostile names, junk files, a real
      Stop, SIGKILL then reaper, three processes on one folder) and Convert checks in the stress file (B, C, U).
- NEW  tools/bump_version.py NEW_VERSION changes the version name wherever it is the current version (the
      launcher and test file names, the code, the README and docstrings), adds an empty CHANGELOG section, and leaves
      history alone. --dry-run shows the plan first; if its own checks fail it puts everything back.
      tests/test_14_bump.py checks it on throwaway git copies.

## CHANGES IN 14.4.9 (over 14.4.8) — first-time install and updates from git, the window quick start, drift checks

- NEW  install.py sets up the private .venv (Linux and macOS): checks the system programs,
      Python 3.14 or newer, the hash-locked libraries, their versions and `pip check`.
      Options: --check, --force, --selfcheck. Safe to run again.
- NEW  The ytmusic launcher runs the entry file for your system and routes `selfcheck`.
- NEW  (Mac) install.py --app writes "YouTube Music CLI.app" into ~/Applications, with no
      developer account: a shell program that starts the window through this folder's launcher,
      errors go to ~/Library/Logs/ytmusic-cli-app.log, and a missing setup shows a dialog.
      --remove-app deletes only a bundle this tool wrote (identified by its bundle identifier).
      Not yet tested on a real Mac: see the note in QUICK START.md.
- NEW  README.md and QUICK START.md: install, first commands, the window (GUI), updating from
      git, removal and troubleshooting.
- NEW  tools/check_docs.py checks the guides and help text against the code: version numbers,
      launcher and file names, commands, install options, minimum mpv and Python, and stale
      wording. tests/test_14_docs.py checks the checker itself.
- FIX  The window's missing-PySide6 message points to install.py instead of a pip command.
- FIX  The guides said a Python other than 3.14 is refused; 3.14 or newer is accepted.
- CHG  Version 14.4.9: the launcher is 14.4.9_Mac.py, the self-check is tests/stress_14_4_9.py,
      and the tests are named test_14_4_9.py. Nothing else in the program changed behaviour.
- FIX  tools/check_docs.py: type annotations that mypy rejected (the minimum-version tuples).
- HELP help shows the install, updates from git and (Linux) the application menu entry.
- CHG  Internal, no change in behaviour: one shared _ui() (constants.py; hardening.py imports it) and one
      shared theme-change handler for the sidebar and player bar (ThemedWidget in ytmusic_gui/common.py).
- CHG  Internal, no change in behaviour: the window's icons are drawn from one table of names and
      drawing functions (ytmusic_gui/icons.py). Every icon was checked pixel for pixel against the old drawing.

## CHANGES IN 14.4.8 (over 14.4.7) — a refused stream link is explained for the track it hit; "Called by" lines checked; help shows the real version

Version 14.4.8 is the next release after 14.4.7 (see VERSIONING.md).

- NEW  A track whose stream link yt-dlp's safety check refused is now marked in `queue list`, `queue list --watch`,
       `queue list --json` ("refused": video ID to reason) and the window's queue: "(skipped: YouTube's stream link
       failed the safety check. Updating yt-dlp usually fixes it.)". Before, the reason appeared only when
       playback failed right at the start; a refusal on track 5 of a running queue left no trace. The track
       playing now is never marked, because it plays. mpv skips a refused track by itself; nothing retries it.
- NEW  `queue list --refusals` prints the saved log of refused links (age, link, the check's own wording). The log
       is `.yt-refusals.jsonl` in the library folder, private (0600), written whole through a temporary file,
       and keeps the newest 200. A log that cannot be written gives one warning per run, never a silent skip.
- CHG  The launcher mpv runs (text in constants.py) now appends each refusal, with the track's link, to
       `ytdl-refusals.jsonl` in mpv's own private folder (capped at 64 KiB, 0600, never through a symlink). The
       existing `ytdl-refusal.json` (the latest one) is written as before. Everything read back from those files
       is checked for type, clamped and size-limited; a bad line is skipped, never trusted. New module:
       ytmusic_cli/refusal_log.py (identical in both copies).
- FIX  `help` (the overview) said "version 14.3.2". It now shows the running version. About ten more version tags
       ("(14.1.2)", "(14.4.2)" ...) are gone from help topics, option help, tooltips and docstrings: they meant
       nothing to a user, and this change log keeps the history.
- CHG  Stale "Called by" lines (about 90, mostly pointing at functions that the 14.4.5 and 14.4.7 splits emptied) are
       corrected from the real call sites; where a name could not be traced reliably (a generic method name) the
       line was removed rather than guessed. A new check, R7, fails the run if a "Called by" line names a function
       that is gone or no longer mentions the function it is listed for.
- NEW  29 checks in tests/test_14_fixes.py (section 13, including the symlink and bad-time cases) and two in tests/test_14_gui.py; R7 in the self-check.

## CHANGES IN 14.4.7 (over 14.4.6) — the five most complex functions split; five broad handlers narrowed; a clearer start-up warning

Version 14.4.7 is the next release after 14.4.6 (see VERSIONING.md). Nothing a user can do changes,
except one warning line that now names its real cause.

- CHG  Five of the most complex functions are split into short ones with the same behaviour (McCabe
       complexity before to after): `_download_once` 30 to 12, `_reap_orphan_mpv` 18 to 9, `_complete_album` 21 to 9,
       `find_album_track` 19 to 12 and `_watch_queue` 19 to 11. Each was compared with the 14.4.6
       code on generated cases (results, messages, files and options passed to yt-dlp identical);
       the process cleanup was also compared with real throw-away processes on Linux. The comparison
       scripts were throw-away and are not part of the program.
- FIX  A refused --outdir (for example /tmp/music, or /) made the start-up say "could not check the saved
       queue (YTMusicWrapperError)". It now says that the saved queue was not checked and names the
       folder problem; the command still reports the same error and stops.
- CHG  Five broad handlers now catch only the failures they expect, so a real bug there is no longer
       swallowed: the three `quit()` calls on mpv (YTMusicWrapperError), stopping an mpv that failed to
       start (OSError, TimeoutExpired) and the switch to UTF-8 output (OSError, ValueError). The others stay
       broad on purpose, each with its reason on its line.
- NEW  Six checks in tests/test_14_fixes.py (sections 11 and 12); three of them fail on the 14.4.6 code.

## CHANGES IN 14.4.6 (over 14.4.5) — broad exception handlers audited; two downloader faults fixed

Version 14.4.6 is the next release after 14.4.5 (see VERSIONING.md). It audits every broad `except`
(`Exception` or `BaseException`); nothing else changes.

- FIX  `DownloaderSession._run_entry`: if saving a report or parking a question crashed, the track was
       never counted, so its batch never finished and its report was never written. The track is now
       counted as failed ("internal error (OSError)"), and a crash after it was counted is passed on
       without counting it twice.
- FIX  `DownloaderSession._question_thread`: a question that crashed left its job showing "waiting for
       your answer" for good. The job is now told it failed, and if that report cannot be saved the
       thread still carries on.
- FIX  A saved queue that cannot be checked at start was ignored unless YTMUSIC_DEBUG was set. It now
       prints one warning line with the error type (no paths); the command still runs.
- CHG  A crashed track download ("unexpected error (KeyError): ...") and the sign-in cookie reader now
       name the error's type; the sign-in reader also leaves a trace line.
- NEW  Readability check R1: every `except Exception` or `except BaseException` must re-raise or carry
       `# noqa: BLE001 - reason` on its line. Each remaining broad handler now has one.
- NEW  Eight checks in tests/test_14_fixes.py (section 11); six fail on the 14.4.5 code.

## CHANGES IN 14.4.5 (over 14.4.4) — a command to install the self-check's tools; three long pieces of code split

Version 14.4.5 is the next release after 14.4.4 (see VERSIONING.md). One new launcher command, and
code moved into smaller files. Nothing the program does changes.

- NEW  `./ytmusic launcher dev-tools` installs ruff, mypy and pip-audit (what the self-check's A40,
       A41 and H12 use) into the tool's own runtime, pinned with file hashes from
       `launcher/lock/dev-<platform>.txt` (made by `tools/lock_dev_tools.py` from
       `requirements-dev.in`). It never changes a library the tool itself uses, installs only wheels,
       and is safe to repeat. The self-check's "not installed" notices now name the tool's own Python
       and this command.
- CHG  Two long pieces of code are split; nothing they do changes. `_cmd_download` (131 lines) is now
       a short step list calling four named helpers (`_save_new_defaults`, `_fill_and_check_encoding`,
       `_download_in_background`, `_download_and_wait`). The album lookup and gap-filling code (10
       functions, 372 lines) moved from `commands_queue.py` into the new `commands_album.py`
       (`commands_queue.py` 1,351 -> 980 lines). The moved functions are character-for-character
       the same; tests that replaced a name inside `commands_queue` now replace it in `commands_album`.
- CHG  `hardening.py` is split. The code that decides how yt-dlp and mpv are started (which programs
       are trusted, refusing config files the tool did not write, their options and arguments, and
       cleaning a search query or link before they see it: 16 functions) moved into the new
       `tool_commands.py`. It builds on `hardening.py` and never the other way round, so there is no
       import loop. Every function is identical to before (checked by comparing the parsed code), and
       the five modules that use them only changed their `import` lines. `hardening.py` is now
       838 lines on Linux and 886 on Mac (it was 1,271 and 1,319), which clears the Mac size warning.

## CHANGES IN 14.4.4 (over 14.4.3) — background warnings kept for 48 hours; AcoustID notes and lock; refusal reason in playback; review round 5 checks

    - CHG  The "already downloaded" prompt and the "metadata conflict" prompt
           are ONE numbered menu: 1 do nothing, 2 re-tag with YouTube's
           metadata, 3 custom metadata, 4 replace the track, 5 AcoustID's
           metadata (5 only when AcoustID can run). Options 1-4 keep their
           numbers either way. An unanswered menu does nothing.
    - NEW  An interrupted download is undone: Ctrl-C (or option 4) puts
           the library index, the replaced file and created folders back.
           Leftover staging folders, retag copies and backups older than
           6 hours are cleaned up once per library per run. Links are never
           followed.
    - FIX  A password fallback for a saved login now says why (gpg-agent
           could not be asked, or failed); it was silent before.
    - FIX  A saved login setting that cannot be read is reported, not
           skipped silently. A queue removal that cannot sync to mpv is
           traced.
    - FIX  The window waits for an answer in 30 s slices and gives up after
           10 minutes with a loud error, so a stuck window cannot hold a
           download thread forever.
    - CHG  The AcoustID tag mapping is one function (tags_from_sidecar),
           used by the menu and the re-tag path.
    - CHG  The window and the terminal offer the SAME answers, in the same
           order, from one list (ytmusic_cli/answers.py). The window shows a
           pop-up with the numbered choices; "custom" opens a four-field form.
           Answers are checked by the downloader; older words (skip, retag,
           keep) still work. Custom tags are for one track and cannot be saved
           for every question.
    - DOC  help_text.py and the beginner guide describe the numbered menus,
           the password note and the window's 10-minute limit.

    Fixes and checks, no new commands. The name 14.4.4 is the next release after 14.4.3 (see VERSIONING.md).
- CHG  The AcoustID tag check says why it cannot run before a download starts (a key that is not valid,
       pyacoustid or fpcalc missing): a Note on the command line and in the window. Without a key nothing
       changes.
- CHG  pyacoustid is a locked library: the launcher installs it with hashes, and before it loads, its own
       files and every library it runs are checked (eleven, was two).
- CHG  A yt-dlp answer refused by the CVE-2026-123095 guard is named in the playback failure message
       (only for a refusal in the last 120 seconds), with its own hint: a safety refusal, not a timing
       or network problem.
- CHG  requirements.lock (a Linux lock) is removed from the Mac repo; requirements-macos.lock is added
       (26 libraries, hashes for macOS 14 arm64 and Intel-compatible wheels). Re-make it on a Mac with
       tools/lock_dependencies.py.


    Background jobs used to throw away their warnings (the daemon's output
    went to /dev/null), so "Chromaprint not found" or an AcoustID error never
    reached you. Now:
    - NEW  Each warning a job prints (AcoustID, re-tag failures) is kept two
           ways: a short note in the job's report, shown by `download --status`
           and the Downloads page, and the full text in the job's own log.
    - NEW  `download --log JOB` prints a job's log (job numbers are in --status).
    - NEW  Show logs (a button on the Downloads page) opens a pop-out window: the
           newest job by default, or All jobs together; Live re-reads every 3 seconds
           while it is open; Copy puts the shown text on the clipboard (no file).
    - CHG  Logs and report notes, and the failure texts in reports, are deleted
           or hidden 48 hours after they were written. A job's whole report goes
           after 48 hours too (only your own saved notes are kept).
    - CHG  A report keeps at most 20 notes per job; the rest are counted and
           are in the log. A log stops growing at 256 KB (the report still gets notes).
    - SEC  Logs are 0600 regular files in the private state folder, never
           followed through a link. Terminal control codes are removed, and the
           AcoustID key is replaced by [hidden] before anything is written.
    - SEC  A log that cannot be written says why in the report, never silently.
    - NOTE A cleanup that cannot delete a file is traced (YTMUSIC_TRACE=1) only.
           It is tried again at the next cleanup.
- CHG  A failed playback says why on its status line, in the terminal and the window: a yt-dlp
       safety refusal first, then yt-dlp's answer, then mpv's error text. It is never left empty.
- CHG  Sign-out from the menu: a saved login that could not be deleted keeps its default, is named
       as NOT ALL DELETED, and the menu goes on to sign-in instead of stopping.
- CHG  An mpv that does not answer `mpv --version` within 3 seconds gets its own warning (not the
       "could not read" text), and that result is not kept for the rest of the run.
- CHG  YTMUSIC_TRACE=1 prints the yt-dlp launcher's trace lines as they happen (before, only after a
       failure).
- CHG  The network speed checks report a dropped connection as a named FAIL and go on to the summary.
- CHG  The three long window constructors (the Downloads, Logins and main window) are split into
       named helpers for the widgets, the layout and the signal connections. The same widgets are
       built in the same order; nothing changes on screen.
- FIX  Type and readability checks of the stress test (A41, R2, R5): `signin.py` passes the
       keyring name to yt-dlp as before (a name; yt-dlp makes its own enum) but now typed as Any,
       so a strict yt-dlp type check passes; `notes_bundle.py` names the errors an import can
       raise once (`_IMPORT_ERRORS`) instead of adding tuples inside `except`; the inner function
       `old_enough` in `download.py` has a description; the module map lists `answers.py`.
       No behaviour changes.
- CHG  The Keychain: if it does not answer within 100 seconds, the tool waits 5 seconds, checks whether
       the change was made anyway, and tries again, up to 3 times. After the last try a boxed failure
       is printed and nothing is changed by the tool. Before, one timeout stopped the tool at once.

## CHANGES IN 14.4.3 (over 14.4.2) — review fixes: no silent errors, safer cleanup and sign-out, the mpv CVE guard, leaner comments

    No new functions: existing ones were fixed, checked and hardened (review
    rounds 1 to 4, 24 to 26 Nov 2026). The name 14.4.3 was chosen by you for
    that reason (see VERSIONING.md).

    - FIX  Silent failures now say so: a failed save in mpv's yt-dlp helper
           leaves a trace line and removes its .tmp file; mpv's version that
           cannot be read is reported (playback.py); the background
           prefetcher's stderr collector leaves a trace line (background.py).
    - SEC  The orphan-mpv cleanup (mpv_cleanup.py) needs the exact name mpv
           and one of the tool's own ytm-* socket folders, checks the start
           time and signals through a pidfd, so it cannot hit another
           program or a reused process ID; an unknown age is not "old".
    - SEC  hardening._ensure_not_symlink refuses the write when its own check
           fails (it used to allow it).
    - SEC  mpv 0.29.0 up to 0.42.0 (CVE-2026-123095): yt-dlp's answer to mpv
           is checked before mpv sees it. Every string field is checked, not
           only fields named like URLs, and the check fails closed: an
           answer that is not JSON, is nested too deep or holds control
           characters is refused. A refused answer is never saved, and a
           saved one that fails the check is deleted (constants.py).
    - FIX  Keyring: a failed `secret-tool clear` was ignored, so a login could
           leave the list while still stored; it now raises and stays listed.
    - FIX  "Sign out of everything" stopped at the first failure and could
           leave opened logins (decrypted cookies) on disk; it now runs every
           step and names what it could not delete. The wait after closing
           the browser is bounded (signin.py).
    - FIX  Reworded sign-in messages: one that also asks for a sign-in is
           reported loudly and the login offered (5 of 7 plausible wordings
           were filed as "removed or unavailable"). Connection and server
           errors (certificate, HTTP 429, 5xx, timeouts) are checked first,
           so they are no longer read as sign-in problems; one that carries a
           bare sign-in word gets a one-line note naming it (login_errors.py).
    - FIX  The sign-in advice after a failed playback matches whole words only
           ("age" no longer matches inside "message", "storage", "page").
    - FIX  tools/lock_dependencies.py stops with a clear message on a timeout
           and writes requirements.lock only after every download succeeded;
           tools/record_fixtures.py refuses a recording that holds login or
           cookie fields, naming the field but never its value.
    - DOC  The change log moved out of ytmusic_cli/__init__.py into this file;
           the MODULE MAP stays there. Comments that restated the code,
           justified a choice or carried version tags were cut (comment lines
           1,075 -> 512); module overviews moved to
           YTMusic_CLI_Beginner_Guide.docx, and each module names its chapter.
           The compiled code of those edits is unchanged (syntax trees
           compared with docstrings blanked).
    - TST  tests/test_14_fixes.py (the fixes above, against fake players and
           helpers), tests/test_14_speed.py (playback start, skip, encode,
           re-tag; slow is a WARN), more checks in tests/test_14_logins.py;
           the stress test runs both.
    - SEC  Mac: the same cleanup rules use psutil's start time (macOS has no
           pidfd); every Keychain call has a 120 s limit, and a failed
           Keychain delete keeps the login listed.
    - DOC  Mac: the Mac-only overview text (macos.py, and the parts of
           cookie_files.py, mpv_cleanup.py and ytmusic_gui that differ) is in
           the guide's chapter "The Mac copy".
    - CHG  14.4.2.py is now 14.4.3.py; tests/stress_14_4_2.py and
           tests/test_14_4_2.py are now tests/stress_14_4_3.py and
           tests/test_14_4_3.py.
    - OPEN Not yet fixed: a refused mpv answer is explained only in mpv's
           log; the keyring delete still trusts secret-tool's "not found";
           a slow Keychain answer can land after the 120 s limit (Mac).

## CHANGES IN 14.4.2 (over 14.4.1) — lower sample rates and mono, for small files on purpose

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

## CHANGES IN 14.4.1 (over 14.4.0) — quality and sample rate; notes: pop-out, outside editor, archival copies, bundles; review of 14.4.0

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

## CHANGES IN 14.4.0 (over 14.3.2) — encrypted cookie profiles and shared session password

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

## CHANGES IN 14.3.2 (over 14.3.1) — download quality; notes on songs, albums, playlists and artists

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

## CHANGES IN 14.3.1 (over 14.3.0) — links in the search box; Browse as lists; the download format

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

## CHANGES IN 14.3.0 (over 14.2.2) — queue shuffle; a quiet window; the packaged tool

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

## CHANGES IN 14.2.2 (over 14.2.1) — clearer code; everything works as before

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

## CHANGES IN 14.2.1 (over 14.2.0) — audit fixes; offline YouTube tests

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

## CHANGES IN 14.2.0 (over 14.1.3 and 14.1.3_Mac) — a redesigned window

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

## CHANGES IN 14.1.3_Mac (over 14.1.3; the program still says 14.1.3) — a Mac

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

## CHANGES IN 14.1.3 (over 14.1.2) — no silent library clean-up

    - FIX  A library record whose file was deleted or moved was removed
           without a word. Now a warning names the track, its album and
           the old path, once (LibraryIndex.lookup, _say_record_removed).
    - CHG  14.1.2.py is now 14.1.3.py; tests/stress_14_1_2.py and
           tests/test_14_1_2.py are now tests/stress_14_1_3.py and
           tests/test_14_1_3.py.
    - TEST test_14_core.py section 13.

## CHANGES IN 14.1.2 (over 14.1.1) — album tracks from your library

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

## CHANGES IN 14.1.1 (over 14.1.0) — a type-check fix

    - FIX  stress check A34 (mypy) failed with PySide6's real types:
           queue_panel.py and logins_panel.py reused the loop variable
           `widget` for a second loop holding wider widgets. The second
           loop now uses `row_widget`. The window behaves exactly as before.
    - CHG  14.1.0.py is now 14.1.1.py; tests/stress_14_1_0.py and
           tests/test_14_1_0.py are now tests/stress_14_1_1.py and
           tests/test_14_1_1.py.

## CHANGES IN 14.1.0 (over 14.0.1) — every option in the window; one sign-in for everything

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

## CHANGES IN 14.0.1 (over 14.0.0) — downloads and logins in the window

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

## CHANGES IN 14.0.0 (over 13.1.0) — a window (PySide6) on a shared core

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

## CHANGES IN 13.1.0 (over 13.0.0) — under git; checked libraries; smaller modules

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

## CHANGES IN 12.2.1 (over 12.2.0) — sign in with a browser; logins saved encrypted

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

## CHANGES IN 12.2.0 (over 12.1.11) — background downloads on three threads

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

## CHANGES IN 12.1.11 (over 12.1.10) — one kept-alive mpv; the login question for more errors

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

## CHANGES IN 12.1.10 (over 12.1.9) — review fixes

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

## CHANGES IN 12.1.9 (over 12.1.1) — saved cookie files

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

## CHANGES IN 12.1.1 (over 12.1.0) — config hardening and annotations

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

## CHANGES IN 12.1.0 (over 12.0.5) — credentials are opt-in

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

## CHANGES IN 12.0.5 (over 12.0.4)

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

## CHANGES IN 12.0.4 (over 12.0.3)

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

## CHANGES IN 12.0.3 (over 12.0.2) — albums with missing video IDs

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

## CHANGES IN 12.0.2 (over 12.0.1) — review: errors, lint, hardening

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

## CHANGES IN 12.0.1 (over 12.0.0)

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

## CHANGES IN 12.0.0 (over 11.6.11)

    - See the 12.0.0 header. `play` now pings/replaces a frozen mpv,
      `queue list --watch` exists, `--skip-current` is consistent,
      playback-start verification retries, `download` retag uses true
      metadata, last-search cache expires after 14 days, `play` does
      not overwrite the last-search cache, and the tracker commit
      failure path no longer leaks a reservation.

## CHANGES IN 11.6.10 (over 11.6.9) — shorter gaps between streamed songs

    - NEW  Look-ahead. While a track plays, a small background helper
           resolves the NEXT TWO queue entries with yt-dlp and keeps the
           answers in mpv's private folder.
    - CHG  The pause before mpv opens a stream is now exact when yt-dlp
           says when the link becomes valid ("available_at").
    - Not used: mpv's own --prefetch-playlist.
