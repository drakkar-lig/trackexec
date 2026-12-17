# trackexec

Record the execution path of python code, then replay it with a
debugger-like interface, analyse it to find which instructions took the
most time, or print what the program was doing at a given time.

The recording is designed to run in production: execution traces are
compact binary files, and the code you want to trace is selected by
package, so the rest of the program (e.g., the standard library or other
libraries) is not traced.


## Replaying a trace

```
trackexec replay TRACE_DIR
```

Use `<n>`, `<s>`, `<c>` (next, step, continue), set breakpoints, and jump
in time (e.g., to a timestamp seen in a log file). Press `<h>` for help.
Replaying a trace has no impact on the traced program, which may still be
running.


## Analysing a trace

```
trackexec analyse TRACE_DIR
```

This displays the "hot points" of the trace, i.e., the instructions which
consumed the most execution time. For each instruction (i.e., source code
line), the following columns are displayed:

* `Cumulated`: total execution time of the instruction, over the whole trace.
* `Average`: average execution time of the instruction.
* `Max`: longest execution time of the instruction; this is the maximum time
  this instruction blocked the program.
* `Frequency`: number of times the instruction was executed (0 for an
  instruction which was already running when the recording started).

The execution time of an instruction includes the time spent in the
functions it calls. If the program was still running at the end of the
trace, the instructions still running are considered with their execution
time so far.

Use `--sort-column` to sort by `cumulated-runtime` (the default),
`average-runtime`, `max-runtime` or `frequency`, and `--num-items` to
select how many instructions are displayed (default: 20).
With `--file-id FILE_ID`, these columns are displayed alongside each line
of the given source file instead (file IDs are listed in the first column
of the default view).

Note that, to limit the overhead, timestamps are only recorded from time
to time, and the execution times of instructions are interpolated between
them. However, when an instruction takes longer than 1 ms (e.g., waiting
for I/O, `time.sleep()`, or calling a slow function which is not
recorded), the recorder detects it and records its exact start and end
timestamps. The time trackexec spends writing the trace files is also
excluded from the execution times.

A source line executed several times in a row (e.g., a one-line loop or list
comprehension) is recorded as a single execution. This keeps traces small,
and avoids steps where nothing seems to happen when replaying them. As a
result, `Frequency` counts these repetitions as one, and `Average` and `Max`
are the execution times of the whole series.

The first time a trace is analysed or replayed, trackexec computes an index
of the source lines executed, which may take hours if the program ran for
months. This index is saved progressively, in subdirectory
`log_sources_index` of the trace: if interrupted, the computation resumes
where it stopped, and if the program is still running, only the new part of
the trace is indexed next time. If the trace directory is read-only, the
index is saved in `~/.cache/trackexec` instead.


## Looking at a time window

When a log file tells that something happened at a given time, these
commands show what the program was doing. They print plain text (or JSON
with `--json`), so they are also suitable for scripts and AI agents.

```
trackexec calls TRACE_DIR --from 10:52:29 --to +1s
```

This summarizes the function calls of the time window as a tree:

```
     TOTAL       SELF   CALLS  FUNCTION
    1.000s        0us       0  server/process.py:129 EvProcess.run
    1.000s  960.964ms       0    common/evloop.py:430 EventLoop.loop
  16.723ms    5.960ms     282      server/logs.py:215 NetconsoleListener.handle_event
  10.170ms    6.584ms     282        server/logs.py:86 LogsHub.log  [+3 hidden]
```

The calls to a function by the same caller are merged. `TOTAL` is the time
spent in the function during the window, and `SELF` excludes the functions
it calls (if they are recorded). `CALLS` is 0 if the function was already
running at the start of the window; resuming a generator counts as a call.

```
trackexec path TRACE_DIR --from 10:52:29.020 --to +5ms
```

This lists the source lines executed, in order, as
`<time> <file>:<line>  <source code>`, after the call stack at the start of
the window. A line executed several times in a row is only listed once.

Both commands accept these options:

* `--from` and `--to`: a local time `[YYYY-MM-DD ]HH:MM:SS[.ffffff]`; the
  date is only needed if the trace lasts several days. `--to` may also be a
  duration (e.g., `+500ms`, `+2s`, `+3m`). The default is the whole trace.
* `--function NAME`: only show what runs in this function (`my_method` or
  `MyClass.my_method`), including the functions it calls.
* `--depth N`: do not show more than N levels of nested calls.
* `--limit N`: limit the size of the output (default: 200 functions or 500
  lines, 0 for no limit). When lines are left out, `path` tells which
  `--from` value to use to continue.

`path` also accepts `--file PATH`, to only show the lines of the files whose
path ends with PATH.

Most timestamps are estimated (see the previous section), so select a window
slightly larger than needed. If the program is still running, its most
recent instructions may not be in the trace yet.


## Using trackexec with AI agents

Directory `skills/trackexec` contains a skill which teaches AI coding agents
how to investigate an execution trace with these commands. For instance, to
install it for Claude Code, from a clone of this repository:

```
mkdir -p ~/.claude/skills
cp -r skills/trackexec ~/.claude/skills/
```

Then ask for instance: "The server was slow at 10:52:29. Its trackexec trace is
in /path/to/trace. What was it doing?"


## Recording a trace

### From the command line

```
trackexec record [-o TRACE_DIR] [-i PATH_OR_MODULE]... [--gap-threshold MS] SCRIPT [ARG...]
trackexec record [-o TRACE_DIR] [-i PATH_OR_MODULE]... [--gap-threshold MS] -m MODULE [ARG...]
```

This runs the program (as `python SCRIPT` or `python -m MODULE` would do)
and records its execution. By default, the code recorded is the code in
the directory of SCRIPT, or the code of the top-level package of MODULE.
Use `-i` (repeatable) to select other files, directories or modules.
The trace is saved in `trackexec-<YYMMDD-HHMMSS>` unless `-o` is given.
Instructions taking longer than `--gap-threshold` (default: 1 ms) get exact
start and end timestamps.


### From the code of the program

```python
import trackexec
import mypackage

with trackexec.recording("/tmp/my-trace", include=mypackage):
    mypackage.main()
```

Or, if start and stop happen at different places:

```python
trackexec.start("/tmp/my-trace", include=[mypackage, "/path/to/script.py"])
...
trackexec.stop()
```

The keyword argument `gap_threshold` (in seconds, default 0.001) is the
duration above which an instruction gets exact start and end timestamps
(`None` disables this).

`include` accepts modules, packages, module names, file paths and
directory paths, or a list of them. The code executed at module level
(i.e., when a module is imported) is not recorded, unless its source file
is listed in the `module_level` keyword argument.

Only the thread calling `start()` is recorded, and recording stops in
forked child processes.

With python 3.12 or later, trackexec relies on `sys.monitoring`, so the
code which is not recorded runs at almost full speed. With older python
versions, or if no `sys.monitoring` tool id is free, it falls back to
`sys.settrace()`. The environment variable `TRACKEXEC_BACKEND` (`auto`,
`monitoring` or `settrace`) allows to force this choice.

trackexec was written for the [WalT project](https://walt-project.liglab.fr).


## Development

```
git clone https://github.com/drakkar-lig/trackexec.git
cd trackexec
python3 -m venv .venv
.venv/bin/pip install -e .
```

Contributions are welcome: open an issue or a pull request on
https://github.com/drakkar-lig/trackexec.
