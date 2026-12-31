"""Multipass outcome: did the call really fail, and what is its error?

Pure functions, no IO. coach.py, repair.py and gate.py call them. A working call can read as a
failure in several ways, and each would set off coaching, a wrong diagnosis and a hold:

  shell_result(text)      (exit code or None, output) of a shell call, whichever wrapper it came
                          in ({"result":"exit N\\n..."}, "exit N\\n...", "Exit code N\\n...").
                          Login-shell noise at the top is dropped: a broken line in a .profile is
                          not this command's error.
  check_only(cmd, code, out)
                          "look" when a non-zero exit only says "no match" or "not there": every
                          step was a look (grep, ls, which, test, diff ...) and none complained.
                          "after" when the last step was one but an earlier step did something:
                          that step's own result is unknown, so the caller says so. "" otherwise,
                          and whenever it is unclear: a hidden failure costs more than a note.
  saved_to_file(text)     the result was too long and was saved to a file: the call worked.
  error_focus(text)       the few lines that say what went wrong. A program prints its output
                          first and its error last, so the head of the text is the wrong place.
  targets(tool, input)    short digests of what a call acts on (paths, addresses, ids), so two
                          calls can be compared without keeping their text.
  is_look(tool, input)    a call that only looks (screenshot, list, get, grep): never a fix.
"""
import functools
import hashlib
import json
import re
from lazyre import rx as _rx

_REMOTE_SHELL = _rx(r"^mcp__(?!hearthbot__).+__(?:run_command|execute_command|exec_command|run_shell_command|shell_exec|ssh_exec)$")


def is_remote_shell(tool):
    """A connector that runs a shell command on a machine of the user's own (any server name)."""
    return bool(_REMOTE_SHELL.search(tool or ""))


def is_shell(tool):
    return tool == "Bash" or is_remote_shell(tool)

# ---------------------------------------------------------------- shell results

_WRAPPED = _rx(r'^\s*\{\s*"result"\s*:\s*"', re.S)
_EXIT = _rx(r"^\s*exit(?: code| status)?[ :]*(-?\d+)\b[ \t]*\n?", re.I)
# "/root/.profile: line 9: /.local/bin/env: No such file or directory"
_LOGIN_NOISE = _rx(r"^\S*/\.(?:profile|bash_profile|bash_login|bashrc|zshrc|zprofile|zshenv): line \d+: .*$",
                          re.M)
_TIMED_OUT = _rx(r"\[timed out\]\s*$|\btimed out after \d+\s*(?:s|ms|seconds?|minutes?)\b", re.I)


def unwrap(text):
    """The text inside a {"result": "..."} wrapper, else the text itself."""
    t = text if isinstance(text, str) else ("" if text is None else str(text))
    if _WRAPPED.match(t):
        try:
            v = json.loads(t)
            if isinstance(v, dict) and isinstance(v.get("result"), str):
                return v["result"]
        except ValueError:                           # cut short on the way: undo the escapes
            t = _WRAPPED.sub("", t, count=1)
            t = t.replace("\\n", "\n").replace('\\"', '"').replace("\\t", "\t")
    return t


def shell_result(text):
    t = unwrap(text)
    code = None
    m = _EXIT.match(t)
    if m:
        code = int(m.group(1))
        t = t[m.end():]
    return code, _LOGIN_NOISE.sub("", t).strip("\n")


# ---------------------------------------------------------------- reading a command

_HEREDOC = _rx(r"<<(-?)[ \t]*('[^'\n]{1,60}'|\"[^\"\n]{1,60}\"|\\?[\w.-]{1,60})")
CMD_MAX = 20000                                     # a command is read up to here
OUT_HEAD, OUT_TAIL, LINE_MAX = 4000, 12000, 500      # and an output to here
_ASSIGN = _rx(r"^[A-Za-z_][A-Za-z0-9_]*=")
_KEYWORDS = {"do", "done", "then", "fi", "else", "elif", "esac", "{", "}", "(", ")", "!", "if", "while",
             "until", "time", "sudo", "nohup", "setsid", "env", "command", "exec", "xargs", "nice",
             "stdbuf"}
_WRAPPERS = {"timeout": 1, "gtimeout": 1}           # program names that take N operands, then a command
_NAME = _rx(r"^[A-Za-z\[][A-Za-z0-9_.+-]*$")


def strip_heredocs(cmd):
    """The command with every heredoc body removed (its words are data, not programs). One pass."""
    c = cmd if isinstance(cmd, str) else ""
    if "<<" not in c:
        return c[:CMD_MAX]
    lines, out, wait = c.split("\n"), [], []
    size = 0
    for ln in lines:
        if wait:
            tab, end = wait[0]
            body = ln.lstrip("\t ") if tab else ln
            if body == end or (body.startswith(end) and body[len(end):][:1] in ("'", '"', ")", ";", " ")):
                wait.pop(0)
                rest = body[len(end):]
                if rest.strip():
                    out.append(rest)
            continue
        if "<<" in ln and "<<<" not in ln:
            for m in _HEREDOC.finditer(ln[:4000]):
                w = m.group(2)
                wait.append((bool(m.group(1)), w[1:-1] if w[0] in "'\"" else w.lstrip("\\")))
            ln = _HEREDOC.sub("", ln[:4000])         # so that a second pass finds none
        out.append(ln)
        size += len(ln) + 1
        if size > CMD_MAX:
            break
    return "\n".join(out)[:CMD_MAX]


def clip(text):
    """An output's head and tail: an error stands at one of them, and no pattern runs over more."""
    t = text if isinstance(text, str) else ("" if text is None else str(text))
    if len(t) > OUT_HEAD + OUT_TAIL:
        t = t[:OUT_HEAD] + "\n" + t[-OUT_TAIL:]
    return "\n".join(ln[:LINE_MAX] for ln in t.split("\n"))


def split_top(cmd, seps):
    """Split on separators that sit outside quotes, $( ) and backticks. Returns [(sep, part)]."""
    out, buf, q, depth, sep, i = [], [], None, 0, "", 0
    n = len(cmd)
    while i < n:
        ch = cmd[i]
        if q:
            if ch == "\\" and q == '"' and i + 1 < n:
                buf.append(cmd[i:i + 2])
                i += 2
                continue
            if ch == q:
                q = None
            buf.append(ch)
            i += 1
            continue
        if ch == "\\" and i + 1 < n:
            buf.append(cmd[i:i + 2])
            i += 2
            continue
        if ch in "'\"`":
            q = ch
        elif ch == "(":
            depth += 1
        elif ch == ")":
            depth = max(0, depth - 1)
        elif depth == 0:
            hit = next((s for s in seps if cmd.startswith(s, i)), None)
            # "2>&1", "&>" and ">|" are redirections, not separators
            if hit == "&" and (cmd[i - 1:i] in (">", "<") or cmd[i + 1:i + 2] == ">"):
                hit = None
            if hit == "|" and cmd[i - 1:i] == ">":
                hit = None
            if hit:
                out.append((sep, "".join(buf)))
                buf, sep = [], hit
                i += len(hit)
                continue
        buf.append(ch)
        i += 1
    out.append((sep, "".join(buf)))
    return [(s, x.strip()) for s, x in out if x.strip()]


def _words(part):
    """Shell words of one simple command, quotes removed, redirections dropped."""
    toks = re.findall(r"(?:[^\s'\"\\]|\\.|'[^']*'|\"(?:[^\"\\]|\\.)*\")+", part)
    out = []
    skip = False
    for t in toks:
        if skip:
            skip = False
            continue
        if re.match(r"^\d*(?:>>?|<)&?\d*$|^&>>?$", t):
            skip = not re.search(r"&\d$", t)
            continue
        if re.match(r"^(?:\d*|&)(?:>>?|<)", t):
            continue
        out.append(re.sub(r"\\(.)", r"\1", re.sub(r"'([^']*)'|\"((?:[^\"\\]|\\.)*)\"",
                                                   lambda m: m.group(1) or m.group(2) or "", t)))
    return out


def program(part):
    """(program, args) of one simple command, past assignments, keywords and wrappers."""
    ws = _words(part)
    i = 0
    while i < len(ws):
        w = ws[i]
        base = w.rsplit("/", 1)[-1]
        if _ASSIGN.match(w) or base in _KEYWORDS:
            i += 1
            if base in ("nice", "xargs", "env", "sudo", "stdbuf", "exec"):
                while i < len(ws) and ws[i].startswith("-"):
                    i += 1
            continue
        if base in _WRAPPERS:
            i += 1
            while i < len(ws) and ws[i].startswith("-"):
                i += 1
            i += _WRAPPERS[base]
            continue
        return (base, ws[i + 1:]) if _NAME.match(base) else ("", ws[i + 1:])
    return "", []


def _ssh_skip(args):
    i = 0
    takes = set("BbcDEeFIiJLlmOoPpQRSWw")
    while i < len(args) and args[i].startswith("-"):
        i += 2 if len(args[i]) == 2 and args[i][1] in takes else 1
    return i


def _ssh_remote(args):
    """The remote command of an ssh call, or None."""
    i = _ssh_skip(args)
    rest = args[i + 1:]
    return " ".join(rest) if rest else None


def simple_commands(cmd, _depth=0):
    """Every simple command as (program, args), ssh and sh -c bodies included, heredocs left out."""
    return list(_simple(cmd if isinstance(cmd, str) else "", _depth))


@functools.lru_cache(maxsize=16)
def _simple(cmd, _depth):
    out = []
    for _, part in split_top(strip_heredocs(cmd), ("&&", "||", ";", "\n", "|", "&")):
        prog, args = program(part)
        if not prog:
            continue
        out.append((prog, args))
        inner = None
        if prog == "ssh":
            inner = _ssh_remote(args)
        elif prog in ("sh", "bash", "zsh") and "-c" in args[:3]:
            k = args.index("-c")
            inner = args[k + 1] if k + 1 < len(args) else None
        if inner and _depth < 2:
            out += _simple(inner, _depth + 1)
    return tuple(out)


# ---------------------------------------------------------------- looks that found nothing

# exit 1 (or the code named) means "no match", "different" or "not there" for these
_NO_MATCH = {"grep": (1,), "egrep": (1,), "fgrep": (1,), "zgrep": (1,), "rg": (1,), "ugrep": (1,),
             "ag": (1,), "pgrep": (1,), "diff": (1,), "cmp": (1,), "test": (1,), "[": (1,), "[[": (1,),
             "which": (1, 2, 3, 4), "type": (1,), "hash": (1,), "whereis": (1,), "crontab": (1,), "lsof": (1,),
             "is-active": (1, 3, 4)}
# these fail when one of the paths they were asked about is missing: fine after other output
_PATH_LOOK = {"ls": (1, 2), "cat": (1,), "head": (1,), "tail": (1,), "wc": (1,), "stat": (1,), "du": (1,),
              "file": (1,), "sed": (2, 4), "find": (1,), "cut": (1,), "sort": (2,), "grep": (2,), "egrep": (2,),
              "rg": (2,), "zgrep": (2,), "ugrep": (2,)}
_HARMLESS = {"cd", "echo", "printf", "true", "sleep", "export", "set", "pushd", "popd", "read"}
# Lines that mean something really broke, wherever they stand
_BROKE = _rx(
    r"^Traceback \(most recent call last\)|^[\w.]{0,80}(?:Error|Exception): |^fatal: |^(?:\W{0,4})error\b|"
    r"^Permission denied \(|^ssh: |^curl: \(\d+\)|connection (?:refused|reset|timed out)|syntax error|"
    r"segmentation fault|no space left on device|^killed$|cannot connect to|quota exceeded|"
    r"\bagent-proxy\]|network settings? (?:don'?t |do not )?allows?\b|exiting with failure", re.I)
_CNF = _rx(r"^(?:[^\s:]{1,80}: )*(?:line \d+: )?[^\s:]{1,80}: (?:command )?not found$|"
                  r"^zsh:\d+: .{0,120}not found", re.I)
_MISSING_PATH = _rx(r"^([\w.+-]{1,40}): .{1,400}No such file or directory$")
_FROM_SHELL = _rx(r"^(?:/\S{1,60}/)?(?:-?(?:ba|z|da|k)?sh)(?::| line \d)")
_STRICT = _rx(r"\bset -[a-zA-Z]*e|\bset -o\s*(?:errexit|pipefail)|-o pipefail|\b(?:ba|z|da)?sh -[a-zA-Z]*e\b|"
                     r"\btrap\b|\bexit\b|\breturn\b")


def _broke(out, progs=()):
    """Whether any line of the output says that something went wrong. A line that opens with the
    name of a program this command ran is that program complaining; only "no such file" is an answer."""
    for ln in out.split("\n"):
        ln = ln.strip()
        if not ln:
            continue
        if _BROKE.search(ln) or _CNF.search(ln) or _FROM_SHELL.match(ln):
            return True
        m = _MISSING_PATH.match(ln)
        if m:
            if m.group(1) not in _PATH_LOOK:
                return True
            continue
        head = ln.split(":", 1)[0]
        if ":" in ln and head in progs:
            return True
    return False


_MUTATES = {"sed": _rx(r"^-(?:[a-zA-Z]*i|-in-place)"), "find": _rx(r"^-(?:delete|exec|ok|fprint)"),
            "sort": _rx(r"^-(?:o|-output)")}


def _looks(prog, args):
    """Whether this simple command can only look."""
    if prog == "systemctl":
        return any(a in ("is-active", "is-enabled", "is-failed", "status", "list-timers", "show", "cat",
                         "list-units") for a in args)
    if prog == "crontab":
        return "-l" in args
    if prog in ("docker", "git", "gh", "tailscale", "launchctl", "journalctl", "sqlite3"):
        verb = next((a for a in args if not a.startswith("-")), "")
        if prog == "journalctl":
            return not any(a.startswith(("--vacuum", "--rotate", "--flush")) for a in args)
        if verb in ("branch", "remote") and len([a for a in args if a != verb and a not in ("-a", "-v", "-vv", "-r")]):
            return False
        return verb in ("ps", "images", "inspect", "logs", "log", "status", "show", "diff", "ls-files", "ls-remote",
                        "branch", "list", "view", "grep", "rev-parse", "remote")
    if prog == "awk" and any("system(" in a or "|" in a and "getline" in a for a in args):
        return False
    if prog in _MUTATES and any(_MUTATES[prog].match(a) for a in args):
        return False
    return prog in _LOOK_PROGS or prog in ("ssh", "", "for", "case", "select", "local", "declare", "shift", "wait")


def _last_segments(cmd):
    """The simple commands whose status is the command's own: the last pipeline of the last
    && / || list, or None when a loop, a strict shell or a background job makes that unclear."""
    parts = split_top(cmd, ("&&", "||", ";", "\n", "&"))
    while parts and re.match(r"^(?:done|fi|esac|\}|\))\s*(?:$|[<>|&]|2>)", parts[-1][1]):
        parts = parts[:-1]                            # the loop's status is its body's last step
    if not parts:
        return []
    tail = [parts[-1]]
    i = len(parts) - 1
    while i > 0 and parts[i][0] in ("&&", "||"):
        i -= 1
        tail.insert(0, parts[i])
    return [p for _, p in tail]


# what runs inside these is not read, or it writes: its own result is unknown
_HIDDEN = _rx(r"(?:^|[;&|]\s*)\$\(|\$\((?!date|basename|dirname|pwd|cat |head |ls )|`|<\(|(?:^|[;&|]\s*)\(|(?<![0-9&<>=-])>>?\s*(?!&|/dev/null)[\w/.~$\"']")


def check_only(cmd, code, out, _depth=0):
    if not isinstance(cmd, str) or not isinstance(code, int) or isinstance(code, bool) or not 0 < code <= 4:
        return ""
    if len(cmd) > CMD_MAX:
        return ""
    out = clip(out)
    c = strip_heredocs(cmd)
    every = simple_commands(c)
    if _TIMED_OUT.search(out) or _STRICT.search(c) or _broke(out, {p for p, _ in every if p}):
        return ""
    tail = _last_segments(c)
    if not tail:
        return ""
    said = "\n".join(ln for ln in out.split("\n") if not _MISSING_PATH.match(ln.strip())).strip()
    ok_any = False
    for seg in tail:
        pipe = split_top(seg, ("|",))
        if not pipe:
            return ""
        prog, args = program(pipe[-1][1])
        if prog == "ssh":
            inner = _ssh_remote(args)
            if inner is None or _depth or not check_only(inner, code, out, _depth + 1):
                return ""
            ok_any = True
            continue
        if prog in _HARMLESS:
            continue
        if prog == "systemctl" and _looks(prog, args):
            prog = "is-active"
        if prog == "command" or (prog == "" and re.match(r"^\s*command -v\b", pipe[-1][1])):
            prog = "which"
        elif not _looks(prog, args):
            if len(tail) > 1 and pipe is not None and seg is not tail[-1]:
                continue                              # its own result is told apart below ("after")
            return ""
        known = prog in _NO_MATCH or prog in _PATH_LOOK
        if code in _NO_MATCH.get(prog, ()):
            if not out.strip() and any(re.match(r"^-[a-zA-Z]*v", a) for a in args):
                return ""                             # `... | grep -v noise` and nothing at all came back
            ok_any = True
            continue
        if code in _PATH_LOOK.get(prog, ()):
            others = [1 for q, a in every if q in _PATH_LOOK and q not in _HARMLESS]
            paths = [a for a in args if not a.startswith("-")]
            if not said or (len(others) < 2 and len(paths) < 2):
                return ""                             # the only thing asked for is missing: tell it
            ok_any = True
            continue
        if known and len(tail) > 1:                   # `ls x && head x`: the other one failed
            continue
        return ""
    if not ok_any:
        return ""
    acted = [p for p, a in every if not _looks(p, a)]
    if any(p == "systemctl" for p in acted):
        return ""                                     # "restart x; is-active x": the answer is the result
    if acted or _HIDDEN.search(c) or any(p == "case" for p, _ in every):
        return "after"
    if out.strip().split("\n")[-1].strip() == "failed" or re.search(r"^\s*Active: failed", out, re.M):
        return ""                                     # is-active, status: "failed" is not "nothing there"
    return "look"


_SAVED = _rx(r"\s*(?:<\w+>)?\s*(?:error: )?(?:the )?result \([\d,]+ characters[^)\n]{0,80}\) exceeds maximum allowed tokens\. Output has been saved to \S+", re.I)


def saved_to_file(text):
    """Only the harness's own notice, at the very start and with no exit code in front of it."""
    return bool(_SAVED.match((text if isinstance(text, str) else "")[:600]))


# ---------------------------------------------------------------- the error's own words

_ERR_LINE = _rx(
    r"(?:^|\b)(?:error|fatal|exception|traceback|failed|failure|denied|refused|cannot|can't|could not|"
    r"couldn't|unable to|not found|no such|invalid|unknown|unrecognized|missing|timed out|timeout|"
    r"unexpected|killed|rejected|conflict|unauthori[sz]ed|forbidden|usage:|exceeds|http [45]\d\d|"
    r"\w+(?:error|exception):)", re.I)
FOCUS_MAX = 400


def error_focus(text):
    """The error lines of a shell call's output: a crash's last line, else the last lines that
    read as an error, else its last two lines. "" when there is no output."""
    lines = [ln.strip() for ln in clip(text).split("\n") if ln.strip()]
    if not lines:
        return ""
    for i in range(len(lines) - 1, -1, -1):           # a traceback ends in "SomeError: why"
        if lines[i].startswith("Traceback (most recent call last)"):
            end = next((ln for ln in lines[i + 1:] if re.match(r"^[\w.]*(?:Error|Exception|Interrupt|Exit)\b", ln)),
                       None)
            if end:
                return ("Traceback: " + end)[:FOCUS_MAX]
            break
    hits = [ln for ln in lines[-15:] if _ERR_LINE.search(ln)]
    return "\n".join(hits[-3:] if hits else lines[-2:])[:FOCUS_MAX]


def names_an_error(text):
    """Whether the output says anything that reads as an error at all."""
    lines = [ln for ln in clip(text).split("\n") if ln.strip()]
    if 0 < len(lines) <= 2:
        return True                                   # a failed command that says one thing says why
    return any(_ERR_LINE.search(ln) for ln in lines[-15:])


# ---------------------------------------------------------------- what a call acts on

_URL = _rx(r"https?://([^\s/\"'<>?#)]+)([^\s\"'<>?#)]*)", re.I)
_PATH = _rx(r"(?<![\w:/.])(?:~|\$HOME)?/(?:[\w.@%+-]+/)*[\w.@%+-]+")
_FILE = _rx(r"(?<![\w/])[\w-]+\.(?:py|sh|js|ts|json|jsonl|md|txt|csv|tsv|html|css|ya?ml|toml|db|sqlite|"
                   r"zip|tgz|gz|tar|pdf|png|jpe?g|mp3|m4a|wav|service|conf|log|plist|docx|xlsx|pptx)\b", re.I)
_UUID = _rx(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b", re.I)
_REF = _rx(r"\b(?:trig|cmsg|session|cse|chan|toolu|task|t)_[A-Za-z0-9]{8,}\b")
_SLUG = _rx(r"\b[A-Za-z0-9][\w.-]*/[A-Za-z0-9][\w.-]*(?=\s|$|['\"])")
_NOT_SLUG = _rx(r"^(?:application|text|image|audio|video|multipart|font|origin|upstream|refs|heads)/", re.I)
_MAIL = _rx(r"[\w.+-]{1,64}@[\w-]{1,63}(?:\.[\w-]{1,63}){1,4}")
_GENERIC = _rx(r"^(?:~|\$HOME)?(?:/(?:dev(?:/\w+)?|tmp|root|home|etc|opt|usr|var|bin|sbin|lib|mnt|users|"
                      r"usr/(?:local/)?s?bin(?:/.*)?|bin/.*|opt/homebrew(?:/.*)?|home/\w+|users/\w+|var/(?:lib|log)|"
                      r".*/venv/bin/.*|.*/\.venv/bin/.*|.*/\.ssh(?:/.*)?|.*/\.profile))$", re.I)
_ID_KEYS = _rx(r"(?:^|_)(?:id|ids|ref|slug|uri|path|file|filename|url)s?$|Id$|Ids$")
_NOT_TARGET_KEYS = _rx(r"tab_?id|browser_?id|window|session_?id|if_version|device", re.I)
MAX_TARGETS = 16


def _dig(s):
    return hashlib.sha1(s.strip().lower().rstrip("/").encode("utf-8", "replace")).hexdigest()[:8]


def _text_targets(s, slugs=False):
    out = []
    for m in _URL.finditer(s):
        host = re.sub(r"^www\.", "", m.group(1).rsplit("@", 1)[-1].lower())
        path = m.group(2).rstrip("/.,")
        if path:
            out.append("u:" + host + path)
    body = _URL.sub(" ", s)
    for m in _PATH.finditer(body):
        p = m.group(0).rstrip(".,")
        if _GENERIC.match(p):
            continue
        out.append(p)
        base = p.rsplit("/", 1)[-1]
        if _FILE.fullmatch(base):
            out.append("p|" + base)                   # a file in a known place
    out += ["b|" + m.group(0) for m in _FILE.finditer(body)]     # a bare file name
    out += ["@" + m.group(0).lower() for m in _MAIL.finditer(body)]
    out += [m.group(0) for m in _UUID.finditer(body)] + [m.group(0) for m in _REF.finditer(body)]
    if slugs:
        out += [m.group(0) for m in _SLUG.finditer(body) if not _NOT_SLUG.match(m.group(0))]
    return out


_INTERPRETERS = ("python", "python3", "node", "perl", "ruby", "bash", "sh", "zsh", "osascript")


def inline_code(prog, args):
    """The program's argument is source code, not a name (python3 -c "...", bash -c "...")."""
    return prog in _INTERPRETERS and bool(args) and args[0] in ("-", "-c", "-e")


def _command_targets(cmd):
    """The commands themselves, whole: "rm .lock && make all" works on the "make all" that failed."""
    out = []
    for prog, args in simple_commands(cmd):
        if prog in _LOOK_PROGS or prog == "ssh" or not args or inline_code(prog, args):
            continue
        if prog in ("git", "make") and "-C" in args[:-1]:
            out.append("p|" + args[args.index("-C") + 1].rstrip("/"))    # another folder is another thing
        out.append("c:%s %s" % (prog, " ".join(args)))
    return out[:4]


def targets(tool, tool_input):
    """Digests of the things this call names, most specific first, at most MAX_TARGETS."""
    ti = tool_input if isinstance(tool_input, dict) else {}
    raw = []
    if is_shell(tool):
        cmd = ti.get("command") if isinstance(ti.get("command"), str) else ""
        cmd = strip_heredocs(cmd)[:6000]
        raw = _command_targets(cmd) + _text_targets(cmd, slugs=True) + [
            "h|" + next((a for a in args[_ssh_skip(args):]), "").rsplit("@", 1)[-1]
            for q, args in simple_commands(cmd) if q == "ssh"][:2]
    else:
        def walk(v, key, depth):
            if depth > 4 or len(raw) > 60:
                return
            if isinstance(v, dict):
                for k, x in v.items():
                    if not _NOT_TARGET_KEYS.search(str(k)):
                        walk(x, str(k), depth + 1)
            elif isinstance(v, (list, tuple)):
                for x in v[:20]:
                    walk(x, key, depth + 1)
            elif isinstance(v, str) and v.strip():
                raw.extend(_text_targets(v[:2000]))
                if _ID_KEYS.search(key) and len(v) <= 200 and not v.lower().startswith("http"):
                    raw.append(re.sub(r"\s+", " ", v))
        walk(ti, "", 0)
    out = []
    for s in raw:
        h = s[0] + _dig(s[2:]) if s[:2] in ("p|", "b|", "c:", "h|") else _dig(s)
        if h not in out:
            out.append(h)
    return out[:MAX_TARGETS]


def same_thing(a, b):
    """Whether two calls' targets share something specific. The same file name in two different
    folders is two files; a bare name may be either."""
    a, b = set(a or []), set(b or [])
    if any(x[:1] not in ("p", "h") for x in a & b):
        return True
    return any(("b" if x[0] == "p" else "p") + x[1:] in b for x in a if x[:1] in ("p", "b") and len(x) == 9)


def apart(a, b):
    """Both calls name something specific and none of it is shared."""
    ha, hb = ({t for t in x or [] if t[:1] == "h"} for x in (a, b))
    if ha and hb and not ha & hb:
        return True                                   # two machines
    named = lambda x: [t for t in x or [] if not (len(t) == 9 and t[0] in "ch")]   # a whole command names nothing
    a, b = named(a), named(b)
    return bool(a) and bool(b) and not same_thing(a, b)


# ---------------------------------------------------------------- calls that only look

_LOOK_WORDS = {"get", "list", "search", "find", "read", "fetch", "query", "view", "show", "check", "status",
               "describe", "browse", "screenshot", "snapshot", "context", "info", "wait", "hover", "scroll",
               "zoom", "lookup", "details", "stat", "history", "tabs", "windows", "inspect", "cursor"}
_ACT_WORDS = {"create", "update", "delete", "send", "write", "append", "replace", "edit", "add", "remove",
              "click", "type", "press", "submit", "upload", "install", "push", "run", "execute", "navigate",
              "move", "rename", "set", "trash", "label", "download", "start", "open", "save", "prepare",
              "confirm", "manage", "fill", "select", "drag", "post", "reply", "share", "publish", "close"}
_LOOK_TOOLS = {"computer": ("screenshot", "wait", "zoom", "scroll", "hover", "mouse_move", "cursor_position")}
_LOOK_PROGS = set(_NO_MATCH) | set(_PATH_LOOK) | _HARMLESS | {"pwd", "date", "whoami", "ps", "df", "id", "jq",
                                                              "tree", "uname", "hostname", "sha256sum", "md5sum",
                                                              "less", "more", "awk", "tr", "uniq", "column"}


def tool_words(tool):
    return [w for w in re.split(r"[_\W]+|(?<=[a-z])(?=[A-Z])", (tool or "").split("__")[-1])
            if w for w in [w.lower()]]


def is_look(tool, tool_input):
    ti = tool_input if isinstance(tool_input, dict) else {}
    if is_shell(tool):
        progs = [p for p, _ in simple_commands(ti.get("command") or "") if p != "ssh"]
        cmd = strip_heredocs(ti.get("command") or "")
        if re.search(r"(?<![0-9&])>>?\s*(?!&|/dev/null)\S", cmd):
            return False                              # it writes a file
        return bool(progs) and all(p in _LOOK_PROGS for p in progs) and " -i" not in " ".join(
            a for p, args in simple_commands(cmd) if p == "sed" for a in [" " + x for x in args])
    short = (tool or "").split("__")[-1]
    if short in _LOOK_TOOLS:
        return ti.get("action") in _LOOK_TOOLS[short]
    words = tool_words(tool)
    if isinstance(ti.get("action"), str):             # one tool, many verbs: the action says which
        words = [w for w in re.split(r"[_\W]+", ti["action"].lower()) if w]
    if any(w in _ACT_WORDS for w in words):
        return False
    return any(w in _LOOK_WORDS for w in words)
