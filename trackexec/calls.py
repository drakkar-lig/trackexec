"""Summarize the function calls of a time window, as a call tree."""
import json

from collections import deque

from trackexec.reader import LogsReader
from trackexec.window import (
        CallStack, FilePaths, Window, format_duration, format_time
)


class Node:
    """A function of the call tree. All calls to this function by the same
    parent node are merged."""
    __slots__ = ("function", "num_calls", "total", "self_time", "children",
                 "shown_children")

    def __init__(self, function):
        self.function = function
        self.num_calls = 0
        self.total = 0
        self.self_time = 0
        self.children = {}        # Function -> Node
        self.shown_children = ()  # set by _select_nodes()

    def count_descendants(self):
        count, nodes = 0, [self]
        while nodes:
            children = nodes.pop().children.values()
            count += len(children)
            nodes.extend(children)
        return count


class CallTreeBuilder(CallStack):

    def __init__(self, reader, root_name):
        super().__init__(reader, root_name)
        self.roots = {}  # Function -> Node

    def _node(self, idx):
        """Return the node of self.frames[idx], or None if this frame is not
        in a function of interest"""
        frame = self.frames[idx]
        if frame.node is None:
            root_depth = self.root_depth(idx)
            if root_depth == 0:
                return None
            if root_depth == idx + 1:
                siblings = self.roots
            else:
                siblings = self._node(idx - 1).children
            function = self.function(idx)
            frame.node = siblings.get(function)
            if frame.node is None:
                frame.node = siblings[function] = Node(function)
            frame.node.num_calls += frame.called
        return frame.node

    def update(self, time, file_id, lineno, depth):
        super().update(time, file_id, lineno, depth)
        # create the node now, to keep the nodes ordered by first call
        if (self._in_window and lineno != 0 and depth > 0 and
                self.frames[-1].node is None):
            self._node(len(self.frames) - 1)

    def window_reached(self):
        if not self._in_window:
            super().window_reached()
            for idx in range(len(self.frames)):
                self._node(idx)

    def _pop(self, time):
        if self._in_window:
            frame = self.frames[-1]
            node = self._node(len(self.frames) - 1)
            duration = time - frame.start
            if node is not None:
                node.total += duration
                node.self_time += duration - frame.children_time
            if len(self.frames) > 1:
                self.frames[-2].children_time += duration
        super()._pop(time)

    def finish(self, time):
        while self.frames:
            self._pop(time)


def _select_nodes(roots, max_depth, limit):
    """Select the nodes to show: level by level, so that the limit hides the
    details rather than the end of the tree. Return the top-level nodes
    selected."""
    num_shown = 0

    def select(nodes):
        nonlocal num_shown
        nodes = list(nodes)
        if limit > 0 and num_shown + len(nodes) > limit:
            # not enough room for all: keep the longest ones
            longest = sorted(nodes, key=lambda node: node.total, reverse=True)
            kept = set(map(id, longest[:limit - num_shown]))
            nodes = [node for node in nodes if id(node) in kept]
        num_shown += len(nodes)
        return nodes

    shown_roots = select(roots.values())
    queue = deque((node, 1) for node in shown_roots)
    while queue:
        node, depth = queue.popleft()
        if max_depth is None or depth < max_depth:
            node.shown_children = select(node.children.values())
            queue.extend((child, depth + 1) for child in node.shown_children)
    return shown_roots


def _walk(nodes):
    """Yield (<node>, <depth>, <num-hidden-descendants>) of shown nodes.
    Only the direct parent of hidden nodes counts them."""
    stack = [(node, 0) for node in reversed(nodes)]
    while stack:
        node, depth = stack.pop()
        shown = set(map(id, node.shown_children))
        num_hidden = sum(1 + child.count_descendants()
                         for child in node.children.values()
                         if id(child) not in shown)
        yield node, depth, num_hidden
        stack.extend((child, depth + 1)
                     for child in reversed(node.shown_children))


def _print_text(args, window, paths, nodes, num_hidden_roots):
    print(f"trace:   {args.trace_dir}")
    print(f"window:  {window}")
    print(f"sources: {paths.base}/")
    print()
    if not nodes:
        print(f"Function {args.function} did not run in this time window.")
        return
    print(f"{'TOTAL':>10} {'SELF':>10} {'CALLS':>7}  FUNCTION")
    truncated = num_hidden_roots > 0
    for node, depth, num_hidden in _walk(nodes):
        function = node.function
        line = (f"{format_duration(node.total):>10} "
                f"{format_duration(node.self_time):>10} "
                f"{node.num_calls:>7}  {'  ' * depth}"
                f"{paths.short[function.file_id]}:{function.lineno} "
                f"{function.name}")
        if num_hidden > 0:
            line += f"  [+{num_hidden} hidden]"
            truncated = True
        print(line)
    if num_hidden_roots > 0:
        print(f"[+{num_hidden_roots} other top-level functions hidden]")
    if truncated:
        print("\nSome functions are hidden: use --function NAME to focus on "
              "one,\nor change --limit and --depth.")


def _print_json(args, window, paths, nodes, num_hidden_roots):
    result = {
        "trace": str(args.trace_dir),
        "from": format_time(window.start),
        "to": format_time(window.end),
        "num_hidden": num_hidden_roots,
        # a flat list (with depths), since a very deep tree could exceed
        # the limits of JSON encoders and decoders
        "calls": [{
            "depth": depth + 1,
            "function": node.function.name,
            "file": paths.full[node.function.file_id],
            "line": node.function.lineno,
            "num_calls": node.num_calls,
            "total_us": node.total,
            "self_us": node.self_time,
            "num_hidden": num_hidden,
        } for node, depth, num_hidden in _walk(nodes)],
    }
    print(json.dumps(result, indent=1))


def trackexec_calls(args):
    reader = LogsReader(args.trace_dir)
    window = Window(reader, args.from_time, args.to_time)
    tree = CallTreeBuilder(reader, args.function)
    for event in window.follow(tree):
        tree.update(*event)
    tree.finish(window.end)
    nodes = _select_nodes(tree.roots, args.depth, args.limit)
    num_hidden_roots = len(tree.roots) - len(nodes)
    show = _print_json if args.json else _print_text
    show(args, window, FilePaths(reader), nodes, num_hidden_roots)
