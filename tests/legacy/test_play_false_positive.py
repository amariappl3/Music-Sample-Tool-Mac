#!/usr/bin/env python3
"""Reproduction test: `play` can report success when the new track never played.

Run it from anywhere:
    python test_play_false_positive.py

The program is looked up next to this file (12.0.4.py). To test another
copy, pass its path:  python test_play_false_positive.py 12.0.5.py

Requirements: mpv on PATH (tested with mpv 0.37.0), and ytmusicapi installed
in the Python that runs this script. No network access is needed.

Playback uses mpv's null audio output, set through a temporary MPV_HOME, so
no sound plays and your own mpv settings are not changed.

Scenario: track A is playing. The user runs `play` for track B, which is
corrupt and cannot start. The program should report failure, but the check
passes because A is still playing.
"""
import importlib.util
import os
import random
import shutil
import sys
import tempfile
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

os.environ["YTMUSIC_NO_PREFETCH"] = "1"
os.environ["MPV_HOME"] = str(MPV_HOME)


def preflight():
    if shutil.which("mpv") is None:
        sys.exit("mpv was not found on PATH. Install mpv, then run the test again.")
    if not PROGRAM.is_file():
        sys.exit(f"Program not found: {PROGRAM}")


def make_media():
    MEDIA.mkdir(parents=True)
    MPV_HOME.mkdir(parents=True)
    (MPV_HOME / "mpv.conf").write_text("ao=null\n", encoding="utf-8")
    # A 4-second silent WAV file. mpv detects the format from the content.
    with wave.open(str(MEDIA / "A.m4a"), "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(8000)
        wav.writeframes(b"\x00\x00" * 8000 * 4)
    # Random bytes that mpv cannot decode.
    (MEDIA / "B_corrupt.m4a").write_bytes(random.Random(1).randbytes(4000))


def load_program():
    spec = importlib.util.spec_from_file_location("ytmusic_cli", PROGRAM)
    module = importlib.util.module_from_spec(spec)
    sys.modules["ytmusic_cli"] = module
    spec.loader.exec_module(module)
    return module


def run(m):
    sess = m.MpvSession.open_persistent(audio_only=True, foreground=True)
    try:
        # Track A is playing now.
        sess.replace_playlist([str(MEDIA / "A.m4a")], start_index=0)
        if not sess.wait_until_playing(15):
            raise RuntimeError("track A never started; check the mpv install")

        bad = str(MEDIA / "B_corrupt.m4a")
        # The same steps the `play` command runs for a new track B.
        if hasattr(sess, "append_and_verify"):   # 12.0.5 and later
            outcome = sess.append_and_verify(bad, attempt_timeout=2.0,
                                             delay=0.5, max_tries=1)
            ok = outcome == "playing"
        else:                                      # 12.0.4
            sess.append(bad)
            if sess.current_position() < 0:
                sess._set("playlist-pos", 0)
            ok = sess.verify_or_retry_playing([bad], start_index=0,
                                              attempt_timeout=2.0, delay=0.5,
                                              max_tries=1)
            outcome = "playing" if ok else "failed"
        now_playing = str(sess._get("path"))
        print(f"program reported: {outcome}; mpv is now playing: "
              f"{os.path.basename(now_playing)}")
        if ok and "B_corrupt" not in now_playing:
            print("BUG REPRODUCED: play reported success, but B never played.")
        else:
            print("not reproduced")
    finally:
        sess.quit()
        sess.close()
        m._remove_socket_dir(sess._sock_path)


def main():
    preflight()
    make_media()
    m = load_program()
    try:
        run(m)
    finally:
        shutil.rmtree(TMP, ignore_errors=True)


if __name__ == "__main__":
    main()
