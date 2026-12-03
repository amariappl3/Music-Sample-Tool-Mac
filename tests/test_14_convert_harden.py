#!/usr/bin/env python3
"""tests/test_14_convert_harden.py: the converter under attack and under mistakes (ytmusic_cli/convert.py), real ffmpeg.

Run:  python3 tests/test_14_convert_harden.py
1. the reaper deletes only unfinished temporary files that are old, ordinary, yours and exactly named;
2. ffmpeg is given hard caps on the output's length and size, and the caps really work;
3. a source swapped while it is looked at is not converted;
4. hostile file names (newline, escape codes, leading '-', 'file:', quotes, '$(...)', very long) convert safely;
5. fuzz: random hostile names and options never crash, never leak a control code, never leave a file behind;
6. Stop kills ffmpeg for real (a stand-in tool, and a 15-minute file) and leaves no temporary file;
7. a run killed with SIGKILL leaves a temporary file that the next run in that folder reaps, and says so;
8. several processes converting one folder at once: every output is a real audio file, no file is lost.
Skipped when ffmpeg or ffprobe is not installed.
"""

import os
import random
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

PROJECT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT))

FFMPEG, FFPROBE = shutil.which("ffmpeg"), shutil.which("ffprobe")
if not (FFMPEG and FFPROBE):
    print("SKIP: ffmpeg and ffprobe are needed for these checks")
    sys.exit(0)

SCRATCH = Path(tempfile.mkdtemp(prefix="t14harden-"))
os.environ["XDG_CONFIG_HOME"] = str(SCRATCH / "config")
os.environ["HOME"] = str(SCRATCH / "home")
(SCRATCH / "home").mkdir()

from ytmusic_cli import convert  # noqa: E402
from ytmusic_cli import library_moves  # noqa: E402
from ytmusic_cli.constants import CONVERT_TEMP_RE, YTMusicWrapperError  # noqa: E402

ENTRY = next(PROJECT.glob("[0-9]*.[0-9]*.[0-9]*_*.py"))
FAILURES = 0
FOLDERS = 0
RNG = random.Random(20261201)


def check(name: str, ok: bool, detail: str = "") -> None:
    """Print one result line and count failures."""
    global FAILURES
    FAILURES += not ok
    print(f"  {'PASS' if ok else 'FAIL'}  {name}" + (f"  ({detail})" if detail and not ok else ""))


def fresh() -> Path:
    """A new empty folder."""
    global FOLDERS
    FOLDERS += 1
    folder = SCRATCH / f"case{FOLDERS}"
    folder.mkdir()
    return folder


def tone(path: Path, seconds: float = 1.0) -> Path:
    """Make a short sound file; the codec follows the name's ending."""
    subprocess.run([str(FFMPEG), "-loglevel", "error", "-y", "-f", "lavfi", "-i",
                    f"sine=frequency=440:duration={seconds}", str(path)], check=True, capture_output=True)
    return path


def is_audio(path: Path) -> bool:
    """True when ffprobe reads `path` as a file with an audio stream."""
    done = subprocess.run([str(FFPROBE), "-v", "error", "-show_entries", "stream=codec_type", "-of", "csv=p=0",
                           f"file:{path}"], capture_output=True, text=True, check=False)
    return "audio" in done.stdout


def leftovers(folder: Path) -> list[str]:
    """The temporary conversion files in `folder` (by the converter's own name rule)."""
    return sorted(p.name for p in folder.iterdir() if convert._TEMP_MARK in p.name)


def cli(*args: str, home: Path) -> subprocess.CompletedProcess:
    """Run the real command line with its own settings folder."""
    env = {**os.environ, "HOME": str(home), "XDG_CONFIG_HOME": str(home / "cfg"), "PYTHONIOENCODING": "utf-8"}
    return subprocess.run([sys.executable, str(ENTRY), *args], capture_output=True, text=True, env=env,
                          timeout=300, check=False)


OPTS = convert.convert_options("mp3", "128k")
NOTES: list[str] = []
convert.note = lambda text, *a, **k: NOTES.append(text)          # type: ignore[assignment]

print("1. the reaper")
folder = fresh()
OLD = time.time() - 7200


def plant(name: str, old: bool = True) -> Path:
    """Make a file called `name` in `folder`, old or new."""
    path = folder / name
    path.write_bytes(b"x" * 100)
    if old:
        os.utime(path, (OLD, OLD))
    return path


stale = plant(".0123456789ab.converting.mp3")
fresh_one = plant(".fedcba987654.converting.flac", old=False)
# A default Mac disk ignores letter case, so ".0123456789AB..." would BE the stale file above, not a look-alike.
CASE_BLIND = (folder / ".0123456789AB.converting.mp3").exists()
decoys = [plant(n) for n in (".0123456789ab.converting.exe", ".0123456789a.converting.mp3",
                              *([] if CASE_BLIND else [".0123456789AB.converting.mp3"]),
                              "0123456789ab.converting.mp3", ".0123456789ab.converting.mp3.bak", "song.mp3",
                              ".0123456789ab.convertingXmp3")]
link_target = plant("target.dat", old=False)
link = folder / ".aaaaaaaaaaaa.converting.wav"
link.symlink_to(link_target)
os.utime(link, (OLD, OLD), follow_symlinks=False)
directory = folder / ".bbbbbbbbbbbb.converting.opus"
directory.mkdir()
os.utime(directory, (OLD, OLD))
NOTES.clear()
done = convert.sweep_temp_files(folder)
check("an old, exactly named temporary file is deleted, and reported", not stale.exists() and len(done) == 1
      and any("unfinished conversion" in n for n in NOTES), str(done))
check("a file still being written (new) is left", fresh_one.exists())
check("look-alike names are all left", all(p.exists() for p in decoys), str([p.name for p in decoys if not p.exists()]))
check("a link with the right name is left, and so is what it points to", link.is_symlink() and link_target.exists())
check("a folder with the right name is left", directory.is_dir())
real_euid = os.geteuid
os.geteuid = lambda: real_euid() + 1                                  # type: ignore[assignment]
stale2 = plant(".0123456789ac.converting.mp3")
check("a file that another user owns is left", convert.sweep_temp_files(folder) == [] and stale2.exists())
os.geteuid = real_euid                                                # type: ignore[assignment]
check("a folder that cannot be read is no crash", convert.sweep_temp_files(folder / "missing") == [])
check("the same name rule is used everywhere", CONVERT_TEMP_RE.match(".0123456789ab.converting.m4a")
      and not CONVERT_TEMP_RE.match(".0123456789ab.converting.mp3\n"))
sub = folder / "sub"
sub.mkdir()
deep = sub / ".1111111111aa.converting.mp3"
deep.write_bytes(b"x")
os.utime(deep, (OLD - 86400 * 2, OLD - 86400 * 2))
actions = library_moves.sweep_leftovers(folder, now=time.time() + 86400)
check("the library cleanup deletes old ones in subfolders too (6-hour age), and nothing it should not",
      not deep.exists() and not stale2.exists() and (folder / "song.mp3").exists() and link.is_symlink() and directory.is_dir(),
      str(actions))
src = tone(fresh() / "a.wav")
old_temp = src.parent / ".abcabcabcabc.converting.mp3"
old_temp.write_bytes(b"x")
os.utime(old_temp, (OLD, OLD))
convert._swept_folders.discard(str(src.parent))
result = convert.convert_file(src, OPTS)
check("converting in a folder reaps its old leftovers first, then converts",
      result.status == "converted" and not old_temp.exists() and (src.parent / "a.mp3").exists(), result.message)

print("2. caps on the output")
folder = fresh()
src = tone(folder / "five.wav", 5.0)
probe = convert._probe(src)
args = convert._output_limits(OPTS, probe)
check("a known length: -t is the length plus 5 % and 5 s; -fs is the size estimate",
      args[0] == "-t" and abs(float(args[1]) - (5.0 * 1.05 + 5)) < 0.5 and args[2] == "-fs" and int(args[3]) > 0, str(args))
no_length = convert._Probe(probe.container, None, probe.audio_index, probe.codec, probe.sample_rate, probe.channels,
                           None, False)
check("no known length: the longest and biggest the converter takes",
      convert._output_limits(OPTS, no_length) == ("-t", str(convert.MAX_SECONDS), "-fs", str(convert.MAX_BYTES)))
for caps, what in ((("-t", "1", "-fs", "100000000"), "-t 1 stops at one second"), (("-t", "10", "-fs", "9000"), "-fs 9000 stops at 9 kB")):
    tmp = convert._new_temp(src, "mp3")
    real_limits = convert._output_limits
    convert._output_limits = lambda o, p, c=caps: c                    # type: ignore[assignment]
    try:
        convert._run_ffmpeg(src, tmp, OPTS, probe, None)
    finally:
        convert._output_limits = real_limits
    made = convert._probe(tmp)
    size = tmp.stat().st_size
    ok = (made.duration or 0) < 1.6 if caps[1] == "1" else size <= 9000 + 4096
    check(f"ffmpeg really obeys it: {what}", ok, f"{made.duration} s, {size} bytes")
    tmp.unlink()
real_run = convert._run_ffmpeg
convert._output_limits = lambda o, p: ("-t", "2", "-fs", "100000000")  # type: ignore[assignment]
try:
    result = convert.convert_file(src, OPTS)
finally:
    convert._output_limits = real_limits
check("an output cut short by a cap is refused, not kept as if it were fine", result.status == "failed"
      and "length" in result.message and not (folder / "five.mp3").exists() and not leftovers(folder), result.message)

print("3. a source swapped while it is looked at")
folder = fresh()
src = tone(folder / "swap.wav", 1.0)
real_probe = convert._probe


def swapping_probe(path: Path):
    """The real answer, then somebody replaces the file."""
    answer = real_probe(path)
    if path == src:
        other = tone(folder / "other.wav", 1.0)
        os.replace(other, src)
    return answer


convert._probe = swapping_probe                                       # type: ignore[assignment]
try:
    result = convert.convert_file(src, OPTS)
finally:
    convert._probe = real_probe                                       # type: ignore[assignment]
check("a replaced file is not converted, and nothing is left", result.status == "failed" and "changed" in result.message
      and not leftovers(folder) and not (folder / "swap.mp3").exists(), result.message)
target = tone(folder / "real.wav", 1.0)
swapped = folder / "swapped.wav"
swapped.symlink_to(target)
check("a link is refused outright", convert.convert_file(swapped, OPTS).status == "failed")
check("a link to a folder is reported, not followed silently",
      (lambda f: any("link to a folder" in p for p in f.problems))(
          (lambda: ((folder / "ld").symlink_to(fresh()), convert.find_audio_files([str(folder)], True))[1])()))

print("4. hostile file names")
names = ["a\nb.wav", "a\x1b[31mred.wav", "--help.wav", "-i.wav", "file:evil.wav", "http:x.wav", "a b'c\"d.wav",
         "$(id).wav", "`id`.wav", "a;rm -rf x.wav", "a|b&c.wav", "‮gpj.wav", "x" * 120 + ".wav", "é名😀.wav", ".hidden.wav",
         "~weird.wav", "-.wav", "a:b.wav", "%n%s.wav", "..wav.wav"]
folder = fresh()
for name in names:
    try:
        src = tone(folder / name)
    except (OSError, subprocess.CalledProcessError):
        continue
    for fmt in ("mp3", "flac"):
        before = set(os.listdir(folder))
        result = convert.convert_file(src, convert.convert_options(fmt))
        added = set(os.listdir(folder)) - before
        ok = (result.status == "converted" and len(added) == 1 and is_audio(folder / next(iter(added)))
              and not re.search(r"[\x00-\x08\x0b-\x1f\x7f]", result.message))
        check(f"{name[:18]!r} -> {fmt}", ok, f"{result.status}: {result.message[:80]!r} {added}")
        for extra in added:
            (folder / extra).unlink()
        if not ok:
            break
check("nothing else was made (no stray option file like 'help' or 'i')", sorted(os.listdir(folder)) ==
      sorted(n for n in names if (folder / n).exists()))

print("5. fuzz")
pieces = ["\x00", "\x1b[2J", "\n", "\r", "\t", "‮", "​", "/", "\\", "..", ".", "-", "--", "~", "$", "`", "'", '"', ";", "|",
          "&", "%n", "名", "😀", "file:", "http://", "A" * 300, " "]
bad_ctrl = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")
problems_seen = []
for _ in range(400):
    text = "".join(RNG.choice(pieces) if RNG.random() < 0.7 else chr(RNG.randrange(1, 0x3000)) for _ in range(RNG.randrange(0, 12)))
    try:
        found = convert.find_audio_files([text, text + ".wav"], RNG.random() < 0.5)
    except Exception as exc:  # noqa: BLE001
        problems_seen.append(f"find: {type(exc).__name__} on {text[:30]!r}")
        continue
    if any(bad_ctrl.search(p) for p in found.problems) or found.files:
        problems_seen.append(f"find: control code or file for {text[:30]!r}")
    fmt, quality, rate, channels = (RNG.choice(["mp3", "m4a", "opus", "flac", "wav", "best", text]),
                                    RNG.choice([None, "auto", "128k", "16bit", "999k", text]),
                                    RNG.choice(["auto", "44.1k", "16k", "96k", text]),
                                    RNG.choice(["auto", "mono", "stereo", "5.1", text]))
    try:
        convert.convert_options(fmt, quality, rate, channels)
    except YTMusicWrapperError:
        pass
    except Exception as exc:  # noqa: BLE001
        problems_seen.append(f"options: {type(exc).__name__} on {fmt!r}/{quality!r}")
check("400 hostile names and settings: only clean answers or clean errors, never a file found", not problems_seen,
      "; ".join(problems_seen[:4]))
folder = fresh()
junk = {"empty.mp3": b"", "text.mp3": b"hello" * 1000, "zeros.wav": b"\0" * 100_000, "riff.wav": b"RIFF\xff\xff\xff\xffWAVE",
        "m3u.mp3": b"#EXTM3U\nfile:///etc/passwd\nhttp://evil.example/x.mp3\n", "concat.wav": b"ffconcat version 1.0\nfile /etc/passwd\n",
        "hls.m4a": b"#EXTM3U\n#EXT-X-VERSION:3\n#EXTINF:1,\nhttp://evil.example/seg.ts\n#EXT-X-ENDLIST\n",
        "sdp.mp3": b"v=0\r\nm=audio 5004 RTP/AVP 0\r\nc=IN IP4 127.0.0.1\r\n", "random.flac": RNG.randbytes(50_000)}
for name, data in junk.items():
    (folder / name).write_bytes(data)
for name in junk:
    result = convert.convert_file(folder / name, convert.convert_options("opus"))
    check(f"{name}: refused with a sentence, nothing made", result.status == "failed" and result.message
          and sorted(os.listdir(folder)) == sorted(junk), f"{result.status} {result.message[:80]}")

home = fresh()
for args in (("convert", "~nosuchuser/x.wav", "--format", "mp3"), ("--outdir", "~nosuchuser/lib", "convert", "x.wav", "--format", "mp3"),
             ("--outdir", "~nosuchuser/lib", "queue", "list")):
    done = cli(*args, home=home)
    check(f"a mistyped ~name in {args[0]} is a sentence and a failing exit, not a traceback",
          done.returncode != 0 and "Traceback" not in done.stderr and done.stderr.strip(), done.stderr[-200:])

print("6. Stop kills ffmpeg")
fake_dir = fresh()
pid_file = fake_dir / "pid"
fake = fake_dir / "fake_ffmpeg"
fake.write_text(f"#!/bin/sh\necho $$ > {pid_file}\nfor last; do :; done\necho partial > \"${{last#file:}}\"\nexec sleep 120\n")
fake.chmod(0o755)
real_resolve = convert._resolve_tool
convert._resolve_tool = lambda name, trusted: str(fake) if name == "ffmpeg" else real_resolve(name, trusted)  # type: ignore[assignment]
folder = fresh()
src = tone(folder / "s.wav", 2.0)
stop = threading.Event()
outcome: list = []
worker = threading.Thread(target=lambda: outcome.append(convert.convert_file(src, OPTS, None, stop.is_set)))
worker.start()
deadline = time.monotonic() + 15
while not pid_file.exists() and time.monotonic() < deadline:
    time.sleep(0.05)
pid = int(pid_file.read_text().strip() or 0) if pid_file.exists() else 0
check("the stand-in ffmpeg is running", pid > 0 and Path(f"/proc/{pid}").exists() if sys.platform.startswith("linux") else pid > 0)
started = time.monotonic()
stop.set()
worker.join(20)
convert._resolve_tool = real_resolve                                  # type: ignore[assignment]
gone = False
for _ in range(40):
    try:
        os.kill(pid, 0)
        state = Path(f"/proc/{pid}/stat").read_text().split()[2] if Path(f"/proc/{pid}/stat").exists() else "gone"
        if state == "Z":
            gone = False
    except (ProcessLookupError, FileNotFoundError):
        gone = True
        break
    time.sleep(0.1)
check("Stop answered within a second or two", not worker.is_alive() and time.monotonic() - started < 5)
check("the result says it was stopped, the original is untouched, no temporary file", outcome and outcome[0].status == "failed"
      and "stopped" in outcome[0].message and src.exists() and not leftovers(folder), str(outcome))
check("the ffmpeg process is gone (no zombie, no orphan)", gone)

folder = fresh()
big = folder / "long.flac"
subprocess.run([str(FFMPEG), "-loglevel", "error", "-f", "lavfi", "-i", "sine=frequency=440:duration=900:sample_rate=48000",
                "-ac", "2", str(big)], check=True)
stop = threading.Event()
outcome = []
worker = threading.Thread(target=lambda: outcome.append(convert.convert_file(
    big, convert.convert_options("mp3", "320k"), None, stop.is_set)))
worker.start()
deadline = time.monotonic() + 30
while not leftovers(folder) and time.monotonic() < deadline:
    time.sleep(0.05)
time.sleep(1.0)
grown = max((folder / n).stat().st_size for n in leftovers(folder)) if leftovers(folder) else 0
started = time.monotonic()
stop.set()
worker.join(20)
check("a real 15-minute conversion was under way (the temporary file had grown)", grown > 0, str(grown))
check("... and Stop ended it in about a second, leaving only the original", not worker.is_alive()
      and time.monotonic() - started < 5 and outcome and "stopped" in outcome[0].message
      and sorted(os.listdir(folder)) == ["long.flac"], str(outcome) + str(os.listdir(folder)))
children = subprocess.run(["pgrep", "-f", f"{folder}/.*converting"], capture_output=True, text=True).stdout.split() \
    if shutil.which("pgrep") else []
check("no ffmpeg of that run is left", not children, str(children))

print("7. a run killed with SIGKILL, then the reaper")
home = fresh()
folder = fresh()
big = folder / "long.flac"
shutil.copy2(SCRATCH / (big.parent.name) / "long.flac", big) if False else subprocess.run(
    [str(FFMPEG), "-loglevel", "error", "-f", "lavfi", "-i", "sine=frequency=440:duration=900:sample_rate=48000", "-ac", "2", str(big)],
    check=True)
env = {**os.environ, "HOME": str(home), "XDG_CONFIG_HOME": str(home / "cfg")}
proc = subprocess.Popen([sys.executable, str(ENTRY), "convert", str(big), "--format", "mp3", "--quality", "320k"], env=env,
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
deadline = time.monotonic() + 30
while not leftovers(folder) and time.monotonic() < deadline:
    time.sleep(0.05)
time.sleep(0.5)
os.killpg(proc.pid, signal.SIGKILL)
proc.wait(10)
time.sleep(0.5)
check("after SIGKILL the original is untouched and a temporary file is left (nothing could clean it)",
      big.exists() and len(leftovers(folder)) >= 1, str(os.listdir(folder)))
left = leftovers(folder)
check("the leftover has the exact name the reaper accepts", all(CONVERT_TEMP_RE.match(n) for n in left), str(left))
other = tone(folder / "next.wav", 1.0)
done = cli("convert", str(other), "--format", "mp3", home=home)
check("a new run right away does NOT delete a recent file (it could belong to a live run)",
      done.returncode == 0 and all((folder / n).exists() for n in left), done.stdout + done.stderr)
for name in left:
    os.utime(folder / name, (OLD, OLD))
other2 = tone(folder / "next2.wav", 1.0)
done = cli("convert", str(other2), "--format", "mp3", home=home)
check("once it is old, the next run in that folder deletes it and says so (on screen, not silently)",
      done.returncode == 0 and not leftovers(folder) and "unfinished conversion" in done.stderr + done.stdout,
      done.stdout + done.stderr)

print("8. several processes, one folder")
home = fresh()
folder = fresh()
for i in range(6):
    tone(folder / f"song{i}.wav", 1.0)
procs = [subprocess.Popen([sys.executable, str(ENTRY), "convert", str(folder), "--format", "mp3", "--keep"],
                          env={**os.environ, "HOME": str(home), "XDG_CONFIG_HOME": str(home / "cfg")},
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) for _ in range(3)]
outs = [p.communicate(timeout=300) for p in procs]
check("three runs at once all end cleanly", all(p.returncode == 0 for p in procs), str([(p.returncode, o[1][-120:]) for p, o in zip(procs, outs)]))
check("no temporary file is left", not leftovers(folder), str(os.listdir(folder)))
mp3s = sorted(p for p in folder.iterdir() if p.suffix == ".mp3")
check("every output is a real audio file", mp3s and all(is_audio(p) for p in mp3s), str([p.name for p in mp3s]))
check("every song has at least one output, and all six originals are still there",
      all(any(m.name.startswith(f"song{i}") for m in mp3s) for i in range(6)) and all((folder / f"song{i}.wav").exists() for i in range(6)))
folder = fresh()
for i in range(6):
    tone(folder / f"song{i}.wav", 1.0)
procs = [subprocess.Popen([sys.executable, str(ENTRY), "convert", str(folder), "--format", "mp3", "--replace", "--yes"],
                          env={**os.environ, "HOME": str(home), "XDG_CONFIG_HOME": str(home / "cfg")},
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) for _ in range(3)]
outs = [p.communicate(timeout=300) for p in procs]
mp3s = sorted(p for p in folder.iterdir() if p.suffix == ".mp3")
check("with Replace: no song is lost (every song has a real mp3), no temporary file",
      all(any(m.name.startswith(f"song{i}") and is_audio(m) for m in mp3s) for i in range(6)) and not leftovers(folder),
      str(os.listdir(folder)))
check("... and an original is deleted only when its mp3 exists",
      all(((folder / f"song{i}.wav").exists() or any(m.name.startswith(f"song{i}") for m in mp3s)) for i in range(6)))

print("9. the lock: one run per file")
import fcntl  # noqa: E402

folder = fresh()
src = tone(folder / "busy.wav", 1.0)
holder = os.open(src, os.O_RDONLY)
fcntl.flock(holder, fcntl.LOCK_EX)
result = convert.convert_file(src, OPTS)
check("a file another run holds is skipped with a sentence, nothing made", result.status == "skipped"
      and "another conversion" in result.message and sorted(os.listdir(folder)) == ["busy.wav"], result.message)
folder_run = convert.convert_files([src], OPTS)
check("... also through convert_files (a summary can count it as skipped)", folder_run and folder_run[0].status == "skipped")
done = cli("convert", str(src), "--format", "mp3", home=home)
check("... and from another process, through the real command (exit 0, says why)", done.returncode == 0
      and "another conversion" in done.stdout + done.stderr and sorted(os.listdir(folder)) == ["busy.wav"], done.stdout + done.stderr)
os.close(holder)
result = convert.convert_file(src, OPTS)
check("released: it converts normally", result.status == "converted" and (folder / "busy.mp3").exists(), result.message)
check("the lock leaves nothing behind (no lock file, no temporary file)", sorted(os.listdir(folder)) == ["busy.mp3", "busy.wav"])
src2 = tone(folder / "crash.wav", 1.0)
child = subprocess.Popen([sys.executable, "-c", "import fcntl,os,sys,time\nfd=os.open(sys.argv[1],os.O_RDONLY)\n"
                          "fcntl.flock(fd,fcntl.LOCK_EX)\nprint('held',flush=True)\ntime.sleep(60)", str(src2)],
                         stdout=subprocess.PIPE, text=True)
child.stdout.readline()                                               # type: ignore[union-attr]
check("a lock held by another process is respected", convert.convert_file(src2, OPTS).status == "skipped")
child.kill()
child.wait(10)
check("a process killed while holding the lock frees it at once (no stale lock to clean)",
      convert.convert_file(src2, OPTS).status == "converted")
check("a link is never opened for locking", convert.convert_file(folder / "busy.mp3", OPTS).status in ("skipped", "converted")
      and (lambda link: (link.symlink_to(src2), convert.convert_file(link, OPTS).status)[1])(folder / "lnk.wav") == "failed")

shutil.rmtree(SCRATCH, ignore_errors=True)
print("\nall passed" if not FAILURES else f"\n{FAILURES} failed")
sys.exit(1 if FAILURES else 0)
