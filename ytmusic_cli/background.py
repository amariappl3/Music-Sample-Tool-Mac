"""ytmusic_cli/background.py: the background downloader.

Overview: Beginner Guide, chapter "ytmusic_cli/background.py".
"""

import contextlib
import json
import os
import shutil
import signal
import socket
import stat
import threading
import time
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Optional

from .constants import (
    _CONTROL_RE, _DL_IDLE_EXIT, _LATER_DEFAULT_HOURS, _LATER_MAX_TRACKS, _DL_MAX_QUESTIONS, _DL_MAX_WAITING, _DL_NORMAL_THREADS, _DL_QUESTION_MAX_AGE,
    _DL_SOCKET_NAME, _DL_SOCKET_PATH_MAX,
    _DL_MAX_UNSAVED_REPORTS, _DL_STOP_WAIT, _DL_TRACE_NAME, _MAX_INPUT, FALLBACK_ALBUM,
    FALLBACK_ARTIST, PROG, YTMusicWrapperError,
)
from .hardening import (
    _clamp_text, _env_flag, _new_staging_dir, _peer_credentials_ok,
    _set_trace_file, _trace,
)
from .storage import _true_category, LibraryIndex
from .downloader_state import _dl_file, _notice_set
from .job_notes import job_scope, prune_old_logs
from .keyring_logins import _is_unlocked_copy
from .download import _download_track_safely
from .download_types import Question, TrackTask
from .download_requests import (   # checking an "add" request, and the _Batch it becomes
    _album_check_note, _Batch, _batch_from_request,
)
from .later import later_add, later_hours_problem
from .library_moves import sweep_leftovers
from .login_errors import _looks_rate_limited
from .tagging import _acoustid_ready, _retag_existing
from .answers import MENU_KINDS, _question_signature, custom_tags, menu_keys
from .downloader_client import (
    _desktop_notice, _dl_connect, _dl_read_line, _load_reports, _QUESTION_CHOICES, _save_report,
)
from .gdrive_queue import UploadJob, UploadQueue, check_upload_request


# ============================================================================
# 8b. BACKGROUND DOWNLOADER (threads, queues, parked questions, banner)
# ============================================================================
# Overview: Beginner Guide, chapter "ytmusic_cli/background.py".


# ---- the session itself -----------------------------------------------------



@dataclass
class _ParkedItem:
    """One question waiting on thread 3, with the track it belongs to.

    answer stays None until you answer it with `download --status` (or
    thread 3 fills in a saved answer).
        by_rule        True when the answer came from a saved answer, not from you
        manual         True after a saved answer did not work: saved answers
                       are then never used for it again; it waits for YOU
        retry_question, retry_answer, retry_login
                       for a "failed" question: what was tried, so "retry"
                       can try the same thing again
        login          for a "login" answer: the login sent with it (your
                       saved login, opened by the terminal that answered);
                       None means the Firefox login
    Made by: DownloaderSession._park(). Used by: DownloaderSession.
    """
    id: int
    job_id: int
    task: TrackTask
    question: Question
    created: float = field(default_factory=time.monotonic)
    answer: Optional[str] = None
    by_rule: bool = False
    manual: bool = False
    retry_question: Optional[Question] = None
    retry_answer: Optional[str] = None
    retry_login: Optional[str] = None
    login: Optional[str] = None
    tags: Optional[dict[str, Any]] = None




class DownloaderSession:
    """The background downloader: three threads, their queues, held tracks and questions, and (when an
    upload is asked for) a fourth thread that uploads to Google Drive (gdrive_queue.UploadQueue).

    One lock (self.cond, a threading.Condition) guards every list below, so
    the threads and the socket loop never change them at the same moment.
    Every queue entry is ONE track, written (batch, track).

        queues[0], queues[1]   the queues of download threads 1 and 2
        running[0], running[1] the entry each of them is working on (or None)
        held                   entries that have no thread yet (rule above)
        active_ids             video IDs being downloaded right now, so the
                               same track never downloads twice at once
        batches                the commands that still have tracks to finish
        questions              thread 3's queue, oldest first
        saved_answers          "same problem" key -> the answer you chose to use
                               for every question like it (until the session ends)
        saved_logins           "same problem" key -> the login sent with a saved
                               "login" answer (kept until the session ends)
        resolving              the question thread 3 is carrying out now
        rate_limited           tracks that failed because YouTube limited the connection, by video
                               ID (at most _LATER_MAX_TRACKS); `download --defer` saves them for later
        uploader               the upload queue (thread 4), or None until the first "upload" request; while
                               it is busy download thread 2 takes no new track (_upload_busy())
        unsaved_reports        job reports that could not be written to disk yet;
                               each later report retries them (at most _DL_MAX_UNSAVED_REPORTS)
        _banner_lock           the one thread writing the banner file; files and desktop
                               notices are written OUTSIDE self.cond, so a slow disk
                               never makes `status` or a new command wait

    Made by: _downloader_main().
    """

    def __init__(self) -> None:
        """Set up empty queues. The threads start in start_threads().

        Called by: _downloader_main().
        """
        self.cond = threading.Condition()
        self._banner_lock = threading.Lock()       # only one thread writes the banner file at a time (not self.cond)
        self.queues: list[list[tuple[_Batch, TrackTask]]] = [[] for _ in range(_DL_NORMAL_THREADS)]
        self.running: list[Optional[tuple[_Batch, TrackTask]]] = [None] * _DL_NORMAL_THREADS
        self.held: list[tuple[_Batch, TrackTask]] = []
        self.batches: dict[int, _Batch] = {}
        self.questions: list[_ParkedItem] = []
        self.unsaved_reports: list[dict[str, Any]] = []     # reports that could not be written yet; retried by _report
        self.resolving: Optional[_ParkedItem] = None
        self.rate_limited: dict[str, TrackTask] = {}   # video ID -> a track YouTube's limit stopped (see defer())
        self.libraries: dict[str, "LibraryIndex"] = {}
        self._swept: set[str] = set()   # libraries already swept for leftovers
        # Job numbers carry on from the saved reports, so "Job 7" is never two different jobs.
        self.next_job = 1 + max((r["job"] for r in _load_reports() if isinstance(r.get("job"), int)), default=0)
        self.next_question = 1
        self.active_ids: set[str] = set()
        self.saved_answers: dict[str, str] = {}
        self.saved_logins: dict[str, str] = {}
        self.unlocked: set[str] = set()
        self.stopping = False
        self.banner_on = False
        self.idle_since = time.monotonic()
        self.threads: list[threading.Thread] = []
        self.uploader: Optional[UploadQueue] = None   # thread 4, made by the first "upload" request (_uploads())

    def _sweep_once(self, root: Path) -> None:
        """Remove what an interrupted run left in one library (once per library, per run of the tool).

        Called by: DownloaderSession._run_track().
        """
        with self.cond:
            if str(root) in self._swept:
                return
            self._swept.add(str(root))
        sweep_leftovers(root)

    def start_threads(self) -> None:
        """Start download threads 1 and 2 and the question thread (thread 3).

        Called by: _downloader_main().
        """
        for number in range(1, _DL_NORMAL_THREADS + 1):
            self.threads.append(threading.Thread(
                target=self._normal_thread, args=(number,),
                name=f"download-{number}", daemon=True))
        self.threads.append(threading.Thread(
            target=self._question_thread, name="download-3", daemon=True))
        for thread in self.threads:
            thread.start()

    def wait_for_threads(self, timeout: float) -> None:
        """Wait up to `timeout` seconds in total for the threads to finish.

        Called by: _downloader_main().
        """
        deadline = time.monotonic() + timeout
        for thread in self.threads:
            thread.join(max(0.0, deadline - time.monotonic()))

    # ---- placing tracks -----------------------------------------------------

    def _pick_thread_locked(self) -> Optional[int]:
        """Where the oldest held track should go: 1, 2, or None (keep holding it).

        The rule is in the section header above. "Shorter" counts the
        tracks waiting in a queue, not the one being downloaded. While an
        upload runs, thread 2 is paused and only an idle thread 1 takes a
        track (the rest stay held). The caller holds self.cond.
        Called by: DownloaderSession._dispatch_locked().
        """
        if self._upload_busy():
            # Thread 2 is paused while an upload runs: only thread 1 may take a track, and only when it is idle.
            return 1 if self.running[0] is None and not self.queues[0] else None
        for index in range(_DL_NORMAL_THREADS):
            if self.running[index] is None and not self.queues[index]:
                return index + 1
        lengths = [len(queue) for queue in self.queues]
        if len(set(lengths)) == 1:
            return None
        return lengths.index(min(lengths)) + 1

    def _dispatch_locked(self) -> None:
        """Place held tracks, oldest first, for as long as the rule names a thread.

        Runs whenever a queue may have become shorter. The caller holds self.cond.
        Called by: DownloaderSession.add_job(), DownloaderSession._normal_thread(),
        DownloaderSession._uploads_idle().
        """
        while self.held:
            number = self._pick_thread_locked()
            if number is None:
                _trace("_dispatch_locked", f"{len(self.held)} track(s) held: both queues are equally long")
                return
            entry = self.held.pop(0)
            self.queues[number - 1].append(entry)
            _trace("_dispatch_locked",
                   f"track {entry[1].number} of job {entry[0].id} placed on download thread {number}")
            self.cond.notify_all()

    def add_job(self, request: dict[str, Any]) -> dict[str, Any]:
        """Handle an "add" request: check it, split it into one entry per track, place them.

        Called by: DownloaderSession._handle().
        """
        with self.cond:
            if self.stopping:
                return {"ok": False, "error": "the downloader is shutting down; try again in a moment"}
            batch = _batch_from_request(request, self.next_job)
            waiting = len(self.held) + sum(len(queue) for queue in self.queues)
            if waiting + batch.total > _DL_MAX_WAITING:
                return {"ok": False, "error": f"too many tracks are already waiting "
                        f"({waiting}); try again when some have finished"}
            self.next_job += 1
            self.batches[batch.id] = batch
            self.unlocked.update(task.cookie_source for task in batch.tasks
                                 if task.cookie_source and _is_unlocked_copy(task.cookie_source))
            for task in batch.tasks:
                self.held.append((batch, task))
            self._dispatch_locked()
            return {
                "ok": True, "job": batch.id, "tracks": batch.total,
                "placed": [sum(1 for b, _t in queue if b is batch) for queue in self.queues],
                "held": sum(1 for b, _t in self.held if b is batch),
                "album_check": _album_check_note(batch.kind, batch.expected, batch.total),
            }

    # ---- uploads to Google Drive (thread 4) ---------------------------------

    def _upload_busy(self) -> bool:
        """True while an upload job is queued or running (a plain read, safe with self.cond held).

        Called by: DownloaderSession._pick_thread_locked(), _normal_thread(), _idle_too_long().
        """
        uploader = self.uploader
        return uploader is not None and uploader.busy

    def _uploads(self) -> UploadQueue:
        """The upload queue, made (with its thread's join entry) on the first upload request.

        Called by: DownloaderSession.add_upload().
        """
        with self.cond:
            if self.uploader is None:
                self.uploader = UploadQueue(report=self._report_upload, on_change=self._uploads_idle,
                                            new_question_id=self._new_question_id, settled=self._upload_settled,
                                            questions_changed=self._sync_attention)
            return self.uploader

    def _new_question_id(self) -> int:
        """The next question number, shared by download and upload questions so they never clash.

        Called by: the upload queue (given to it in DownloaderSession._uploads()), with no lock of its own held.
        """
        with self.cond:
            number = self.next_question
            self.next_question += 1
            return number

    def _upload_settled(self, job_id: int, files_left: int, failed: list[tuple[str, str]], answered: bool) -> None:
        """An upload question ended (answered, expired or dropped): its files no longer wait in the job's report.

        Called by: the upload queue, as its settled callback (given to it in DownloaderSession._uploads()).
        """
        self._report(job_id, parked=-files_left, failed=failed, answered=1 if answered else 0)

    def _uploads_idle(self) -> None:
        """The upload queue went idle: thread 2 may work again and held tracks are placed.

        Called by: the upload queue, as its on_change callback (given to it in DownloaderSession._uploads()).
        """
        with self.cond:
            self.idle_since = time.monotonic()
            self._dispatch_locked()
            self.cond.notify_all()

    def add_upload(self, request: dict[str, Any]) -> dict[str, Any]:
        """Handle an "upload" request: check every path with the file guards (never trusting the sender), queue the job.

        The reply says how many files will be uploaded and why any were refused; a job with no file left,
        or over a cap, is refused as a whole and nothing is queued.
        Called by: DownloaderSession._handle().
        """
        checked = check_upload_request(request)
        found = checked.found
        refused = [{"name": name, "why": why} for name, why in found.refused[:20]]
        if not found.files:
            return {"ok": False, "error": "no file can be uploaded", "refused": refused}
        with self.cond:
            if self.stopping:
                return {"ok": False, "error": "the downloader is shutting down; try again in a moment"}
            job = checked.job(self.next_job)
            self.next_job += 1
        uploader = self._uploads()
        if not uploader.submit(job):
            return {"ok": False, "error": "the downloader is shutting down; try again in a moment"}
        with self.cond:
            if uploader.thread is not None and uploader.thread not in self.threads:
                self.threads.append(uploader.thread)
            self.cond.notify_all()
        _trace("add_upload", f"job {job.id}: {len(job.files)} file(s) queued for upload, {len(found.refused)} refused")
        return {"ok": True, "job": job.id, "files": len(job.files), "bytes": found.total_bytes,
                "refused": refused, "refused_total": len(found.refused),
                "skipped_hidden": found.skipped_hidden, "skipped_other": found.skipped_other}

    def _report_upload(self, job: UploadJob) -> None:
        """Save the report of a finished (or stopped) upload job.

        Called by: DownloaderSession.stop(), and the upload queue as its report callback (given to it in
        DownloaderSession._uploads()).
        """
        notes = list(job.notes)
        if job.stopped:
            notes.append("stopped before every file was uploaded")
        # A retry's files were counted by the first try's report (as waiting), so it adds no tracks; files
        # held by a question are waiting, not failed.
        self._report(job.id, label="upload", tracks=0 if job.is_retry else len(job.files), ok=job.ok,
                     failed=job.failed_now(), parked=len(job.held), notes=notes)
        prune_old_logs()
        _trace("_report_upload", f"job {job.id} finished: {job.ok} uploaded, {len(job.failed)} not"
               + (f", {len(job.held)} wait for retry or skip" if job.held else ""))

    # ---- threads 1 and 2 ----------------------------------------------------

    def _normal_thread(self, number: int) -> None:
        """Body of download thread 1 or 2: take the first track in its queue, download it, repeat.

        Called by: DownloaderSession.start_threads() (as a thread).
        """
        index = number - 1
        while True:
            with self.cond:
                # Thread 2 takes nothing new while an upload runs (it finishes the track it has first);
                # _uploads_idle() wakes it. The 1 s timeout is a safety net, not the normal wake-up.
                while (not self.queues[index] or (number == 2 and self._upload_busy())) and not self.stopping:
                    self.cond.wait(1.0)
                if self.stopping:
                    return
                entry = self.queues[index].pop(0)
                entry[0].state = "running"
                self.running[index] = entry
                self._dispatch_locked()
            try:
                self._run_entry(number, entry)
            except Exception as exc:  # noqa: BLE001 - never let one track end the thread; _run_entry already counted it
                _trace("_normal_thread", f"download thread {number}: unexpected {type(exc).__name__}")
            finally:
                with self.cond:
                    self.running[index] = None
                    self.idle_since = time.monotonic()
                    self._dispatch_locked()

    def _library_for(self, root: Path) -> "LibraryIndex":
        """The one LibraryIndex the whole session shares for a library folder.

        Sharing it lets two threads see each other's new files at once.
        Called by: DownloaderSession._run_track(), DownloaderSession._apply_tag_answer().
        """
        with self.cond:
            lib = self.libraries.get(str(root))
            if lib is None:
                lib = self.libraries[str(root)] = LibraryIndex(root)
            return lib

    def _run_track(self, task: TrackTask, mode: str, answer: Optional[str] = None,
                   answer_tags: Optional[dict[str, Any]] = None) -> tuple[bool, str, Optional[Question]]:
        """Download one track in its own staging folder. Returns (ok, message, question).

        If the same video is already being downloaded by another thread, this
        waits for it first (then the library check sees the finished file),
        so one track is never downloaded twice at the same time. If the session
        is stopping while it waits, it gives up without running the track.
        Called by: DownloaderSession._run_entry(), DownloaderSession._resolve_question().
        """
        vid = task.video_id
        with self.cond:
            while vid in self.active_ids and not self.stopping:
                self.cond.wait()
            if vid in self.active_ids:
                # Stopping while another thread still owns this video: do not run it, and do not touch
                # the owner's claim (the finally below would release it too early).
                return False, "stopped before this track was downloaded", None
            self.active_ids.add(vid)
        staging: Optional[Path] = None
        try:
            root = Path(task.library_root)
            self._sweep_once(root)
            staging = _new_staging_dir(root)
            _url, ok, msg, question = _download_track_safely(
                task, self._library_for(root), staging, mode=mode, answer=answer, answer_tags=answer_tags)
            return ok, msg, question
        except Exception as exc:  # noqa: BLE001 - a crash is this track's failure, shown in the report
            return False, f"could not run: {_clamp_text(str(exc), 200)}", None
        finally:
            if staging is not None:
                shutil.rmtree(staging, ignore_errors=True)
            with self.cond:
                self.active_ids.discard(vid)
                self.cond.notify_all()

    def _run_entry(self, number: int, entry: tuple[_Batch, TrackTask]) -> None:
        """Download ONE track, or park its question on thread 3, and record the result.

        A track that needs an answer does not hold anything up: it is added
        to the end of thread 3's queue and the thread takes its next track.
        When this was the last track of its command, the report is saved.
        Called by: DownloaderSession._normal_thread().
        """
        batch, task = entry
        title = _clamp_text(task.title, 120)
        counted = False       # True once this track is in the batch's totals (see the except below)
        try:
            _trace("_run_entry", f"download thread {number}: track {task.number} of {task.total} of job {batch.id} started")
            with job_scope(batch.id, title) as collected:
                ok, msg, question = self._run_track(task, batch.mode)
            if collected.texts or collected.dropped:
                self._report(batch.id, notes=collected.take())
            parked = question is not None and self._park(batch.id, task, question)
            with self.cond:
                batch.done += 1
                if parked:
                    batch.parked += 1
                elif question is not None:
                    batch.failed.append((title, "needed your answer, but the question queue was "
                                                "full or the downloader was stopping; not downloaded"))
                elif ok:
                    batch.ok += 1
                    self.rate_limited.pop(task.video_id, None)
                else:
                    batch.failed.append((title, self._failure_text_locked(task, msg)))
                counted = True
                complete = self._complete_locked(batch)
            _trace("_run_entry", f"download thread {number}: track {task.number} of job {batch.id} "
                   + ("parked" if parked else "ok" if ok and question is None else "failed"))
        except Exception as exc:  # noqa: BLE001 - counted as a failed track below, or passed on if already counted
            # A crash in the bookkeeping (a report that could not be saved, a
            # full disk) must not leave the track uncounted: the batch would
            # then never finish and its report would never be written. So the
            # track is counted as failed, with the error's type in the report.
            _trace("_run_entry", f"download thread {number}: unexpected {type(exc).__name__}")
            if counted:
                raise                                  # already counted; _normal_thread traces it
            with self.cond:
                batch.done += 1
                batch.failed.append((title, f"internal error ({type(exc).__name__}); "
                                            "the track may not have been saved"))
                complete = self._complete_locked(batch)
        if complete:
            self._report_batch(batch)

    def _note_rate_limited_locked(self, task: TrackTask, msg: object) -> bool:
        """Remember a track that failed because YouTube limited the connection. True when it was kept.

        The list holds at most _LATER_MAX_TRACKS tracks; a track over the limit stays an ordinary failure.
        The caller holds self.cond.
        Called by: DownloaderSession._failure_text_locked(), DownloaderSession._drop_old_questions_locked().
        """
        if not _looks_rate_limited(msg):
            return False
        if task.video_id not in self.rate_limited and len(self.rate_limited) >= _LATER_MAX_TRACKS:
            return False
        self.rate_limited[task.video_id] = replace(task, cookie_source=None)
        return True

    def _failure_text_locked(self, task: TrackTask, msg: object) -> str:
        """The text for a failed track's report; a rate-limited one also says how to save it for later.

        The caller holds self.cond.
        Called by: DownloaderSession._run_entry(), DownloaderSession._resolve_question().
        """
        text = _clamp_text(str(msg), 300)
        if self._note_rate_limited_locked(task, msg):
            return _clamp_text(text, 240) + f" (limited by YouTube: `{PROG} download --defer` saves it for later)"
        return text

    def _claimable_questions_locked(self) -> list["_ParkedItem"]:
        """The unanswered "failed" questions whose error is YouTube's limit: tracks `--defer` can take.

        The caller holds self.cond.
        Called by: DownloaderSession.defer(), DownloaderSession.status().
        """
        return [item for item in self.questions
                if item.answer is None and item.question.kind == "failed"
                and _looks_rate_limited(str(item.question.detail.get("error") or ""))]

    def defer(self, hours: Any) -> dict[str, Any]:
        """Handle a "defer" request: move every track YouTube's limit stopped into the saved-for-later list.

        Takes the tracks in self.rate_limited and the waiting "failed" questions whose error is the limit,
        and saves them (per library folder, later.later_add) with a wait of `hours` from now. A track that
        could not be saved (a full list, an unwritable folder) goes back where it was, so nothing is lost.
        A saved question is closed in its job's report ("saved for later"). The file is written without
        holding self.cond. Reply: ok, saved, unsaved (still held here), ready_at (seconds since 1970), errors.
        Called by: DownloaderSession._handle(), DownloaderSession._defer_on_idle().
        """
        problem = later_hours_problem(hours)
        if problem:
            return {"ok": False, "error": problem}
        with self.cond:
            items = self._claimable_questions_locked()
            taken = {id(item) for item in items}
            self.questions = [item for item in self.questions if id(item) not in taken]
            tasks: dict[str, TrackTask] = dict(self.rate_limited)
            for item in items:
                tasks.setdefault(item.task.video_id, replace(item.task, cookie_source=None))
            self.rate_limited = {}
        by_root: dict[str, list[TrackTask]] = {}
        for task in tasks.values():
            by_root.setdefault(task.library_root, []).append(task)
        kept: set[str] = set()
        errors: list[str] = []
        ready_at = 0.0
        for root, group in by_root.items():
            try:
                found = later_add(Path(root), group, float(hours))
            except YTMusicWrapperError as exc:
                errors.append(_clamp_text(str(exc), 200))
                continue
            have = {task.video_id for task in found.tasks}
            kept.update(task.video_id for task in group if task.video_id in have)
            ready_at = max(ready_at, found.not_before)
        with self.cond:                                   # what was not saved goes back
            from_questions = {item.task.video_id for item in items}
            for video_id, task in tasks.items():
                if video_id not in kept and video_id not in from_questions and len(self.rate_limited) < _LATER_MAX_TRACKS:
                    self.rate_limited.setdefault(video_id, task)
            self.questions.extend(item for item in items if item.task.video_id not in kept)
        for item in items:
            if item.task.video_id in kept:
                self._report(item.job_id, parked=-1, failed=[
                    (_clamp_text(item.task.title, 120), "saved for later (download --later)")])
        if items:
            self._sync_attention()
        saved = len(kept)
        if errors and not saved:
            return {"ok": False, "error": errors[0]}
        return {"ok": True, "saved": saved, "unsaved": len(tasks) - saved, "ready_at": int(ready_at),
                "errors": errors}

    def _defer_on_idle(self) -> None:
        """Before the session quits by itself (idle too long), save the tracks YouTube's limit stopped for later.

        The same step as `download --defer` with the default wait, so those failures are not lost when the
        downloader ends. The result, good or bad, is written as a note in a report of its own (shown by
        `download --status`); a failure to save is also traced, and never stops the session from ending.
        Not used for `download --stop`: you asked for the end. Does nothing when no track was stopped.
        Called by: DownloaderSession.serve().
        """
        with self.cond:
            if not self.rate_limited:
                return
            job = self.next_job
            self.next_job += 1
        try:
            reply = self.defer(_LATER_DEFAULT_HOURS)
        except Exception as exc:  # noqa: BLE001 - the session must still end; the report below says what happened
            reply = {"ok": False, "error": f"unexpected {type(exc).__name__}"}
        if reply.get("ok") and reply.get("saved"):
            note = (f"{reply['saved']} track(s) stopped by YouTube's limit were saved for later when the downloader "
                    f"ended on its own: {PROG} download --later queues them once the wait is over.")
            if reply.get("unsaved"):
                note += f" {reply['unsaved']} could not be saved and were lost."
        elif reply.get("ok"):
            return
        else:
            note = ("tracks stopped by YouTube's limit could NOT be saved for later when the downloader ended: "
                    + _clamp_text(str(reply.get("error")), 200))
        _trace("_defer_on_idle", note[:120])
        self._report(job, label="saved for later", notes=[note])

    def _complete_locked(self, batch: _Batch) -> bool:
        """True exactly once: when every track of the batch is finished, parked or dropped.

        The caller holds self.cond and then calls _report_batch().
        Called by: DownloaderSession._run_entry(), DownloaderSession.stop().
        """
        if batch.state == "done" or batch.done < batch.total:
            return False
        batch.state = "done"
        self.batches.pop(batch.id, None)
        return True

    def _report_batch(self, batch: _Batch) -> None:
        """Save the report of a finished command, with the album length check.

        Called by: DownloaderSession._run_entry(), DownloaderSession.stop().
        """
        notes = []
        check = _album_check_note(batch.kind, batch.expected, batch.total)
        if check and batch.expected != batch.total:    # only worth keeping when tracks are missing
            notes.append(check)
        if batch.stopped:
            notes.append("stopped before every track was downloaded")
        self._report(batch.id, label=batch.kind, tracks=batch.total, ok=batch.ok,
                     failed=batch.failed, parked=batch.parked, notes=notes)
        prune_old_logs()
        self._release_unlocked()
        _trace("_report_batch", f"job {batch.id} finished: {batch.ok} ok, "
               f"{len(batch.failed)} failed, {batch.parked} waiting for an answer")

    def _report(self, job_id: int, *, label: str = "", tracks: int = 0, ok: int = 0,
                failed: Optional[list[tuple[str, str]]] = None, parked: int = 0,
                notes: Optional[list[str]] = None, answered: int = 0, auto: int = 0) -> None:
        """Add what a command (or one answered question) did to its job's report.

        The numbers are ADDED to the job's report (_save_report): parked=-1
        means "one question of this job is no longer waiting". The file is
        written without holding self.cond (callers must not hold it either).
        Called by: DownloaderSession._report_batch(), DownloaderSession._resolve_question(),
        DownloaderSession._next_answered_question(), DownloaderSession.stop(), DownloaderSession._defer_on_idle(),
        DownloaderSession._report_question_crash(), DownloaderSession._report_upload(),
        DownloaderSession._run_entry(), DownloaderSession._upload_settled(), DownloaderSession.defer().
        """
        now = int(time.time())
        entry = {
            "job": job_id, "label": label, "tracks": tracks, "ok": ok,
            "parked": parked, "answered": answered, "auto": auto,
            "notes": [{"when": now, "text": text} for text in notes or []],
            "failed": [{"title": title, "error": error, "when": now} for title, error in failed or []],
            "when": now,
        }
        # A report that cannot be written (a full disk) is kept and retried with the next one, and
        # `download --status` says so. The numbers are added up, so a late report gives the same sums.
        with self.cond:
            pending, self.unsaved_reports = self.unsaved_reports + [entry], []
        still_unsaved = [item for item in pending if not _save_report(item)]
        if still_unsaved:
            with self.cond:
                self.unsaved_reports = (still_unsaved + self.unsaved_reports)[-_DL_MAX_UNSAVED_REPORTS:]

    # ---- thread 3: the question queue ----------------------------------------

    def _park(self, job_id: int, task: TrackTask, question: Question, *,
              manual: bool = False, retry: Optional[tuple[Question, str]] = None,
              retry_login: Optional[str] = None) -> bool:
        """Add a question to the END of thread 3's queue.

        manual=True marks it as "a saved answer did not work here": saved
        answers are never used for it again. retry is what was tried (for a
        "failed" question). Returns False if the queue is full or the session
        is stopping (a question parked then would be lost when the process
        ends, with its banner on). retry_login is the login that try used.
        Then makes sure the banner is on and sends the one desktop notice.
        Called by: DownloaderSession._run_entry(), DownloaderSession._resolve_question().
        """
        with self.cond:
            if self.stopping or len(self.questions) >= _DL_MAX_QUESTIONS:
                return False
            item = _ParkedItem(id=self.next_question, job_id=job_id, task=task,
                               question=question, manual=manual)
            if retry is not None:
                item.retry_question, item.retry_answer = retry
                item.retry_login = retry_login
            self.next_question += 1
            self.questions.append(item)
            self.cond.notify_all()
            _trace("_park", f"question {item.id} ({question.kind}) added to the end of thread 3's queue"
                   + (", waiting for your own answer" if manual else ""))
        self._sync_attention()
        return True

    def _needs_you_locked(self, item: _ParkedItem) -> bool:
        """True when a question waits for YOU: unanswered and not covered by a saved answer.

        A question your saved answer covers is answered by thread 3 as soon
        as it is free, so it does not keep the banner on and is not asked.
        The caller holds self.cond.
        Called by: DownloaderSession._sync_attention(), DownloaderSession.status().
        """
        if item.answer is not None:
            return False
        return item.manual or _question_signature(item.question) not in self.saved_answers

    def _sync_attention(self) -> None:
        """Make the banner file match the questions: on while any question is unanswered.

        Runs only when something changed (a question parked, answered,
        finished or expired), and rewrites the file each time, so a deleted
        or tampered banner file is repaired at the next change. The desktop
        notice is sent only on the change from "nothing waiting" to
        "something waiting", so a batch of questions causes ONE notice. The
        check happens under self.cond; the file write happens outside it (a
        slow disk must not freeze `status`) under _banner_lock, and writes
        whatever banner_on says at that moment, so the last writer always
        leaves the file matching the latest state.
        Called by: DownloaderSession._park(), answer_question(), stop(), _question_thread(),
        _next_answered_question(), DownloaderSession._uploads(), DownloaderSession.defer().
        """
        with self.cond:
            waiting = (any(self._needs_you_locked(item) for item in self.questions)
                       or (self.uploader is not None and self.uploader.waiting_questions > 0))
            send_notice = waiting and not self.banner_on
            self.banner_on = waiting
        with self._banner_lock:
            with contextlib.suppress(YTMusicWrapperError, OSError):
                _notice_set("questions", self.banner_on)
        if send_notice:
            _desktop_notice()

    def answer_question(self, item_id: Any, choice: Any, apply_all: Any = False,
                        login: Any = None, tags: Any = None) -> dict[str, Any]:
        """Handle an "answer" request: record the answer so thread 3 can carry on.

        apply_all=True also SAVES the answer for this problem (see
        _question_signature): thread 3 then uses it for every other question
        about the same problem, waiting now or parked later in this session,
        except those marked manual.
        login (only with "login"): the login to retry with, e.g. an opened
        copy of your saved login, which this session then owns and deletes.
        A locked "keyring:NAME" is refused (no password can be asked here).
        Without it, "login" means the Firefox login, as before.
        Called by: DownloaderSession._handle().
        """
        if type(item_id) is not int:           # not True/False, which Python treats as 1/0
            return {"ok": False, "error": "a question number is needed"}
        if type(apply_all) is not bool:
            return {"ok": False, "error": "apply_all must be true or false"}
        if login is not None:
            if (type(login) is not str or not login or len(login) > _MAX_INPUT
                    or _CONTROL_RE.search(login)):
                return {"ok": False, "error": "the login sent with the answer is not valid"}
            if login.strip().lower().startswith("keyring:"):
                return {"ok": False, "error": "a saved keyring login must be opened before it is sent"}
            if choice != "login":
                return {"ok": False, "error": "a login goes only with the answer 'login'"}
        if type(choice) is not str:
            return {"ok": False, "error": "that is not one of the choices"}
        checked_tags: Optional[dict[str, Any]] = None
        if choice == "custom":
            checked_tags, problem = custom_tags(tags)
            if checked_tags is None:
                return {"ok": False, "error": problem}
        elif tags is not None:
            return {"ok": False, "error": "tags go only with the answer 'custom'"}
        with self.cond:
            item = next((q for q in self.questions if q.id == item_id), None)
            uploader = self.uploader
        if item is None:
            # Not a download question: perhaps an upload's "retry or skip?" (asked by thread 4, not thread 3).
            # Handled with the session lock released: the upload queue calls back into the session.
            if uploader is not None and apply_all and any(row["id"] == item_id for row in uploader.question_rows()):
                return {"ok": False, "error": "an upload answer is for one job and cannot be saved for all"}
            reply = uploader.answer(item_id, choice) if uploader is not None else None
            return reply or {"ok": False, "error": "no such question (it may have been answered or expired)"}
        with self.cond:
            if item not in self.questions:
                return {"ok": False, "error": "no such question (it may have been answered or expired)"}
            if choice not in self._offered_words(item.question.kind):
                return {"ok": False, "error": "that is not one of the choices"}
            if item.answer is not None:
                return {"ok": False, "error": "that question is already answered"}
            if choice == "custom" and apply_all:
                return {"ok": False, "error": "custom tags are for one track and cannot be saved for all"}
            item.answer = str(choice)
            item.tags = checked_tags
            item.login = login
            item.by_rule = False
            if login is not None and _is_unlocked_copy(login):
                self.unlocked.add(login)
            _trace("answer_question", f"question {item.id} ({item.question.kind}) answered: {item.answer}")
            key = _question_signature(item.question)
            if apply_all and key is not None:
                self.saved_answers[key] = item.answer
                if login is not None:
                    self.saved_logins[key] = login
                else:
                    self.saved_logins.pop(key, None)
                _trace("answer_question", f"answer {item.answer} saved for every {item.question.kind} question")
            self.cond.notify_all()
        self._sync_attention()
        return {"ok": True, "saved": bool(apply_all and key is not None)}

    def _drop_old_questions_locked(self) -> list["_ParkedItem"]:
        """Remove questions nobody answered within _DL_QUESTION_MAX_AGE and return them.

        The caller holds self.cond, so nothing is written here; the caller
        reports the returned questions after letting go of the lock.
        A "failed" question about YouTube's limit is not lost: its track goes to self.rate_limited, which the
        idle exit saves for later (_defer_on_idle).
        Called by: DownloaderSession._next_answered_question().
        """
        now = time.monotonic()
        expired = [item for item in self.questions
                   if item.answer is None and now - item.created > _DL_QUESTION_MAX_AGE]
        for item in expired:
            self.questions.remove(item)
            if item.question.kind == "failed":
                self._note_rate_limited_locked(item.task, item.question.detail.get("error"))
            _trace("_drop_old_questions_locked", f"question {item.id} expired unanswered")
        return expired

    def _next_answered_question(self) -> Optional[_ParkedItem]:
        """Wait for the first ANSWERED question in thread 3's queue and return it.

        Unanswered questions are skipped, not waited for. Returns None
        when the session is stopping. Expired questions are taken off the
        queue under the lock; their reports and the banner are written after it.
        Called by: DownloaderSession._question_thread().
        """
        while True:
            with self.cond:
                if self.stopping:
                    return None
                expired = self._drop_old_questions_locked()
                filled = self._apply_saved_answers_locked()
                for item in self.questions:
                    if item.answer is not None:
                        self.resolving = item
                        break
                else:
                    item = None
                    if not expired and not filled:
                        self.cond.wait(timeout=30.0)
            for old in expired:                      # file writes and notices: outside the lock
                self._report(old.job_id, parked=-1,
                             failed=[(_clamp_text(old.task.title, 120), "no answer within 6 hours; dropped")])
            if expired or filled:
                self._sync_attention()
            if item is not None:
                return item

    def _apply_saved_answers_locked(self) -> bool:
        """Fill in your saved answer for every unanswered question about the same problem.

        Runs on thread 3. Questions marked manual (a saved answer already
        failed there) are skipped. Returns True if any answer was filled in.
        The caller holds self.cond.
        Called by: DownloaderSession._next_answered_question().
        """
        if not self.saved_answers:
            return False
        filled = False
        for item in self.questions:
            if item.answer is not None or item.manual:
                continue
            key = _question_signature(item.question)
            if key in self.saved_answers:
                item.answer, item.by_rule = self.saved_answers[key], True
                item.login = self.saved_logins.get(key)
                filled = True
                _trace("_apply_saved_answers_locked", f"question {item.id} ({item.question.kind}): "
                       f"your saved answer {item.answer} is used")
        return filled

    def _question_thread(self) -> None:
        """Body of download thread 3: carry out answered questions, oldest first.

        Called by: DownloaderSession.start_threads() (as a thread).
        """
        while True:
            item = self._next_answered_question()
            if item is None:
                return
            try:
                self._resolve_question(item)
            except Exception as exc:  # noqa: BLE001 - never let one question end the thread; the job is told
                _trace("_question_thread", f"question {item.id}: unexpected {type(exc).__name__}")
                self._report_question_crash(item, exc)
            finally:
                with self.cond:
                    if item in self.questions:
                        self.questions.remove(item)
                    self.resolving = None
                    self.idle_since = time.monotonic()
            self._sync_attention()
            self._release_unlocked()

    def _report_question_crash(self, item: "_ParkedItem", exc: Exception) -> None:
        """Tell the job's report that one question ended in an internal error.

        Without this the job would show that question as "waiting for your
        answer" forever, although it was already taken off the queue.
        A failure to write this report is traced (nothing more can be done).
        Called by: DownloaderSession._question_thread().
        """
        title = _clamp_text(item.task.title, 120)
        try:
            self._report(item.job_id, parked=-1,
                         failed=[(title, f"internal error ({type(exc).__name__}); "
                                         "the track may not have been saved")])
        except Exception as report_exc:  # noqa: BLE001 - the report itself failed; nothing left to tell
            _trace("_report_question_crash", f"report not saved: {type(report_exc).__name__}")

    def _resolve_question(self, item: _ParkedItem) -> None:
        """Carry out one answered question and save the result as a report.

        A "tags" question re-tags a file already in the library, except
        "replace", which runs the download again. The others run the normal
        download steps again with the answer (and any custom tags). A
        "failed" question either gives up ("drop") or tries the same answer
        again ("retry"). If an answer that thread 3 filled in from your SAVED
        answers does not work (another question comes up, or it fails), the
        track goes back to the end of the queue marked manual.
        Called by: DownloaderSession._question_thread().
        """
        question, task, choice = item.question, item.task, item.answer or ""
        login = item.login
        _trace("_resolve_question", f"question {item.id} ({question.kind}): carrying out the answer {choice}"
               + (" (saved answer)" if item.by_rule else ""))
        title = _clamp_text(task.title, 120)
        if question.kind == "failed":
            if choice == "drop" or item.retry_question is None or item.retry_answer is None:
                self._report(item.job_id, parked=-1, answered=1,
                             failed=[(title, "you gave up on this track")])
                return
            question, choice = item.retry_question, item.retry_answer
            login = item.retry_login
        if choice == "login" and login:
            task = replace(task, cookie_source=login)
        follow_up: Optional[Question] = None
        with job_scope(item.job_id, title) as collected:
            try:
                if question.kind == "tags" and choice != "replace":
                    ok, msg = self._apply_tag_answer(task, question.detail, choice, item.tags)
                else:
                    ok, msg, follow_up = self._run_track(task, "park", choice, answer_tags=item.tags)
            except Exception as exc:  # noqa: BLE001 - a crash is this question's failure, shown in the report
                ok, msg = False, f"unexpected error: {_clamp_text(str(exc), 200)}"
        notes = collected.take()
        if item.by_rule and (follow_up is not None or not ok):
            # A SAVED answer did not work for this track. It goes back to the
            # END of thread 3's queue, marked manual, so no saved answer is
            # tried on it again until you answer it yourself.
            back = follow_up or Question("failed", {"error": _clamp_text(msg, 300)})
            retry = None if follow_up is not None else (question, choice)
            if self._park(item.job_id, item.task, back, manual=True, retry=retry,
                          retry_login=login if retry is not None else None):
                _trace("_resolve_question", f"question {item.id}: the saved answer did not work; "
                       "back to the end of the queue for your own answer")
                self._report(item.job_id, auto=1, notes=notes)
                return
        parked_again = follow_up is not None and self._park(item.job_id, item.task, follow_up)
        with self.cond:
            if ok and not parked_again:
                self.rate_limited.pop(task.video_id, None)
            failed = [] if ok or parked_again else [(title, self._failure_text_locked(task, msg))]
        self._report(item.job_id, ok=1 if ok and not parked_again else 0, failed=failed,
                     parked=0 if parked_again else -1, notes=notes,
                     answered=0 if item.by_rule else 1, auto=1 if item.by_rule else 0)

    def _apply_tag_answer(self, task: TrackTask, detail: dict[str, Any], choice: str,
                          custom: Optional[dict[str, Any]] = None) -> tuple[bool, str]:
        """Carry out a re-tag answer to a "tags" question. Returns (ok, message).

        "nothing" changes nothing. "youtube" uses YouTube's tags (the track's own),
        "custom" the tags typed for it, "acoustid" AcoustID's artist, album and
        title. The file must still be inside the library. "replace" is not handled
        here: it downloads the track again (see _resolve_question).
        detail is the question's detail (the file and AcoustID's tags).
        Called by: DownloaderSession._resolve_question().
        """
        if choice == "nothing":
            return True, "left the file as downloaded"
        root = Path(task.library_root)
        path = Path(str(detail.get("path") or ""))
        try:
            path.resolve(strict=True).relative_to(root.resolve(strict=True))
        except (OSError, ValueError, RuntimeError):
            return False, "the file is no longer inside the library"
        number: Optional[int] = task.track_number
        if choice == "custom":
            if custom is None:
                return False, "no custom metadata was given for this track"
            artist, album, title = custom["artist"], custom["album"], custom["title"]
            number = custom["track_number"]
        elif choice == "youtube":
            artist = _true_category(task.artist, FALLBACK_ARTIST)
            album = _true_category(task.album, FALLBACK_ALBUM)
            title = _true_category(task.title, task.video_id)
        elif choice == "acoustid":
            artist = _true_category(str(detail.get("artist") or ""), _true_category(task.artist, FALLBACK_ARTIST))
            album = _true_category(str(detail.get("album") or ""), _true_category(task.album, FALLBACK_ALBUM))
            title = _true_category(str(detail.get("title") or ""), _true_category(task.title, task.video_id))
        else:
            return False, f"unknown answer {choice!r}"
        ok, msg = _retag_existing(path, artist, album, title, number, task.track_total)
        if ok:
            self._library_for(root).record(task.video_id, path, artist=artist, album=album, title=title)
        return ok, msg

    def _offered_words(self, kind: str) -> tuple[str, ...]:
        """The answer words a question of `kind` accepts right now.

        A numbered menu offers option 5 (AcoustID) only when AcoustID can run.
        A "tags" question only exists because AcoustID ran, so it always has it.
        Called by: DownloaderSession.answer_question(), DownloaderSession.status().
        """
        if kind == "tags":
            return menu_keys(acoustid_on=True)
        if kind == "exists":
            return menu_keys(acoustid_on=_acoustid_ready()[0])
        return tuple(key for key, _label in _QUESTION_CHOICES.get(kind, ()))

    # ---- the socket side ------------------------------------------------------

    def status(self) -> dict[str, Any]:
        """Handle a "status" request: the threads, the commands still running and every waiting question.

        Called by: DownloaderSession._handle().
        """
        with self.cond:
            return {
                "ok": True,
                "threads": [
                    {"thread": index + 1,
                     "running": _clamp_text(entry[1].title, 120) if entry is not None else None,
                     "waiting": len(self.queues[index])}
                    for index, entry in enumerate(self.running[:_DL_NORMAL_THREADS])],
                "held": len(self.held),
                "uploads": (self.uploader.status() if self.uploader is not None
                            else {"busy": False, "running": None, "percent": 0, "waiting_jobs": 0, "job": None}),
                "unsaved_reports": len(self.unsaved_reports),
                "deferrable": len(set(self.rate_limited)
                                  | {item.task.video_id for item in self._claimable_questions_locked()}),
                "jobs": [{"id": b.id, "kind": b.kind, "state": b.state, "done": b.done,
                          "total": b.total,
                          "parked": sum(1 for q in self.questions
                                        if q.job_id == b.id and self._needs_you_locked(q))}
                         for b in self.batches.values()]
                        + (self.uploader.jobs_summary() if self.uploader is not None else []),
                "questions": [{"id": q.id, "kind": q.question.kind,
                               "title": _clamp_text(q.task.title, 120),
                               "detail": q.question.detail,
                               "answered": q.answer is not None,
                               "same_as": _question_signature(q.question),
                               "choices": (list(self._offered_words(q.question.kind))
                                           if q.question.kind in MENU_KINDS else None),
                               "manual": q.manual,
                               "covered": q.answer is None and not self._needs_you_locked(q)}
                              for q in self.questions]
                             + (self.uploader.question_rows() if self.uploader is not None else []),
                "saved_answers": [{"same_as": key, "answer": answer}
                                  for key, answer in self.saved_answers.items()],
            }

    def stop(self) -> dict[str, Any]:
        """Handle a "stop" request: drop what has not started and let running tracks finish.

        Called by: DownloaderSession._handle(), DownloaderSession.serve(),
        _downloader_main().
        """
        with self.cond:
            dropped = [entry for queue in self.queues for entry in queue] + list(self.held)
            dropped_questions = list(self.questions)
            waiting = len(dropped_questions)
            self.stopping = True
            for queue in self.queues:
                queue.clear()
            self.held.clear()
            self.questions.clear()
            touched: dict[int, _Batch] = {}
            for batch, _task in dropped:
                batch.stopped = True
                batch.done += 1
                touched[batch.id] = batch
            complete = [b for b in touched.values() if self._complete_locked(b)]
            self.cond.notify_all()
        self._sync_attention()
        for batch in complete:
            self._report_batch(batch)
        for item in dropped_questions:
            # Like an expired question: it no longer waits, so the job's report must not say it does.
            self._report(item.job_id, parked=-1,
                         failed=[(_clamp_text(item.task.title, 120), "dropped when the downloads were stopped")])
        self._release_unlocked()
        upload_questions = []
        if self.uploader is not None:
            for upload_job in self.uploader.stop():
                self._report_upload(upload_job)       # queued uploads that never started
            upload_questions = self.uploader.take_questions()
            self.uploader.settle(upload_questions, "dropped when the downloads were stopped")
        waiting += len(upload_questions)
        _trace("stop", f"stopping: {len(dropped)} track(s) and {waiting} question(s) dropped")
        return {"ok": True, "discarded_tracks": len(dropped), "discarded_questions": waiting}

    def _release_unlocked(self, everything: bool = False) -> None:
        """Delete opened-login files that no waiting track or question needs any more.

        A download command hands its opened login to this session
        (_hand_over_unlocked); this is where it ends. everything=True (the
        session is ending) deletes them all.
        Called by: DownloaderSession._report_batch(), _question_thread(), stop(),
        _downloader_main().
        """
        with self.cond:
            needed: set[str] = set()
            if not everything:
                needed = {task.cookie_source or "" for batch in self.batches.values()
                          for task in batch.tasks}
                needed |= {item.task.cookie_source or "" for item in self.questions}
                needed |= {item.login or "" for item in self.questions}
                needed |= {item.retry_login or "" for item in self.questions}
                needed |= set(self.saved_logins.values())
            done = [path for path in self.unlocked if path not in needed]
            self.unlocked.difference_update(done)
        for path in done:
            with contextlib.suppress(OSError):
                Path(path).unlink()
        if done:
            _trace("_release_unlocked", f"{len(done)} opened login file(s) deleted")

    def _idle_too_long(self) -> bool:
        """True when nothing has been queued, running or waiting for _DL_IDLE_EXIT seconds.

        Called by: DownloaderSession.serve().
        """
        with self.cond:
            busy = (any(entry is not None for entry in self.running)
                    or any(self.queues) or bool(self.held) or self._upload_busy()
                    or bool(self.questions) or self.resolving is not None
                    or (self.uploader is not None and self.uploader.waiting_questions > 0))
            if busy:
                self.idle_since = time.monotonic()
                return False
            return time.monotonic() - self.idle_since > _DL_IDLE_EXIT

    def _handle(self, conn: socket.socket) -> None:
        """Answer one connection: read a JSON request, run it, send a JSON reply.

        Called by: DownloaderSession.serve().
        """
        conn.settimeout(5.0)
        if not _peer_credentials_ok(conn):
            return
        try:
            request = json.loads(_dl_read_line(conn).decode("utf-8"))
            if not isinstance(request, dict):
                raise ValueError("request is not an object")
            op = request.get("op")
            # "add2" (not "add"): its tracks carry audio_quality. A downloader still running from before
            # an update only knows "add", so it answers "unknown request" instead of quietly ignoring the
            # quality (see commands_download._send_download()).
            if op == "add2":
                reply = self.add_job(request)
            elif op == "upload":
                reply = self.add_upload(request)
            elif op == "status":
                reply = self.status()
            elif op == "answer":
                reply = self.answer_question(request.get("id"), request.get("choice"),
                                             request.get("apply_all", False),
                                             request.get("login"), request.get("tags"))
            elif op == "stop":
                reply = self.stop()
            elif op == "defer":
                reply = self.defer(request.get("hours"))
            else:
                reply = {"ok": False, "error": "unknown request"}
        except (OSError, ValueError, RecursionError, YTMusicWrapperError) as exc:
            reply = {"ok": False, "error": _clamp_text(str(exc), 200)}
        except Exception as exc:  # noqa: BLE001 - a bad request never ends the session; the caller gets an error reply
            _trace("_handle", f"unexpected {type(exc).__name__} while answering a request")
            reply = {"ok": False, "error": "the request could not be handled"}
        with contextlib.suppress(OSError):
            conn.sendall(json.dumps(reply).encode("utf-8") + b"\n")

    def serve(self, listener: socket.socket, stop_requested: threading.Event) -> None:
        """Answer requests until a stop is asked for, or the session has been idle too long.

        Called by: _downloader_main().
        """
        while True:
            if stop_requested.is_set() and not self.stopping:
                self.stop()
            if self.stopping:
                return
            if self._idle_too_long():
                _trace("serve", "nothing to do for a long time: the session ends")
                self._defer_on_idle()
                self.stop()
                return
            try:
                conn, _addr = listener.accept()
            except socket.timeout:
                continue
            except OSError:
                return
            with conn:
                self._handle(conn)


def _downloader_main() -> int:
    """The background downloader process: bind the private socket and serve until told to stop.

    Output goes nowhere. With YTMUSIC_TRACE=1 the trace goes to
    <runtime>/ytmusic-cli/downloader.trace (private, emptied at each start).
    Exits quietly when another session is already running.
    Called by: _internal_mode() for the internal `_downloader` command. That command
    is started as a separate process by _dl_start_session; you never run it yourself.
    """
    try:
        sock_path = _dl_file(_DL_SOCKET_NAME)
    except YTMusicWrapperError:
        return 1
    if _env_flag("YTMUSIC_TRACE"):
        with contextlib.suppress(OSError):
            fd = os.open(sock_path.with_name(_DL_TRACE_NAME),
                         os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0), 0o600)
            os.fchmod(fd, 0o600)
            _set_trace_file(os.fdopen(fd, "w", encoding="utf-8"))
    with contextlib.suppress(OSError):
        devnull = os.open(os.devnull, os.O_RDWR)
        for stream_fd in (0, 1, 2):
            os.dup2(devnull, stream_fd)
        if devnull > 2:
            os.close(devnull)
    if len(str(sock_path)) > _DL_SOCKET_PATH_MAX:
        _trace("_downloader_main", "the socket path is too long for a unix socket")
        return 1
    live = _dl_connect()
    if live is not None:
        live.close()
        _trace("_downloader_main", "another session is already running: this one ends")
        return 0
    try:
        st = sock_path.lstat()
        if not stat.S_ISSOCK(st.st_mode) or st.st_uid != os.getuid():
            return 1
        sock_path.unlink()
    except FileNotFoundError:
        pass
    except OSError:
        return 1
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    old_umask = os.umask(0o177)                 # the socket file is made 0600
    try:
        listener.bind(str(sock_path))
    except OSError:
        listener.close()
        return 1
    finally:
        os.umask(old_umask)
    listener.listen(8)
    listener.settimeout(1.0)
    stop_requested = threading.Event()
    with contextlib.suppress(ValueError, OSError):
        signal.signal(signal.SIGTERM, lambda _signum, _frame: stop_requested.set())
    # A new session has no questions yet: a banner left by a session that
    # crashed is stale, so it is removed now.
    with contextlib.suppress(YTMusicWrapperError, OSError):
        _notice_set("questions", False)
    session = DownloaderSession()
    session.start_threads()
    _trace("_downloader_main", "the background downloader is running")
    prune_old_logs()
    try:
        session.serve(listener, stop_requested)
    finally:
        listener.close()
        with contextlib.suppress(OSError):
            sock_path.unlink()
        if not session.stopping:
            session.stop()
        session.wait_for_threads(_DL_STOP_WAIT)
        session._release_unlocked(everything=True)
        _trace("_downloader_main", "the background downloader has ended")
    return 0
