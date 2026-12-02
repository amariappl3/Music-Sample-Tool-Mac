#!/usr/bin/env python3
"""tests/test_14_convert.py: the converter (ytmusic_cli/convert.py) and the `convert` command, with real ffmpeg.

Run:  python3 tests/test_14_convert.py
Generates small sound files (2 seconds), converts them between every pair of formats, and checks what comes
out (codec, length, tags, cover art, settings), what is left behind (nothing but the new file), what is
refused (text renamed to .mp3, playlists, links, other people's formats), and that Replace never deletes an
original unless the new file was checked. Skipped when ffmpeg or ffprobe is not installed.
"""

import contextlib
import io
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

PROJECT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT))

FFMPEG, FFPROBE = shutil.which("ffmpeg"), shutil.which("ffprobe")
if not (FFMPEG and FFPROBE):
    print("SKIP: ffmpeg and ffprobe are needed for these checks")
    sys.exit(0)

SCRATCH = Path(tempfile.mkdtemp(prefix="t14conv-"))
os.environ["XDG_CONFIG_HOME"] = str(SCRATCH / "config")
os.environ["HOME"] = str(SCRATCH / "home")
(SCRATCH / "home").mkdir()

from ytmusic_cli import cli, convert  # noqa: E402
from ytmusic_cli.constants import YTMusicWrapperError  # noqa: E402
from ytmusic_cli.models import QueueEntry  # noqa: E402
from ytmusic_cli.storage import LibraryIndex, PersistentQueue  # noqa: E402

FAILURES = 0
FOLDERS = 0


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


def ffmpeg(*args: str) -> None:
    """Run ffmpeg quietly; a failure here is a failure of the test itself."""
    done = subprocess.run([FFMPEG, "-loglevel", "error", "-y", *args], capture_output=True, text=True, check=False)
    if done.returncode != 0:
        raise RuntimeError(done.stderr)


def tone(path: Path, seconds: float = 2.0, *extra: str) -> Path:
    """Make a sound file of `seconds` seconds; the codec follows the name's ending."""
    ffmpeg("-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds}", *extra, str(path))
    return path


def probe(path: Path) -> dict:
    """ffprobe's answer about `path` as a dict."""
    done = subprocess.run([FFPROBE, "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(path)],
                          capture_output=True, text=True, check=False)
    return json.loads(done.stdout)


def audio_of(path: Path) -> dict:
    """The audio stream of `path`."""
    return next(s for s in probe(path)["streams"] if s["codec_type"] == "audio")


def leftovers(folder: Path) -> list[str]:
    """Temporary files left in `folder` (there must be none)."""
    return [p.name for p in folder.rglob("*") if convert._TEMP_MARK in p.name]


FORMATS = ("m4a", "mp3", "opus", "flac", "wav")
CODEC = {"m4a": "aac", "mp3": "mp3", "opus": "opus", "flac": "flac", "wav": "pcm_s16le"}

print("1. the settings")
check("the formats are the five, never 'best'", convert.CONVERT_FORMATS == FORMATS, str(convert.CONVERT_FORMATS))
for name, args in (("an unknown format", ("aiff",)), ("'best'", ("best",)), ("a bitrate for flac", ("flac", "192k")),
                   ("a bit depth for mp3", ("mp3", "16bit")), ("320k at 16 kHz (mp3 cannot)", ("mp3", "320k", "16k")),
                   ("a sample rate opus does not take", ("opus", "96k", "44.1k")), ("an empty format", ("",))):
    try:
        convert.convert_options(*args)
        check(f"refused: {name}", False)
    except YTMusicWrapperError as exc:
        check(f"refused: {name}", bool(str(exc)))
default = convert.convert_options("mp3")
check("no quality given: the balanced default of the format", default.quality == "192k" and not default.replace)
check("auto is kept as auto", convert.convert_options("m4a", "auto").quality == "auto")
sample = tone(fresh() / "p.wav")
probed = convert._probe(sample)
for fmt in FORMATS:
    args = convert.ffmpeg_args(convert.convert_options(fmt), probed)
    text = " ".join(args)
    check(f"{fmt}: the options come from the tables only (no file name or user text in them)",
          str(sample) not in text and sample.name not in text and "-vn" in args and "-map_metadata" in args, text)
check("mp3 192k: libmp3lame and the bitrate", "libmp3lame" in convert.ffmpeg_args(convert.convert_options("mp3"), probed)
      and "192k" in convert.ffmpeg_args(convert.convert_options("mp3"), probed))
check("flac 24bit: the 24 bit options",
      "s32" in convert.ffmpeg_args(convert.convert_options("flac", "24bit"), probed))
check("wav 24bit: pcm_s24le", "pcm_s24le" in convert.ffmpeg_args(convert.convert_options("wav", "24bit"), probed))
check("the tools get a short environment (no LD_PRELOAD, no BASH_ENV)",
      not {"LD_PRELOAD", "BASH_ENV", "LD_LIBRARY_PATH"} & set(
          (lambda: (os.environ.update(LD_PRELOAD="x", BASH_ENV="y", LD_LIBRARY_PATH="z"), convert._tool_env())[1])()))
for key in ("LD_PRELOAD", "BASH_ENV", "LD_LIBRARY_PATH"):
    os.environ.pop(key, None)

print("\n2. every format into every other (keep)")
SOURCES = {"wav": ("-c:a", "pcm_s16le"), "mp3": (), "m4a": (), "opus": (), "flac": ()}
# Homebrew's ffmpeg is built without libvorbis, and ffmpeg's own vorbis encoder can write nothing for a short
# tone. Then the source .ogg is made with Opus audio, which an .ogg file may hold too.
_ENCODER_LIST = subprocess.run([FFMPEG, "-hide_banner", "-encoders"], capture_output=True, text=True,
                               check=False).stdout
if "libvorbis" in _ENCODER_LIST:
    VORBIS_ARGS = ("-c:a", "libvorbis")
elif "libopus" in _ENCODER_LIST:
    VORBIS_ARGS = ("-c:a", "libopus")
else:
    VORBIS_ARGS = ("-c:a", "vorbis", "-strict", "-2")
OGG = ("ogg", VORBIS_ARGS)
bad_pairs = 0
total = 0
for src_fmt in (*SOURCES, "ogg"):
    folder = fresh()
    source = tone(folder / f"song.{src_fmt}", 2.0, *(SOURCES.get(src_fmt) or (OGG[1] if src_fmt == "ogg" else ())))
    original = source.read_bytes()
    for target in FORMATS:
        if target == src_fmt:
            result = convert.convert_file(source, convert.convert_options(target))
            check(f"{src_fmt} -> {target}: already in that format, skipped", result.status == "skipped")
            continue
        total += 1
        result = convert.convert_file(source, convert.convert_options(target))
        out = result.output
        ok = result.status == "converted" and out is not None and out.suffix == f".{target}" and out.parent == folder
        if ok and out is not None:
            stream = audio_of(out)
            seconds = float(probe(out)["format"]["duration"])
            ok = stream["codec_name"] == CODEC[target] and abs(seconds - 2.0) < 0.3
        ok = ok and source.read_bytes() == original and not leftovers(folder)
        bad_pairs += not ok
        if not ok:
            check(f"{src_fmt} -> {target}", False, f"{result}")
        if out is not None and out.exists():
            out.unlink()
check(f"{total} conversions: right codec, right length, original untouched, nothing left behind", bad_pairs == 0,
      f"{bad_pairs} bad")

print("\n3. tags, cover art, quality, rate, channels")
folder = fresh()
cover = folder / "cover.jpg"
ffmpeg("-f", "lavfi", "-i", "color=c=red:s=64x64", "-frames:v", "1", str(cover))
tagged = folder / "tagged.mp3"
ffmpeg("-f", "lavfi", "-i", "sine=frequency=440:duration=2", "-i", str(cover), "-map", "0:a", "-map", "1:v", "-c:a",
       "libmp3lame", "-c:v", "mjpeg", "-id3v2_version", "3", "-metadata", "title=Hello", "-metadata", "artist=Me",
       "-metadata", "album=Disc", "-disposition:v", "attached_pic", str(tagged))
for target in ("m4a", "mp3", "flac", "opus", "wav"):
    if target == "mp3":
        out_result = convert.convert_file(tagged, convert.convert_options("mp3", replace=True))
        check("mp3 -> mp3 re-encoded in place keeps tags and cover",
              out_result.status == "converted" and probe(tagged)["format"].get("tags", {}).get("title") == "Hello"
              and any(s["codec_type"] == "video" for s in probe(tagged)["streams"]))
        continue
    out_result = convert.convert_file(tagged, convert.convert_options(target))
    info = probe(out_result.output) if out_result.output else {"format": {}, "streams": []}
    tags = {k.lower(): v for k, v in info["format"].get("tags", {}).items()}
    for stream_info in info["streams"]:                      # ogg and opus keep their tags on the stream
        tags.update({k.lower(): v for k, v in stream_info.get("tags", {}).items()})
    has_cover = any(s["codec_type"] == "video" for s in info["streams"])
    if target == "wav":                       # wav keeps what it can; the cover cannot be held
        check("wav: converted, no cover (it cannot hold one), no failure", out_result.status == "converted" and not has_cover)
    elif target == "opus":
        check("opus: tags kept, cover left out without failing",
              out_result.status == "converted" and tags.get("title") == "Hello" and not has_cover, str(tags))
    else:
        check(f"{target}: title, artist, album and the cover art carried over",
              tags.get("title") == "Hello" and tags.get("artist") == "Me" and tags.get("album") == "Disc" and has_cover,
              f"{tags} cover={has_cover}")
folder = fresh()
stereo = tone(folder / "s.wav", 2.0, "-ac", "2", "-ar", "44100")
made = convert.convert_file(stereo, convert.convert_options("mp3", "128k", "22.05k", "mono"))
stream = audio_of(made.output) if made.output else {}
check("sample rate and channels asked for are what comes out", stream.get("sample_rate") == "22050"
      and stream.get("channels") == 1, str(stream))
made = convert.convert_file(stereo, convert.convert_options("flac", "24bit"))
check("flac 24bit gives 24-bit audio", made.output is not None and
      (audio_of(made.output).get("bits_per_raw_sample") == "24" or audio_of(made.output).get("sample_fmt") == "s32"))
low = convert.convert_file(stereo, convert.convert_options("m4a", "64k"))
high = convert.convert_file(stereo, convert.convert_options("m4a", "256k"))
check("a higher bitrate makes a bigger file", low.output is not None and high.output is not None
      and low.output.stat().st_size < high.output.stat().st_size)

print("\n4. names, and where the file goes")
folder = fresh()
names = ["-i evil.wav", "a b 'q' \"d\".wav", "x;rm -rf y.wav", "concat:a|b.wav", "file:x.wav", "http:foo.wav",
         "über 音楽.wav", "$(id).wav", "a\nb.wav", "--help.wav"]
for name in names:
    tone(folder / name, 1.0)
results = [convert.convert_file(folder / name, convert.convert_options("mp3")) for name in names]
check("every odd name converts, the new file beside the original, with the new ending",
      all(r.status == "converted" and r.output is not None and r.output.parent == folder and r.output.suffix == ".mp3"
          for r in results), str([r.message for r in results if r.status != "converted"]))
check("no message holds a line break or control character (names are made printable)",
      all("\n" not in r.message and "\x1b" not in r.message for r in results))
check("no stray file was made by a name acting as an option or command", sorted(p.name for p in folder.iterdir())
      == sorted(names + [Path(n).with_suffix(".mp3").name for n in names]), str(sorted(p.name for p in folder.iterdir())))
folder = fresh()
song = tone(folder / "Song.wav", 1.0)
(folder / "Song.mp3").write_bytes(b"someone else's file")
made = convert.convert_file(song, convert.convert_options("mp3"))
check("a name already taken is never overwritten: 'Song (2).mp3'", made.output == folder / "Song (2).mp3"
      and (folder / "Song.mp3").read_bytes() == b"someone else's file", str(made))
os.symlink("/nonexistent", folder / "Song (3).mp3")
made = convert.convert_file(song, convert.convert_options("mp3"))
check("a dangling link in the way counts as taken too", made.output == folder / "Song (4).mp3", str(made))
folder = fresh()
song = tone(folder / "m.wav", 1.0)
os.chmod(song, 0o640)
made = convert.convert_file(song, convert.convert_options("mp3"))
check("the new file has the original's permissions (no execute bit)",
      made.output is not None and stat.S_IMODE(made.output.stat().st_mode) == 0o640)
os.chmod(song, 0o755)
made = convert.convert_file(song, convert.convert_options("opus"))
check("an executable original gives a non-executable file", made.output is not None
      and stat.S_IMODE(made.output.stat().st_mode) == 0o644)

print("\n5. what is refused")
folder = fresh()
text = folder / "text.mp3"
text.write_text("this is just words\n")
empty = folder / "empty.mp3"
empty.write_bytes(b"")
playlist = folder / "list.m4a"
playlist.write_text("#EXTM3U\n#EXT-X-VERSION:3\n#EXTINF:2,\nhttp://127.0.0.1:9/never.mp3\n")
concat = folder / "script.wav"
concat.write_text("ffconcat version 1.0\nfile 'text.mp3'\n")
silent_video = folder / "video-only.mp4"
ffmpeg("-f", "lavfi", "-i", "color=c=blue:s=64x64:d=1", "-an", str(silent_video))
sound_video = folder / "video-sound.mp4"
ffmpeg("-f", "lavfi", "-i", "color=c=blue:s=64x64:d=1", "-f", "lavfi", "-i", "sine=duration=1", "-shortest", str(sound_video))
good = tone(folder / "good.wav", 1.0)
link = folder / "link.wav"
os.symlink(good, link)
before_names = {p.name for p in folder.iterdir()}
for item, why in ((text, "text renamed to .mp3"), (empty, "an empty file"), (playlist, "a playlist that names a web address"),
                  (concat, "an ffconcat script"), (silent_video, "a video with no sound")):
    result = convert.convert_file(item, convert.convert_options("mp3"))
    check(f"refused: {why}", result.status == "failed" and result.output is None, str(result))
result = convert.convert_file(link, convert.convert_options("mp3"))
check("refused: a link to a file (even a good one)", result.status == "failed" and "link" in result.message, str(result))
result = convert.convert_file(folder / "nothing-here.wav", convert.convert_options("mp3"))
check("refused: a file that is not there", result.status == "failed")
result = convert.convert_file(folder, convert.convert_options("mp3"))
check("refused: a folder given as a file", result.status == "failed")
result = convert.convert_file(sound_video, convert.convert_options("mp3"))
check("a video with sound: the sound is converted and the video's absence is said",
      result.status == "converted" and "video" in result.message, str(result))
check("nothing was made for the refused ones, and nothing is left behind",
      {p.name for p in folder.iterdir()} == before_names | {"video-sound.mp3"} and not leftovers(folder),
      str(sorted(p.name for p in folder.iterdir())))
check("the refused files are exactly as they were", text.read_text() == "this is just words\n" and empty.read_bytes() == b"")

print("\n6. limits")
folder = fresh()
song = tone(folder / "lim.wav", 2.0)
real = (convert.MAX_BYTES, convert.MAX_SECONDS, shutil.disk_usage)
convert.MAX_BYTES = 10
check("a file over the size limit is refused", convert.convert_file(song, convert.convert_options("mp3")).status == "failed")
convert.MAX_BYTES = real[0]
convert.MAX_SECONDS = 1
check("a file over the length limit is refused", convert.convert_file(song, convert.convert_options("mp3")).status == "failed")
convert.MAX_SECONDS = real[1]
convert.shutil.disk_usage = lambda _p: shutil._ntuple_diskusage(100, 99, 1)  # type: ignore[attr-defined]
made = convert.convert_file(song, convert.convert_options("mp3"))
convert.shutil.disk_usage = real[2]
check("too little free space is refused before anything is written", made.status == "failed" and "space" in made.message
      and not leftovers(folder), str(made))
check("after the limits are restored the file converts", convert.convert_file(song, convert.convert_options("mp3")).status
      == "converted")

print("\n7. Replace: the original goes only after the new file passed")
folder = fresh()
song = tone(folder / "r.wav", 2.0)
made = convert.convert_file(song, convert.convert_options("mp3", replace=True))
check("Replace deletes the original and keeps the new file", made.status == "converted" and made.replaced
      and not song.exists() and made.output is not None and made.output.is_file(), str(made))
folder = fresh()
song = tone(folder / "ip.mp3", 2.0, "-b:a", "256k")
big = song.stat().st_size
made = convert.convert_file(song, convert.convert_options("mp3", "64k", replace=True))
check("the same format with Replace is re-encoded in place (smaller, same name, nothing else made)",
      made.status == "converted" and song.stat().st_size < big and [p.name for p in folder.iterdir()] == ["ip.mp3"], str(made))
check("the same format without Replace is skipped", convert.convert_file(song, convert.convert_options("mp3")).status == "skipped")

real_run = convert._run_ffmpeg


def faulty(kind: str):
    """A stand-in for ffmpeg that goes wrong in one way."""
    def run(source, tmp, options, probe_, cancel):
        if kind == "garbage":
            tmp.write_bytes(b"not audio at all")
        elif kind == "long":
            tone(tmp.with_name("long.wav"), 9.0)
            shutil.copy(tmp.with_name("long.wav"), tmp)
            os.rename(tmp.with_name("long.wav"), tmp.with_name("gone.wav"))
            os.unlink(tmp.with_name("gone.wav"))
        elif kind == "wrongcodec":
            real_run(source, tmp, convert.convert_options("flac"), probe_, cancel)
        elif kind == "changes":
            real_run(source, tmp, options, probe_, cancel)
            with source.open("ab") as handle:
                handle.write(b"\0" * 16)
        elif kind == "empty":
            tmp.write_bytes(b"")
        elif kind == "cancel":
            raise convert.Cancelled
        elif kind == "error":
            raise YTMusicWrapperError("ffmpeg could not make the file (exit 1): pretend")
    return run


for kind, wanted in (("garbage", "failed"), ("long", "failed"), ("wrongcodec", "failed"), ("empty", "failed"),
                     ("cancel", "failed"), ("error", "failed")):
    folder = fresh()
    song = tone(folder / "k.wav", 2.0)
    original = song.read_bytes()
    convert._run_ffmpeg = faulty(kind)
    try:
        made = convert.convert_file(song, convert.convert_options("mp3", replace=True))
    finally:
        convert._run_ffmpeg = real_run
    check(f"{kind}: failed, the original untouched, no new file, no temporary file",
          made.status == wanted and song.read_bytes() == original and not made.replaced
          and sorted(p.name for p in folder.iterdir()) == ["k.wav"], f"{made} {sorted(p.name for p in folder.iterdir())}")
folder = fresh()
song = tone(folder / "c.wav", 2.0)
convert._run_ffmpeg = faulty("changes")
try:
    kept = convert.convert_file(song, convert.convert_options("mp3", replace=True))
    in_place_song = tone(folder / "d.mp3", 2.0)
    kept_in_place = convert.convert_file(in_place_song, convert.convert_options("mp3", "64k", replace=True))
finally:
    convert._run_ffmpeg = real_run
check("an original that changed while converting is kept (the new file is made, nothing is deleted)",
      kept.status == "converted" and not kept.replaced and song.exists() and "kept" in kept.message, str(kept))
check("an in-place replace of a file that changed meanwhile is refused", kept_in_place.status == "failed"
      and "changed" in kept_in_place.message, str(kept_in_place))
check("and no temporary file is left", not leftovers(folder))

print("\n8. Replace follows the file in the library and the queue")
library = fresh()
song = tone(library / "Track [AAAAAAAAAAA].m4a", 2.0)
note = library / "Track [AAAAAAAAAAA].note.txt"
note.write_text("my note\n")
LibraryIndex(library).record("AAAAAAAAAAA", song, artist="A", album="B", title="Track")
queue = PersistentQueue(library)
queue.add([QueueEntry(video_id="AAAAAAAAAAA", title="Track", artist="A", target=str(song), source="local")])
made = convert.convert_file(song, convert.convert_options("mp3", replace=True), library)
new = library / "Track [AAAAAAAAAAA].mp3"
check("the converted file exists and the original is gone", made.status == "converted" and new.is_file() and not song.exists())
index = LibraryIndex(library)
check("the library index now names the new file", index.lookup("AAAAAAAAAAA") == new, str(index.lookup("AAAAAAAAAAA")))
check("the queue entry plays the new file", PersistentQueue(library).entries()[0].target == str(new))
check("the .note.txt followed the file", (library / "Track [AAAAAAAAAAA].note.txt").is_file())
other = tone(library / "Other [BBBBBBBBBBB].m4a", 1.0)
LibraryIndex(library).record("BBBBBBBBBBB", other, title="Other")
convert.convert_file(other, convert.convert_options("flac"), library)
check("keep mode leaves the index and the queue alone", LibraryIndex(library).lookup("BBBBBBBBBBB") == other)

print("\n9. finding the files")
folder = fresh()
(folder / "sub" / "deep").mkdir(parents=True)
tone(folder / "one.wav", 1.0)
tone(folder / "two.mp3", 1.0)
tone(folder / "sub" / "three.flac", 1.0)
tone(folder / "sub" / "deep" / "four.ogg", 1.0, *VORBIS_ARGS)
(folder / "notes.txt").write_text("hi")
(folder / ".abc123.converting.mp3").write_bytes(b"temp")
os.symlink(folder / "one.wav", folder / "link.wav")
os.symlink(folder / "sub", folder / "linkdir")
flat = convert.find_audio_files([str(folder)])
deep = convert.find_audio_files([str(folder)], recursive=True)
check("a folder gives its audio files only (no text, no temporary file, no link)",
      sorted(p.name for p in flat.files) == ["one.wav", "two.mp3"], str([p.name for p in flat.files]))
check("--recursive adds the subfolders (a linked folder is not followed)",
      sorted(p.name for p in deep.files) == ["four.ogg", "one.wav", "three.flac", "two.mp3"], str([p.name for p in deep.files]))
check("a linked file in a folder is reported", any("link" in p for p in flat.problems), str(flat.problems))
named = convert.find_audio_files([str(folder / "one.wav"), str(folder / "one.wav"), str(folder / "none.wav"),
                                  str(folder / "link.wav"), str(folder / "linkdir"), "", "x" * 5000])
check("files named by hand: once each; missing, links and empty names are reported",
      [p.name for p in named.files] == ["one.wav"] and len(named.problems) == 5, str(named.problems))
empty_dir = fresh()
check("an empty folder is reported", convert.find_audio_files([str(empty_dir)]).problems != [])
cap = convert.MAX_FILES
convert.MAX_FILES = 2
capped = convert.find_audio_files([str(folder)], recursive=True)
convert.MAX_FILES = cap
check("the number of files in one run is capped, and it says so", len(capped.files) == 2
      and any("first 2" in p for p in capped.problems), str(capped.problems))

print("\n10. the saved choice")
check("nothing saved: Keep", convert.replace_setting() is False)
convert.store_replace(True)
check("saved Replace is read back", convert.replace_setting() is True)
cfg = SCRATCH / "config" / "ytmusic-cli" / "cookies.json"
saved = json.loads(cfg.read_text()) if cfg.exists() else {}
check("it is stored in the settings file as true", saved.get(convert.SETTING) is True, str(saved))
cfg.write_text(json.dumps({convert.SETTING: "yes"}))
check("a value that is not exactly true counts as Keep", convert.replace_setting() is False)
convert.store_replace(False)
check("saving Keep removes the entry", convert.SETTING not in json.loads(cfg.read_text()))

print("\n11. the command")


def run(*args: str, stdin_tty: bool = False) -> tuple[int, str, str]:
    """Run `convert ...` in this process; (exit code, what it printed, what it said on stderr)."""
    out, err = io.StringIO(), io.StringIO()
    real_isatty = sys.stdin.isatty
    sys.stdin.isatty = lambda: stdin_tty  # type: ignore[method-assign]
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(["convert", *args, "--outdir", str(SCRATCH / "lib")])
    finally:
        sys.stdin.isatty = real_isatty  # type: ignore[method-assign]
    return code, out.getvalue(), err.getvalue()


folder = fresh()
one, two = tone(folder / "a.wav", 1.0), tone(folder / "b.wav", 1.0)
code, out, err = run(str(folder), "--format", "mp3")
check("a folder run converts every file, keeps the originals, and exits 0",
      code == 0 and one.exists() and two.exists() and (folder / "a.mp3").is_file() and "2 converted" in out, out + err)
code, out, err = run(str(folder), "--format", "mp3")
check("run again: the ones that exist get 'name (2)' (nothing overwritten), exit 0", code == 0
      and (folder / "a (2).mp3").is_file(), out + err)
code, out, err = run(str(folder / "a.wav"), "--format", "opus", "--replace")
check("--replace with no terminal and no --yes: refused, nothing deleted", code == 1 and one.exists() and "--yes" in err, out + err)
code, out, err = run(str(folder / "a.wav"), "--format", "opus", "--replace", "--yes")
check("--replace --yes: converted and the original deleted", code == 0 and not one.exists() and (folder / "a.opus").is_file(),
      out + err)
code, out, err = run(str(folder / "b.wav"), "--format", "wav", "--keep")
check("a file already in the format is skipped, exit 0", code == 0 and "SKIPPED" in out and "1 skipped" in out, out)
junk = folder / "junk.mp3"
junk.write_text("words")
code, out, err = run(str(junk), "--format", "wav")
check("a file that fails: FAILED, exit 1", code == 1 and "FAILED" in out and "1 failed" in out, out)
code, out, err = run(str(folder / "b.wav"), "--format", "flac", "--json")
data = json.loads(out) if out.strip().startswith("{") else {}
check("--json: one object with the counts and one entry per file", data.get("converted") == 1
      and data["results"][0]["status"] == "converted" and data["results"][0]["output"].endswith("b.flac"), out[:300])
for what, argv in (("no format", [str(folder / "b.wav")]), ("'best'", [str(folder / "b.wav"), "--format", "best"]),
                   ("a bad pair", [str(folder / "b.wav"), "--format", "mp3", "--quality", "16bit"]),
                   ("no files", ["--format", "mp3"]), ("nothing usable", [str(folder / "missing.wav"), "--format", "mp3"])):
    code, out, err = run(*argv)
    check(f"refused with a sentence and exit 1: {what}", code == 1 and "Error" in err, out + err)
code, out, err = run("--default-mode", "replace")
check("--default-mode replace saves the choice", code == 0 and convert.replace_setting() is True, out + err)
code, out, err = run(str(folder / "b.wav"), "--format", "opus")
check("a saved Replace asks too: no terminal, no --yes, refused", code == 1 and (folder / "b.wav").exists(), out + err)
code, out, err = run(str(folder / "b.wav"), "--format", "opus", "--keep")
check("--keep overrides a saved Replace for one run", code == 0 and (folder / "b.wav").exists(), out + err)
code, out, err = run("--default-mode", "keep")
check("--default-mode keep saves Keep", code == 0 and convert.replace_setting() is False)
try:
    run(str(folder / "b.wav"), "--format", "flac", "--replace", "--keep")
    refused = False
except SystemExit as exc:
    refused = exc.code == 2
check("--replace together with --keep is refused by the parser", refused)

shutil.rmtree(SCRATCH, ignore_errors=True)
print(f"\n{FAILURES} failed" if FAILURES else "\nall passed")
sys.exit(1 if FAILURES else 0)
