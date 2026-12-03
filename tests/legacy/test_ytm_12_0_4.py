#!/usr/bin/env python3
"""Reproduction tests for suspected defects in 12.0.4.py.

Run it from anywhere:
    python test_ytm_12_0_4.py

The program is looked up next to this file (12.0.4.py). To test another
copy, pass its path:  python test_ytm_12_0_4.py 12.0.5.py

Requirements: mpv on PATH (tested with mpv 0.37.0), and ytmusicapi installed
in the Python that runs this script. yt-dlp is optional for these tests.
No network access is needed.

Playback uses mpv's null audio output. A temporary MPV_HOME holds that
setting, so no sound plays and your own mpv settings are not changed.

Each check states the behaviour the program's own documentation promises.
A check prints BUG REPRODUCED when the program does something else.
"""
import contextlib
import importlib.util
import io
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile
import time
import wave
from pathlib import Path

HERE = Path(__file__).resolve().parent
if len(sys.argv) > 1:
    PROGRAM = Path(sys.argv[1]).resolve()
else:
    PROGRAM = Path(os.environ.get("YTM_PROGRAM", HERE / "12.0.4.py"))
TMP = Path(tempfile.mkdtemp(prefix="ytm-tests-"))
MEDIA = TMP / "media"
MPV_HOME = TMP / "mpv-home"

# Keep the program from starting its background look-ahead helper.
os.environ["YTMUSIC_NO_PREFETCH"] = "1"
# mpv reads its config from $MPV_HOME; the config sends audio to nowhere.
os.environ["MPV_HOME"] = str(MPV_HOME)

RESULTS = []


def report(name, reproduced, detail):
    tag = "BUG REPRODUCED" if reproduced else "not reproduced"
    RESULTS.append((name, reproduced))
    print(f"[{tag}] {name}\n    {detail}\n")


def preflight():
    if shutil.which("mpv") is None:
        sys.exit("mpv was not found on PATH. Install mpv, then run the tests again.")
    if not PROGRAM.is_file():
        sys.exit(f"Program not found: {PROGRAM}")


def make_media():
    MEDIA.mkdir(parents=True)
    MPV_HOME.mkdir(parents=True)
    (MPV_HOME / "mpv.conf").write_text("ao=null\n", encoding="utf-8")
    # A 4-second silent WAV file. mpv detects the format from the content,
    # so the .m4a name only has to pass the program's extension check.
    with wave.open(str(MEDIA / "A.m4a"), "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(8000)
        wav.writeframes(b"\x00\x00" * 8000 * 4)
    # Random bytes that mpv cannot decode, so this track never starts.
    (MEDIA / "B_corrupt.m4a").write_bytes(random.Random(1).randbytes(4000))


def load_program():
    spec = importlib.util.spec_from_file_location("ytmusic_cli", PROGRAM)
    module = importlib.util.module_from_spec(spec)
    sys.modules["ytmusic_cli"] = module
    spec.loader.exec_module(module)
    return module


# ---------------------------------------------------------------------------
# 1. The mpv security-version check never fires on a real mpv.
#    The program's own comment: "On startup we warn if mpv is older than 0.42.0".
# ---------------------------------------------------------------------------
def test_mpv_version_warning(m):
    mpv_bin = m._resolve_tool("mpv", m._TRUSTED_MPV)
    out = subprocess.run([mpv_bin, "--version"], capture_output=True, text=True)
    lines = out.stdout.splitlines() or [""]
    first_line = lines[0]
    buf = io.StringIO()
    with contextlib.redirect_stderr(buf):
        m._check_mpv_version()
    # Both wordings of the warning (before and after 15.1.2's review removed an unverifiable CVE number)
    # end with the same advice, so this check holds for either.
    warned = "Upgrade to mpv 0.42.0" in buf.getvalue()
    # Accept both "mpv v0.42.0" and "mpv 0.37.0" (some distribution builds omit the "v").
    match = re.search(r"mpv v?(\d+)\.(\d+)\.(\d+)", first_line)
    version = tuple(int(part) for part in match.groups()) if match else None
    older = version is not None and version < (0, 42, 0)
    # A defect only if the warning is missing on an older mpv, or appears on a
    # 0.42.0-or-newer mpv. An unreadable version line is always reported.
    reproduced = version is None or older != warned
    report(
        "mpv < 0.42 CVE warning on startup",
        reproduced=reproduced,
        detail=(f"`mpv --version` first line: {first_line!r}\n"
                f"    parsed version: {version}\n"
                f"    warning expected: {older}, warning printed: {warned}"),
    )


# ---------------------------------------------------------------------------
# 2. A foreground (--no-keep-alive) playback waits about 3 s after mpv quits.
#    mpv stays a zombie child of this process until it is reaped, so
#    /proc/<pid> still exists, and os.kill(pid, 0) succeeds on zombies.
# ---------------------------------------------------------------------------
def test_foreground_exit_wait(m):
    timings = []
    original = m._wait_for_process_exit

    def timed(pid, timeout=2.0):
        start = time.monotonic()
        gone = original(pid, timeout)
        timings.append((pid, gone, time.monotonic() - start))
        return gone

    m._wait_for_process_exit = timed
    start = time.monotonic()
    try:
        m.play_with_mpv(str(MEDIA / "A.m4a"), audio_only=True)
    finally:
        m._wait_for_process_exit = original
    total = time.monotonic() - start
    if not timings:
        report("foreground playback returns promptly after mpv quits",
               reproduced=False, detail="the exit wait was never reached")
        return
    pid, gone, waited = timings[0]
    try:
        with open(f"/proc/{pid}/status", encoding="utf-8") as fh:
            zombie = any(line.startswith("State:") and "Z" in line for line in fh)
    except OSError:
        zombie = None  # process already reaped
    report(
        "foreground playback returns promptly after mpv quits",
        reproduced=waited >= 1.9,
        detail=(f"mpv pid {pid}: the exit wait returned {gone} after "
                f"{waited:.2f}s (process is a zombie: {zombie}).\n"
                f"    the whole play_with_mpv call took {total:.2f}s for a 4 s clip."),
    )


# ---------------------------------------------------------------------------
# 3. `play` appends to the kept-alive playlist. Its retry path
#    (verify_or_retry_playing -> replace_playlist) replaces the whole mpv
#    playlist, which drops tracks already queued in mpv.
# ---------------------------------------------------------------------------
def test_play_retry_wipes_playlist(m):
    sess = m.MpvSession.open_persistent(audio_only=True, foreground=True)
    ok = None
    names_before, names_after = [], []
    try:
        sess.replace_playlist([str(MEDIA / "A.m4a")], start_index=0)
        if not sess.wait_until_playing(15):
            raise RuntimeError("track A never started; check the mpv install")
        # Wait for A to finish, so mpv is idle with A still in its playlist.
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline and sess._get("idle-active") is not True:
            time.sleep(0.3)
        names_before = [os.path.basename(sess.playlist_entry_url(i) or "")
                        for i in range(sess.playlist_count())]

        # The steps `play` runs for a new track that fails to load.
        bad = str(MEDIA / "B_corrupt.m4a")
        if hasattr(sess, "append_and_verify"):   # 12.0.5 and later
            ok = sess.append_and_verify(bad, attempt_timeout=2.0, delay=0.5,
                                        max_tries=2) == "playing"
        else:                                      # 12.0.4
            sess.append(bad)
            if sess.current_position() < 0:
                sess._set("playlist-pos", 0)
            ok = sess.verify_or_retry_playing([bad], start_index=0,
                                              attempt_timeout=2.0, delay=0.5,
                                              max_tries=2)
        names_after = [os.path.basename(sess.playlist_entry_url(i) or "")
                       for i in range(sess.playlist_count())]
    finally:
        sess.quit()
        sess.close()
        m._remove_socket_dir(sess._sock_path)

    report(
        "failed `play` keeps tracks already queued in mpv",
        reproduced=(ok is False) and ("A.m4a" not in names_after),
        detail=(f"mpv playlist before: {names_before}\n"
                f"    playlist after the failed play and retry: {names_after}\n"
                f"    playing verified: {ok} (expected False, B is corrupt)"),
    )


def main():
    preflight()
    make_media()
    m = load_program()
    try:
        test_mpv_version_warning(m)
        test_foreground_exit_wait(m)
        test_play_retry_wipes_playlist(m)
    finally:
        shutil.rmtree(TMP, ignore_errors=True)
    n = sum(1 for _name, bad in RESULTS if bad)
    print(f"Summary: {n} of {len(RESULTS)} suspected defects reproduced.")


if __name__ == "__main__":
    main()
