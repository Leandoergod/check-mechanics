# -*- coding: utf-8 -*-
"""Battery for check_mechanics.py.

Run:  python test_check_mechanics.py      (from this folder or any other)

Every check prints its name: `[OK]  name` or `[FAIL] name  <- detail`. The last line is
`TOTAL: passed/all · checks inspected N`; zero checks is code 2 "could not check", not "clean".

Sections (headers are printed):
  1 shared-budget rules (pipe-exit-code, non-ascii-grep, unmeasured-fallback,
    msys-path-python-c) and the hook entry
  2 status-after-pipe, status-after-substitution, encoding-crash-output
  3 empty-diff-side (two forms, each with a must-hit and a must-miss example)
  4 grep-o-backtracking (corpus of real hangs, borders, look-alikes, speed of parsing)
  5 http-write-status (writes that must be caught, reads that must not, accepted false positives)
  6 grep-tool-gitignore (temporary git repository as a fixture)
  7 fixed-string-case, find-msys-to-python
  8 entry points, rule names, examples, hooks.example.json
Negative checks use a CORRECT instance of the subject (a grep is there, a repeat is there - but
not the form), so that silence is not just the absence of the subject.
Hook runs use a fresh session id each; budget files of the battery are removed at the end.
"""
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import uuid

sys.stdout.reconfigure(encoding="utf-8")
sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import check_mechanics as cm  # noqa: E402

MODULE = os.path.join(HERE, "check_mechanics.py")
EXAMPLES = os.path.join(HERE, "examples")

PASS, FAIL = [], []
SESSIONS = []


def check(name, cond, detail=""):
    (PASS if cond else FAIL).append(name)
    print("%s %s%s" % ("[OK]  " if cond else "[FAIL]", name, "" if cond else "  <- " + str(detail)))


def section(title):
    print("== " + title)


def names(command, output=None):
    return [n for n, _ in cm.analyze(command, output)]


def shared4(command):
    """The four rules of the shared budget only (other rules may also fire on a command)."""
    return {n for n in names(command) if n in cm.SHARED_RULES}


def new_sid(tag):
    sid = "cm-%s-%s" % (tag, uuid.uuid4().hex[:8])
    SESSIONS.append(sid)
    return sid


def run_hook_raw(raw):
    p = subprocess.run([sys.executable, "-B", MODULE, "--hook"], input=raw, capture_output=True, timeout=60)
    return p.returncode, p.stdout.decode("utf-8", "replace"), p.stderr.decode("utf-8", "replace"), p.stdout


def bash_event(command, sid, tool_response="__absent__", tool="Bash"):
    ev = {"tool_name": tool, "session_id": sid, "tool_input": {"command": command}}
    if tool_response != "__absent__":
        ev["tool_response"] = tool_response
    return json.dumps(ev, ensure_ascii=False).encode("utf-8")


def run_hook(command, sid, tool_response="__absent__"):
    rc, out, err, _ = run_hook_raw(bash_event(command, sid, tool_response))
    return rc, out, err


def run_cli(*args):
    p = subprocess.run([sys.executable, "-B", MODULE] + list(args), capture_output=True, timeout=60)
    return p.returncode, p.stdout.decode("utf-8", "replace"), p.stderr.decode("utf-8", "replace")


def tag(rule):
    """How a rule shows up in the hook output."""
    return "- %s:" % rule


def main():
    # ============================== 1 ==============================
    section("1 shared-budget rules and the hook entry")
    E = "\U0001F3AC"  # an emoji
    check("pipe-exit-code: grep | head inside an && chain",
          shared4('grep -c foo f.md | head -3 && echo done') == {cm.PIPE_EXIT_CODE})
    check("pipe-exit-code: grep | head inside an || chain",
          shared4('grep -c foo f.md | head -3 || exit 1') == {cm.PIPE_EXIT_CODE})
    check("non-ascii-grep: emoji in the grep pattern", shared4('grep -c "%s klip" file.md' % E) == {cm.NON_ASCII_GREP})
    check("non-ascii-grep: accented letter in the grep segment", shared4('grep "café" f.md') == {cm.NON_ASCII_GREP})
    check("unmeasured-fallback: || echo prints an outcome claim",
          shared4('test -f x || echo "no such file"') == {cm.UNMEASURED_FALLBACK})
    check("msys-path-python-c: /c/ path inside python -c",
          shared4('python -c "print(open(\'/c/Users/x/f.md\').read())"') == {cm.MSYS_PATH_PYTHON_C})
    check("non-ascii-grep and unmeasured-fallback together",
          shared4('grep "%s" f || echo "no matches"' % E) == {cm.NON_ASCII_GREP, cm.UNMEASURED_FALLBACK})
    check("silent: standalone grep | head without a chain", shared4('grep foo f | head') == set())
    check("silent: ASCII grep", shared4('grep -n "TODO-17" file.md') == set())
    check("silent: non-ASCII outside grep", shared4('git commit -m "café menu"') == set())
    check("silent: non-ASCII in a neighbouring segment", shared4('rg TODO src && git commit -m "café"') == set())
    check("silent: fallback says FAIL", shared4('make build || echo FAIL') == set())
    check("silent: fallback says MISS", shared4('grep x f || echo MISS') == set())
    check("silent: fallback prints a variable", shared4('grep x f || echo exit=$?') == set())
    check("silent: native C:/ path in python -c", shared4('python -c "open(\'C:/data/x\')"') == set())
    check("silent: grep -c over a .py file with an MSYS path",
          shared4('grep -c "def test_" "/c/Users/x/test-check.py"') == set())
    check("silent: wc -c over a .py file with an MSYS path", shared4('wc -c "/c/Users/x/file.py"') == set())
    check("silent: python script with an MSYS path argument (not python -c)",
          shared4('python scan.py "/c/Users/x/f.md"') == set())
    check("msys-path-python-c: python -c in a later pipeline segment",
          shared4('cat x | python -c "open(\'/c/Users/x/f.md\')"') == {cm.MSYS_PATH_PYTHON_C})
    check("silent: ls -la", shared4('ls -la work/') == set())

    rc, out, err, raw = run_hook_raw(bash_event('grep "%s" f.md' % E, new_sid("e2e"), {"stdout": ""}))
    check("hook: Bash event exits 0", rc == 0, rc)
    try:
        hso = json.loads(out).get("hookSpecificOutput") or {} if out.strip() else {}
    except ValueError:
        hso = {}
    check("hook: hookEventName is PostToolUse", hso.get("hookEventName") == "PostToolUse", out[:200])
    check("hook: additionalContext carries the prefix", "check-mechanics" in (hso.get("additionalContext") or ""))
    check("hook: stdout is ASCII", all(b < 128 for b in raw))
    rc, out, err, _ = run_hook_raw(bash_event('grep "%s" f.md' % E, new_sid("read"), {"stdout": ""}, tool="Read"))
    check("hook: non-Bash event (Read) is silent", rc == 0 and out.strip() == "", (rc, out[:100]))
    rc, out, err, _ = run_hook_raw(b"{broken json")
    check("hook: broken JSON on stdin is silent", rc == 0 and out.strip() == "", (rc, out[:100]))
    rc, out, err = run_hook('ls -la', new_sid("clean"), {"stdout": ""})
    check("hook: clean command gives empty output and exit 0", rc == 0 and out.strip() == "", (rc, out[:100]))

    sid = new_sid("cap")
    outs = [run_hook('grep "%s" f.md' % E, sid, {"stdout": ""})[1].strip() for _ in range(cm.MAX_SHARED + 1)]
    check("hook: shared budget - first %d calls warn" % cm.MAX_SHARED, all(o != "" for o in outs[:cm.MAX_SHARED]))
    check("hook: shared budget - call %d is silent" % (cm.MAX_SHARED + 1), outs[cm.MAX_SHARED] == "")
    sid2 = new_sid("cleancnt")
    run_hook('ls -la', sid2, {"stdout": ""})
    check("hook: no budget file without a warning", not os.path.exists(cm.budget_path(sid2, cm.SHARED)))

    # ============================== 2 ==============================
    section("2 status-after-pipe, status-after-substitution, encoding-crash-output")

    def hit(fn, arg):
        try:
            r = fn(arg)
        except Exception:
            return False
        return isinstance(r, list) and len(r) == 1

    def miss(fn, arg):
        try:
            r = fn(arg)
        except Exception:
            return False
        return isinstance(r, list) and len(r) == 0

    pipe = cm.rule_status_after_pipe
    subst = cm.rule_status_after_substitution
    enc = cm.rule_encoding_crash_output
    check("rule function for encoding-crash-output exists", callable(getattr(cm, "rule_encoding_crash_output", None)))
    check("rule function for status-after-pipe exists", callable(getattr(cm, "rule_status_after_pipe", None)))
    check("rule function for status-after-substitution exists",
          callable(getattr(cm, "rule_status_after_substitution", None)))
    check("budget of encoding-crash-output is 3", cm.BUDGETS.get(cm.ENCODING_CRASH_OUTPUT) == 3)
    check("budget of status-after-pipe is 5", cm.BUDGETS.get(cm.STATUS_AFTER_PIPE) == 5)
    check("budget of status-after-substitution is 3", cm.BUDGETS.get(cm.STATUS_AFTER_SUBSTITUTION) == 3)

    check("status-after-pipe: | tail; echo $?", hit(pipe, 'python t.py | tail -1; echo "rc=$?"'))
    check("status-after-pipe: head branch", hit(pipe, 'python t.py | head -3; echo "rc=$?"'))
    check("status-after-pipe: && separator", hit(pipe, 'python t.py | tail -5 && echo "rc=$?"'))
    check("status-after-pipe: || separator", hit(pipe, 'python t.py | tail -5 || echo "rc=$?"'))
    check("status-after-pipe: newline separator", hit(pipe, 'python t.py | tail -5\necho "rc=$?"'))
    check("status-after-pipe: rc=$? without echo", hit(pipe, 'python t.py | tail -1; rc=$?'))
    check("silent status-after-pipe: PIPESTATUS in the same command",
          miss(pipe, 'python t.py | tail -1; echo "rc=${PIPESTATUS[0]} last=$?"'))
    check("silent status-after-pipe: set -o pipefail", miss(pipe, 'set -o pipefail; python t.py | tail -1; echo "rc=$?"'))
    check("silent status-after-pipe: no pipeline", miss(pipe, 'python t.py; echo "rc=$?"'))
    check("silent status-after-pipe: tail without $? after it", miss(pipe, 'ls | tail -1; echo done'))
    s = "x | tail -1 && " * 20000
    t0 = time.perf_counter()
    pipe(s)
    dt = time.perf_counter() - t0
    check("status-after-pipe: 300 000-char stress line under 1 s", dt < 1.0, "%.3f s" % dt)
    t0 = time.perf_counter()
    pipe(s + "echo $?")
    dt = time.perf_counter() - t0
    check("status-after-pipe: stress line with $? at the end under 1 s", dt < 1.0, "%.3f s" % dt)

    check("status-after-substitution: echo \"$(false) exit=$?\"", hit(subst, 'true; echo "$(false) exit=$?"'))
    check("status-after-substitution: printf",
          hit(subst, 'grep -q x f; printf "%s %s\\n" "$(basename /a/b)" "$?"'))
    check("silent status-after-substitution: $? before $(...)", miss(subst, 'false; echo "exit=$? $(true)"'))
    check("silent status-after-substitution: segment is not echo/printf", miss(subst, 'x=$(foo); y=$?'))
    check("silent status-after-substitution: echo without substitution", miss(subst, 'false; echo "exit=$?"'))

    TB = "Traceback (most recent call last):\n  File \"t.py\", line 1, in <module>\n"
    ENC = "UnicodeEncodeError: 'charmap' codec can't encode character '\\u2192' in position 0"
    DEC = "UnicodeDecodeError: 'utf-8' codec can't decode byte 0xd0 in position 3"
    check("encoding-crash-output: UnicodeEncodeError in stderr", hit(enc, {"stdout": "", "stderr": TB + ENC + "\n"}))
    check("encoding-crash-output: UnicodeDecodeError in stdout", hit(enc, {"stdout": TB + DEC + "\n", "stderr": ""}))
    check("encoding-crash-output: traceback cut by tail, last line only", hit(enc, {"stdout": ENC + "\n", "stderr": ""}))
    check("encoding-crash-output: CRLF output", hit(enc, {"stdout": "ok\r\n" + ENC + "\r\n", "stderr": ""}))
    check("silent encoding-crash-output: error name not at line start (except)",
          miss(enc, {"stdout": "    except (OSError, UnicodeDecodeError) as exc:\n", "stderr": ""}))
    check("silent encoding-crash-output: indented commit message in git show",
          miss(enc, {"stdout": "commit abc\nAuthor: x\n\n    UnicodeEncodeError: fixed printing\n", "stderr": ""}))
    check("silent encoding-crash-output: output given as a string", miss(enc, ENC + "\n"))
    check("silent encoding-crash-output: output is None", miss(enc, None))
    check("silent encoding-crash-output: fields are not strings", miss(enc, {"stdout": None, "stderr": 5}))
    check("silent encoding-crash-output: clean output", miss(enc, {"stdout": "rc=0\n", "stderr": ""}))

    GREP_TAIL = 'grep x f | tail -2 && echo $?'
    rc, o, e = run_hook(GREP_TAIL, new_sid("gt"))
    check("hook: grep | tail && echo $? gives pipe-exit-code", tag(cm.PIPE_EXIT_CODE) in o, o[:200])
    check("hook: same command - status-after-pipe suppressed by pipe-exit-code",
          tag(cm.PIPE_EXIT_CODE) in o and tag(cm.STATUS_AFTER_PIPE) not in o, o[:200])
    sid = new_sid("spent")
    with open(cm.budget_path(sid, cm.SHARED), "w") as f:
        f.write(str(cm.MAX_SHARED))
    rc, o, e = run_hook(GREP_TAIL, sid)
    check("hook: same command with the shared budget spent gives status-after-pipe",
          tag(cm.STATUS_AFTER_PIPE) in o and tag(cm.PIPE_EXIT_CODE) not in o, o[:200])
    sid = new_sid("p5x")
    hits = sum(tag(cm.STATUS_AFTER_PIPE) in run_hook('python t.py | tail -1; echo "rc=$?"', sid)[1] for _ in range(5))
    check("hook: status-after-pipe fires 5 times in a session", hits == 5, hits)
    rc, o, e = run_hook('python t.py | tail -1; echo "rc=$?"', sid)
    check("hook: sixth status-after-pipe is silent (budget 5)", tag(cm.STATUS_AFTER_PIPE) not in o and hits == 5)
    rc, o, e = run_hook(GREP_TAIL, sid)
    check("hook: 5 status-after-pipe warnings do not silence pipe-exit-code", tag(cm.PIPE_EXIT_CODE) in o, o[:200])
    rc, o, e = run_hook('true; echo "$(false) exit=$?"', new_sid("subst"))
    check("hook: gives status-after-substitution", tag(cm.STATUS_AFTER_SUBSTITUTION) in o, o[:200])
    rc, o, e = run_hook("python t.py | tail -3", new_sid("enc"),
                        {"stdout": TB + ENC + "\n", "stderr": "", "interrupted": False, "isImage": False})
    check("hook: gives encoding-crash-output from tool_response", tag(cm.ENCODING_CRASH_OUTPUT) in o, o[:200])
    check("hook: output is ASCII (encoding case)", bool(o) and all(ord(c) < 128 for c in o))
    rc, o, e = run_hook('echo hi', new_sid("notr"))
    check("hook: event without tool_response, no traceback", rc == 0 and "Traceback" not in e, e[-200:])
    rc, o, e = run_hook('echo hi', new_sid("strtr"), ENC)
    check("hook: tool_response as a string, no traceback and no encoding-crash-output",
          rc == 0 and "Traceback" not in e and tag(cm.ENCODING_CRASH_OUTPUT) not in o, (o[:100], e[-100:]))
    rc, o, e = run_hook('echo hi', new_sid("nonetr"), None)
    check("hook: tool_response None, no traceback", rc == 0 and "Traceback" not in e, e[-200:])

    # ============================== 3 ==============================
    section("3 empty-diff-side")
    eds = cm.rule_empty_diff_side

    def has(res, text):
        return isinstance(res, list) and text in res

    pos_a = [
        ("cut -d· attached", "cut -d· -f1 table.md"),
        ("cut -d '·' quoted after a space", "cut -d '·' -f2 table.md"),
        ('cut --delimiter="→"', 'cut --delimiter="→" -f1 a.txt'),
        ("cut inside <( )", "diff <(cut -d· -f1 a) b.txt; wc -l b.txt"),
        ("cut after cd ;", "cd /tmp; cut -d'—' -f3 f"),
        ("cut in a pipeline after grep", "grep x f | cut -d· -f1"),
    ]
    for nm, c in pos_a:
        check("empty-diff-side cut form fires: " + nm, has(eds(c), cm.W_CUT_DELIMITER))
    neg_a = [
        ("cut -d' ' ASCII", "cut -d' ' -f1 f"),
        ("cut -d, ASCII", "cut -d, -f2 f.csv"),
        ("cut -d$'\\t' ASCII", "cut -d$'\\t' -f1 f"),
        ("cut -c over accented text (not caught by design)", "cut -c1-40 café.md"),
        ("awk -F: ASCII, non-ASCII in the program", "awk -F: '{print \"café\", $1}' f"),
        ("non-ASCII in the grep argument, cut with ASCII", "grep 'café' f | cut -d'|' -f2"),
        ("echo with the word cut and non-ASCII", "echo 'cut -d→' > /dev/null"),
        ("awk -F'·' attached - correct split", "awk -F'·' '{print $1}' f"),
        ('awk -F "→" after a space - correct split', 'awk -F "→" \'{print $2}\' f'),
        ("gawk -F with an accented letter - correct split", "gawk -Fé '{print $1}' f"),
    ]
    for nm, c in neg_a:
        r = eds(c)
        check("empty-diff-side cut form silent: " + nm, isinstance(r, list) and not has(r, cm.W_CUT_DELIMITER))
    pos_b = [
        ("diff <( ) <( ) bare", "diff <(sort a) <(sort b)"),
        ("diff -u <( ) file", "diff -u <(sort a) b.txt"),
        ("diff after ;", "cd x; diff <(cut -d'|' -f1 a) <(cut -d'|' -f1 b)"),
        ("diff and echo rc", 'diff <(ls a) <(ls b); echo "rc=$?"'),
    ]
    for nm, c in pos_b:
        check("empty-diff-side diff form fires: " + nm, has(eds(c), cm.W_DIFF_SIDES))
    neg_b = [
        ("diff of files without <(", "diff -u a.txt b.txt"),
        ("diff <( ) with wc -l", "diff <(sort a) <(sort b); wc -l a b"),
        ("diff <( ) with grep -c", "grep -c . a; diff <(sort a) <(sort b)"),
        ("diff <( ) with grep -nc in a cluster", "diff <(sort a) <(sort b) | grep -nc '^<'"),
        ("diff <( ) with --count", "diff <(sort a) <(sort b); rg --count x a"),
        ("the word diff in a file name", "git log --oneline -3 -- diff.txt"),
    ]
    for nm, c in neg_b:
        r = eds(c)
        check("empty-diff-side diff form silent: " + nm, isinstance(r, list) and not has(r, cm.W_DIFF_SIDES))
    both = eds("diff <(cut -d· -f1 a) <(cut -d· -f1 b)")
    check("empty-diff-side: both forms in one command -> 2 warnings",
          has(both, cm.W_CUT_DELIMITER) and has(both, cm.W_DIFF_SIDES) and len(both) == 2)
    check("empty-diff-side silent: empty command", eds("") == [])

    rc, o, e = run_hook("diff <(cut -d· -f1 a) <(cut -d· -f1 b)", new_sid("eds"))
    check("hook: gives empty-diff-side", tag(cm.EMPTY_DIFF_SIDE) in o, o[:200])
    check("hook: output is ASCII (empty-diff-side case)", bool(o) and all(ord(c) < 128 for c in o))
    check("hook: no traceback (empty-diff-side case)", rc == 0 and "Traceback" not in e, e[-200:])
    sid = new_sid("edscap")
    hits = sum(tag(cm.EMPTY_DIFF_SIDE) in run_hook("cut -d· -f1 f", sid)[1] for _ in range(3))
    check("hook: empty-diff-side fires 3 times in a row", hits == 3, hits)
    rc, o, e = run_hook("cut -d· -f1 f", sid)
    check("hook: fourth empty-diff-side is silent (budget 3)", tag(cm.EMPTY_DIFF_SIDE) not in o and hits == 3)
    rc, o, e = run_hook('python t.py | tail -1; echo "rc=$?"', sid)
    check("hook: 3 empty-diff-side warnings do not silence status-after-pipe", tag(cm.STATUS_AFTER_PIPE) in o, o[:200])
    rc, o, e = run_hook("cut -d, -f1 f.csv", new_sid("edsascii"))
    check("hook: ASCII delimiter - empty-diff-side silent", tag(cm.EMPTY_DIFF_SIDE) not in o and rc == 0)

    # ============================== 4 ==============================
    section("4 grep-o-backtracking")
    gob = cm.rule_grep_o_backtracking

    def gfires(c):
        try:
            r = gob(c)
        except Exception:
            return False
        return isinstance(r, list) and cm.W_GREP_O_BACKTRACKING in r

    def gsilent(c):
        try:
            r = gob(c)
        except Exception:
            return False
        return isinstance(r, list) and r == []

    corpus = [
        ("-oiE over an archive file", "grep -oiE '.{0,500}ID-404' notes/archive.md"),
        ("BRE, -n -o separate", "grep -n -o '.\\{0,200\\}--chat team.\\{0,250\\}' commands.md"),
        ("after sed |, -o -E", "sed -n '135p' map.md | grep -o -E \".{0,200}R1[0-3].{0,300}\""),
        ("after sed |, -oE", "sed -n '137p' commands.md | grep -oE '.{0,260}rotate-logs.{0,400}'"),
        ("BRE in double quotes, -o -i", "grep -o -i \".\\{0,300\\}interested parties.\\{0,100\\}\" research.md"),
        ("-rn -o -E", "grep -rn -o -E \".{0,420}not before the release.{0,140}\" docs/notes/"),
        ("-rnoiE, | inside the pattern", "grep -rnoiE \".{0,200}(03\\.01|04\\.01).{0,200}\" docs/notes/"),
        ("-o -E with angle brackets", "grep -o -E \".{0,300}id=<8 hex>.{0,400}\" docs/commands.md"),
        ("-n -o -E", "grep -n -o -E \".{0,300}42 ?17.{0,300}\" plan.md"),
        ("-rhoiE, | inside the pattern", "grep -rhoiE \".{0,120}(xml|upload file|import).{0,120}\" research/topic/"),
    ]
    for nm, c in corpus:
        check("grep-o-backtracking corpus: " + nm, gfires(c))
    pos = [
        ("N = 30 - threshold included", "grep -oE '.{0,30}X' f"),
        ("{1,50}", "grep -oE '.{1,50}X' f"),
        ("{,200}", "grep -oE '.{,200}X' f"),
        ("class [^ ]{0,200}", "grep -oE '[^ ]{0,200}X' f"),
        ("--only-matching", "grep --only-matching -E '.{0,100}X' f"),
        ("flags after the pattern", "grep '.{0,100}X' -oE f"),
        ("egrep -o", "egrep -o '.{0,100}X' f"),
        ("inside $( )", "v=$(grep -oE '.{0,100}X' f); echo \"$v\""),
        ("inside $( ) without assignment", "echo $(grep -oE '.{0,100}X' f)"),
        ("inside <( )", "diff <(grep -oE '.{0,100}X' a) b; wc -l b"),
        ("after cd &&", "cd dir && grep -oE '.{0,100}X' f"),
        ("timeout prefix", "timeout 15 grep -oE '.{0,200}X' f"),
        ("second line of a multi-line command", "echo start\ngrep -oE '.{0,200}X' f"),
        ("line continuation \\ + newline", "grep -oE \\\n'.{0,200}X' f"),
        ("atom \\S", "grep -oE '\\S{0,200}X' f"),
        ("atom \\w", "grep -oE '\\w{0,200}X' f"),
        ("atom [[:alpha:]]", "grep -oE '[[:alpha:]]{0,200}X' f"),
        ("atom - group (.|x)", "grep -oE '(.|x){0,200}X' f"),
        ("BRE group (live corpus)",
         "LC_ALL=C grep -a -o '\"text\":\"\\(\\\\.\\|[^\"\\\\]\\)\\{0,7000\\}' f.jsonl"),
        ("--extended-regexp", "grep -o --extended-regexp '.{0,100}X' f"),
        ("\\\" inside double quotes and |", "grep -h -o -E \"[^\\\"]{0,160}(review|edit)\" f"),
    ]
    for nm, c in pos:
        check("grep-o-backtracking fires: " + nm, gfires(c))
    neg = [
        ("N = 29 - below the threshold", "grep -oE '.{0,29}X' f"),
        ("-cE without -o", "grep -cE '.{0,200}X' f"),
        ("-nE without -o", "grep -nE '.{0,200}X' f"),
        ("-oP - PCRE", "grep -oP '.{0,200}X' f"),
        ("-o without -E: { is a literal in BRE", "grep -o '.{0,200}X' f"),
        ("-E with the BRE form: \\{ is a literal in ERE", "grep -oE '.\\{0,200\\}X' f"),
        ("-o --perl-regexp", "grep -o --perl-regexp '.{0,200}X' f"),
        ("repeat in a neighbouring segment (sed)", "grep -o X f | sed 's/.\\{0,200\\}//'"),
        ("commit message in quotes (-oE: the silence rests on the quotes)",
         "git commit -m \"note: grep -oE '.{0,200}X'\""),
        ("echo with the word grep in quotes (-oE, grep is not the first word)", "echo \"x grep -oE '.{0,200}X' f\""),
        ("grep -o without a repeat", "grep -o 'X' f"),
        ("{0,} - unbounded, not the form", "grep -oE '.{0,}X' f"),
        ("rg -o - not caught by design", "rg -o '.\\{0,200\\}X' f"),
        ("-o of another tool, grep without -o", "sort -o out.txt f; grep -E '.{0,200}X' out.txt"),
        ("a tool with grep in its name", "my-grep -oE '.{0,200}X' f"),
        ("a script with grep in its name", "python grep_helper.py -oE '.{0,200}X' f"),
        ("empty command", ""),
    ]
    for nm, c in neg:
        check("grep-o-backtracking silent: " + nm, gsilent(c))
    check("grep-o-backtracking after an anchor, N=200 (accepted false positive)", gfires("grep -oE 'X.{0,200}' f"))
    check("grep-o-backtracking after an anchor, N=1500 (hang)", gfires("grep -oE 'X.{0,1500}' f"))

    rc, o, e = run_hook(corpus[3][1], new_sid("gob"))
    check("hook: gives grep-o-backtracking", tag(cm.GREP_O_BACKTRACKING) in o, o[:200])
    check("hook: output is ASCII (grep-o case)", bool(o) and all(ord(c) < 128 for c in o))
    check("hook: no traceback (grep-o case)", rc == 0 and "Traceback" not in e, e[-200:])
    rc, o, e = run_hook("grep -cE '.{0,200}X' f", new_sid("gobce"))
    check("hook: -cE - grep-o-backtracking silent", tag(cm.GREP_O_BACKTRACKING) not in o and rc == 0)
    sid = new_sid("gobcap")
    hits = sum(tag(cm.GREP_O_BACKTRACKING) in run_hook("grep -oE '.{0,200}X' f", sid)[1] for _ in range(3))
    check("hook: grep-o-backtracking fires 3 times in a row", hits == 3, hits)
    rc, o, e = run_hook("grep -oE '.{0,200}X' f", sid)
    check("hook: fourth grep-o-backtracking is silent (budget 3)", tag(cm.GREP_O_BACKTRACKING) not in o and hits == 3)
    rc, o, e = run_hook('python t.py | tail -1; echo "rc=$?"', sid)
    check("hook: 3 grep-o-backtracking warnings do not silence status-after-pipe",
          tag(cm.STATUS_AFTER_PIPE) in o, o[:200])

    # failure isolation: a crashing grep-o rule must not drop what the other rules found
    def hook_inprocess(command):
        raw = json.dumps({"tool_name": "Bash", "session_id": "cm-inproc",
                          "tool_input": {"command": command}}).encode("utf-8")
        old = sys.stdout
        buf = io.StringIO()
        sys.stdout = buf
        try:
            cm.hook_main(raw)
        finally:
            sys.stdout = old
        return buf.getvalue()

    def boom(_c):
        raise ValueError("No closing quotation")

    real_rule, real_budget = cm.rule_grep_o_backtracking, cm._take_budget
    try:
        cm._take_budget = lambda p, c: True
        base = hook_inprocess("grep -c x f.txt | head -1 && echo ok")
        cm.rule_grep_o_backtracking = boom
        broken = hook_inprocess("grep -c x f.txt | head -1 && echo ok")
    finally:
        cm._take_budget = real_budget
        cm.rule_grep_o_backtracking = real_rule
    check("control: pipe-exit-code in the hook output without a failure", tag(cm.PIPE_EXIT_CODE) in base, base[:200])
    check("failure isolation: grep-o rule raises - pipe-exit-code stays", tag(cm.PIPE_EXIT_CODE) in broken, broken[:200])

    for nm, c in (("20 000 non-firing segments + one at the end", "grep -n '.{0,200}x' f; " * 20000 + "grep -oE '.{0,200}x' f"),
                  ("unclosed quote + 200 000 chars", "grep -oE '" + "a" * 200000),
                  ("50 000 repeats of `grep -o ` without a pattern", "grep -o " * 50000),
                  ("200 000 chars without grep", "echo " + "{0,99} " * 30000)):
        t0 = time.perf_counter()
        try:
            r = gob(c)
        except Exception:
            r = None
        dt = time.perf_counter() - t0
        check("grep-o-backtracking speed: %s - under 1 s" % nm, isinstance(r, list) and dt < 1.0, "%.2f s" % dt)

    # ============================== 5 ==============================
    section("5 http-write-status")
    http = cm.rule_http_write_status

    def wfires(c):
        return len(http(c)) == 1

    check("http-write-status fires: curl -X PATCH",
          wfires('curl -X PATCH https://shop.example.com/admin/products/1.json -d @p.json'))
    check("http-write-status fires: requests.put",
          wfires('python -c "import requests; requests.put(\'https://pay.example.com/v3/x\')"'))
    check("http-write-status fires: httpx + method=POST",
          wfires('python s.py --url https://api.example.com/v1/orders --method=POST  # httpx'))
    check("http-write-status fires: urllib + method='DELETE'",
          wfires('python -c "import urllib.request as u; '
                 "r=u.Request('https://api.example.com/v2/orders', method='DELETE'); u.urlopen(r)\""))
    check("http-write-status silent: DELETE inside dots", not wfires('echo "api.example.com ...DELETE... orders"'))
    check("http-write-status silent: reading downloaded API docs", not wfires('grep -n "DELETE" docs/vendor-api.md'))
    check("http-write-status silent: GET (a read, not a write)", not wfires('curl -s https://api.example.com/v3/payments/123'))
    check("http-write-status silent: DELETE in SQL without a request", not wfires('echo "DELETE FROM t" | sqlite3 db.sqlite'))
    check("http-write-status silent: a service name without a write", not wfires('ls exports/shop-export/'))
    check("http-write-status accepted false positive: verb from a grep pattern",
          wfires('curl -s https://api.example.com/v2/orders | grep -i delete'))
    check("http-write-status accepted false positive: URL and verb in echo prose",
          wfires('echo "see http://shop.example.com about DELETE"'))
    check("http-write-status accepted false positive: commit message with the .post( form",
          wfires('git commit -m "the .post( form of the shop client"'))
    check("http-write-status not caught by design: the write target hidden in a script file",
          not wfires('python upload_shop.py'))
    for nm, c in (("client after `cd X;`", 'cd inbox; curl -X POST https://api.example.com/v3/payments -d @p.json'),
                  ("client on a new line", 'cd inbox\ncurl -X PATCH https://shop.example.com/admin/products/1.json'),
                  ("prefix variable before the client", 'TOKEN=$KEY curl -X PATCH https://shop.example.com/admin/products/1.json'),
                  ("client inside a for loop", 'for f in *.json; do curl -X POST https://api.example.com/v1/orders -d @$f; done'),
                  ("client in parentheses", '(curl -X DELETE https://api.example.com/v2/orders/1)'),
                  ("client after time", 'time curl -X POST https://api.example.com/v3/payments'),
                  ("client after export", 'export A=1; curl -X PUT https://shop.example.com/admin/x.json'),
                  ("write in the second link of an && chain", 'cd /tmp && curl -X POST https://api.example.com/v3/payments'),
                  ("requests.post inline", 'python -c "import requests; requests.post(\'https://shop.example.com/x\')"')):
        check("http-write-status must fire: " + nm, wfires(c))
    check("http-write-status fires: client.post(...) via httpx",
          wfires('python -c "import httpx; c=httpx.Client(); c.post(\'https://shop.example.com/admin/x.json\')"'))
    check("http-write-status fires: session.patch(...) inline",
          wfires('python -c "s.patch(\'https://pay.example.com/v3/x\')"'))

    WRITE_CMD = 'curl -X PATCH https://shop.example.com/admin/products/1.json -d @p.json'
    sess = new_sid("http")
    for _ in range(6):
        run_hook(WRITE_CMD, sess)
    o = run_hook(WRITE_CMD, sess)[1]
    check("hook: http-write-status budget spent - silent", tag(cm.HTTP_WRITE_STATUS) not in o, o[:200])
    o = run_hook('grep -c "café" file.txt', sess)[1]
    check("hook: shared budget not affected - non-ascii-grep works", tag(cm.NON_ASCII_GREP) in o, o[:200])
    rc, o, e, _ = run_hook_raw(b"not json at all")
    check("hook: not JSON at all - exit 0, empty", (rc, o) == (0, ""), (rc, o[:100]))

    # ============================== 6 ==============================
    section("6 grep-tool-gitignore")
    gti = cm.rule_grep_tool_gitignore
    fix = tempfile.mkdtemp(prefix="cm-gitfix-")
    norepo = tempfile.mkdtemp(prefix="cm-norepo-")
    try:
        subprocess.run(["git", "init", "-q", fix], check=True, capture_output=True)
        for rel, text in ((".gitignore", "secret.txt\nignored-dir/\n"), ("visible.txt", "visible\n"),
                          ("secret.txt", "hidden\n"), (os.path.join("clean", "visible2.txt"), "visible\n"),
                          (os.path.join("ignored-dir", "x.txt"), "hidden\n")):
            os.makedirs(os.path.dirname(os.path.join(fix, rel)), exist_ok=True)
            with open(os.path.join(fix, rel), "w") as f:
                f.write(text)

        def gfire(tool_input, cwd=""):
            return len(gti(tool_input, cwd)) == 1

        check("grep-tool-gitignore fires: directory with a gitignored file", gfire({"path": fix}))
        check("grep-tool-gitignore fires: no path - cwd is used", gfire({}, fix))
        check("grep-tool-gitignore fires: relative path '.' against cwd", gfire({"path": "."}, fix))
        check("grep-tool-gitignore silent: path is an existing file",
              not gfire({"path": os.path.join(fix, "visible.txt")}))
        check("grep-tool-gitignore silent: directory without gitignored files",
              not gfire({"path": os.path.join(fix, "clean")}))
        check("grep-tool-gitignore silent: relative clean directory against cwd", not gfire({"path": "clean"}, fix))
        check("grep-tool-gitignore silent: path does not exist", not gfire({"path": os.path.join(fix, "nope")}))
        check("grep-tool-gitignore silent: directory outside a git repository", not gfire({"path": norepo}))
        check("grep-tool-gitignore silent: empty input (no path and no cwd)", not gfire({}, ""))
        check("grep-tool-gitignore accepted false positive: ignored directory passed explicitly",
              gfire({"path": os.path.join(fix, "ignored-dir")}))
        old_path = os.environ.get("PATH", "")
        os.environ["PATH"] = ""
        try:
            check("grep-tool-gitignore: git not found - silent", not gfire({"path": fix}))
        finally:
            os.environ["PATH"] = old_path
        real_run = cm.subprocess.run
        cm.subprocess.run = lambda *a, **kw: (_ for _ in ()).throw(subprocess.TimeoutExpired(cmd="git", timeout=2))
        try:
            check("grep-tool-gitignore: git timeout (2 s) - silent", not gfire({"path": fix}))
        finally:
            cm.subprocess.run = real_run
        sid = new_sid("gtb")
        gp = cm.budget_path(sid, cm.GREP_TOOL_GITIGNORE)
        check("grep budget is separate from the http-write and shared budgets",
              len({gp, cm.budget_path(sid, cm.HTTP_WRITE_STATUS), cm.budget_path(sid, cm.SHARED)}) == 3)
        took = [cm._take_budget(gp, cm.BUDGETS[cm.GREP_TOOL_GITIGNORE]) for _ in range(6)]
        check("grep budget 5: five True, sixth False", took == [True] * 5 + [False], took)
        check("pipe-exit-code still works (analyze)", names('grep x f | head -1 && echo ok') == [cm.PIPE_EXIT_CODE])
        check("http-write-status still works (analyze)", names('curl -X PATCH https://a.example.com/x.json') ==
              [cm.HTTP_WRITE_STATUS])
        sid2 = new_sid("gtd")
        rc, o, e, _ = run_hook_raw(json.dumps({"tool_name": "Grep", "session_id": sid2, "cwd": fix,
                                               "tool_input": {"path": fix}}).encode())
        check("hook: Grep over a dirty directory - additionalContext with grep-tool-gitignore",
              rc == 0 and "additionalContext" in o and tag(cm.GREP_TOOL_GITIGNORE) in o, o[:200])
        rc, o, e, _ = run_hook_raw(json.dumps({"tool_name": "Grep", "session_id": sid2, "cwd": fix,
                                               "tool_input": {"path": os.path.join(fix, "clean")}}).encode())
        check("hook: Grep over a clean directory - silent, exit 0", (rc, o) == (0, ""), (rc, o[:100]))
        rc, o, e, _ = run_hook_raw(json.dumps({"tool_name": "Read", "session_id": sid2,
                                               "tool_input": {"file_path": "x"}}).encode())
        check("hook: neither Grep nor Bash - silent", (rc, o) == (0, ""), (rc, o[:100]))
        rc, o, e, _ = run_hook_raw(json.dumps({"tool_name": "Bash", "session_id": sid2,
                                               "tool_input": {"command": "grep x f | head -1 && echo ok"}}).encode())
        check("hook: Bash branch alive (pipe-exit-code)", rc == 0 and tag(cm.PIPE_EXIT_CODE) in o, o[:200])
        rc, o, e, _ = run_hook_raw(b"{broken json")
        check("hook: broken JSON - silent, exit 0 (grep section)", (rc, o) == (0, ""), (rc, o[:100]))
        sid3 = new_sid("gts")
        rc, o, e, _ = run_hook_raw(json.dumps({"tool_name": "Grep", "session_id": sid3, "cwd": fix,
                                               "tool_input": {"path": fix}}).encode())
        check("hook: Grep event spends only the grep budget",
              rc == 0 and os.path.exists(cm.budget_path(sid3, cm.GREP_TOOL_GITIGNORE))
              and not os.path.exists(cm.budget_path(sid3, cm.SHARED))
              and not os.path.exists(cm.budget_path(sid3, cm.HTTP_WRITE_STATUS)))
    finally:
        shutil.rmtree(fix, ignore_errors=True)
        shutil.rmtree(norepo, ignore_errors=True)

    # ============================== 7 ==============================
    section("7 fixed-string-case, find-msys-to-python")
    fsc = cm.rule_fixed_string_case
    fmp = cm.rule_find_msys_to_python

    def one(fn, c):
        return len(fn(c)) == 1

    check("fixed-string-case: rg -c -F", one(fsc, 'rg -c -F "before the call" file.md'))
    check("fixed-string-case: grep -cF", one(fsc, 'grep -cF "BEFORE the call" file.md'))
    check("fixed-string-case: rg --fixed-strings", one(fsc, 'rg --fixed-strings "text" file.md'))
    check("fixed-string-case: fgrep (fixed by itself)", one(fsc, 'fgrep "text" file.md'))
    check("fixed-string-case: -F in the -rnF cluster", one(fsc, 'grep -rnF "text" .'))
    check("fixed-string-case: in a chain after cd", one(fsc, 'cd /repo && rg -F "Text" src/'))
    check("fixed-string-case silent: -iF", not one(fsc, 'grep -iF "text" file.md'))
    check("fixed-string-case silent: -F -i separate", not one(fsc, 'rg -F -i "text" file.md'))
    check("fixed-string-case silent: --ignore-case long form", not one(fsc, 'rg --fixed-strings --ignore-case "t" f'))
    check("fixed-string-case silent: grep without -F", not one(fsc, 'grep -n "text" file.md'))
    check("fixed-string-case silent: the word grep in commit prose", not one(fsc, 'git commit -m "fixed grep -F in the script"'))
    check("fixed-string-case silent: -F of another tool", not one(fsc, 'sort -F file.md'))
    check("fixed-string-case known limit: -F inside quotes is caught", one(fsc, 'grep -n "flag -F here" f'))
    check("find-msys-to-python: find | python", one(fmp, 'find ~/project -name "*.py" | python scan.py'))
    check("find-msys-to-python: through xargs", one(fmp, 'find . -name "*.md" | xargs python count.py'))
    check("find-msys-to-python: xargs with flags", one(fmp, 'find . -type f | xargs -0 python3 read.py'))
    check("find-msys-to-python: redirect to a file, then python",
          one(fmp, 'find ~/x -type f > list.txt && python parse.py list.txt'))
    check("find-msys-to-python: append redirect", one(fmp, 'find /c/Users -name "*.md" >> all.txt; python go.py all.txt'))
    check("find-msys-to-python silent: find without passing to python", not one(fmp, 'find . -name "*.md" | head -20'))
    check("find-msys-to-python silent: python without find", not one(fmp, 'python scan.py && echo ok'))
    check("find-msys-to-python silent: find and python in separate statements",
          not one(fmp, 'find . -name "*.md" ; python unrelated.py'))
    check("find-msys-to-python silent: literal MSYS path in python -c (that is msys-path-python-c)",
          not one(fmp, 'python -c "open(\'/c/Users/x/a.md\')"'))
    check("find-msys-to-python silent: find | grep (no python)", not one(fmp, 'find . -type f | grep -n "x"'))
    check("budget of fixed-string-case exists", cm.FIXED_STRING_CASE in cm.BUDGETS)
    check("budget of find-msys-to-python exists", cm.FIND_MSYS_TO_PYTHON in cm.BUDGETS)
    sid = new_sid("bp")
    paths = {s: cm.budget_path(sid, s) for s in (cm.SHARED, cm.HTTP_WRITE_STATUS, cm.GREP_TOOL_GITIGNORE,
                                                   cm.FIXED_STRING_CASE, cm.FIND_MSYS_TO_PYTHON)}
    check("budget files of fixed-string-case and find-msys-to-python differ from the others",
          len(set(paths.values())) == 5)
    o8 = run_hook('rg -c -F "before the call" file.md', new_sid("fsc"))[1]
    check("hook: gives fixed-string-case", tag(cm.FIXED_STRING_CASE) in o8, o8[:200])
    o9 = run_hook('find ~/project -name "*.py" | python scan.py', new_sid("fmp"))[1]
    check("hook: gives find-msys-to-python", tag(cm.FIND_MSYS_TO_PYTHON) in o9, o9[:200])
    check("hook: output is ASCII (fixed-string case)", (not o8) or all(ord(c) < 128 for c in o8))

    # ============================== 8 ==============================
    section("8 entry points, rule names, examples, hooks.example.json")
    check("analyze: status-after-pipe dropped when pipe-exit-code fires on the same command",
          names('grep x f | tail -2 && echo $?') == [cm.PIPE_EXIT_CODE])
    check("analyze: status-after-pipe kept when pipe-exit-code is silent",
          names('python t.py | tail -1; echo "rc=$?"') == [cm.STATUS_AFTER_PIPE])
    check("http-write-status generalized: POST to any host fires", names('curl -X POST https://example.com/api') ==
          [cm.HTTP_WRITE_STATUS])
    check("http-write-status generalized: write target in a variable fires",
          names('python -c "import requests,os; requests.patch(os.environ[\'URL\'])"') == [cm.HTTP_WRITE_STATUS])
    check("unmeasured-fallback: the fallback canon is English only",
          cm._FALLBACK_CANON == ("fail", "miss") and all(ord(c) < 128 for w in cm._FALLBACK_CANON for c in w))
    check("rule names: 12 core rules + 1 hook-only rule, all distinct",
          len(cm.CORE_RULES) == 12 and len(set(cm.ALL_RULES)) == 13)
    check("rule names: lowercase words with dashes, no numbered labels",
          all(re.match(r"^[a-z]+(-[a-z]+)+$", n) for n in cm.ALL_RULES))
    check("warning texts are ASCII", all(all(ord(c) < 128 for c in v) for k, v in vars(cm).items()
                                          if k.startswith("W_") and isinstance(v, str)))
    check("budget files use their own prefix", os.path.basename(cm.budget_path("s", cm.SHARED)).startswith(
        "check-mechanics-budget-s."))
    check("budgets are pinned: shared 8, own 5 or 3",
          cm.MAX_SHARED == 8 and cm.BUDGETS == {
              cm.HTTP_WRITE_STATUS: 5, cm.GREP_TOOL_GITIGNORE: 5, cm.FIXED_STRING_CASE: 5,
              cm.FIND_MSYS_TO_PYTHON: 5, cm.STATUS_AFTER_PIPE: 5, cm.ENCODING_CRASH_OUTPUT: 3,
              cm.STATUS_AFTER_SUBSTITUTION: 3, cm.EMPTY_DIFF_SIDE: 3, cm.GREP_O_BACKTRACKING: 3},
          (cm.MAX_SHARED, cm.BUDGETS))
    rc, o, e = run_cli("--cmd", "grep -c foo f.md | head -3 && echo done")
    check("--cmd: a firing command -> code 1 and the rule name", rc == 1 and o.startswith(cm.PIPE_EXIT_CODE + ":"),
          (rc, o[:100]))
    rc, o, e = run_cli("--cmd", "ls")
    check("--cmd: a clean command -> code 0 and nothing printed", rc == 0 and o == "", (rc, o[:100]))
    rc, o, e = run_cli("--cmd")
    check("--cmd without a value -> code 2", rc == 2, rc)
    rc, o, e = run_cli()
    check("no entry point -> code 2", rc == 2, rc)
    rc, o, e = run_cli("--cmd", "ls", "--hook")
    check("--cmd and --hook together -> code 2", rc == 2, rc)
    rc, o, e = run_cli("--cmd", "true", "--stderr", os.path.join(EXAMPLES, "encoding-crash.txt"))
    check("--cmd true --stderr <crash file> -> code 1 and encoding-crash-output",
          rc == 1 and cm.ENCODING_CRASH_OUTPUT in o, (rc, o[:100]))
    tmpf = tempfile.mkdtemp(prefix="cm-cli-")
    try:
        out_file = os.path.join(tmpf, "out.txt")
        with open(out_file, "w", encoding="utf-8") as fh:
            fh.write("UnicodeDecodeError: 'utf-8' codec can't decode byte 0xd0\n")
        rc, o, e = run_cli("--cmd", "true", "--stdout", out_file)
        check("--cmd true --stdout <crash file> -> code 1", rc == 1 and cm.ENCODING_CRASH_OUTPUT in o, (rc, o[:100]))
        rc, o, e = run_cli("--cmd", "true", "--stderr", os.path.join(tmpf, "missing.txt"))
        check("--stderr with a missing file -> code 2", rc == 2, rc)
        rc, o, e = run_cli("--hook", "--stdout", out_file)
        check("--hook with --stdout -> code 2", rc == 2, rc)
    finally:
        shutil.rmtree(tmpf, ignore_errors=True)
    with open(os.path.join(EXAMPLES, "commands.txt"), encoding="utf-8") as fh:
        ex = [ln for ln in fh.read().splitlines() if ln.strip() and not ln.lstrip().startswith("#")]
    silent_ex = [ln for ln in ex if not names(ln)]
    check("examples: %d commands, every one fires a rule" % len(ex), ex and not silent_ex, silent_ex)
    fired = {n for ln in ex for n in names(ln)}
    check("examples: every rule of the core except encoding-crash-output has a command",
          fired == set(cm.CORE_RULES) - {cm.ENCODING_CRASH_OUTPUT}, sorted(set(cm.CORE_RULES) - fired))
    try:
        with open(os.path.join(HERE, "hooks.example.json"), encoding="utf-8") as fh:
            hooks = json.load(fh)
        matchers = set()
        ok_cmd = True
        for entry in hooks["hooks"]["PostToolUse"]:
            matchers.update(entry.get("matcher", "").split("|"))
            ok_cmd = ok_cmd and all("--hook" in h.get("command", "") for h in entry["hooks"])
        check("hooks.example.json: valid JSON, PostToolUse matchers cover Bash and Grep, command uses --hook",
              {"Bash", "Grep"} <= matchers and ok_cmd, matchers)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        check("hooks.example.json: valid JSON, PostToolUse matchers cover Bash and Grep, command uses --hook",
              False, exc)

    for sid in SESSIONS:
        for suf in (cm.SHARED,) + cm.ALL_RULES:
            try:
                os.remove(cm.budget_path(sid, suf))
            except OSError:
                pass

    total = len(PASS) + len(FAIL)
    print("\nTOTAL: %d/%d · checks inspected %d" % (len(PASS), total, total))
    if total == 0:
        print("COULD NOT CHECK: 0 checks inspected - the battery executed no check")
        return 2
    if FAIL:
        print("FAILED CHECKS: %s" % ", ".join(FAIL))
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
