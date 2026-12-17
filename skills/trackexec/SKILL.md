---
name: trackexec
description: Find out what a python program really executed, from a trackexec execution trace (a directory containing a "log_index" file). Use when debugging or explaining the behavior of a program which was recorded with trackexec, e.g., "what was the server doing at 10:52:29?", "why did this request take 3 seconds?", "which code path led to this log message?", or when the user mentions trackexec or an execution trace. Also use to record a new trace of a python program, when reading the code is not enough to know which path it takes.
---

# Using trackexec traces

A trackexec trace contains the suite of source lines executed by a python
program, with timestamps, and a copy of its source files. It tells which path
was really taken, so prefer it to guesses based on reading the code.

## Before starting

- Check that `trackexec --help` lists the subcommands `calls` and `path`. If
  the command is not found, look for `bin/trackexec` in the virtual
  environment of the traced program, or ask the user.
- A trace is a directory containing a file `log_index`. A program made of
  several processes may have one trace per process: select the process which
  runs the code of interest.
- Do not use `trackexec replay`: it is interactive, for humans.

## Workflow

Go from the overview to the details. A single second may contain tens of
thousands of lines, so do not start with `path` on a large window.

1. **Select a time window**, usually around the timestamp of a log message or
   of an error reported by the user. Start 1 or 2 seconds before it.
2. **Get the call tree** of this window:
   ```
   trackexec calls TRACE --from "2026-01-31 10:52:28" --to +2s
   ```
   `[+N hidden]` means that functions were left out: focus on this part with
   `--function`, rather than increasing `--limit`.
3. **Focus on a function**, to see what it called and how long this took:
   ```
   trackexec calls TRACE --from "2026-01-31 10:52:28" --to +2s --function MyClass.my_method
   ```
4. **List the lines executed**, once you know what to look for:
   ```
   trackexec path TRACE --from "2026-01-31 10:52:28" --to +2s --function MyClass.my_method --depth 1
   ```
   `--depth 1` hides the functions called by `my_method`. When the output is
   limited, it ends with the `--from` value to use to continue.

Other options: `--file PATH` (`path` only) selects the files whose path ends
with PATH, and `--json` prints full file paths and exact values. Without
`--from` and `--to`, the whole trace is considered; its time range is
displayed on the `window:` line.

Times are in the local time zone of the machine where you run trackexec. If
the log file uses another one, specify it, e.g.
`--from "2026-01-31 09:52:28+00:00"`.

### Reading the results

- File paths are relative to the directory displayed on the `sources:` line.
- In `calls`, `CALLS` is 0 for a function which was already running at the
  start of the window. `SELF` includes the time spent in code which is not
  recorded, such as the standard library: a high `SELF` often means waiting
  (`poll()`, `sleep()`, I/O).
- `path` first displays the call stack at the start of the window. If no line
  follows, the program spent the whole window on the last line of this stack.
- Exceptions are not shown as such: look for a jump to an `except` line, or a
  function which ends without reaching a `return` or its last line.

### Comparing two executions

To find where a failing execution diverges from a successful one, compare
their paths without the timestamps:

```
for t in "10:52:28" "10:58:03"; do
  trackexec path TRACE --from "2026-01-31 $t" --to +2s --function my_function --limit 0 |
    sed -nE 's/^[0-9:.]{15} //p' > "path-$t.txt"
done
diff path-10:52:28.txt path-10:58:03.txt
```

## Finding what takes time

`trackexec analyse TRACE` lists the lines which consumed the most time over
the whole trace. To study a time window, use `trackexec calls` instead.

**Check the size of the trace first.** `analyse` computes an index, unless it
was already done (subdirectory `log_sources_index`). Count roughly 10 minutes
for each 10 MB of file `log_index`. If it would take more than a few minutes,
ask the user before running it. If it is interrupted, it will resume where it
stopped. The index is saved in the trace directory.

## Limits to keep in mind

State your conclusions accordingly:

- **No values.** The trace tells which lines were executed, not the content of
  variables. The branches taken often allow to deduce it.
- **Most timestamps are estimated**, by interpolation. Only instructions
  longer than 1 ms (by default) have exact ones. The order of the lines is
  always exact, but do not draw conclusions from durations of a few
  microseconds.
- **Repeated lines are recorded once.** A line executed several times in a row
  (one-line loop or comprehension) appears as a single execution, also in the
  column `Frequency` of `analyse`.
- **Not everything is recorded**: only one thread, and only the packages or
  directories selected when recording. Code executed when importing modules is
  usually not recorded either. So if a function does not appear, check that
  its file is in the trace before concluding that it was not called:
  `tar tzf TRACE/log_sources.tar.gz`.
- **The trace of a running program is late**: the last instructions are only
  written when a block of data is full, which may take a while if the program
  is idle. Retry later if the window you need is not available yet.
- **The source code may have changed** since the recording. The line numbers
  refer to the copy saved in the trace. To read it:
  `tar xzOf TRACE/log_sources.tar.gz path/to/file.py` (path as listed by
  `tar tzf`, without the leading `/`).

## Recording a trace

```
trackexec record -o TRACE script.py ARGS...
trackexec record -o TRACE -m mymodule ARGS...
```

This runs the program, so make sure that it has no unwanted side effects. By
default, it records the code located in the directory of the script, or in the
top-level package of the module; use `-i PATH_OR_MODULE` (repeatable) to
select something else. TRACE must not exist yet, or be empty.

To record only a part of a program, use this in its code:

```python
import trackexec
with trackexec.recording("/path/to/TRACE", include="mypackage"):
    ...
```
