#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""check_mechanics - flags shell commands whose own result may be unreliable.

An agent (or a person) checks its work with a command, and the command itself can lie by its
mechanics: the exit code of `grep ... | head` belongs to `head`, a non-ASCII grep pattern silently
fails to match, a 2xx answer to an HTTP write does not mean the value was applied. This module
finds such forms in the TEXT of a command (and, for one rule, in its output) and explains them.

One core and two entry points:

  analyze(command, output=None)   -> list of (rule name, warning text) pairs
  python check_mechanics.py --cmd "<command>" [--stdout FILE] [--stderr FILE]
                                  prints the warnings; code 0 - none, 1 - some, 2 - bad call
  python check_mechanics.py --hook
                                  a Claude Code PostToolUse hook: reads the event from stdin,
                                  answers with hookSpecificOutput.additionalContext, never blocks,
                                  any failure -> silent exit 0 (fail-open)

Rules of the core (names, not numbers):
  pipe-exit-code             grep | head/tail inside an && / || chain - the code is head's
  non-ascii-grep             non-ASCII text in a grep segment - the pattern may not match
  unmeasured-fallback        `|| echo "<claim>"` - the fallback prints an outcome nobody measured
  msys-path-python-c         MSYS path /c/... inside `python -c` - native python cannot open it
  http-write-status          an HTTP write - the response code does not prove the value applied
  fixed-string-case          grep/rg -F without -i - the fixed string is case-sensitive
  find-msys-to-python        paths printed by find reach native python through a pipe or a file
  encoding-crash-output      the OUTPUT starts a line with UnicodeEncodeError/UnicodeDecodeError
  status-after-pipe          `$?` read after `| tail`/`| head` - it is the code of tail/head
  status-after-substitution  `$?` after `$(...)` in the same echo - it is the substitution's code
  empty-diff-side            non-ASCII `cut -d` delimiter, or `diff <(...)` without line counts
  grep-o-backtracking        `grep -o` with a bounded repeat {m,N}, N >= 30 - hangs on long lines
Hook only:
  grep-tool-gitignore        the Grep tool searched a directory that holds gitignored files

Limits (what the rules do NOT catch, and accepted false positives):
  - http-write-status sees only the inline command: a write hidden in a script file is not seen;
    it also fires on prose that holds a write verb and a client name (a commit message, an echo,
    a verb coming from a grep pattern) - accepted: a missed write costs more than a false alarm.
  - fixed-string-case splits on spaces and does not understand quotes: `-F` inside a quoted
    pattern reads as a flag (false positive).
  - find-msys-to-python needs a pipe or a redirect: `find ... -exec python {} ;` is not caught.
  - empty-diff-side does not catch `cut -c` over multibyte text, `awk -F'[x]'` in the C locale,
    or diff over ready files (no `<(`).
  - grep-o-backtracking: accepted false positives - a repeat after an anchor with a small N,
    a heredoc body, BRE without quotes; not caught - rg, a pattern from -f or a variable,
    `{N}` without a comma, `$'...'`, a grep after an unpaired quote or a backquote substitution.
  - encoding-crash-output: an error printed not at the start of a line (a logger prefix) is missed.
  - unmeasured-fallback: the fallback canon is English only (`fail`, `miss`); a fallback in
    another language that says "check failed" still fires.
  - grep-tool-gitignore fires on an ignored directory passed explicitly (its files are visible)
    and on build artefacts as the only ignored content.
  - Budget files of the hook live in the OS temp folder (tempfile.gettempdir()) under the prefix
    `check-mechanics-budget-` and are never deleted by the hook.
"""
import argparse
import json
import os
import re
import subprocess
import sys
import tempfile

# --- rule names --------------------------------------------------------------------------------
PIPE_EXIT_CODE = "pipe-exit-code"
NON_ASCII_GREP = "non-ascii-grep"
UNMEASURED_FALLBACK = "unmeasured-fallback"
MSYS_PATH_PYTHON_C = "msys-path-python-c"
HTTP_WRITE_STATUS = "http-write-status"
FIXED_STRING_CASE = "fixed-string-case"
FIND_MSYS_TO_PYTHON = "find-msys-to-python"
ENCODING_CRASH_OUTPUT = "encoding-crash-output"
STATUS_AFTER_PIPE = "status-after-pipe"
STATUS_AFTER_SUBSTITUTION = "status-after-substitution"
EMPTY_DIFF_SIDE = "empty-diff-side"
GREP_O_BACKTRACKING = "grep-o-backtracking"
GREP_TOOL_GITIGNORE = "grep-tool-gitignore"

CORE_RULES = (PIPE_EXIT_CODE, NON_ASCII_GREP, UNMEASURED_FALLBACK, MSYS_PATH_PYTHON_C,
              HTTP_WRITE_STATUS, FIXED_STRING_CASE, FIND_MSYS_TO_PYTHON, ENCODING_CRASH_OUTPUT,
              STATUS_AFTER_PIPE, STATUS_AFTER_SUBSTITUTION, EMPTY_DIFF_SIDE, GREP_O_BACKTRACKING)
ALL_RULES = CORE_RULES + (GREP_TOOL_GITIGNORE,)

# --- hook budgets per session (a noisy rule must not silence the others) -----------------------
SHARED = "shared"            # one budget for the four rules below, spent once per call
SHARED_RULES = (PIPE_EXIT_CODE, NON_ASCII_GREP, UNMEASURED_FALLBACK, MSYS_PATH_PYTHON_C)
MAX_SHARED = 8
BUDGETS = {
    HTTP_WRITE_STATUS: 5,
    GREP_TOOL_GITIGNORE: 5,
    FIXED_STRING_CASE: 5,
    FIND_MSYS_TO_PYTHON: 5,
    STATUS_AFTER_PIPE: 5,
    ENCODING_CRASH_OUTPUT: 3,
    STATUS_AFTER_SUBSTITUTION: 3,
    EMPTY_DIFF_SIDE: 3,
    GREP_O_BACKTRACKING: 3,
}
# order in which the hook spends its own budgets (the shared budget goes first)
OWN_BUDGET_ORDER = (HTTP_WRITE_STATUS, FIXED_STRING_CASE, FIND_MSYS_TO_PYTHON, STATUS_AFTER_PIPE,
                    STATUS_AFTER_SUBSTITUTION, EMPTY_DIFF_SIDE, GREP_O_BACKTRACKING,
                    ENCODING_CRASH_OUTPUT)
BUDGET_PREFIX = "check-mechanics-budget-"

# --- pipe-exit-code: grep|rg ... | head/tail inside a chain (&& / ||) ----------------------------
_CHAIN_GREP = re.compile(r'(?:^|[\s;|&(])(?:grep|egrep|fgrep|rg)\b')
_CHAIN_PIPE_HEAD = re.compile(r'\|\s*(?:head|tail)\b')

# --- non-ascii-grep: non-ASCII in a segment that holds grep/rg (split on | ; && ||) -------------
_SEG_SPLIT = re.compile(r'\|\||&&|[|;]')
_GREP_SEG = re.compile(r'(?:^|\s)(?:grep|egrep|fgrep|rg)\b')

# --- unmeasured-fallback: || echo/printf with a literal claim (no canon words) ------------------
_FALLBACK = re.compile(r'\|\|\s*(?:echo|printf)\b([^|;&]*)')
_FALLBACK_CANON = ("fail", "miss")

# --- msys-path-python-c: /c/... path given to native python -c ----------------------------------
# anchored on the COMMAND position of the segment: `\bpy\b` would match the extension of *.py
_PY_SEG = re.compile(r'^(?:python3?|py)\b')
_DASH_C = re.compile(r'\s-c\b')
_MSYS = re.compile(r'["\'\s]/[a-z]/')

# --- http-write-status: a write verb AND a client that really sends the request -----------------
# Both conditions are checked over the WHOLE command, not per segment: narrowing to one segment
# would miss `cd X; curl -X POST ...`, a client on a new line, `VAR=... curl`, `for ... do curl`,
# `(curl ...)`, `time curl`, `export A=1; curl ...` - all of them are real writes.
_HTTP_WRITE = re.compile(
    r'(?:(?:^|[\s"\'=(-])(?:POST|PUT|PATCH|DELETE)\b'
    r'|requests\.(?:post|put|patch|delete)\b'
    r'|\.(?:post|put|patch|delete)\s*\('       # client.post(...) / session.patch(...)
    r'|method\s*=\s*["\']?(?:POST|PUT|PATCH|DELETE))', re.IGNORECASE)
_HTTP_EXEC = re.compile(r'(?:^|[\s;|&(])(?:curl|wget|http|httpie)\b'
                        r'|requests\.|urllib\b|httpx\b|http\.client\b'
                        r'|\.(?:post|put|patch|delete)\s*\(')

# --- fixed-string-case: grep/rg with -F and without -i ------------------------------------------
_FIXED_TOOL = re.compile(r'^(grep|egrep|fgrep|rg)\b')
_SHORT_FLAGS = re.compile(r'^-[A-Za-z]+$')   # a short flag cluster: -F, -cF, -rnF, -iF

# --- find-msys-to-python: paths from find reach native python ----------------------------------
_PY_CMD = re.compile(r'^(?:python3?|py)\b')
_XARGS = re.compile(r'^xargs\b(.*)$')
_PY_IN_XARGS = re.compile(r'(?:^|\s)(?:python3?|py)\b')
_FIND_CMD = re.compile(r'(?:^|[\s&(])find\b')
# find ... > file: one statement only (no ; and |), otherwise the redirect would reach across
# a pipeline and catch `find | sort > out.py`
_FIND_REDIR = re.compile(r'(?:^|[\s;&(])find\b[^;|]*?>{1,2}\s*[^\s;|&]+')

# --- status-after-pipe: $? read after a `| tail`/`| head` stage --------------------------------
# bounded quantifiers: with `*` a line of `x | tail -1 && ` x 20 000 takes seconds
_PIPE_STATUS = re.compile(
    r'\|\s*(?:tail|head)\b[^;&|\n]{0,400}(?:;|\n|&&|\|\|)\s{0,400}[^;\n]{0,400}\$\?')

# --- status-after-substitution: $? after $(...) in one echo/printf -----------------------------
_SUBST_SPLIT = re.compile(r'\|\||&&|[|;\n]')
_ECHO = re.compile(r'^(?:echo|printf)\b')

# --- empty-diff-side: non-ASCII cut delimiter; diff <(...) without line counts ------------------
_DIFF_SPLIT = re.compile(r'\|\||&&|[|;\n]')
_CUT_TOOL = re.compile(r'(?:^|[\s(])cut\b')
_CUT_DELIM = re.compile(r'\s(?:-d|--delimiter=?)\s*(\'[^\']*\'|"[^"]*"|\S+)')
_DIFF_SUBST = re.compile(r'(?:^|[\s;&|(])diff\b[^;&|\n]{0,400}<\(')
_LINE_COUNT = re.compile(r'\bwc\s+-l\b|\bgrep\s+(?:-[A-Za-z]*\s+)*-[A-Za-z]*c[A-Za-z]*\b|--count\b')

# --- grep-o-backtracking: grep -o with a bounded repeat {m,N} over any atom --------------------
GREP_O_MIN_N = 30
_REPEAT_ERE = re.compile(r'(?<!\\)\{(\d{0,6}),(\d{1,6})\}')
_REPEAT_BRE = re.compile(r'\\\{(\d{0,6}),(\d{1,6})\\\}')
_GREP_TOKEN = re.compile(r'^(?:[A-Za-z_][A-Za-z0-9_]*=)?(?:\$\(|<\(|\()*e?grep$')
_SHORT_TOKEN = re.compile(r'^-[A-Za-z]+$')

# --- encoding-crash-output: an output line STARTING with the name of an encoding error ----------
_ENCODING_ERROR_LINE = re.compile(r'^(?:UnicodeEncodeError|UnicodeDecodeError)\b', re.M)

# --- warning texts (ASCII only: they are printed to any console) -------------------------------
W_PIPE_EXIT_CODE = (
    "the exit code of the chain comes from head/tail (always 0) - a failed grep is swallowed; "
    "run grep as a separate command or print `echo exit=$?` on its own line")
W_NON_ASCII_GREP = (
    "non-ASCII text in a grep segment (emoji, accented or non-Latin letters) - the pattern may "
    "silently fail to match (UTF-8 vs the console code page); anchor on an ASCII part "
    "(an ID, a path, an English term) or use a search tool that reads UTF-8")
W_UNMEASURED_FALLBACK = (
    "the || branch prints a claim about the outcome that nobody measured - a fallback should "
    "only say that the check itself did not pass: \"CHECK FAILED\"")
W_MSYS_PATH_PYTHON_C = (
    "native python.exe does not understand the MSYS path /c/... - FileNotFoundError will read "
    "as \"the file is missing\"; use C:\\... or a path relative to the current folder")
W_HTTP_WRITE_STATUS = (
    "an HTTP write - the response code does NOT prove that the value was applied (an API may "
    "answer 2xx and silently ignore read-only fields). Confirm with a follow-up GET of the field "
    "itself, not of the status; if the field does not take after 2-3 different values, it is "
    "read-only for the API - look for another way instead of trying more formats")
W_GREP_TOOL_GITIGNORE = (
    "Grep over a directory - the search scope was silently narrowed: there are gitignored files "
    "under the path, and ripgrep skips them WITHOUT a warning - both \"0 matches\" and a "
    "non-empty list may be incomplete. Reliable check: git check-ignore -v <path>, "
    "rg --no-ignore, plain grep, or reading the file by its direct path")
W_FIXED_STRING_CASE = (
    "`-F`/`--fixed-strings` is CASE-sensitive - \"0 matches\" may only mean a different case in "
    "the file, not missing text (a false NEGATIVE that reads as \"the edit is not there\"). "
    "Re-check with `-iF`")
W_FIND_MSYS_TO_PYTHON = (
    "`find` prints MSYS paths /c/... - native python.exe cannot open them, and \"N of N "
    "unreadable\" will read as corrupt data. Convert to C:\\... or work with paths relative to "
    "the current folder")
W_ENCODING_CRASH_OUTPUT = (
    "the output shows python crashing on an encoding error: the script failed while the call "
    "succeeded (the code belongs to the last pipeline stage). The result was NOT obtained; "
    "rerun with `PYTHONUTF8=1` and look at the script's own exit code")
W_STATUS_AFTER_PIPE = (
    "`$?` after `... | tail`/`head` is the code of tail/head (always 0), not of the check: the "
    "failure is hidden. Print `${PIPESTATUS[0]}` or run the check as a separate command")
W_STATUS_AFTER_SUBSTITUTION = (
    "`$?` after `$(...)` in the same echo is the code of the substitution, not of the previous "
    "command. Save the code right away: `cmd; rc=$?; echo \"...$rc\"`")
W_CUT_DELIMITER = (
    "non-ASCII delimiter in `cut -d` (a middle dot, an arrow, accented or non-Latin letters) - "
    "cut needs ONE byte and fails: the output is empty, and comparing two such sides gives "
    "\"identical\". Use an ASCII delimiter (`|`, `\\t`) or split with python")
W_DIFF_SIDES = (
    "`diff <(...) <(...)` without counting the lines of each side - a failed substitution gives "
    "an EMPTY side, and empty against empty = \"identical\". Print `wc -l` of each side next to "
    "diff")
W_GREP_O_BACKTRACKING = (
    "`grep -o` with a bounded repeat `{...,N}` (N >= 30) on a long line (a reference file, a "
    "log, *.jsonl) tries every length and can take minutes. Get the context around a match with "
    "python `str.find` and a slice; without `-o` the search is fast, but `grep -n`/`sed -n` "
    "print the long line in full")

PREFIX = ("check-mechanics: the result of this command may be unreliable because of the "
          "mechanics of the check itself:")


# ================================ rules over the command text ================================

def rule_pipe_exit_code(command):
    """grep/rg piped into head/tail while the chain reads the exit code (&& or ||)."""
    if (_CHAIN_GREP.search(command) and _CHAIN_PIPE_HEAD.search(command)
            and ("&&" in command or "||" in command)):
        return [W_PIPE_EXIT_CODE]
    return []


def rule_non_ascii_grep(command):
    """Non-ASCII only in the segment that holds grep/rg: a neighbouring `git commit -m` is fine."""
    for seg in _SEG_SPLIT.split(command):
        if _GREP_SEG.search(seg.strip()) and any(ord(ch) > 127 for ch in seg):
            return [W_NON_ASCII_GREP]
    return []


def rule_unmeasured_fallback(command):
    """`|| echo <literal claim>`; a tail with `$` (a variable, `exit=$?`) is not a literal."""
    for m in _FALLBACK.finditer(command):
        tail = m.group(1).strip().strip('"\'')
        if not tail or "$" in tail:
            continue
        low = tail.casefold()
        if not any(c in low for c in _FALLBACK_CANON):
            return [W_UNMEASURED_FALLBACK]
    return []


def rule_msys_path_python_c(command):
    """All three conditions in ONE segment, python in the command position."""
    for seg in _SEG_SPLIT.split(command):
        s = seg.strip()
        if _PY_SEG.match(s) and _DASH_C.search(s) and _MSYS.search(s):
            return [W_MSYS_PATH_PYTHON_C]
    return []


def rule_http_write_status(command):
    """A write verb and a real request client anywhere in the command (see the comment above)."""
    if _HTTP_WRITE.search(command) and _HTTP_EXEC.search(command):
        return [W_HTTP_WRITE_STATUS]
    return []


def rule_fixed_string_case(command):
    """Split by segments, tool in the COMMAND position: the word grep in prose does not count.
    `fgrep` is fixed by definition."""
    for seg in _SEG_SPLIT.split(command):
        s = seg.strip()
        m = _FIXED_TOOL.match(s)
        if not m:
            continue
        fixed = (m.group(1) == "fgrep")
        icase = False
        for tok in s.split()[1:]:
            if tok == "--fixed-strings":
                fixed = True
            elif tok == "--ignore-case":
                icase = True
            elif _SHORT_FLAGS.match(tok):
                if "F" in tok:
                    fixed = True
                if "i" in tok:
                    icase = True
        if fixed and not icase:
            return [W_FIXED_STRING_CASE]
    return []


def _is_python_stage(stage):
    """Python in the command position of a stage - directly or through xargs."""
    s = stage.strip()
    if _PY_CMD.match(s):
        return True
    m = _XARGS.match(s)
    return bool(m and _PY_IN_XARGS.search(m.group(1)))


def rule_find_msys_to_python(command):
    """A real hand-over is required: `find ...; python ...` are two separate actions."""
    for stmt in command.split(";"):
        find_seen = False
        for stage in stmt.split("|"):
            if find_seen and _is_python_stage(stage):
                return [W_FIND_MSYS_TO_PYTHON]
            if _FIND_CMD.search(stage):
                find_seen = True
    m = _FIND_REDIR.search(command)
    if m:
        for stage in re.split(r'[;|]|&&', command[m.end():]):
            if _is_python_stage(stage):
                return [W_FIND_MSYS_TO_PYTHON]
    return []


def rule_status_after_pipe(command):
    """A pipe into head/tail, then (after ;, &&, || or a newline) a segment that reads `$?`.
    Silent when the command mentions PIPESTATUS or pipefail."""
    if "PIPESTATUS" in command or "pipefail" in command:
        return []
    if _PIPE_STATUS.search(command):
        return [W_STATUS_AFTER_PIPE]
    return []


def rule_status_after_substitution(command):
    """A segment starting with echo/printf where `$(` comes before `$?`."""
    for seg in _SUBST_SPLIT.split(command):
        s = seg.strip()
        if not _ECHO.match(s):
            continue
        i_sub = s.find("$(")
        i_rc = s.find("$?")
        if i_sub != -1 and i_rc != -1 and i_sub < i_rc:
            return [W_STATUS_AFTER_SUBSTITUTION]
    return []


def rule_empty_diff_side(command):
    """Two forms, each with its own text: a non-ASCII `cut -d` delimiter (awk is NOT included:
    it splits on a non-ASCII literal correctly) and `diff` with `<(` and no line count anywhere."""
    out = []
    for seg in _DIFF_SPLIT.split(command):
        m = _CUT_TOOL.search(seg)
        if not m:
            continue
        if any(any(ord(c) > 127 for c in v) for v in _CUT_DELIM.findall(seg[m.end():])):
            out.append(W_CUT_DELIMITER)
            break
    if _DIFF_SUBST.search(command) and not _LINE_COUNT.search(command):
        out.append(W_DIFF_SIDES)
    return out


def _quoted_segments(command):
    """Split a command into segments of tokens, respecting quotes.

    Segment border: `|`, `;`, `&`, newline OUTSIDE quotes; token border: also space and tab.
    Tokens stay raw (quotes and backslashes kept), so the word grep inside quoted prose is a part
    of a bigger token, not a command. A backslash outside single quotes escapes the next char.
    An unclosed quote turns the rest of the command into one token.
    """
    segs, toks, cur = [], [], []
    quote = None
    i, n = 0, len(command)
    while i < n:
        c = command[i]
        if quote:
            cur.append(c)
            if c == "\\" and quote == '"' and i + 1 < n:
                cur.append(command[i + 1])
                i += 1
            elif c == quote:
                quote = None
        elif c in "'\"":
            quote = c
            cur.append(c)
        elif c == "\\" and i + 1 < n:
            cur.append(c)
            cur.append(command[i + 1])
            i += 1
        elif c in " \t":
            if cur:
                toks.append("".join(cur))
                cur = []
        elif c in "|;&\n":
            if cur:
                toks.append("".join(cur))
                cur = []
            if toks:
                segs.append(toks)
                toks = []
        else:
            cur.append(c)
        i += 1
    if cur:
        toks.append("".join(cur))
    if toks:
        segs.append(toks)
    return segs


def rule_grep_o_backtracking(command):
    """grep -o (no -P) with a repeat whose upper bound N >= GREP_O_MIN_N: ERE `{m,N}` with
    -E/egrep, otherwise BRE `\\{m,N\\}`. Neither the atom nor the position is analysed."""
    for toks in _quoted_segments(command):
        for k, t in enumerate(toks):
            if not _GREP_TOKEN.match(t):
                continue
            rest = toks[k + 1:]
            only = perl = False
            ext = t.endswith("egrep")
            for a in rest:
                if a == "--only-matching":
                    only = True
                elif a == "--perl-regexp":
                    perl = ext = True       # PCRE repeats look like ERE ones
                elif a == "--extended-regexp":
                    ext = True
                elif _SHORT_TOKEN.match(a):
                    only = only or "o" in a
                    perl = perl or "P" in a
                    ext = ext or "E" in a or "P" in a
            if not only or perl:
                break
            for m in (_REPEAT_ERE if ext else _REPEAT_BRE).finditer(" ".join(rest)):
                if int(m.group(2)) >= GREP_O_MIN_N:
                    return [W_GREP_O_BACKTRACKING]
            # only the FIRST grep token of a segment: checking each one is quadratic
            break
    return []


# ================================ rule over the output =======================================

def rule_encoding_crash_output(output):
    """output is a dict; its `stdout`/`stderr` fields are read when they are strings
    (anything else - silence, no exception)."""
    if not isinstance(output, dict):
        return []
    parts = [v for v in (output.get("stdout"), output.get("stderr")) if isinstance(v, str)]
    if not parts:
        return []
    if _ENCODING_ERROR_LINE.search("\n".join(parts)):
        return [W_ENCODING_CRASH_OUTPUT]
    return []


# ================================ rule over the Grep tool (hook only) ========================

def rule_grep_tool_gitignore(tool_input, cwd):
    """The Grep tool searched a directory under which git ignores files.

    Path - `tool_input.path`, otherwise `cwd`; a relative path is taken from `cwd`. A file named
    explicitly and a path that is not a directory - silence. For a directory -
    `git ls-files -oi --exclude-standard --directory` in it with a 2 s timeout: non-empty output
    gives the hint; git missing, not a repository or a timeout - silence.
    """
    try:
        path = (tool_input or {}).get("path") or cwd
        if not path:
            return []
        if not os.path.isabs(path) and cwd:
            path = os.path.join(cwd, path)
        if os.path.isfile(path):
            return []
        if not os.path.isdir(path):
            return []
        out = subprocess.run(
            ["git", "ls-files", "-oi", "--exclude-standard", "--directory"],
            cwd=path, capture_output=True, timeout=2)
        if out.returncode == 0 and out.stdout.strip():
            return [W_GREP_TOOL_GITIGNORE]
    except Exception:
        pass
    return []


# ================================ core ======================================================

def _findings(command, output=None):
    """Every rule of the core, without the link between pipe-exit-code and status-after-pipe."""
    if not isinstance(command, str):
        command = ""
    found = []
    found += [(PIPE_EXIT_CODE, w) for w in rule_pipe_exit_code(command)]
    found += [(NON_ASCII_GREP, w) for w in rule_non_ascii_grep(command)]
    found += [(UNMEASURED_FALLBACK, w) for w in rule_unmeasured_fallback(command)]
    found += [(MSYS_PATH_PYTHON_C, w) for w in rule_msys_path_python_c(command)]
    found += [(HTTP_WRITE_STATUS, w) for w in rule_http_write_status(command)]
    found += [(FIXED_STRING_CASE, w) for w in rule_fixed_string_case(command)]
    found += [(FIND_MSYS_TO_PYTHON, w) for w in rule_find_msys_to_python(command)]
    found += [(STATUS_AFTER_PIPE, w) for w in rule_status_after_pipe(command)]
    found += [(STATUS_AFTER_SUBSTITUTION, w) for w in rule_status_after_substitution(command)]
    found += [(EMPTY_DIFF_SIDE, w) for w in rule_empty_diff_side(command)]
    # its own try: a failure of this rule must not drop what the other rules already found
    try:
        grep_o = rule_grep_o_backtracking(command)
    except Exception:
        grep_o = []
    found += [(GREP_O_BACKTRACKING, w) for w in grep_o]
    found += [(ENCODING_CRASH_OUTPUT, w) for w in rule_encoding_crash_output(output)]
    return found


def analyze(command, output=None):
    """Return a list of (rule name, warning text) pairs for a command and, optionally, its output.

    `output` - a dict with string fields `stdout`/`stderr` (read by encoding-crash-output).
    status-after-pipe is dropped when pipe-exit-code fired on the same command: it is the same
    defect told twice. (The hook brings it back when the budget of pipe-exit-code is spent.)
    """
    found = _findings(command, output)
    if any(name == PIPE_EXIT_CODE for name, _ in found):
        found = [(n, t) for n, t in found if n != STATUS_AFTER_PIPE]
    return found


# ================================ entry point: hook =========================================

def budget_path(session_id, suffix):
    safe = "".join(c for c in session_id if c.isalnum() or c in "-_")[:64] or "nosession"
    return os.path.join(tempfile.gettempdir(), "%s%s.%s" % (BUDGET_PREFIX, safe, suffix))


def _take_budget(path, cap):
    """Take one unit of a budget. True - the warning may be given."""
    count = 0
    try:
        with open(path, "r") as f:
            count = int(f.read().strip() or 0)
    except Exception:
        count = 0
    if count >= cap:
        return False
    try:
        with open(path, "w") as f:
            f.write(str(count + 1))
    except Exception:
        pass  # the state was not written - the warning is still given once
    return True


def hook_main(raw=None):
    """PostToolUse hook. Writes hookSpecificOutput JSON to stdout or nothing; always returns 0."""
    try:
        if raw is None:
            raw = sys.stdin.buffer.read()
        data = json.loads(raw.decode("utf-8", "replace"))
        tool = data.get("tool_name")
        session = str(data.get("session_id") or "")
        warns = []
        if tool == "Grep":
            hint = rule_grep_tool_gitignore(data.get("tool_input") or {}, str(data.get("cwd") or ""))
            if hint and _take_budget(budget_path(session, GREP_TOOL_GITIGNORE),
                                     BUDGETS[GREP_TOOL_GITIGNORE]):
                warns += [(GREP_TOOL_GITIGNORE, w) for w in hint]
        elif tool == "Bash":
            command = ((data.get("tool_input") or {}).get("command") or "")
            if not command:
                return 0
            found = _findings(command, data.get("tool_response"))
            shared = [(n, t) for n, t in found if n in SHARED_RULES]
            if shared and _take_budget(budget_path(session, SHARED), MAX_SHARED):
                warns += shared
            for name in OWN_BUDGET_ORDER:
                items = [(n, t) for n, t in found if n == name]
                if not items:
                    continue
                # given only when pipe-exit-code was NOT given in this call (spent budget)
                if name == STATUS_AFTER_PIPE and any(n == PIPE_EXIT_CODE for n, _ in warns):
                    continue
                if _take_budget(budget_path(session, name), BUDGETS[name]):
                    warns += items
        if not warns:
            return 0
        text = PREFIX + "\n" + "\n".join("- %s: %s" % (n, t) for n, t in warns)
        sys.stdout.write(json.dumps({
            "hookSpecificOutput": {
                "hookEventName": "PostToolUse",
                "additionalContext": text,
            }
        }, ensure_ascii=True))
    except Exception:
        pass  # fail-open: the hook never gets in the way of the tool
    return 0


# ================================ entry point: command line =================================

def _read_output(stdout_file, stderr_file):
    """None when no file is given; otherwise a dict for analyze(). OSError goes to the caller."""
    if not stdout_file and not stderr_file:
        return None
    output = {}
    for key, path in (("stdout", stdout_file), ("stderr", stderr_file)):
        if path:
            with open(path, encoding="utf-8", errors="replace") as fh:
                output[key] = fh.read()
    return output


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="check_mechanics.py",
        description="Flag shell commands whose own result may be unreliable.")
    entry = parser.add_mutually_exclusive_group(required=True)
    entry.add_argument("--cmd", metavar="COMMAND", help="the command text to analyze")
    entry.add_argument("--hook", action="store_true",
                       help="run as a Claude Code PostToolUse hook (event JSON on stdin)")
    parser.add_argument("--stdout", metavar="FILE", help="a file with the command's stdout")
    parser.add_argument("--stderr", metavar="FILE", help="a file with the command's stderr")
    args = parser.parse_args(argv)          # a bad call exits with code 2
    if args.hook:
        if args.stdout or args.stderr:
            parser.error("--stdout/--stderr go with --cmd, not with --hook")
        return hook_main()
    try:
        output = _read_output(args.stdout, args.stderr)
    except OSError as exc:
        sys.stderr.write("cannot read the output file: %s\n" % exc)
        return 2
    found = analyze(args.cmd, output)
    for name, text in found:
        print("%s: %s" % (name, text))
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
