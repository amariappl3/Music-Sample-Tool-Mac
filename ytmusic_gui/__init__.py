"""ytmusic_gui: the window for the YouTube Music CLI (PySide6 / Qt).

HOW TO RUN
    Package users: ./ytmusic gui, or double-click YTMusic Tool.app. The
    launcher supplies a private, verified PySide6 installation. Developers
    running 14.4.1.py directly need the pinned dependencies and trusted Python.

THE WINDOW (14.3.2)
    A sidebar of five pages, the message log under them, the player bar at
    the bottom, and the menus File, View, Playback, Logins, Help:
      Listen     search, play, add to the queue or download a result; the queue
      Downloads  start a download (song, album or playlist, in m4a/opus/mp3/best),
                 watch the background downloader, answer its questions; the
                 sidebar counts the questions waiting
      Logins     what `cookies status` shows; choose the default login, sign in
                 with a browser, log out, `cookies keep` and its test, browsers
                 owned by you, the auth file, cookie profiles (import, folder,
                 remove)
      Browse     song, album, artist, playlist, lyrics, related, suggest, charts
      Help       every help topic, and the options that are terminal-only
      Settings   (File menu) library folder, tracker, auth file (settings.py; window.json)
    The sidebar also holds the window's ONE login (Play, Play queue and
    Download; the GUI's --cookies). Every other option of play, queue add,
    queue play and download is on its page under "More options".
    The look (theme.py): Fusion, light or dark like your system (or chosen
    in View > Theme), with an accent colour, lavender by default.

The window is a second "front end" on the same program as the command
line. It does no music work itself: everything goes through
ytmusic_cli/services.py, the shared core, which the command line uses too.

MODULE MAP (in the order they build on each other)
    file             what it holds
    launch.py        run(): checks PySide6 like every library, then opens the window.
                     Imports no Qt at the top, so a missing or unsafe PySide6
                     gives a clear message instead of a crash.
    theme.py         the look: Fusion, light/dark palettes, accent colours (14.2.0)
    icons.py         the player's and the pages' icons, drawn in the theme's colours
    common.py        small helpers: plain-text labels, time format, yes/no and
                     list questions, input cleaning, option groups, the login
                     list, lists with a hint while empty
    workers.py       JobRunner: runs slow work on a background thread and hands
                     the result back to the window's thread
    bridge.py        QtUI: the window's "user interface" for the shared core
                     (messages -> the log; questions -> dialogs)
    log_panel.py     the message log at the bottom of the window
    player_bar.py    Previous / Play-Pause / Next / Stop, the title, the progress
                     bar you can jump in (14.2.0)
    results_view.py  ResultsView: result rows (two lines, with marks) and their
                     buttons: Play, Add to queue, Download, Open, Back, Add all,
                     Download all; shared by Listen and Browse (14.3.1)
    search_panel.py  the search box (words, or a pasted link) and its results
    queue_panel.py   the stored queue; Play queue, Remove, Clear, Shuffle
    downloads_panel.py  the Downloads page (14.0.1); the format and its default (14.3.1)
    logins_panel.py  the Logins page (14.0.1)
    browse_panel.py  the Browse page (14.1.0): lookups and charts as rows (14.3.1)
    help_panel.py    the Help page (14.1.0)
    settings.py      the window's settings (window.json) and the Settings dialog (14.1.0)
    notes_box.py     NotesBox: your note on the item selected, saved as you
                     type (14.3.2)
    sidebar.py       the page list, the window's one login (14.2.0) and the
                     Notes box at the bottom (14.3.2)
    main_window.py   MainWindow: puts the sidebar, pages, menus and shortcuts
                     together; start-up and closing
    app.py           main(): QApplication, installs QtUI, shows the window

THREADS (why the window never freezes)
    Qt draws the window on ONE thread, the "GUI thread". Anything slow
    (network, starting mpv) runs on a background thread from workers.py:
        work     search, add to queue, play, play queue, remove, clear,
                 start a download, answer a download question, stop the
                 downloader, the Browse page's lookups
        player   Previous / Play-Pause / Next / Stop, jumps in the track
                 (quick; never waits behind a slow search)
        poll     the player status, the queue and the downloader's state,
                 refreshed on a timer
        logins   everything on the Logins page (a browser sign-in waits until
                 you close that browser, so it gets its own thread)
    Esc drops the work jobs still waiting their turn; a running search or
    lookup has its result ignored; a running play, add or download always
    finishes; every dropped job says so in the log (workers.py).
    Results come back to the GUI thread through Qt signals, which are safe
    to send between threads. Only the GUI thread touches widgets.

SAFETY
    - Text from YouTube is only ever shown as PLAIN text: Qt would otherwise
      read text that looks like HTML as formatting (common.plain_label and
      the plain-text widgets used everywhere).
    - Passwords are asked in a dialog that hides what you type, and are not
      kept by the window (bridge.py).
    - Anonymous first: a login is opened only when a new mpv will stream,
      your saved login only after a sign-in error and only if you say yes
      in a dialog, and the opened copy is deleted as soon as mpv has its
      own (commands_player.play_target, commands_queue.start_queue_with_login).
    - The window's code is checked at start like the rest of the program
      (14.4.1.py, _check_package), and PySide6 like every library.
    - It refuses to run as root or through sudo, and only one window opens
      at a time: a lock (window.lock, 0600, no symlinks) in your private
      runtime folder that ends with the process (launch.py).
    - No links, no HTML: nothing in the window opens a browser or a link
      (except the sign-in browser you choose), every label is plain text,
      every tooltip fixed text; test_14_gui.py reads the code to check it.
    - Typed and pasted text is length-limited and cleaned of control and
      invisible characters (common.text_box, common.clean); the core checks
      it again. Password boxes cannot be copied or dragged, and are cleared.
    - Settings are kept in window.json, 0600, read only when it is yours
      and small, and never trusted blindly (settings.py).
    - Closing deletes the logins this window opened at once; a crash
      leaves a list of them, so the next start deletes them
      (keyring_logins._sweep_dead_owners).
"""
