"""Select a time window of a trace, and follow the call stack in it.

In this module, times are integers: a number of microseconds since the epoch.
This is the precision displayed to the user, so a time displayed by trackexec
can be given back as a window limit and selects the same instruction.
"""
import os
import re

from datetime import datetime, timedelta

import numpy as np

from trackexec.const import LINENO_UNDEFINED, SEC_AS_TS
from trackexec.functions import FunctionFinder, unknown_function
from trackexec.srcindex import Progress

SEC_AS_US = 1000000
DURATION_UNITS = {"us": 1, "ms": 1000, "s": SEC_AS_US, "m": 60 * SEC_AS_US,
                  "h": 3600 * SEC_AS_US, "d": 86400 * SEC_AS_US}


class QueryError(Exception):
    """Invalid parameter given by the user"""


def ts_to_us(ts):
    """Convert timestamps of the trace (array or single value)"""
    ts = np.asarray(ts, np.int64)
    return (ts // SEC_AS_TS * SEC_AS_US +
            np.rint(ts % SEC_AS_TS * SEC_AS_US / SEC_AS_TS).astype(np.int64))


def us_to_datetime(us):
    secs, us = divmod(int(us), SEC_AS_US)
    return datetime.fromtimestamp(secs).replace(microsecond=us)


def format_time(us):
    return us_to_datetime(us).isoformat(" ", "microseconds")


def format_duration(us):
    if us >= SEC_AS_US:
        return f"{us / SEC_AS_US:.3f}s"
    if us >= 1000:
        return f"{us / 1000:.3f}ms"
    return f"{us}us"


def _datetime_to_us(dt):
    return (int(dt.replace(microsecond=0).timestamp()) * SEC_AS_US +
            dt.microsecond)


def _parse_time(s, trace_start, trace_end):
    if re.fullmatch(r"\d{1,2}:\d{2}(:\d{2}([.,]\d{1,9})?)?", s) is None:
        # fromisoformat() of python < 3.11 only accepts 3 or 6 decimals
        iso = re.sub(r"[.,](\d{1,9})", lambda m: f".{m[1][:6]:0<6}", s)
        try:
            return _datetime_to_us(datetime.fromisoformat(iso))
        except ValueError:
            raise QueryError(
                f"invalid time: '{s}' (expected [YYYY-MM-DD ]HH:MM:SS"
                "[.ffffff])") from None
    # no date specified
    hours, mins, secs = (re.split(":", s.replace(",", ".")) + ["0"])[:3]
    secs, _, decimals = secs.partition(".")
    hours, mins, secs = int(hours), int(mins), int(secs)
    if hours > 23 or mins > 59 or secs > 59:
        raise QueryError(f"invalid time: '{s}'")
    day, last_day = (us_to_datetime(us).replace(hour=0, minute=0, second=0,
                                                microsecond=0)
                     for us in (trace_start, trace_end))
    candidates = []
    while day <= last_day:
        candidates.append(_datetime_to_us(day.replace(
            hour=hours, minute=mins, second=secs,
            microsecond=int(f"{decimals[:6]:0<6}"))))
        day += timedelta(days=1)
    if len(candidates) > 1:
        candidates = [us for us in candidates
                      if trace_start <= us <= trace_end]
    if len(candidates) != 1:
        raise QueryError(f"please specify the date of '{s}': this trace goes "
                         f"from {format_time(trace_start)} "
                         f"to {format_time(trace_end)}")
    return candidates[0]


def _parse_duration(s):
    m = re.fullmatch(r"(\d+(?:\.\d*)?|\.\d+)(us|ms|s|m|h|d)", s)
    if m is None:
        raise QueryError(f"invalid duration: '{s}' (expected for instance "
                         "500ms, 2s, 3m, 1h or 1d)")
    return round(float(m[1]) * DURATION_UNITS[m[2]])


class Window:
    """The part of a trace between two times (both included)"""

    def __init__(self, reader, from_spec=None, to_spec=None):
        """from_spec and to_spec are the times given by the user, or None for
        the limits of the trace; to_spec may also be +<duration>."""
        self.reader = reader
        trace_start, trace_end = (int(ts_to_us(ts))
                                  for ts in reader.time_range)
        self.start, self.end = trace_start, trace_end
        if from_spec is not None:
            self.start = _parse_time(from_spec, trace_start, trace_end)
        if to_spec is not None:
            if to_spec.startswith("+"):
                self.end = self.start + _parse_duration(to_spec[1:])
            else:
                self.end = _parse_time(to_spec, trace_start, trace_end)
        if self.end < self.start:
            raise QueryError("the end of the time window is before its start")
        if self.start > trace_end or self.end < trace_start:
            raise QueryError("this time window is outside of the trace, which "
                             f"goes from {format_time(trace_start)} "
                             f"to {format_time(trace_end)}")
        self.start = max(self.start, trace_start)
        self.end = min(self.end, trace_end)

    def __str__(self):
        return (f"{format_time(self.start)} -> {format_time(self.end)} "
                f"({format_duration(self.end - self.start)})")

    def follow(self, call_stack):
        """Update the given CallStack up to the start of the window, then
        yield the events of the window, as tuples
        (<time>, <file-id>, <lineno>, <stack-depth>).
        As in reader.block_events, lineno is 0 when a function returns."""
        reader = self.reader
        # last block starting strictly before the window, because several
        # events may have the same time (subtracting 1us to be safe with
        # rounding)
        reader.seek_by_timestamp(
                (self.start - 1) * SEC_AS_TS // SEC_AS_US)
        call_stack.init(reader.block_start_stack.tolist(), self.start)
        last_block = int(np.searchsorted(
                ts_to_us(reader.block_timestamps), self.end, side="right")) - 1
        last_block = max(last_block, reader.current_block_id)
        progress = Progress("Reading the trace...",
                            last_block + 1 - reader.current_block_id)
        while True:
            events = reader.block_events
            times = ts_to_us(events.timestamp)
            i_start, i_end = (
                    int(np.searchsorted(times, self.start, side="left")),
                    int(np.searchsorted(times, self.end, side="right")))
            rows = list(zip(times.tolist(), events.file_id.tolist(),
                            events.lineno.tolist(),
                            events.stack_depth.tolist()))
            for _, file_id, lineno, depth in rows[:i_start]:
                call_stack.update(self.start, file_id, lineno, depth)
            if i_start < i_end or reader.current_block_id == last_block:
                call_stack.window_reached()
            yield from rows[i_start:i_end]
            progress.block_done()
            if reader.current_block_id == last_block:
                break
            reader.next()
        progress.close()


class Frame:
    __slots__ = ("file_id", "lineno", "function", "enclosing", "confirmed",
                 "start", "call_seen", "called", "root_depth", "node",
                 "children_time")

    def __init__(self, file_id, lineno, start, call_seen, called):
        self.file_id = file_id
        self.lineno = lineno
        self.function = None
        self.enclosing = None  # function definition enclosing lineno
        # False until we get a line which was really executed by this frame
        self.confirmed = False
        self.start = start
        self.call_seen = call_seen  # False if from a saved call stack
        self.called = called        # False if called before the window
        self.root_depth = None
        self.node = None      # for calls.py
        self.children_time = 0


class CallStack:
    """The call stack of the recorded program, updated by update().
    If root_name is given, the part of interest is what runs in the functions
    having this name, see root_depth()."""

    def __init__(self, reader, root_name=None):
        self.frames = []
        self._functions = FunctionFinder(reader)
        self._root_name = root_name
        self._in_window = False

    def init(self, stack, time):
        self.frames = [Frame(file_id, lineno, time, False, False)
                       for file_id, lineno in stack]

    def window_reached(self):
        self._in_window = True

    def update(self, time, file_id, lineno, depth):
        """Process an event. If it is the execution of a line (lineno is not
        0), the last frame is the one executing it afterwards."""
        frames = self.frames
        if depth == 0:
            return  # unexpected
        if lineno == LINENO_UNDEFINED:
            # the function at this depth returns
            while len(frames) >= depth:
                self._pop(time)
            return
        while len(frames) > depth or (
                len(frames) == depth and frames[-1].file_id != file_id):
            self._pop(time)
        while len(frames) < depth - 1:
            # The recorder does not repeat a line number which is the same
            # in the calling function (e.g., with a generator expression),
            # so we have no event for this intermediate frame.
            if len(frames) > 0:
                caller = frames[-1]
                self._push(caller.file_id, caller.lineno, time)
            else:
                self._push(file_id, LINENO_UNDEFINED, time)
        if len(frames) < depth:
            self._push(file_id, lineno, time)
        frame = frames[-1]
        frame.lineno = lineno
        if not frame.confirmed:
            self._confirm(frame, lineno)

    def _push(self, file_id, lineno, time):
        self.frames.append(
                Frame(file_id, lineno, time, True, self._in_window))

    def _pop(self, time):
        self.frames.pop()

    def _confirm(self, frame, lineno):
        # When a block of the trace starts just after a call, the line number
        # of the last frame may still be the one of its caller. So if we
        # already guessed its function, check this guess.
        if (frame.function is None or frame.enclosing !=
                self._functions.enclosing(frame.file_id, lineno)):
            frame.function = self._guess_function(
                    len(self.frames) - 1, lineno)
            frame.root_depth = None
        frame.confirmed = True

    def _guess_function(self, idx, lineno):
        frame = self.frames[idx]
        if lineno == LINENO_UNDEFINED:
            return unknown_function(frame.file_id)
        frame.enclosing = self._functions.enclosing(frame.file_id, lineno)
        caller, caller_lineno = None, None
        if idx > 0:
            caller = self.function(idx - 1)
            caller_lineno = self.frames[idx - 1].lineno
        return self._functions.of_frame(frame.file_id, lineno, caller,
                                        caller_lineno, frame.call_seen)

    def function(self, idx):
        """Return the function executed by self.frames[idx]"""
        frame = self.frames[idx]
        if frame.function is None:
            frame.function = self._guess_function(idx, frame.lineno)
        return frame.function

    def root_depth(self, idx):
        """Return the depth of the outermost frame of interest, if it is
        self.frames[idx] or one of its callers, otherwise 0."""
        if self._root_name is None:
            return 1
        frame = self.frames[idx]
        if frame.root_depth is None:
            root_depth = self.root_depth(idx - 1) if idx > 0 else 0
            if root_depth == 0 and self.function(idx).matches(self._root_name):
                root_depth = idx + 1
            frame.root_depth = root_depth
        return frame.root_depth


class FilePaths:
    """Shorten the file paths by removing their common base directory"""

    def __init__(self, reader):
        self.full = reader.filenames
        self.base = os.path.commonpath(
                [os.path.dirname(path) for path in self.full])
        self.short = [os.path.relpath(path, self.base) for path in self.full]
