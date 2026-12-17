"""Find which function each source code line belongs to.

Function names are not recorded in execution traces, but the source files
are, so we retrieve the names by parsing them.
"""
import ast
import warnings

from typing import NamedTuple

INLINE_CODE_KINDS = {
    ast.Lambda: "<lambda>",
    ast.GeneratorExp: "<genexpr>",
    ast.ListComp: "<listcomp>",
    ast.SetComp: "<setcomp>",
    ast.DictComp: "<dictcomp>",
}


class Function(NamedTuple):
    file_id: int
    lineno: int         # line number of its definition (0 if unknown)
    name: str           # qualified name, e.g. "MyClass.my_method"
    first_lineno: int   # line number of its first statement
    is_generator: bool

    def matches(self, name):
        """Check if name is the name of this function, possibly without
        its first components (e.g., the class name)"""
        return self.name == name or self.name.endswith("." + name)


def unknown_function(file_id):
    return Function(file_id, 0, "<unknown>", 0, False)


def _first_lineno(stmt):
    decorators = getattr(stmt, "decorator_list", [])
    return min(node.lineno for node in [stmt, *decorators])


class _FileFunctions(ast.NodeVisitor):

    def __init__(self, file_id, source):
        self.module = Function(file_id, 1, "<module>", 1, False)
        self.functions = {}     # line number -> Function (if not module)
        self.inline_codes = {}  # line number -> (kind, start line number)
        self._file_id = file_id
        self._names = []
        self._found_yield = False
        try:
            with warnings.catch_warnings():
                # do not report issues of the traced program
                warnings.simplefilter("ignore")
                tree = ast.parse(source)
            self.visit(tree)
        except (SyntaxError, ValueError, RecursionError):
            # e.g., python syntax not supported by this version
            self.module = unknown_function(file_id)
            self.functions, self.inline_codes = {}, {}

    def _visit_definition(self, node):
        # Decorators, default values, etc. are evaluated by the enclosing
        # function: this function only starts at its first statement.
        self._names.append(node.name)
        saved_found_yield, self._found_yield = self._found_yield, False
        start = _first_lineno(node.body[0])
        linenos = range(start, node.end_lineno + 1)
        saved_functions, self.functions = self.functions, {}
        for child in ast.iter_child_nodes(node):
            self.visit(child)
        nested, self.functions = self.functions, saved_functions
        # the docstring is not executed
        body = node.body
        if len(body) > 1 and ast.get_docstring(node, clean=False) is not None:
            body = body[1:]
        function = Function(self._file_id, node.lineno, ".".join(self._names),
                            _first_lineno(body[0]), self._found_yield)
        self.functions.update(dict.fromkeys(linenos, function))
        self.functions.update(nested)
        self._found_yield = saved_found_yield
        self._names.pop()

    visit_FunctionDef = _visit_definition
    visit_AsyncFunctionDef = _visit_definition
    visit_ClassDef = _visit_definition

    def _visit_yield(self, node):
        self._found_yield = True
        self.generic_visit(node)

    visit_Yield = _visit_yield
    visit_YieldFrom = _visit_yield
    visit_Await = _visit_yield  # coroutines are suspended and resumed too

    def _visit_inline_code(self, node):
        info = (INLINE_CODE_KINDS[type(node)], node.lineno)
        for lineno in range(node.lineno, node.end_lineno + 1):
            self.inline_codes[lineno] = info
        self.generic_visit(node)

    visit_Lambda = _visit_inline_code
    visit_GeneratorExp = _visit_inline_code
    visit_ListComp = _visit_inline_code
    visit_SetComp = _visit_inline_code
    visit_DictComp = _visit_inline_code


class FunctionFinder:

    def __init__(self, reader):
        self._reader = reader
        self._files = {}

    def _file_functions(self, file_id):
        result = self._files.get(file_id)
        if result is None:
            try:
                source = self._reader.read_source_file(file_id)
            except UnicodeDecodeError:
                source = "\0"  # not parseable either
            result = self._files[file_id] = _FileFunctions(file_id, source)
        return result

    def enclosing(self, file_id, lineno):
        """Return the function definition enclosing the given line"""
        file_functions = self._file_functions(file_id)
        return file_functions.functions.get(lineno, file_functions.module)

    def of_frame(self, file_id, lineno, caller, caller_lineno, at_start):
        """Return the function executed by a stack frame, given a line of
        this frame, and the function and current line of its caller (None if
        there is no caller). at_start tells if the line is the first one
        executed by the frame."""
        function = self.enclosing(file_id, lineno)
        inline_code = self._file_functions(file_id).inline_codes.get(lineno)
        if inline_code is None:
            return function
        # This line contains a lambda function, generator expression, etc.:
        # is the frame executing it, or the enclosing function itself?
        called_by_itself = (
            caller is not None and caller.file_id == file_id and
            self.enclosing(file_id, caller_lineno) == function)
        if at_start and lineno != function.first_lineno:
            # a function starts at its first line, except when resuming a
            # generator
            is_inline = called_by_itself or not function.is_generator
        else:
            is_inline = (called_by_itself and caller_lineno in
                         self._file_functions(file_id).inline_codes)
        if not is_inline:
            return function
        kind, start_lineno = inline_code
        prefix = "" if function.name == "<module>" else function.name + "."
        return Function(file_id, start_lineno, prefix + kind, start_lineno,
                        False)
