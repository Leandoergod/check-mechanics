Flags shell commands whose own result may be unreliable: 13 rules, a command line and a Claude Code hook.

![check_mechanics --cmd on three commands from examples/ and one clean command](docs/demo.gif)

## Why

An agent checks its own work with commands, and a command can mislead by its mechanics rather than
by its subject. In `grep -c foo f.md | head -3 && echo done` the chain reads the exit status of `head`,
because the exit status of a pipeline is that of its last command: a failed search is swallowed.

The same happens in quieter ways: a non-ASCII search pattern silently matches nothing, a 2xx answer
to an HTTP write does not mean that the value was applied, a search tool skips ignored files without
a word. Each of these turns "the check passed" into a claim nobody measured.

`check_mechanics.py` reads the text of a command (and, for one rule, its output) and names the form
that makes the result unreliable, with a short way around it. It only warns: it never blocks a command
and never runs it. The core is one function, `analyze(command, output=None)`; around it sit two
entries, a command line and a Claude Code hook.

## Quick start

Standard library only, a single file. Tested on Python 3.14.

```
python check_mechanics.py --cmd "grep -c foo f.md | head -3 && echo done"
```

`--cmd` prints one line per warning, `<rule name>: <text>`. Exit codes: 0 - no warnings, 1 - at
least one warning, 2 - a bad call (for example `--cmd` without a value) or an output file that cannot
be read. `--stdout FILE` and `--stderr FILE` hand the output of the command to the one rule that reads
it:

```
python check_mechanics.py --cmd "python report.py" --stderr examples/encoding-crash.txt
```

`examples/commands.txt` holds one command per rule that reads the command text, each with a comment
above it; `examples/encoding-crash.txt` is a sample stderr for `encoding-crash-output`, the rule that
reads the output.

As a Claude Code hook: copy the two entries of `hooks.example.json` (matchers `Bash` and `Grep`)
into the `hooks` section of a `.claude/settings.json` and replace `/path/to/` with the folder of
`check_mechanics.py`. Each entry runs:

```
python /path/to/check_mechanics.py --hook
```

The hook reads the PostToolUse event from stdin. For a Bash call it runs the core over the command
and its output; for a Grep call it runs `grep-tool-gitignore`. It answers with
`hookSpecificOutput.additionalContext`, a string that Claude Code adds to the context alongside the
tool result, and with nothing else: it never blocks, and any failure ends in a silent exit 0
(fail-open). Warnings have budgets per session (see Limits): four rules share one budget and every
other rule has its own, so a noisy rule does not silence the rules outside its budget.

## Install as a Claude Code plugin

The repository is also a Claude Code plugin with its own marketplace. In a Claude Code session:

```
/plugin marketplace add Leandoergod/check-mechanics
/plugin install check-mechanics@check-mechanics
```

In a session, `/plugin install` opens the plugin's details in the `/plugin` panel, where the install
itself happens. From a shell:

```
claude plugin marketplace add Leandoergod/check-mechanics
claude plugin install check-mechanics@check-mechanics
```

What gets installed is one hook on the results of Bash and Grep calls (`hooks/hooks.json`), with the
same two matchers as `hooks.example.json`. It runs `python3 check_mechanics.py --hook` from the plugin
folder. On a Grep call it runs `git ls-files` in the searched folder; it does not touch the network;
the budget counters of its warnings live in the OS temp folder.

Requirement: `python3` on PATH. On Windows that is the `python3` command of the Python install
manager.

If `python3` is not on PATH, Claude Code shows a hook failure line (`hook failed ... Executable not
found`); it does not get in the way of work.

The manual path stays: `hooks.example.json` and the command line, as in Quick start. With the plugin
installed, remove the entries of `hooks.example.json` from `settings.json`: otherwise the hook runs
twice and spends the shared warning budgets twice as fast, because both copies use the same budget
files (the prefix `check-mechanics-budget-` and the `session_id`).

## Example output

Three commands from `examples/` and one clean command, run in a shell:

```
$ python check_mechanics.py --cmd 'grep -c foo f.md | head -3 && echo done'; echo "exit=$?"
pipe-exit-code: the exit code of the chain comes from head/tail (always 0) - a failed grep is swallowed; run grep as a separate command or print `echo exit=$?` on its own line
exit=1
$ python check_mechanics.py --cmd 'grep -c "café" menu.txt'; echo "exit=$?"
non-ascii-grep: non-ASCII text in a grep segment (emoji, accented or non-Latin letters) - the pattern may silently fail to match (UTF-8 vs the console code page); anchor on an ASCII part (an ID, a path, an English term) or use a search tool that reads UTF-8
exit=1
$ python check_mechanics.py --cmd 'python report.py' --stderr examples/encoding-crash.txt; echo "exit=$?"
encoding-crash-output: the output shows python crashing on an encoding error: the script failed while the call succeeded (the code belongs to the last pipeline stage). The result was NOT obtained; rerun with `PYTHONUTF8=1` and look at the script's own exit code
exit=1
$ python check_mechanics.py --cmd 'grep -c foo f.md'; echo "exit=$?"
exit=0
```

The GIF at the top shows the same kind of run. It is recorded from `docs/demo.tape` with vhs, which
writes terminal GIFs from such a script of keystrokes.

## How it works

```mermaid
flowchart LR
    CMD["--cmd COMMAND, optional --stdout / --stderr files"] --> CORE["analyze(command, output): 12 rules of the core"]
    HOOK["--hook: PostToolUse event on stdin"] -- "Bash call: command and its output" --> CORE
    HOOK -- "Grep call: path or cwd" --> GIT["grep-tool-gitignore: are there ignored files under the path?"]
    CORE --> PAIRS["pairs: rule name, warning text"]
    PAIRS --> PRINT["one line per warning; exit 0 / 1 / 2"]
    PAIRS --> BUDGET["budget of warnings per rule and session"]
    GIT --> BUDGET
    BUDGET --> CTX["hookSpecificOutput.additionalContext; always exit 0"]
```

Every rule of the core looks at the text of the command, except `encoding-crash-output`, which reads
its output. `status-after-pipe` is dropped when `pipe-exit-code` fired on the same command: it is the
same defect told twice (the hook brings it back once the budget of `pipe-exit-code` is spent).

## Rules

| Rule | What it catches | Example command |
|---|---|---|
| `pipe-exit-code` | `grep` or `rg` piped into `head`/`tail` inside an `&&`/`\|\|` chain: the exit status of a pipeline is that of its last command, so a failed search is swallowed | `grep -c foo f.md \| head -3 && echo done` |
| `non-ascii-grep` | non-ASCII text in a segment that runs `grep` or `rg`: GNU grep takes the encoding of the pattern and of the data from the `LC_CTYPE` locale, so a pattern typed through a console with another code page may silently match nothing | `grep -c "café" menu.txt` |
| `unmeasured-fallback` | an `\|\| echo "<claim>"` (or `printf`) branch that prints an outcome nobody measured, instead of saying that the check itself did not pass | `test -f report.txt \|\| echo "no report yet"` |
| `msys-path-python-c` | an MSYS path `/c/...` inside the code of `python -c`: in our probe under Git for Windows, native Python 3.14 answered `False` to `os.path.exists('/c/Windows')` | `python -c "print(open('/c/Users/me/notes.md').read())"` |
| `http-write-status` | an HTTP write (POST, PUT, PATCH or DELETE through curl, wget, httpie, `requests`, `httpx`, `urllib`, `http.client`): the response code does not prove that the value was applied; confirm with a follow-up GET of the field itself | `curl -X PATCH https://api.example.com/items/1 -d @item.json` |
| `fixed-string-case` | `grep`/`rg` with `-F` and without `-i`, the option with which grep will ignore case distinctions: "0 matches" may only mean another case in the file | `grep -cF "Ready" status.md` |
| `find-msys-to-python` | paths printed by `find` reach native Python through a pipe or a file: in our probe `find /c/Windows` printed `/c/Windows`, and Python reading that path from a file answered `False` to `os.path.exists` | `find /c/notes -name "*.md" \| python count.py` |
| `encoding-crash-output` | the OUTPUT has a line that starts with `UnicodeEncodeError` or `UnicodeDecodeError`: the script died while the call may look successful; the warning suggests `PYTHONUTF8=1`, which enables the Python UTF-8 Mode | `python report.py`, with that error in its stderr |
| `status-after-pipe` | `$?` read after a `\| tail` or `\| head` stage: bash expands `$?` to the exit status of the most recently executed command, here the pipeline that ends in tail; `${PIPESTATUS[0]}` keeps the status of the first command | `python check.py \| tail -1; echo "rc=$?"` |
| `status-after-substitution` | `$?` after `$(...)` in the same `echo`/`printf`: it reads the status of the substitution, not of the previous command | `false; echo "$(date) exit=$?"` |
| `empty-diff-side` | a non-ASCII `cut -d` delimiter (in our probe GNU cut 8.32 refused `·` with "the delimiter must be a single character" and printed nothing), and `diff <(...) <(...)` with no line count anywhere: an empty side against an empty side reads as "identical" | `diff <(cut -d'·' -f1 a.txt) <(cut -d'·' -f1 b.txt)` |
| `grep-o-backtracking` | `grep -o` with a bounded repeat `{m,N}`, N >= 30: in our measurement with GNU grep 3.0 on one line of 100 KB, `grep -oE '.{0,200}needle.{0,200}'` took 3.9 s against 0.04 s for `grep -c needle` | `grep -oE '.{0,200}needle.{0,200}' big.jsonl` |
| `grep-tool-gitignore` (hook only) | the Grep tool of Claude Code searched a directory that holds gitignored files: in our probe (Claude Code 2.1.337, ripgrep 14.1.1) a match in a gitignored file was reported neither by the Grep tool nor by `rg` without `--no-ignore`; the hint suggests `git check-ignore -v <path>`, which prints the exclude pattern together with the path | a Grep tool call over a directory |

## How it differs

A GitHub code search on 2026-12-05 for `"PostToolUse" "additionalContext" "PIPESTATUS"` returned
187 files in 139 repositories. Among the projects that this and other searches turned up, six check
the same subject; five of them share only one class with the rules here: the exit code of a pipeline
(`$?` after a pipe, `PIPESTATUS`). Of the 13 rules here, two are covered by the analyzers found; for
the other eleven we found no rule in the code and texts we read.
What this tool does well, and where it is weaker, by its own code:

- Good: rules beyond the exit code of a pipeline: a non-ASCII search pattern, MSYS paths that reach
  native Python, the status of an HTTP write, an encoding crash in the output, the Grep tool over
  gitignored files, an empty side of `diff`, a slow `grep -o`, an unmeasured fallback.
- Good: one core, two entries: a command line with exit codes 0, 1 and 2 for any shell or script,
  and a Claude Code hook.
- Good: it never blocks and never runs the command; the hook is fail-open.
- Good: it attests itself: 83 hand-written mutants, all caught (see Self-attestation).
- Weaker: it only warns; nothing is blocked or fixed.
- Weaker: the rules are hand-written regular expressions over the text of a command, not a shell
  parser.
- Weaker: no rules specific to zsh.
- Weaker: no catalogue of traps behind the rules: each warning explains itself, nothing more.
- Weaker: built and tested on Windows with Git for Windows; several rules (MSYS paths, console code
  pages) matter mostly there.

## Limits

- The rules read the text of a command. A check hidden in a script file is not seen, and the rules
  are hand-written regular expressions, not a shell parser: only `grep-o-backtracking` splits the
  command with quotes taken into account.
- `http-write-status` fires on any HTTP write, not on a list of known services, so it fires more
  often than a narrower rule would. It also fires on prose that holds a write verb and a client name
  (a commit message, an echo, a verb coming from a grep pattern). Accepted: a missed write costs more
  than a false alarm.
- `fixed-string-case` splits on spaces and does not understand quotes: `-F` inside a quoted pattern
  reads as a flag (a false positive).
- `find-msys-to-python` needs a pipe or a redirect: `find ... -exec python {} ;` is not caught. It
  also fires on `find ... | xargs python ...`, although in our probe xargs handed `/c/Windows` to
  native Python already converted to `C:/Windows`, which opened: MSYS2 converts the arguments that
  look like Unix paths when it calls a native program (a false positive).
- `empty-diff-side` does not catch `cut -c` over multibyte text, `awk -F'[x]'` in the C locale, or
  diff over ready files (no `<(`).
- `grep-o-backtracking`: accepted false positives are a repeat after an anchor with a small N, a
  heredoc body and BRE without quotes; not caught are rg, a pattern from `-f` or from a variable,
  `{N}` without a comma, `$'...'`, and a grep after an unpaired quote or a backquote substitution.
- `encoding-crash-output`: an error printed not at the start of a line (behind a logger prefix) is
  missed.
- `unmeasured-fallback`: the words that make a fallback honest are English only (`fail`, `miss`); a
  fallback in another language that says "check failed" still fires.
- `grep-tool-gitignore` fires on an ignored directory passed explicitly, where the hint may be
  needless, and on build artefacts as the only ignored content. It runs `git ls-files -oi --exclude-standard
  --directory` in the directory with a 2 s timeout; a missing git, a directory outside a repository
  or a timeout mean silence.
- Budgets of the hook per session: 8 shared by `pipe-exit-code`, `non-ascii-grep`,
  `unmeasured-fallback` and `msys-path-python-c`; 5 each for `http-write-status`, `fixed-string-case`,
  `find-msys-to-python`, `status-after-pipe` and `grep-tool-gitignore`; 3 each for
  `encoding-crash-output`, `status-after-substitution`, `empty-diff-side` and `grep-o-backtracking`.
  The counters are files in the OS temp folder (`tempfile.gettempdir()`) named with the prefix
  `check-mechanics-budget-`, and the hook never deletes them.
- Built and tested on Windows with Git for Windows, on Python 3.14 only.

## Self-attestation

`check_mechanics.mutations.json` is a corpus of 83 hand-written mutants of `check_mechanics.py`,
run against its own battery `test_check_mechanics.py` (273 checks) with `mutate_check.py` from
[mutation-attestation](https://github.com/Leandoergod/mutation-attestation) (commit `924686a`); the
committed result is `check_mechanics.mutations-result.json`.

Self-attestation: COVERED 83 of 83

```
Total: COVERED 83 · HOLE 0 · NOT COUNTED 0 (crash 0 · no start 0) · SKIPPED 0
```

There are no holes. To rerun, put `mutate_check.py` from that repository into this folder and run:

```
python mutate_check.py check_mechanics.py test_check_mechanics.py check_mechanics.mutations.json --timeout 120
```

## License

MIT, see [LICENSE](LICENSE).
