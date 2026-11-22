"""ytmusic_gui: the window for the YouTube Music CLI (PySide6 / Qt).

HOW TO RUN
    python 14.0.1.py gui            (needs PySide6-Essentials; see requirements.in)

THE WINDOW (14.0.1)
    Three tabs above the message log and the player bar:
      Listen     search, play, add to the queue or download a result; the queue
      Downloads  start a download (song, album or playlist, in m4a/opus/mp3/best),
                 watch the background downloader, answer its questions; the
                 tab's title counts the questions waiting
      Logins     what `cookies status` shows; choose the default login, sign in
                 with a browser, log out, `cookies keep` and its test, browsers
                 owned by you, and the auth file for album lookups

The window is a second "front end" on the same program as the command
line. It does no music work itself: everything goes through
ytmusic_cli/services.py, the shared core, which the command line uses too.

MODULE MAP (in the order they build on each other)
    file             what it holds
    launch.py        run(): checks PySide6 like every library, then opens the window.
                     Imports no Qt at the top, so a missing or unsafe PySide6
                     gives a clear message instead of a crash.
    common.py        small helpers: plain-text labels, time format, yes/no question
    workers.py       JobRunner: runs slow work on a background thread and hands
                     the result back to the window's thread
    bridge.py        QtUI: the window's "user interface" for the shared core
                     (messages -> the log; questions -> dialogs)
    log_panel.py     the message log at the bottom of the window
    player_bar.py    Previous / Play-Pause / Next / Stop, the title and progress
    search_panel.py  the search box and its results; Play, Add to queue, Download
    queue_panel.py   the stored queue; Play queue, Remove, Clear
    downloads_panel.py  the Downloads tab (14.0.1)
    logins_panel.py  the Logins tab (14.0.1)
    main_window.py   MainWindow: puts the panels and tabs together; start-up and closing
    app.py           main(): QApplication, installs QtUI, shows the window

THREADS (why the window never freezes)
    Qt draws the window on ONE thread, the "GUI thread". Anything slow
    (network, starting mpv) runs on a background thread from workers.py:
        work     search, add to queue, play, play queue, remove, clear,
                 start a download, answer a download question, stop the
                 downloader
        player   Previous / Play-Pause / Next / Stop (quick; never waits
                 behind a slow search)
        poll     the player status, the queue and the downloader's state,
                 refreshed on a timer
        logins   everything in the Logins tab (a browser sign-in waits until
                 you close that browser, so it gets its own thread)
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
      (14.0.1.py, _check_package), and PySide6 like every library.
"""
