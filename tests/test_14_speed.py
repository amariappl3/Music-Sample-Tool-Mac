"""tests/test_14_speed.py: how long the things you wait for take (14.4.3). Offline unless --network.

Start-up time per command is measured by the stress test (section J). This
file measures the rest, with the tool's own code on your own machine:
  offline   a local track starting to play (audio really flowing), the
            skip to the next track, encoding a 3-minute track to m4a and
            opus (the tool's own re-encoder, real ffmpeg) and re-tagging;
  --network a real search, and one real song download (m4a), end to end.

Each line is "PASS <what>  <time>" when within its target, or "WARN" with the
target when slower: speed depends on the machine and the moment, so a slow
run is a warning to look into, not a failure. FAIL only means it did not work
at all (playback never started, an encode failed, the download failed).

Runs in a throw-away HOME; mpv plays to a null audio output (no sound).
Run: python tests/test_14_speed.py [--network]   (as your normal account; exit 1 on a FAIL)
"""
import argparse
import importlib
import json
import os
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
import wave
from pathlib import Path

ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
ap.add_argument("--network", action="store_true", help="also time a real search and one real download")
OPT = ap.parse_args()
if os.getuid() == 0:
    print("SKIP: run this as your normal account, not root")
    sys.exit(0)

PROJECT = Path(__file__).resolve().parent.parent
ENTRY = PROJECT / "15.4.1_Mac.py"
ROOT = Path(tempfile.mkdtemp(prefix="t14-speed-"))
HOME = ROOT / "home"
HOME.mkdir()
RUN = ROOT / "run"
RUN.mkdir(mode=0o700)
MPV_HOME = ROOT / "mpv-home"
MPV_HOME.mkdir()
(MPV_HOME / "mpv.conf").write_text("ao=null\n")       # no sound, no audio device needed
for key in [k for k in os.environ if k.startswith(("YTMUSIC_", "MPV_", "XDG_"))]:
    del os.environ[key]
os.environ.update(HOME=str(HOME), XDG_RUNTIME_DIR=str(RUN), MPV_HOME=str(MPV_HOME), YTMUSIC_NO_PREFETCH="1")
sys.path.insert(0, str(PROJECT))
fails: list[str] = []


def timing(name: str, seconds: float, target: float) -> None:
    """Print PASS when `seconds` is within `target`, else WARN (slow is not broken)."""
    kind = "PASS" if seconds <= target else "WARN"
    print(f"{kind} {name}  {seconds * 1000:.0f} ms" + ("" if kind == "PASS" else f"  [target {target:g} s]"),
          flush=True)


def broken(name: str, detail: str = "") -> None:
    """Print FAIL: the thing did not work at all."""
    print(f"FAIL {name}" + (f"  [{detail}]" if detail else ""), flush=True)
    fails.append(name)


def noise_wav(path: Path, seconds: int) -> Path:
    """A stereo 44.1 kHz WAV of noise (noise is the hardest case for an encoder)."""
    with wave.open(str(path), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(44100)
        w.writeframes(os.urandom(seconds * 44100 * 4))
    return path


constants = importlib.import_module("ytmusic_cli.constants")
hardening = importlib.import_module("ytmusic_cli.hardening")
Err = constants.YTMusicWrapperError

# ---------------------------------------------------------------- playback
print("1. playback of a local track")
try:
    hardening._resolve_tool("mpv", constants._TRUSTED_MPV)
    have_mpv = True
except Err as exc:
    print(f"SKIP playback: no usable mpv ({exc})")
    have_mpv = False
if have_mpv:
    playback = importlib.import_module("ytmusic_cli.playback")
    tracks = [noise_wav(ROOT / f"track{i}.wav", 20) for i in (1, 2)]
    session = None
    try:
        start = time.monotonic()
        session = playback.MpvSession.open_persistent(audio_only=True, foreground=True)
        opened = time.monotonic() - start
        timing("mpv started and answering", opened, 2.0)
        start = time.monotonic()
        session.replace_playlist([str(t) for t in tracks])
        while time.monotonic() - start < 15 and not session.is_playing():
            time.sleep(0.02)
        if session.is_playing():
            timing("a local track is playing (audio flowing)", time.monotonic() - start, 1.5)
            start = time.monotonic()
            session.skip()
            while time.monotonic() - start < 10 and not (session.current_position() == 1 and session.is_playing()):
                time.sleep(0.02)
            if session.current_position() == 1 and session.is_playing():
                timing("skip: the next track is playing", time.monotonic() - start, 1.0)
            else:
                broken("skip: the next track never started", session.debug_state())
        else:
            broken("a local track never started playing", session.debug_state())
    except Err as exc:
        broken("mpv could not be started", str(exc)[:200])
    finally:
        if session is not None:
            session.shutdown()

# ---------------------------------------------------------------- encoding and tags
print("2. after a download: encoding and tags")
download = importlib.import_module("ytmusic_cli.download")
ytdlp_run = importlib.import_module("ytmusic_cli.ytdlp_run")
tagging = importlib.import_module("ytmusic_cli.tagging")
try:
    hardening._resolve_tool("ffmpeg", constants._TRUSTED_FFMPEG)
    have_ffmpeg = True
except Err as exc:
    print(f"SKIP encoding: no usable ffmpeg ({exc})")
    have_ffmpeg = False
if have_ffmpeg:
    master = noise_wav(ROOT / "three-minutes.wav", 180)
    for fmt, quality in (("m4a", "192k"), ("opus", "128k")):
        plan = ytdlp_run._encoding_plan(fmt, quality)
        source = ROOT / f"source-{fmt}.wav"
        shutil.copyfile(master, source)
        start = time.monotonic()
        try:
            produced = ytdlp_run._reencode(source, fmt, plan.own_args)
            secs = time.monotonic() - start
            if produced.is_file() and produced.stat().st_size > 0:
                timing(f"encode a 3-minute track to {fmt} {quality}", secs, 15.0)
            else:
                broken(f"encode to {fmt}: no file came out")
        except Err as exc:
            broken(f"encode to {fmt}", str(exc)[:200])
    target = ROOT / "source-m4a.m4a"
    if target.is_file():
        times = []
        for _ in range(3):
            start = time.monotonic()
            ok, message = tagging._retag_existing(target, "Artist", "Album", "Title", 1, 10)
            times.append(time.monotonic() - start)
            if not ok:
                broken("re-tag a track", message[:200])
                break
        else:
            timing("re-tag a track (median of 3)", statistics.median(times), 2.0)

# ---------------------------------------------------------------- network
print("3. YouTube Music (--network)")
if not OPT.network:
    print("SKIP network timings: run with --network")
else:
    env = dict(os.environ)
    start = time.monotonic()
    try:
        done = subprocess.run([sys.executable, str(ENTRY), "search", "daft punk around the world", "--limit", "5"],
                              capture_output=True, text=True, env=env, cwd=PROJECT, timeout=120,
                              stdin=subprocess.DEVNULL)
    except (subprocess.TimeoutExpired, OSError) as exc:
        # A dropped connection is a named FAIL, and the run goes on to the summary.
        broken("search", f"no answer: {type(exc).__name__} (check the connection and run again)")
        done = None
    if done is not None and done.returncode == 0 and done.stdout.strip():
        timing("search (a new command, start-up included)", time.monotonic() - start, 6.0)
    elif done is not None:
        broken("search", (done.stderr or done.stdout).strip()[-200:])
    video = None
    with open(PROJECT / "tests" / "fixtures" / "youtube_live.json", encoding="utf-8") as fh:
        rows = json.load(fh).get("calls", {}).get("search_songs", {}).get("result") or []
    video = next((r.get("videoId") for r in rows if isinstance(r, dict) and r.get("videoId")), None)
    if not video:
        print("SKIP download timing: no recorded song to download")
    else:
        library = ROOT / "library"
        start = time.monotonic()
        try:
            done = subprocess.run([sys.executable, str(ENTRY), "download", f"https://music.youtube.com/watch?v={video}",
                                   "--format", "m4a", "--wait", "--yes", "--outdir", str(library)],
                                  capture_output=True, text=True, env=env, cwd=PROJECT, timeout=600,
                                  stdin=subprocess.DEVNULL)
        except (subprocess.TimeoutExpired, OSError) as exc:
            # A connection that drops mid-download is a named FAIL; the cleanup below still runs.
            broken("download one song", f"no answer: {type(exc).__name__} (the connection may have dropped)")
            done = None
        secs = time.monotonic() - start
        files = [p for p in library.rglob("*.m4a")] if library.is_dir() else []
        if done is not None and done.returncode == 0 and files:
            size_mb = files[0].stat().st_size / 1e6
            timing(f"download one song as m4a ({size_mb:.1f} MB, start-up included)", secs, 60.0)
        elif done is not None:
            broken("download one song", (done.stderr or done.stdout).strip()[-300:])
        try:
            subprocess.run([sys.executable, str(ENTRY), "download", "--stop"], capture_output=True, env=env,
                           cwd=PROJECT, timeout=60, stdin=subprocess.DEVNULL)
        except (subprocess.TimeoutExpired, OSError) as exc:
            broken("stop the background downloader", type(exc).__name__)

shutil.rmtree(ROOT, ignore_errors=True)
print()
print("all worked" if not fails else f"{len(fails)} FAILED: " + "; ".join(fails))
sys.exit(1 if fails else 0)
