#!/usr/bin/env python3
# consistency_check.py
# SHARED TOOL - lives in tower_crane\hooks\, referenced by any project that opts in.
#
# Triggered by Claude Code PostToolUse hook after any .py file write or edit.
# Runs Python AST-based static analysis on the target file.
# Output: terminal stdout + timestamped log file + logs\latest_check.txt; on FAIL, also stderr.
#
# To use in a project: add a PostToolUse hook in that project's .claude\settings.json pointing at
# this file (see MENU.md / templates\optins\consistency_check.json for the canonical snippet), then
# list it in that project's CLAUDE.md under "Tower Crane In Use".
#
# Invocation:
#   <python_launcher> consistency_check.py            # hook mode: reads PostToolUse JSON on stdin
#   <python_launcher> consistency_check.py <file.py>  # direct/test mode: target passed as argv[1]
#
# Exit codes: 0 = PASS (skipped if no target, not a .py file, or CLAUDE_PROJECT_DIR unset).
# 2 = FAIL (certain failure(s) found), with the report also written to stderr - Claude Code only
# surfaces PostToolUse hook output to the calling agent on exit code 2, never on 1. Never exits 1.

import ast
import builtins
import symtable
import sys
import os
import io
import json
from collections import defaultdict
from datetime import datetime
from pathlib import Path

# Force UTF-8 stdout - Windows console defaults to cp1252 which breaks non-ASCII
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")


def emit(line, log_fh, latest_fh, also_stderr=False):
    """Print to terminal and write to both log files. also_stderr additionally prints to stderr."""
    print(line)
    log_fh.write(line + "\n")
    latest_fh.write(line + "\n")
    if also_stderr:
        print(line, file=sys.stderr)


# Names Python supplies without the file binding them.
IMPLICIT_NAMES = frozenset(dir(builtins)) | {
    "__name__", "__file__", "__doc__", "__package__", "__spec__", "__loader__", "__builtins__",
    "__path__", "__cached__", "__annotations__",
    "__class__", "__module__", "__qualname__"}  # implicit inside a class or method body

# Scope nodes a symbol table can be matched back to.
SCOPE_NODES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)


def binds(sym):
    """True when this symbol-table entry gives its name a value (or declares it) in that scope."""
    return (sym.is_assigned() or sym.is_imported() or sym.is_parameter() or sym.is_namespace()
            or sym.is_annotated())


def body_and_outer(node):
    """A scope node's children, split into its own body and the parts run by the enclosing scope
    (decorators, argument defaults, annotations, base classes)."""
    body = node.body if isinstance(node.body, list) else [node.body]
    outer = [child for child in ast.iter_child_nodes(node) if child not in body]
    return body, outer


def scope_nodes_within(scope_node):
    """Every syntax node that belongs to this scope itself, not to a function or class in it."""
    if isinstance(scope_node, SCOPE_NODES):
        todo = list(body_and_outer(scope_node)[0])
    else:
        todo = list(ast.iter_child_nodes(scope_node))
    while todo:
        node = todo.pop()
        if isinstance(node, SCOPE_NODES):
            todo.extend(body_and_outer(node)[1])
            continue
        yield node
        todo.extend(ast.iter_child_nodes(node))


def unresolved_names(source, path, tree):
    """Two sorted lists of (line, name): reads of a name the file binds nowhere, and reads of a
    name that only some other function or class binds, so it cannot be seen from that line.
    Python's own symbol table (stdlib symtable) says what each scope binds. Raises SyntaxError or
    ValueError when the file cannot be analysed."""
    top = symtable.symtable(source, path, "exec")
    # (table, owner): owner is the nearest module, function, lambda or class table. Comprehension
    # and annotation tables are not scopes of their own here; what they read counts for the owner.
    tables = []
    todo = [(top, top)]
    while todo:
        table, owner = todo.pop()
        if table.get_type() in ("function", "class") \
                and table.get_name() not in ("genexpr", "listcomp", "setcomp", "dictcomp"):
            owner = table
        tables.append((table, owner))
        todo.extend((child, owner) for child in table.get_children())

    bound_anywhere = {s.get_name() for t, _ in tables for s in t.get_symbols() if binds(s)}
    module_bound = {s.get_name() for s in top.get_symbols() if binds(s)}
    module_bound |= {s.get_name() for t, _ in tables for s in t.get_symbols()
                     if s.is_declared_global() and binds(s)}
    # `:=` in a module-level comprehension binds a module name, but the module's table does not
    # record it as assigned.
    walrus = {n.target.id for n in scope_nodes_within(tree) if isinstance(n, ast.NamedExpr)}
    module_bound |= walrus
    bound_anywhere |= walrus

    loads = [n for n in ast.walk(tree) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load)]
    never = sorted({(n.lineno, n.id) for n in loads
                    if n.id not in bound_anywhere and n.id not in IMPLICIT_NAMES})

    # A star import can give the module any name, so "not visible here" cannot be known.
    if any(isinstance(n, ast.ImportFrom) and any(a.name == "*" for a in n.names)
           for n in ast.walk(tree)):
        return never, []

    scope_nodes = defaultdict(list)
    for node in ast.walk(tree):
        if isinstance(node, SCOPE_NODES):
            scope_nodes[(getattr(node, "name", "lambda"), node.lineno)].append(node)

    elsewhere = set()
    for table, owner in tables:
        if table.get_type() not in ("module", "function", "class"):
            continue  # annotation and type-parameter tables: not run where they are written
        for sym in table.get_symbols():
            name = sym.get_name()
            if not sym.is_referenced() or not (table is top or sym.is_global()):
                continue
            if name in module_bound or name not in bound_anywhere or name in IMPLICIT_NAMES:
                continue
            if owner is top:
                nodes = [tree]
            else:
                nodes = scope_nodes[(owner.get_name(), owner.get_lineno())]
            found = [n.lineno for sn in nodes for n in scope_nodes_within(sn)
                     if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load) and n.id == name]
            # Never drop a finding because its line could not be placed.
            for line in found or [table.get_lineno()]:
                elsewhere.add((line, name))
    return never, sorted(elsewhere)


# Tower Crane's stated minimum Python (setup enforces it). Below it, this check does what it can
# and reports the rest as "not checked" - see not_checked_notes().
MIN_PYTHON = (3, 8)


def not_checked_notes():
    """Lines for what this run could not check on the Python it is running under. Empty at or
    above the minimum. Context for Claude, not a failure."""
    if sys.version_info >= MIN_PYTHON:
        return []
    have = ".".join(str(n) for n in sys.version_info[:3])
    want = ".".join(str(n) for n in MIN_PYTHON)
    return [f"not checked: string-key spelling and positional-only parameters "
            f"(running Python {have}; Tower Crane's minimum is {want})"]


def check_file(path):
    # utf-8-sig: a byte-order mark at the start of the file is dropped instead of breaking the parse
    with open(path, "r", encoding="utf-8-sig") as f:
        source = f.read()

    findings = []

    # -- Parse ----------------------------------------------------------------
    try:
        tree = ast.parse(source, filename=path)
    except (SyntaxError, ValueError) as e:
        findings.append({
            "severity": "CERTAIN_FAILURE",
            "lines": str(getattr(e, "lineno", None) or "?"),
            "issue": f"SyntaxError - file cannot be parsed: {getattr(e, 'msg', e)}",
            "example": str(e)
        })
        return findings

    # -- Compile --------------------------------------------------------------
    # ast.parse accepts code the compiler rejects: `return`/`yield`/`await` outside a function,
    # `break`/`continue` outside a loop, duplicate argument names, misplaced `from __future__`.
    # Compiling only builds the code object (nothing runs). The tree is valid, so the other checks
    # still run after a failure here.
    try:
        compile(source, path, "exec", dont_inherit=True)
    except (SyntaxError, ValueError) as e:
        findings.append({
            "severity": "CERTAIN_FAILURE",
            "lines": str(getattr(e, "lineno", None) or "?"),
            "issue": f"SyntaxError - file cannot be compiled: {getattr(e, 'msg', e)}",
            "example": str(e)
        })

    lines = source.splitlines()

    # -- Collect definitions ---------------------------------------------------
    defined_functions = {}    # name -> (lineno, arg_count, arg_names)
    # A function name defined more than once (module level, nested, or a method sharing a module
    # function's name) or wrapped in a decorator cannot be matched to one signature by name alone,
    # so calls to it are left out of the argument-count check rather than guessed at.
    def_counts = defaultdict(int)
    decorated_functions = set()

    for node in ast.walk(tree):
        # Function definitions
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            args = node.args
            # Positional-only parameters (before `/`) count as positional too; getattr keeps this
            # working on a Python too old to have them.
            positional = [a.arg for a in getattr(args, "posonlyargs", [])] + [a.arg for a in args.args]
            def_counts[node.name] += 1
            if node.decorator_list:
                decorated_functions.add(node.name)
            # args.defaults covers the TRAILING N positional args - a call may omit any of
            # them and still be valid, so the call-count check below compares against a
            # [min_args, arg_count] range rather than an exact count.
            defined_functions[node.name] = {
                "lineno": node.lineno,
                "arg_count": len(positional),
                "min_args": len(positional) - len(args.defaults),
                "arg_names": positional,
                # only these can be passed by keyword (positional-only ones cannot)
                "kw_names": [a.arg for a in args.args],
                "has_varargs": args.vararg is not None,
                "has_varkw": args.kwarg is not None,
            }

    # -- Check: undefined name references --------------------------------------
    try:
        never, elsewhere = unresolved_names(source, path, tree)
    except (SyntaxError, ValueError):
        never, elsewhere = [], []  # the compile step above has already reported the file
    for found, what in ((never, "is used but never defined or imported in this file"),
                        (elsewhere, "is used where it is not visible: only another function or "
                                    "class defines it")):
        for lineno, name in found:
            findings.append({
                "severity": "CERTAIN_FAILURE",
                "lines": str(lineno),
                "issue": f"Name '{name}' {what}",
                "example": f"Referenced at line {lineno}: `{lines[lineno-1].strip()}`"
            })

    # -- Check: function call argument count mismatches -------------------------
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name):
                fname = node.func.id
                if fname in defined_functions and def_counts[fname] == 1 \
                        and fname not in decorated_functions:
                    defn = defined_functions[fname]
                    # A call unpacking *args/**kwargs, or a def accepting *args/**kwargs, is too
                    # dynamic for this simple count to reason about - skip rather than risk a
                    # false positive.
                    has_star_splat = any(isinstance(a, ast.Starred) for a in node.args)
                    has_kwarg_splat = any(kw.arg is None for kw in node.keywords)
                    if has_star_splat or has_kwarg_splat or defn["has_varargs"] or defn["has_varkw"]:
                        continue
                    # A keyword arg matching a named parameter counts toward coverage same as a
                    # positional one - a required param passed by keyword (e.g. `f(1, 2, c=3)`)
                    # is a valid call, not a missing-arg mismatch. A keyword name not among the
                    # def's positional-or-keyword params (kwonly-after-*, or a typo) means this
                    # simple model doesn't understand the call - skip rather than guess.
                    keyword_names = [kw.arg for kw in node.keywords]
                    if any(k not in defn["kw_names"] for k in keyword_names):
                        continue
                    n_passed = len(node.args) + len(keyword_names)
                    n_expected = defn["arg_count"]
                    n_min = defn["min_args"]
                    arity_desc = str(n_expected) if n_min == n_expected else f"{n_min}-{n_expected}"
                    # Skip 'self' for methods defined at module level (rare but possible)
                    if n_passed < n_min or n_passed > n_expected:
                        findings.append({
                            "severity": "CERTAIN_FAILURE",
                            "lines": str(node.lineno),
                            "issue": (
                                f"Function '{fname}' defined with {arity_desc} positional arg(s) "
                                f"({', '.join(defn['arg_names'])}), called with {n_passed} arg(s)"
                            ),
                            "example": f"Call at line {node.lineno}: `{lines[node.lineno-1].strip()}`"
                        })

    # -- Check: string key consistency (column names / dict keys) --------------
    # Normalises separators to flag 'user_id' / 'user-id' / 'userid' as the same key. Excludes
    # CLI-flag literals ('--zip') and dunder sentinels ('__main__') before the fuzzy-match set,
    # since blind normalisation would otherwise collide either against an unrelated bare word.
    #
    # A Constant that is a literal segment of an f-string (ast.JoinedStr) is also excluded - it's
    # prose/template text, not a key - while a Constant used as a subscript key inside an
    # f-string's `{...}` expression is a different AST node and is still checked normally.
    fstring_fragment_ids = {
        id(v) for node in ast.walk(tree) if isinstance(node, ast.JoinedStr)
        for v in node.values if isinstance(v, ast.Constant)
    }

    string_literals = defaultdict(list)
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            if id(node) in fstring_fragment_ids:
                continue
            val = node.value.strip()
            if not val or " " in val or len(val) <= 2:
                continue
            if val.startswith("-"):
                continue  # CLI-flag literal, e.g. '--zip' - not a key/column name
            if val.startswith("__") and val.endswith("__"):
                continue  # dunder sentinel, e.g. '__main__' - not a key/column name
            # Normalise: lowercase, remove inner underscores/hyphens for fuzzy match. A leading
            # or trailing one marks a different name ('_hub' beside 'hub'), so it is kept.
            bare = val.strip("_-")
            lead = val[:len(val) - len(val.lstrip("_-"))]
            tail = val[len(val.rstrip("_-")):]
            normalised = lead + bare.lower().replace("_", "").replace("-", "") + tail
            string_literals[normalised].append((val, node.lineno))

    for normalised, occurrences in string_literals.items():
        unique_forms = list({v for v, _ in occurrences})
        if len(unique_forms) > 1:
            lines_list = sorted({ln for _, ln in occurrences})
            # Capitals alone or separators alone is drift. Both at once is usually two naming
            # conventions in outside interfaces ('hook_event_name', 'hookEventName'): warn.
            capitals_only = len({v.lower() for v in unique_forms}) == 1
            separators_only = len({v.replace("_", "").replace("-", "") for v in unique_forms}) == 1
            findings.append({
                "severity": "CERTAIN_FAILURE" if capitals_only or separators_only else "WARNING",
                "lines": ", ".join(str(l) for l in lines_list),
                "issue": f"String key/column used under {len(unique_forms)} different spellings: {unique_forms}",
                "example": f"Forms found: {unique_forms} - likely the same column referenced inconsistently"
            })

    # -- Check: duplicate definitions and duplicate dict keys (warning) ----------
    # A def/class name repeated in the same statement list silently replaces the earlier one; a
    # key repeated in one dict literal silently overrides the earlier value. Reported as facts
    # only; what to do about it is left to the reader. Defs/classes under a decorator (property
    # setters, overloads, registrations) and defs in different branches (if/else, try/except) are
    # not compared. Only literal keys (str, bytes, numbers) are compared.
    def warn(lineno, issue, detail):
        findings.append({"severity": "WARNING", "lines": str(lineno), "issue": issue,
                         "example": detail})

    for node in ast.walk(tree):
        for field in ("body", "orelse", "finalbody"):
            stmts = getattr(node, field, None)
            if not isinstance(stmts, list):
                continue
            first_seen = {}
            for st in stmts:
                if isinstance(st, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) \
                        and not st.decorator_list:
                    if st.name in first_seen:
                        warn(st.lineno,
                             f"'{st.name}' is defined again; it replaces the definition at "
                             f"line {first_seen[st.name]}",
                             f"Second definition at line {st.lineno}: `{lines[st.lineno-1].strip()}`")
                    else:
                        first_seen[st.name] = st.lineno
        if isinstance(node, ast.Dict):
            seen_keys = {}
            for k in node.keys:
                if isinstance(k, ast.Constant) and k.value is not None \
                        and isinstance(k.value, (str, bytes, int, float)):
                    ident = (type(k.value).__name__, k.value)
                    if ident in seen_keys:
                        warn(k.lineno,
                             f"Dict key {k.value!r} appears twice in one dict; the later value "
                             f"wins (first at line {seen_keys[ident]})",
                             f"Repeated key at line {k.lineno}: `{lines[k.lineno-1].strip()}`")
                    else:
                        seen_keys[ident] = k.lineno

    return findings


def resolve_target():
    """Direct/test mode: target as argv[1]. Hook mode: read PostToolUse JSON on stdin and pull
    tool_input.file_path. Returns (path, is_hook_mode); path is None when neither yields one (the
    caller then no-ops). is_hook_mode distinguishes an explicit, deliberate invocation (a human or
    check_tower_crane.py's golden-suite runner passing a fixture on purpose - always run it, FAIL
    included) from an automatic live PostToolUse trigger (see the tests\\ skip in main())."""
    if len(sys.argv) > 1 and sys.argv[1].strip():
        return sys.argv[1], False
    # Claude Code delivers PostToolUse context as a JSON object on stdin,
    # e.g. { "tool_input": { "file_path": "..." } }.
    try:
        raw = sys.stdin.read()
    except Exception:
        raw = ""
    if raw and raw.strip():
        try:
            return json.loads(raw).get("tool_input", {}).get("file_path"), True
        except Exception:
            return None, True
    return None, True


def main():
    target, is_hook_mode = resolve_target()
    if not target:
        sys.exit(0)

    # Skip rather than guess a project path - CLAUDE_PROJECT_DIR unset means the target project's
    # logs\ folder can't be determined safely.
    project_root = os.environ.get("CLAUDE_PROJECT_DIR")
    if not project_root:
        print("[WARN] consistency_check.py: CLAUDE_PROJECT_DIR not set - skipping "
              "(cannot determine this project's log folder safely)")
        sys.exit(0)

    # Guard: only process .py files
    if not target.endswith(".py"):
        sys.exit(0)
    if not os.path.exists(target):
        print(f"[WARN] consistency_check.py: target file not found: {target}")
        sys.exit(0)

    # Golden-suite fixtures (tests\<tool>\...) are deliberately valid/invalid code by design - a
    # fail_*.py fixture is SUPPOSED to trip a finding so check_tower_crane.py's golden suite can
    # assert the checker still catches it. Checking one live via the automatic hook would hard-
    # block an editor for touching an intentionally-broken fixture, which is not a real defect.
    # Only skip in hook mode: an explicit direct-mode invocation (a human, or the golden suite
    # itself) is deliberately asking for a real result, FAIL included, and must still get one.
    if is_hook_mode and "tests" in Path(target).resolve().parts:
        print(f"[SKIP] consistency_check.py: {os.path.basename(target)} is under a tests\\ "
              "fixture directory - not checked live (golden-suite fixtures are deliberately "
              "valid/invalid by design; the golden suite exercises them directly).")
        sys.exit(0)

    # Log folder: logs\YYYY-MM\
    now = datetime.now()
    log_root = os.path.join(project_root, "logs")
    month_dir = os.path.join(log_root, now.strftime("%Y-%m"))
    timestamp = now.strftime("%Y-%m-%d_%H-%M-%S")
    basename = os.path.basename(target)
    log_file = os.path.join(month_dir, f"{timestamp}_{basename}.log")
    latest = os.path.join(log_root, "latest_check.txt")
    os.makedirs(month_dir, exist_ok=True)

    # Header to terminal
    print("")
    print("================================================================")
    print("CONSISTENCY CHECK")
    print(f"File   : {basename}")
    print(f"Run at : {now.strftime('%Y-%m-%d %H:%M:%S')}")
    print("================================================================")

    findings = check_file(target)

    os.makedirs(os.path.dirname(log_file), exist_ok=True)
    os.makedirs(os.path.dirname(latest), exist_ok=True)

    with open(log_file, "w", encoding="utf-8") as lf, \
         open(latest, "w", encoding="utf-8") as ltf:

        notes = not_checked_notes()
        if not findings:
            emit(f"[PASS]  No certain failures found in {basename}", lf, ltf)
            for note in notes:
                emit(f"[NOTE]  {note}", lf, ltf)
        else:
            # also_stderr=True on every line: exit code 2 below only gets auto-fed back to
            # Claude Code if the report is actually ON stderr, not just stdout/log files.
            emit("", lf, ltf, also_stderr=True)
            emit("=" * 60, lf, ltf, also_stderr=True)
            emit(f"[FAIL]  CONSISTENCY CHECK -- {basename}", lf, ltf, also_stderr=True)
            emit("=" * 60, lf, ltf, also_stderr=True)
            for i, f in enumerate(findings, 1):
                emit("", lf, ltf, also_stderr=True)
                emit(f"[{i}] {f['severity']}", lf, ltf, also_stderr=True)
                emit(f"    Line(s): {f['lines']}", lf, ltf, also_stderr=True)
                emit(f"    Issue:   {f['issue']}", lf, ltf, also_stderr=True)
                emit(f"    Detail:  {f['example']}", lf, ltf, also_stderr=True)
            emit("", lf, ltf, also_stderr=True)
            emit("=" * 60, lf, ltf, also_stderr=True)
            n_warn = sum(1 for f in findings if f["severity"] == "WARNING")
            tail = f" and {n_warn} warning(s)" if n_warn else ""
            emit(f"  {len(findings) - n_warn} certain failure(s){tail} found. Claude must resolve before continuing.", lf, ltf, also_stderr=True)
            for note in notes:
                emit(f"  [NOTE] {note}", lf, ltf, also_stderr=True)
            emit("=" * 60, lf, ltf, also_stderr=True)
            emit("", lf, ltf, also_stderr=True)

    print("")
    if findings:
        sys.exit(2)
    sys.exit(0)


if __name__ == "__main__":
    main()
