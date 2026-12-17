"""List the source lines executed in a time window."""
import json

from trackexec.reader import LogsReader
from trackexec.window import (
        CallStack, FilePaths, QueryError, Window, format_time
)

MAX_SOURCE_LEN = 100


def _selected_file_ids(reader, suffix):
    file_ids = set(i for i, path in enumerate(reader.filenames)
                   if path.endswith(suffix))
    if len(file_ids) == 0:
        raise QueryError(f"no file path ends with '{suffix}' in this trace")
    return file_ids


class PathLister:

    def __init__(self, args):
        self.args = args
        self.reader = LogsReader(args.trace_dir)
        self.window = Window(self.reader, args.from_time, args.to_time)
        self.file_ids = None
        if args.file is not None:
            self.file_ids = _selected_file_ids(self.reader, args.file)
        self.initial_stack = []
        self.next_time = None  # set if the limit was reached

    def lines(self):
        """Yield the lines selected, as tuples (<time>, <file-id>, <lineno>,
        <depth>, <function>, <new-call>), and set self.initial_stack before
        the first one."""
        args = self.args
        call_stack = _PathCallStack(self.reader, args.function)
        self.initial_stack = call_stack.initial_stack
        num_lines = 0
        last_frame = None
        for time, file_id, lineno, depth in self.window.follow(call_stack):
            call_stack.update(time, file_id, lineno, depth)
            if lineno == 0 or depth == 0:
                continue
            if self.file_ids is not None and file_id not in self.file_ids:
                continue
            root_depth = call_stack.root_depth(depth - 1)
            if root_depth == 0:
                continue
            relative_depth = depth - root_depth + 1
            if args.depth is not None and relative_depth > args.depth:
                continue
            if num_lines == args.limit and args.limit > 0:
                self.next_time = time
                return
            num_lines += 1
            frame = call_stack.frames[-1]
            yield (time, file_id, lineno, relative_depth,
                   call_stack.function(depth - 1), frame is not last_frame)
            last_frame = frame


class _PathCallStack(CallStack):

    def __init__(self, reader, root_name):
        super().__init__(reader, root_name)
        self.initial_stack = []  # call stack at the start of the window

    def window_reached(self):
        if not self._in_window:
            super().window_reached()
            self.initial_stack.extend(
                    (frame.file_id, frame.lineno, self.function(idx))
                    for idx, frame in enumerate(self.frames))


def _print_text(lister):
    args, reader, window = lister.args, lister.reader, lister.window
    paths = FilePaths(reader)
    print(f"trace:   {args.trace_dir}")
    print(f"window:  {window}")
    print(f"sources: {paths.base}/")

    def source_line(file_id, lineno):
        text = reader.source_line(file_id, lineno)
        if len(text) > MAX_SOURCE_LEN:
            text = text[:MAX_SOURCE_LEN - 3] + "..."
        return text

    def print_initial_stack():
        print("\nCall stack at the start of the window:")
        for file_id, lineno, function in lister.initial_stack:
            print(f"  {paths.short[file_id]}:{lineno}  "
                  f"{source_line(file_id, lineno)}  [{function.name}]")
        print("\nLines executed:")

    # only print the date if it changes
    last_date = None
    empty = True
    for time, file_id, lineno, depth, function, new_call in lister.lines():
        if empty:
            print_initial_stack()
            empty = False
        date, clock = format_time(time).split(" ")
        if date != last_date:
            print(f"-- {date}")
            last_date = date
        line = (f"{clock} {'  ' * (depth - 1)}{paths.short[file_id]}:{lineno}"
                f"  {source_line(file_id, lineno)}")
        if new_call:
            # entering this function, or returning to it
            line += f"  [{function.name}]"
        print(line)
    if empty:
        print_initial_stack()
        if (args.function, args.file, args.depth) == (None, None, None):
            print("(none: the program was still executing the last line of "
                  "this call stack)")
        else:
            print("(none matching the given options)")
    if lister.next_time is not None:
        print(f"\nStopped after {args.limit} lines. To continue, use "
              f"--from '{format_time(lister.next_time)}'.\n"
              "To get fewer lines, use --function, --file or --depth, "
              "or see `trackexec calls`.")


def _print_json(lister):
    reader, window = lister.reader, lister.window
    filenames = reader.filenames
    lines = [{
        "time": format_time(time),
        "file": filenames[file_id],
        "line": lineno,
        "depth": depth,
        "function": function.name,
        "source": reader.source_line(file_id, lineno),
    } for time, file_id, lineno, depth, function, _ in lister.lines()]
    print(json.dumps({
        "trace": str(lister.args.trace_dir),
        "from": format_time(window.start),
        "to": format_time(window.end),
        "initial_stack": [{
            "file": filenames[file_id],
            "line": lineno,
            "function": function.name,
            "source": reader.source_line(file_id, lineno),
        } for file_id, lineno, function in lister.initial_stack],
        "lines": lines,
        # where to continue if the limit was reached, otherwise null
        "next_from": (None if lister.next_time is None
                      else format_time(lister.next_time)),
    }, indent=1))


def trackexec_path(args):
    lister = PathLister(args)
    if args.json:
        _print_json(lister)
    else:
        _print_text(lister)
