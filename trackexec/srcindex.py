"""Storage of the sources index.

The sources index tells, for each source code line, in which blocks of the
trace it was executed, how many times, and its cumulated and max durations.
Computing it may take hours on very long traces, so it is cached on disk, in
segments: segment N covers SOURCES_INDEX_SEGMENT_BLOCKS consecutive blocks of
the trace, and is saved in file "<N>.npz" as soon as it is computed. Thus an
interrupted computation can be resumed, and only the last segment has to be
updated when the trace gets longer.
"""
import hashlib
import os
import secrets
import sys
import tempfile
import zipfile
import zlib

from collections import defaultdict
from pathlib import Path
from time import monotonic

import numpy as np

from trackexec.const import SOURCES_INDEX_SEGMENT_BLOCKS, SOURCES_INDEX_VERSION

# errors raised when reading a missing, damaged or unexpected file
INVALID_FILE_ERRORS = (OSError, EOFError, KeyError, ValueError,
                       zipfile.BadZipFile, zlib.error)


def _new_item():
    return [set(), 0, 0, 0]


class Segment:
    """Attributes:
    * next_block_id: the first block not indexed yet
    * items: a dictionary {(<file-id>, <lineno>) -> [
                              set(<block-ids>),
                              <num-occurences>,
                              <cum-duration>,
                              <max-duration>]}
      (the sets of block ids are left empty when loading a segment without
      its blocks)
    * running: the instructions still running at the end of the last block
      indexed, as {<stack-depth>: (<file-id>, <lineno>, <duration-so-far>)}
    """
    def __init__(self, next_block_id, running):
        self.next_block_id = next_block_id
        self.items = defaultdict(_new_item)
        self.running = running


def _user_cache_dir(trace_dir):
    cache_home = os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache"
    path_hash = hashlib.sha256(os.fsencode(trace_dir.resolve())).hexdigest()
    return Path(cache_home) / "trackexec" / path_hash[:32]


class SourcesIndexStore:

    def __init__(self, trace_dir, trace_id):
        """trace_id is an integer saved in each file, used to ignore the
        files computed from another trace (e.g., if the trace directory was
        replaced)."""
        self._trace_id = trace_id
        # By order of preference. The index is better stored with the trace,
        # but the trace directory may be read-only.
        self._dirs = [trace_dir / "log_sources_index"]
        try:
            self._dirs.append(_user_cache_dir(trace_dir))
        except RuntimeError:
            pass  # no home directory
        self._save_dir_idx = 0
        self._save_dir_checked = False
        self._temp_dir = None
        self._paths = {}  # segment number -> file

    # reading
    # -------
    def _open(self, path):
        """Open a segment file, raise ValueError if it is not usable"""
        data = np.load(path, allow_pickle=False)
        try:
            version, trace_id = data["version"], data["trace_id"]
            if version != SOURCES_INDEX_VERSION or trace_id != self._trace_id:
                raise ValueError("obsolete file")
        except BaseException:
            data.close()
            raise
        return data

    def load(self, segment_num, with_blocks=False):
        """Return the given segment, or None if it was not saved yet"""
        best_path, best_next_block_id = None, 0
        for dir_path in self._dirs:
            path = dir_path / f"{segment_num}.npz"
            try:
                with self._open(path) as data:
                    next_block_id = int(data["next_block_id"])
            except INVALID_FILE_ERRORS:
                continue
            if next_block_id > best_next_block_id:
                best_path, best_next_block_id = path, next_block_id
        if best_path is None:
            return None
        try:
            with self._open(best_path) as data:
                segment = self._decode(segment_num, data, with_blocks)
        except INVALID_FILE_ERRORS:
            return None
        self._paths[segment_num] = best_path
        return segment

    @staticmethod
    def _decode(segment_num, data, with_blocks):
        running = {depth: (file_id, lineno, duration)
                   for depth, file_id, lineno, duration
                   in data["running"].tolist()}
        segment = Segment(int(data["next_block_id"]), running)
        for file_id, lineno, *values in data["items"].tolist():
            segment.items[(file_id, lineno)] = [set(), *values]
        if with_blocks:
            first_block_id = segment_num * SOURCES_INDEX_SEGMENT_BLOCKS
            for item, bits in zip(segment.items.values(), data["blocks"]):
                block_ids = np.flatnonzero(np.unpackbits(bits))
                item[0].update((block_ids + first_block_id).tolist())
        return segment

    def blocks_containing(self, file_id, lineno):
        """Return the sorted ids of the blocks where the given source line
        was executed, as a numpy array"""
        result = [np.empty(0, np.int64)]
        for segment_num, path in sorted(self._paths.items()):
            with self._open(path) as data:
                items = data["items"]
                rows = np.flatnonzero((items[:, 0] == file_id) &
                                      (items[:, 1] == lineno))
                if len(rows) > 0:
                    block_ids = np.flatnonzero(
                            np.unpackbits(data["blocks"][rows[0]]))
                    result.append(block_ids +
                                  segment_num * SOURCES_INDEX_SEGMENT_BLOCKS)
        return np.concatenate(result)

    # writing
    # -------
    def ensure_can_save(self):
        """Select a directory where segments can be saved. To be called before
        a long computation, to detect access issues early."""
        while not self._save_dir_checked:
            save_dir = self._save_dir
            try:
                save_dir.mkdir(parents=True, exist_ok=True)
                self._write_file(save_dir / "check", lambda f: None)
                (save_dir / "check").unlink(missing_ok=True)
                self._save_dir_checked = True
            except OSError as e:
                self._use_next_save_dir(e)

    @property
    def _save_dir(self):
        return self._dirs[self._save_dir_idx]

    def _use_next_save_dir(self, error):
        if self._temp_dir is not None:
            raise error  # the temporary directory was the last resort
        failed_dir = self._save_dir
        self._save_dir_idx += 1
        self._save_dir_checked = False
        note = ""
        if self._save_dir_idx == len(self._dirs):
            self._temp_dir = tempfile.TemporaryDirectory(prefix="trackexec-")
            self._dirs.append(Path(self._temp_dir.name))
            note = " (temporary: it will have to be computed again next time)"
        print(f"trackexec: cannot save the sources index in {failed_dir} "
              f"({error.strerror or error}), using {self._save_dir}{note}.",
              file=sys.stderr)

    @staticmethod
    def _write_file(path, write):
        # Write a temporary file, then rename it: this way, other processes
        # never see an incomplete file, even if we are interrupted.
        # note: we do not use the tempfile module here because it ignores the
        # umask, and other users may have to read the file.
        tmp_path = path.with_name(f".{path.name}.{secrets.token_hex(8)}.tmp")
        try:
            with open(tmp_path, "xb") as f:
                write(f)
            os.replace(tmp_path, path)
        except BaseException:
            tmp_path.unlink(missing_ok=True)
            raise

    def save(self, segment_num, segment):
        arrays = self._encode(segment_num, segment)
        while True:
            self.ensure_can_save()
            path = self._save_dir / f"{segment_num}.npz"
            try:
                self._write_file(
                        path, lambda f: np.savez_compressed(f, **arrays))
                break
            except OSError as e:  # e.g., disk full
                self._use_next_save_dir(e)
        self._paths[segment_num] = path

    def _encode(self, segment_num, segment):
        first_block_id = segment_num * SOURCES_INDEX_SEGMENT_BLOCKS
        # blocks: one row per item, one bit per block of the segment
        blocks = np.zeros((len(segment.items),
                           (SOURCES_INDEX_SEGMENT_BLOCKS + 7) // 8), np.uint8)
        for row, item in zip(blocks, segment.items.values()):
            flags = np.zeros(SOURCES_INDEX_SEGMENT_BLOCKS, bool)
            flags[np.fromiter(item[0], np.int64) - first_block_id] = True
            row[:] = np.packbits(flags)
        items = [(*location, *item[1:])
                 for location, item in segment.items.items()]
        running = [(depth, *info) for depth, info in segment.running.items()]
        return {
            "version": np.uint64(SOURCES_INDEX_VERSION),
            "trace_id": np.uint64(self._trace_id),
            "next_block_id": np.uint64(segment.next_block_id),
            # columns: file_id, lineno, num_occurences, cum_duration,
            # max_duration
            "items": np.array(items, np.uint64).reshape(-1, 5),
            # columns: stack_depth, file_id, lineno, duration_so_far
            "running": np.array(running, np.uint64).reshape(-1, 4),
            "blocks": blocks,
        }


def _format_duration(secs):
    mins, secs = divmod(round(secs), 60)
    hours, mins = divmod(mins, 60)
    if hours > 0:
        return f"{hours}h{mins:02}m"
    if mins > 0:
        return f"{mins}m{secs:02}s"
    return f"{secs}s"


class Progress:
    """Report progress on stderr: continuously on a terminal, otherwise
    (e.g., log file) by printing a line from time to time."""

    def __init__(self, label, num_blocks):
        self._label = label
        self._num_blocks = num_blocks
        self._num_done = 0
        self._isatty = sys.stderr.isatty()
        self._period = 0.5 if self._isatty else 30
        self._start = monotonic()
        self._next_report = self._start + 1  # no report if it is fast
        self._reported = False

    def block_done(self):
        self._num_done += 1
        now = monotonic()
        if now < self._next_report:
            return
        self._next_report = now + self._period
        self._reported = True
        remaining = ((now - self._start) / self._num_done *
                     (self._num_blocks - self._num_done))
        msg = (f"{self._label} {self._num_done}/{self._num_blocks}"
               f" blocks, about {_format_duration(remaining)} left")
        if self._isatty:
            print(f"\r{msg}\x1b[K", end="", file=sys.stderr, flush=True)
        else:
            print(msg, file=sys.stderr, flush=True)

    def close(self):
        if self._reported and self._isatty:
            print(file=sys.stderr)
