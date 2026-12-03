"""ytmusic_cli/download_types.py: the small data containers of a download run (section 8).

TrackTask, Question and the result tuple, kept apart so download.py and library_moves.py can both use them
without importing each other.

Overview: Beginner Guide, chapter "ytmusic_cli/download_types.py".
"""

from dataclasses import dataclass, field
from typing import Any, Optional

from .constants import FALLBACK_ALBUM, FALLBACK_ARTIST, PODCAST_FOLDER
from .storage import _normalize_category, _true_category


@dataclass
class TrackTask:
    """Everything needed to download ONE track. Plain data, so it can travel as JSON.

        video_id, url, title      the track
        artist, album             as YouTube Music names them ("" if unknown)
        track_number, track_total the album's numbering (None for a single song)
        number, total             this track's place in its command ("[i/N]")
        audio_format, audio_quality, keep_video, cookie_source, skip_existing
                                  the options of the `download` command
        library_root              the library folder, as text
        verify_sidecar            True when an AcoustID key is configured
        podcast                   True for a podcast episode: it goes to <library>/Podcasts/<show>/ whatever
                                  its artist tag says (the folder name is a constant, never taken from the task)

    Made by: _build_tasks() and _task_from_dict(). Read by: _download_track().
    """
    video_id: str
    url: str
    title: str
    artist: str = ""
    album: str = ""
    track_number: Optional[int] = None
    track_total: Optional[int] = None
    number: int = 1
    total: int = 1
    audio_format: str = "m4a"
    keep_video: bool = False
    cookie_source: Optional[str] = None
    library_root: str = ""
    audio_quality: str = "auto"
    skip_existing: bool = True
    verify_sidecar: bool = False
    podcast: bool = False


@dataclass
class Question:
    """A question a background download cannot answer for itself.

        kind    "exists"  the track is already in your library
                "login"   YouTube wants a sign-in the tool may not use unasked
                "tags"    AcoustID names different tags than YouTube Music
        detail  short facts (text only) for showing the question and for
                carrying on once it is answered

    _download_track() returns one instead of asking at a keyboard. The
    background downloader parks it on thread 3 (section 8b).
    Made by: _download_track(). Read by: DownloaderSession.
    """
    kind: str
    detail: dict[str, Any] = field(default_factory=dict)


_TrackResult = tuple[str, bool, str, Optional[Question]]


@dataclass(frozen=True)
class _TrackNames:
    """A track's names, worked out once from its TrackTask.

    folder_artist / folder_album: safe folder names (_normalize_category); for a podcast episode
        folder_artist is PODCAST_FOLDER and folder_album the show;
    artist / album / title: the text written into the tags (_true_category);
    track_number / track_total: as YouTube Music gave them.
    """
    folder_artist: str
    folder_album: str
    artist: str
    album: str
    title: str
    track_number: Optional[int]
    track_total: Optional[int]

    @classmethod
    def of(cls, task: TrackTask) -> "_TrackNames":
        """The names of `task`. Called by: _download_track()."""
        return cls(
            folder_artist=PODCAST_FOLDER if task.podcast else _normalize_category(task.artist, FALLBACK_ARTIST),
            folder_album=_normalize_category(task.album, FALLBACK_ALBUM),
            artist=_true_category(task.artist, FALLBACK_ARTIST),
            album=_true_category(task.album, FALLBACK_ALBUM),
            title=_true_category(task.title, task.video_id),
            track_number=task.track_number, track_total=task.track_total,
        )
