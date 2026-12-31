"""Multipass in agents other than Claude: one translator in front of gate.py.

CLI: `host.py <codex|hermes|openclaw> <EVENT>` reads one JSON object on stdin and always exits 0.

gate.py judges the events of Claude Code. Each agent here has its own names for tools and events and its
own way to report a failed call. This file turns those into the shape gate.py knows, asks it, and turns
the answer back. The checks, the notes, the log and the settings are the same ones Claude uses.

  codex     hooks/codex.json runs this file directly. In and out: Codex's hook JSON.
  hermes    __init__.py (a Hermes plugin) calls it. In: {"session_id", "tool_name", "args", ...}.
  openclaw  openclaw/index.js (an OpenClaw plugin) calls it. In: the same.

Events for hermes and openclaw, and the answer (one JSON object, or nothing):
  prompt     a user message, before the model sees it    {"note": text}
  before     a tool call that is about to run            {"block": reason}
  after      a tool call that ran                        {"note": text}
  stop       the agent is about to end its turn          {"hold": text}
  ended      the turn is over and was not held           nothing; the note waits for the next prompt
  compacted  the conversation was summarized             nothing; the next prompt gets the `mp` line again

What an agent cannot do is not faked. Hermes and OpenClaw can hold a turn only in some cases, so an open
failure is told again with the user's next message (`ended`). Codex does not tell its hooks the exit code
of a command, and runs no hook at all after a failed MCP call. Both are in the session file it keeps, and
that file is read here. When it cannot be read, the call counts as unknown: neither failed nor fixed.
"""
import hashlib
import json
import os
import re
import sys
import time
from datetime import datetime

import coach as C
import gate
import ledger as L
import repair as P

HOSTS = ("codex", "hermes", "openclaw")
CARRY_FILE = "carry.json"
STASH_FILE = "stash"            # a note from `before`, which can only block: told with the call's result
STARTED_FILE = "started"        # the session has had its first note
CARRY_MAX_AGE = 24 * 3600
DROPPED_WINDOW = 5 * 60
TAIL = 2 * 1024 * 1024          # how much of a Codex session file is read
RECENT = 10 * 60                # a call that finished longer ago than this is not reported late
SETTLE = 5                      # seconds a finished command may still wait for its own hook

# Each agent's own tools, by the Claude tool that does the same job. MCP tools keep their names.
NAMES = {
    "codex": {"apply_patch": "Edit", "view_image": "Read", "exec_command": "Bash", "spawn_agent": "Agent"},
    "hermes": {"terminal": "Bash", "execute_code": "NotebookEdit", "read_file": "Read", "write_file": "Write",
               "patch": "Edit", "search_files": "Grep", "web_search": "WebSearch", "web_extract": "WebFetch",
               "browser_exec": "mcp__remote-browser__browser_exec", "delegate_task": "Agent",
               "skills_list": "Skill", "skill_view": "Skill", "memory": "mcp__memory__memory",
               "session_search": "mcp__claude-code-remote__search_sessions"},
    "openclaw": {"exec": "Bash", "read": "Read", "write": "Write", "edit": "Edit", "apply_patch": "Edit",
                 "web_search": "WebSearch", "web_fetch": "WebFetch", "sessions_spawn": "Agent",
                 "memory_search": "mcp__memory__memory_search", "memory_get": "mcp__memory__memory_read",
                 "sessions_list": "mcp__claude-code-remote__list_sessions",
                 "sessions_history": "mcp__claude-code-remote__list_events"},
}
_STAMP = re.compile(r"^\[[A-Z][a-z]{2} \d{4}-\d\d-\d\d \d\d:\d\d[^\]\n]{0,20}\]\s*")
_OPENCLAW_EXIT = re.compile(r"\n*\(Command exited with code -?\d+\)\s*$")
# OpenClaw puts text from outside between two marks, with a line about them in front.
_OPENCLAW_WRAP = re.compile(r"<<<EXTERNAL_UNTRUSTED_CONTENT[^>\n]*>>>\n?(.*?)\n?<<<END_EXTERNAL_UNTRUSTED_CONTENT", re.S)
_OPENCLAW_SOURCE = re.compile(r"\A(?:Source: [^\n]*\n)?(?:---\n)?")
_WAITS = ("pending_approval", "approval_required")
NEEDS_APPROVAL = "It needs the user's approval."
_OPENCLAW_NO = re.compile(r"^(?:exec denied\b|SYSTEM_RUN_DENIED\b|Blocked hostname\b|Blocked: |Command did not run: approval|"
                          r"Command is blocked because no interactive approval)", re.I)
# Nobody said no here: the agent stopped the run, or its own guard against loops stepped in.
_NOBODYS_NO = ("run-aborted", "steering", "internal-dispose", "tool-admission", "client-grant-revoked")


# ---------------------------------------------------------------- shared helpers

def tool_name(host, name, args):
    """The name gate.py knows this tool by."""
    name = name if isinstance(name, str) else ""
    if host == "openclaw":
        if name == "browser":
            return "mcp__remote-browser__browser_%s" % (args.get("action") or "act")
        if "__" in name and not name.startswith("mcp__"):
            return "mcp__" + name                     # OpenClaw calls them server__tool
    return NAMES[host].get(name, name)


def tool_input(host, name, args):
    args = args if isinstance(args, dict) else {}
    if host == "codex" and name == "exec_command" and "cmd" in args:
        return {"command": args["cmd"]}
    urls = args.get("urls")
    if name == "web_extract" and isinstance(urls, list) and urls and isinstance(urls[0], str):
        return dict(args, url=urls[0])
    return args


def _own_name(text, known, name):
    """The note names the tool the way this agent does."""
    short = known.split("__")[-1]
    if not text or not name or short == name or known.startswith("mcp__") and "__" in name:
        return text
    return re.sub(r"(?<![\w-])%s(?= (?:failed|was refused|call failed))" % re.escape(short), lambda m: name, text)


def _parts(out):
    """(deny reason, context, hold) of a gate.py answer."""
    if not out:
        return None, None, None
    hso = out.get("hookSpecificOutput") or {}
    deny = hso.get("permissionDecisionReason") if hso.get("permissionDecision") == "deny" else None
    hold = out.get("reason") if out.get("decision") == "block" else None
    return deny, hso.get("additionalContext"), hold


def _join(*texts):
    return "\n\n".join(t for t in texts if t) or None


def _error_text(value):
    """The message inside an error result, whatever it is wrapped in."""
    if isinstance(value, str):
        try:
            obj = json.loads(value)
        except ValueError:
            return value
        return _error_text(obj) if isinstance(obj, (dict, list)) else value
    if isinstance(value, dict):
        for k in ("error", "message", "stderr"):
            v = value.get(k)
            if isinstance(v, str) and v.strip():
                return v
            if isinstance(v, dict):
                return _error_text(v)
        if isinstance(value.get("content"), list):
            return _error_text(value["content"])
    if isinstance(value, list):
        texts = [b["text"] for b in value if isinstance(b, dict) and isinstance(b.get("text"), str)]
        if texts:
            return _error_text(texts[0]) if len(texts) == 1 else "\n".join(texts)
    return json.dumps(value, ensure_ascii=False, default=str) if value is not None else ""


def _command_failed(code, out):
    return {"error": "Exit code %d\n%s" % (code, out or "")}


def _judge(d, base, outcome, now):
    """Tell gate.py how a call ended and return the note for the model."""
    if outcome is None:
        return None
    if "refused" in outcome:                           # somebody's no: never coached toward another route
        gate.decide("PermissionDenied", dict(base, reason=outcome["refused"]), now, d)
        return C.pending_refusal(d, now, L.read_mode(d))
    event = "PostToolUseFailure" if "error" in outcome else "PostToolUse"
    return _parts(gate.decide(event, dict(base, **outcome), now, d))[1]


def _path(d, name):
    return os.path.join(d, name)


def _put(d, name, text):
    with open(_path(d, name), "w", encoding="utf-8") as f:
        f.write(text)


def _take(d, name):
    """The text of a one-time file, which is then gone. None when there is none."""
    try:
        with open(_path(d, name), "r", encoding="utf-8") as f:
            text = f.read()
        os.remove(_path(d, name))
        return text
    except OSError:
        return None


# ---------------------------------------------------------------- a turn that could not be held

def _newest_hold(d, since):
    for ln in reversed(L.read(d, L.GATE)):
        if ln.get("hook") in ("H9", "H9u") and ln.get("verdict") == "hold" and (ln.get("ts") or 0) >= since:
            return ln
    return None


def carry(d, payload, now, dropped=False, own=None):
    """The turn is over. If gate.py would have held it, or did and the agent let it end anyway
    (`dropped`), keep one short note for the next prompt."""
    if dropped:
        ln = _newest_hold(d, now - DROPPED_WINDOW)
    else:
        ln = _newest_hold(d, now) if _parts(gate.decide("Stop", payload, now, d))[2] else None
    if ln is None or ln.get("kind") == "refused":      # a refusal is never pushed again
        return
    tool = ln.get("tool")
    _put(d, CARRY_FILE, json.dumps({"ts": now, "hook": ln.get("hook"), "kind": ln.get("kind"),
                                    "stage": ln.get("stage"), "tool": (own or {}).get(tool, tool)}))
    L.append(d, L.GATE, {"ts": now, "hook": "host", "event": "carried", "kind": ln.get("kind"), "tool": tool})


def carried(d, now):
    try:
        note = json.loads(_take(d, CARRY_FILE) or "")
    except ValueError:
        return None
    if now - (note.get("ts") or 0) > CARRY_MAX_AGE:
        return None
    if note.get("hook") == "H9u":
        words = ", ".join(gate.UNFIXED_WORDS.get(k, k) for k in str(note.get("kind") or "").split("+") if k)
        return ("Multipass: your last answer reported a problem and left it (%s). If it still matters to what the "
                "user wants now, fix it and check the fix. If it cannot be fixed from here, say why in one line." % words)
    kind = note.get("kind") or "failed"
    step = P.stage_text(min(int(note.get("stage") or 1) + 1, P.ESCALATE_AT), kind)
    return ("Multipass: your last turn ended with a failed call still open: %s (%s). If it still matters to what the "
            "user wants now, take the next step: %s. If it is settled, go on." % (note.get("tool") or "a call", kind, step))


# ---------------------------------------------------------------- Hermes and OpenClaw

def _shell_outcome(code, out, running=False):
    if isinstance(code, bool) or not isinstance(code, int):
        return {"tool_response": {"stdout": out or ""}} if running else None
    return _command_failed(code, out) if code != 0 else {"tool_response": {"stdout": out or ""}}


def _refused(text, waits=False):
    """A call that did not run because of a rule or a person. Multipass's own block is no news."""
    if text.startswith("Multipass:"):
        return None
    return {"refused": NEEDS_APPROVAL if waits else text}


def hermes_outcome(name, raw):
    """How a Hermes tool call ended. Its results are JSON text, with `status` beside them."""
    result, status = raw.get("result"), raw.get("status")
    try:
        obj = json.loads(result) if isinstance(result, str) else result
    except ValueError:
        obj = None
    said = obj.get("status") if isinstance(obj, dict) else None
    text = raw.get("error_message") or _error_text(obj if obj is not None else result)
    if said in _WAITS and (name in ("terminal", "execute_code") or "approved" in obj):
        return _refused(text, waits=True)
    if status and status != "ok":                      # a tool that worked may still say "blocked", of a task for one
        if text.startswith("BLOCKED: You have "):      # Hermes stopped a loop of reads: not a failure, not a no
            return None
        if text.startswith("BLOCKED: ") or "blocked" in (said, status) and raw.get("error_type") != "invalid_arguments":
            return _refused(text)
    if name == "terminal" and isinstance(obj, dict) and obj.get("exit_code") is not None:
        out = "\n".join(x for x in (obj.get("output"), obj.get("error")) if isinstance(x, str) and x)
        return _shell_outcome(obj["exit_code"], out)
    if status and status != "ok":
        return {"error": text}
    return {"tool_response": obj if obj is not None else result}


def openclaw_outcome(name, raw):
    """How an OpenClaw tool call ended: result.details has the exit code, isError the rest."""
    result = raw.get("result") if isinstance(raw.get("result"), dict) else {}
    details = result.get("details") if isinstance(result.get("details"), dict) else {}
    if name == "exec" and details.get("status") == "approval-pending":
        return _refused("", waits=True)
    if name == "exec" and details.get("status") == "approval-unavailable":
        return _refused(_error_text(result.get("content") or details))
    if raw.get("isError"):
        text = _error_text(result.get("content") or details)
        inner = _OPENCLAW_WRAP.search(text)
        text = _OPENCLAW_SOURCE.sub("", inner.group(1)).strip() if inner else text
        why = details.get("deniedReason")
        if why in _NOBODYS_NO:
            return None
        if why or details.get("status") in ("blocked", "denied") or _OPENCLAW_NO.match(text):
            return _refused(text)
        return {"error": text}
    if name == "exec":
        text = _error_text(result.get("content")) if result.get("content") else ""
        out = details.get("aggregated") if isinstance(details.get("aggregated"), str) else _OPENCLAW_EXIT.sub("", text)
        if details.get("exitReason") not in (None, "exit") and details.get("exitCode") in (None, 0):
            return {"error": "%s\n%s" % ("Command timed out" if "timeout" in str(details["exitReason"])
                                         else "Command stopped: %s" % details["exitReason"], out)}
        return _shell_outcome(details.get("exitCode"), out, details.get("status") == "running")
    return {"tool_response": {"content": result.get("content"), "isError": False}}


OUTCOME = {"hermes": hermes_outcome, "openclaw": openclaw_outcome}


def neutral(host, event, raw, now, d):
    name = raw.get("tool_name") or ""
    args = tool_input(host, name, raw.get("args"))
    known = tool_name(host, name, args)
    base = {"session_id": raw.get("session_id"), "tool_name": known, "tool_input": args}
    if raw.get("agent_id"):
        base["agent_id"] = raw["agent_id"]
    if event == "prompt":
        start = None
        if not os.path.exists(_path(d, STARTED_FILE)):
            _put(d, STARTED_FILE, "")
            start = _parts(gate.decide("SessionStart", {}, now, d))[1]
        said = None
        if raw.get("user", True):                      # not a sub-agent's task, a timer or another session
            text = _STAMP.sub("", raw.get("text") or "")
            late = carried(d, now) if L.read_mode(d) != "off" else None
            said = _join(late, _parts(gate.decide("UserPromptSubmit", {"prompt": text}, now, d))[1])
        note = _join(start, said)
        return {"note": note} if note else None
    if event == "before":
        deny, note, _ = _parts(gate.decide("PreToolUse", base, now, d))
        if note:
            _put(d, STASH_FILE, note)
        return {"block": deny} if deny else None
    if event == "after":
        note = _join(_take(d, STASH_FILE), _own_name(_judge(d, base, OUTCOME[host](name, raw), now), known, name))
        return {"note": note} if note else None
    if event in ("stop", "ended"):
        payload = {"stop_hook_active": bool(raw.get("held")), "last_assistant_message": raw.get("text") or ""}
        back = {v.split("__")[-1]: k for k, v in reversed(NAMES[host].items())}
        if event == "ended":
            carry(d, payload, now, bool(raw.get("dropped")), back)
            return None
        hold = _parts(gate.decide("Stop", payload, now, d))[2]
        ln = _newest_hold(d, now) if hold else None
        if ln and ln.get("tool") in back:
            hold = _own_name(hold, ln["tool"], back[ln["tool"]])
        return {"hold": hold} if hold else None
    if event == "compacted":
        _take(d, STARTED_FILE)
    return None


# ---------------------------------------------------------------- Codex

def _when(o):
    try:
        return datetime.fromisoformat(str(o.get("timestamp")).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0.0


def finished_calls(path):
    """[(call id, time, item)] of the commands and MCP calls near the end of a Codex session file."""
    try:
        with open(path, "rb") as f:
            size = f.seek(0, os.SEEK_END)
            f.seek(max(0, size - TAIL))
            raw = f.read()
    except (OSError, TypeError):
        return []
    out = []
    for line in raw.split(b"\n")[1 if size > TAIL else 0:]:
        if b'"item_completed"' not in line or (b'"CommandExecution"' not in line and b'"McpToolCall"' not in line):
            continue
        try:
            o = json.loads(line)
            item = o["payload"]["item"]
            if o["payload"]["type"] == "item_completed" and item["type"] in ("CommandExecution", "McpToolCall"):
                out.append((str(item["id"]), _when(o), item))
        except (ValueError, KeyError, TypeError):
            continue
    return out


def _claim(d, call_id):
    """True for the first hook that reports this call: hooks of parallel calls run side by side."""
    folder = os.path.join(d, "calls")
    try:
        os.makedirs(folder, exist_ok=True)
        os.close(os.open(os.path.join(folder, hashlib.sha1(call_id.encode()).hexdigest()[:20]),
                         os.O_CREAT | os.O_EXCL | os.O_WRONLY))
        return True
    except OSError:
        return False


def codex_item_outcome(item):
    if item["type"] == "CommandExecution":
        code = item.get("exit_code")
        if not isinstance(code, int) or code < 0:      # still running, or stopped with the session
            return None
        out = item.get("aggregated_output") or ""
        return _command_failed(code, out) if code else {"tool_response": {"stdout": out}}
    if item.get("status") != "failed":
        return None
    return {"error": _error_text(item.get("error") or item.get("result"))}


def codex_item_call(item):
    if item["type"] == "CommandExecution":
        cmd = item.get("command")
        return "Bash", {"command": cmd[-1] if isinstance(cmd, list) and cmd else str(cmd or "")}
    args = item.get("arguments")
    return "mcp__%s__%s" % (item.get("server"), item.get("tool")), args if isinstance(args, dict) else {}


def catch_up(d, payload, now, skip=None, ending=False):
    """Notes for calls that failed without a hook of their own: MCP calls, and commands that went on in
    the background and ended later."""
    notes = []
    for call_id, ts, item in finished_calls(payload.get("transcript_path")):
        if call_id == skip or now - ts > RECENT:
            continue
        if item["type"] == "CommandExecution" and not ending and now - ts < SETTLE:
            continue                                   # its own hook may be on its way
        outcome = codex_item_outcome(item)
        if not outcome or "error" not in outcome or not _claim(d, call_id):
            continue
        tool, args = codex_item_call(item)
        notes.append(_judge(d, {"tool_name": tool, "tool_input": args}, outcome, now))
    return _join(*notes[-2:])


def codex(event, payload, now, d):
    name = payload.get("tool_name") or ""
    args = tool_input("codex", name, payload.get("tool_input"))
    base = dict(payload, tool_name=tool_name("codex", name, args), tool_input=args)
    call_id = str(payload.get("tool_use_id") or "")
    if event == "PostToolUse":
        outcome = {"tool_response": payload.get("tool_response")}
        if base["tool_name"] == "Bash":
            item = next((i for c, _, i in reversed(finished_calls(payload.get("transcript_path"))) if c == call_id), None)
            outcome = codex_item_outcome(item) if item else None
        base.pop("tool_response", None)
        note = _own_name(_judge(d, base, outcome, now), base["tool_name"], name) if _claim(d, call_id or repr(now)) else None
        note = _join(note, catch_up(d, payload, now, skip=call_id))
        return {"hookSpecificOutput": {"hookEventName": event, "additionalContext": note}} if note else None
    late = None
    if event in ("PreToolUse", "Stop", "UserPromptSubmit"):
        late = catch_up(d, payload, now, skip=call_id or None, ending=event == "Stop")
    out = gate.decide(event, base, now, d)
    if event == "Stop" or not late:
        return out
    deny, note, _ = _parts(out)
    if deny:
        return out                                     # the reason for the block comes first
    return {"hookSpecificOutput": {"hookEventName": event, "additionalContext": _join(late, note)}}


# ---------------------------------------------------------------- entry point

def answer(host, event, raw, now, d):
    """The hook's answer, or None. Never raises: an error lets the call or the turn go on."""
    try:
        return codex(event, raw, now, d) if host == "codex" else neutral(host, event, raw, now, d)
    except Exception as e:
        try:
            L.append(d, L.GATE, {"ts": now, "hook": "gate", "verdict": "error", "err": type(e).__name__,
                                 "event": ("%s:%s" % (host, event))[:40]})
        except Exception:
            pass
        return None


def main(argv=None):
    argv = sys.argv if argv is None else argv
    try:
        host, event = argv[1], argv[2]
        if host not in HOSTS:
            return 0
        try:
            raw = json.loads(sys.stdin.buffer.read().decode("utf-8", "replace") or "{}")
        except ValueError:
            raw = {}
        raw = raw if isinstance(raw, dict) else {}
        out = answer(host, event, raw, time.time(), L.state_dir(raw.get("session_id")))
        if out:
            sys.stdout.write(json.dumps(out) + "\n")
    except Exception:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
