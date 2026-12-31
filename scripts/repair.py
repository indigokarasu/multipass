"""Multipass repair: what kind of failure this is, its fingerprint, and the next rung.

Pure functions, no IO. coach.py and gate.py call them.

  failure_class(err, text)  one of CLASSES (err is routes.err_class's verdict; a "denied" verdict is
                            always refused). Kinds that a catch-all "logic" would hide are told apart:
                            unknown (nobody knows whether it ran), killed, timeout, stale, mismatch,
                            unreachable, toobig, scope, egress, crash and silent.
  shell_failure(cmd, code, out)  the same for a shell call, read from its error lines, with a text
                            for the fingerprint
  signature(text)           short digest of the error with numbers, ids, quotes and paths blanked,
                            so the same failure on different inputs gets the same signature
  soft_failure(payload)     (failed, text, err) for a call that returned but did not work:
                            success:false / ok:false / an error key, or a human-check / login wall
                            page (that one is a refusal, never breakage)
  stage_text(stage, cls)    the ordered repair step for the Nth distinct failure in a streak
  error_head(text)          the error's own words, without the content a tool quotes after them
                            (a quoted file that says "403" is not an auth failure)

Repair order: sharper retry -> another route ->
split the task -> prerequisite first -> escalate (R11 + one R13 ask). Never retry forever.
"""
import hashlib
import json
import re
from lazyre import rx as _rx

CLASSES = ("refused", "unknown", "egress", "scope", "killed", "timeout", "stale", "mismatch", "conflict",
           "rate", "unreachable", "toobig", "auth", "crash", "missing", "request", "network", "silent",
           "logic")
NEW_KINDS = ("unknown", "egress", "scope", "killed", "timeout", "stale", "mismatch", "unreachable",
             "toobig", "crash", "silent", "conflict")
# Kinds where another route is the wrong next step: no route is named for these.
NO_ROUTES = ("unknown", "egress", "scope", "conflict", "mismatch", "stale")

# Checked in this order, before the older kinds.
_UNKNOWN = _rx(r"outcome is unknown|may or may not have (?:completed|finished|run)|"
                      r"may have (?:finished|completed), may still be running")
_EGRESS = _rx(r"network settings don'?t allow this host|\[agent-proxy\].{0,120}failed|"
                     r"no rule or network setting allows", re.S)
_SCOPE = _rx(r"not one of this project'?s|cannot be managed from here|no tool here (?:shows|can)|"
                    r"(?:leave it|leave them) (?:open|as (?:it is|they are)) and tell the user|"
                    r"not (?:available|supported|possible) (?:from|in) (?:here|this (?:session|project|connector))|"
                    r"\bcannot remove non-bridge\b|operation (?:is )?not supported")
_STALE = _rx(r"tab \S+ is not in|tab group .{0,40}no longer exists|tab (?:\S+ )?no longer exists|"
                    r"target navigated or closed|navigated or was closed|which page this action targets|"
                    r"another site than the one it was checked|stale element|element (?:\S+ )?(?:is )?(?:no longer|"
                    r"not) (?:exists?|attached|found|in the)|ref \S+ (?:is )?(?:not found|stale)|"
                    r"not found in (?:the )?(?:current )?(?:page )?snapshot|take a (?:new|fresh) snapshot")
_MISMATCH = _rx(r"old str(?:ing)? (?:was )?not found|string to replace not found|must match the file content|"
                       r"old str(?:ing)? .{0,40}(?:multiple|more than one|\d+) (?:matches|times|places)|"
                       r"found \d+ matches of the string")
_UNREACHABLE = _rx(r"robots unreachable|robots\.txt\) could not be read|failed at its site|"
                          r"nothing of the page was retrieved")
_TOOBIG = _rx(r"over \S+ \d+ ?[mk]b limit|(?:too large|too big) (?:to|for)|exceeds the (?:maximum|\d+)|"
                     r"file size (?:limit|exceeds)|payload too large|\b413\b")
_CRASH = _rx(r"^traceback|\b(?!modulenotfound)\w+(?:error|exception): |segmentation fault|panicked at|"
                    r"syntaxerror")

_CONFLICT = _rx(
    r"version conflict|edit conflict|write conflict|if[ _-]?version|if[ _-]?match|"
    r"stale (?:version|token|write|read)|precondition failed|\b409\b|\b412\b|"
    r"(?:changed|modified) since (?:you|it was|the last)|out of date with")
_RATE = _rx(r"\b429\b|rate[- ]?limit|too many requests|\bquota\b|throttl")
_AUTH = _rx(
    r"\b401\b|\b403\b|unauthori[sz]ed|\bforbidden\b|auth(?:entication|orization)? "
    r"(?:failed|required|error)|invalid (?:token|credentials?|api[ _-]?key)|bad credentials|"
    r"not logged in|login required|\bauth login\b|invalid grant|re-?consent|(?:don'?t|do not|does not|doesn'?t) have (?:access|permission)|"
    r"permission to \S+ denied to|access denied for|token (?:expired|revoked)")
_MISSING = _rx(
    r"command not found|no module named|modulenotfounderror|is not installed|not installed|"
    r"no such (?:tool|command)|unknown tool|tool \S+ (?:is )?not (?:found|available)|"
    r"executable file not found")
_REQUEST = _rx(
    r"\b400\b|\b404\b|\b405\b|\b422\b|bad request|not found|no such file|does not exist|"
    r"invalid (?:argument|parameter|request|input|path|value|json)|unknown (?:option|flag|"
    r"command|argument|field)|\busage:|missing required|unprocessable|validation (?:error|failed)|"
    r"unrecognized (?:argument|option)|syntax error|is required\b")
_NETWORK = _rx(
    r"timeout|timed out|econnreset|econnrefused|connection (?:reset|refused|closed|aborted)|"
    r"could not resolve|getaddrinfo|\bdns\b|network (?:error|is unreachable)|unreachable|"
    r"\b50[0-4]\b|bad gateway|service unavailable|temporarily")

HINTS = {
    "unknown": "Nobody knows whether this call took effect. Look at the real state first (what it was "
               "meant to change); repeat it only if it did not happen.",
    "killed": "The command was killed part-way, often because it restarted or killed its own parent. "
              "Check what it already did, then run only the rest, detached if it restarts a service.",
    "timeout": "It ran past the time limit, so it was cut off. Don't wait inside the call: narrow the "
               "search (no `find /` or `grep -r /`), or start it detached with output to a log and "
               "read the log in short calls.",
    "stale": "The page or tab changed under the call. List the tabs or take a new snapshot, then "
             "repeat the step on what is there now.",
    "mismatch": "The text to replace is not in the file as sent: read the current version and copy the "
                "exact text from it, with the new version token.",
    "unreachable": "That address did not answer or does not exist. Don't refetch it: search for the "
                   "page's current address or use another source for the same fact.",
    "toobig": "Over this tool's size limit; a retry gives the same answer. Ask for a part of it, or use "
              "the tool the message names.",
    "scope": "This session can't do that here by design. Follow the message's own instruction; don't "
             "look for another way in.",
    "egress": "The sandbox's network does not allow that host. Don't probe other hosts or mirrors; use "
              "something already allowed, or ask the user to allow the host.",
    "crash": "The script crashed: fix the line the last error names, then rerun.",
    "silent": "It failed without saying why, or its errors were sent to /dev/null. Rerun the failing "
              "step alone with errors shown.",
    "conflict": "Version conflict, not breakage: re-read the current version, merge your change "
                "into it and retry once with the new version token. Keep what others changed.",
    "rate": "Rate-limited: don't hammer it. Use a second source (R2) now, or a scheduled "
            "recheck (R12) after the wait it names.",
    "auth": "Access failed: try another credential path first (another account already signed "
            "in, another connector, your own server R4, the user's Chrome R8). Never read credential files.",
    "missing": "A tool or module is missing: install it in the sandbox (R5) or find one (R6), "
               "then rerun.",
    "request": "The request itself is likely wrong (path, args, verb or shape): fix it from the "
               "tool's own docs or --help before switching route.",
    "network": "Network or outage: retry once after a short wait, then take another route.",
    "logic": "Change the input or the approach; don't resend the same call.",
}

STAGES = (
    None,
    "sharpen it once (fix the args, path or source the error points at), then switch route",
    "switch to another route",
    "split the task (one item, page, file or account at a time) and finish the parts that work",
    "get the prerequisite first (the access, install or missing input this needs), then come back",
    "escalate: deliver the working part (R11) and put only what is left in one bundled ask (R13); "
    "stop cycling",
)
ESCALATE_AT = 5            # five rungs with no new information


_BODY_MARKERS = _rx(
    r"current content follows|content follows|current (?:file|document|version) (?:is|follows)|"
    r"\n-{3,}\s*\n|\n={3,}\s*\n|\n```", re.I)
HEAD_MAX = 400


def error_head(text):
    """The error itself: everything before the first marker of quoted content, at most HEAD_MAX
    characters. Tools often append the file or page they were working on, and its words
    (403, forbidden, rate limit) are not this call's failure."""
    t = text if isinstance(text, str) else ("" if text is None else str(text))
    m = _BODY_MARKERS.search(t)
    if m:
        t = t[:m.start()]
    return t[:HEAD_MAX]


def failure_class(err, text):
    if err == "denied":
        return "refused"
    full = (text if isinstance(text, str) else str(text or ""))[:2000].lower().replace("_", " ")
    if _UNKNOWN.search(full):
        return "unknown"
    if _EGRESS.search(full):
        return "egress"
    t = error_head(text).lower().replace("_", " ").replace("\u2019", "'")
    for name, rx in (("scope", _SCOPE), ("stale", _STALE), ("mismatch", _MISMATCH)):
        if rx.search(t):
            return name
    if _CONFLICT.search(t):
        return "conflict"
    for name, rx in (("rate", _RATE), ("unreachable", _UNREACHABLE), ("toobig", _TOOBIG), ("auth", _AUTH),
                     ("missing", _MISSING), ("crash", _CRASH), ("request", _REQUEST), ("network", _NETWORK)):
        if rx.search(t):
            return name
    if err == "transient":
        return "network"
    return "logic"


def shell_failure(cmd, code, out):
    """(kind, focus) for a shell call that exited non-zero. The kind comes from the exit code and
    the error lines, never from the command's ordinary output; the focus feeds the fingerprint,
    with the exit code and programs in it when the output says nothing."""
    import outcome as O                               # stdlib-only module, no cycle
    focus = O.error_focus(out)
    if _EGRESS.search((out or "").lower()):
        return "egress", "egress " + focus
    if code == 124 or O._TIMED_OUT.search(out or ""):
        return "timeout", "timed out"
    if isinstance(code, int) and (code < 0 or code in (130, 137, 143)):
        return "killed", "killed %d" % code
    kind = failure_class("hard", focus) if focus else "silent"
    if kind == "logic" and not O.names_an_error(out):
        kind = "silent"
    if kind == "silent" or not focus:
        progs = sorted({p for p, _ in O.simple_commands(cmd)})
        focus = "exit %s from %s" % (code, " ".join(progs[-6:]))
    return kind, focus


_SIG_SUBS = [
    (_rx(r"[a-z][a-z0-9+.-]*://\S+"), "<u>"),
    (_rx(r"(?:/[\w.@-]+)+/?"), "<p>"),
    (_rx(r"\"[^\"]{0,200}\"|'[^']{0,200}'|`[^`]{0,200}`"), "<q>"),
    (_rx(r"\b[0-9a-f]{7,}\b"), "<h>"),
    (_rx(r"\d+"), "#"),
    (_rx(r"\s+"), " "),
]


def signature(text):
    import outcome as O
    t = O.unwrap(text or "").lower()[:600]            # the wrapper is not a quoted value
    for rx, rep in _SIG_SUBS:
        t = rx.sub(rep, t)
    t = t.strip()[:240]
    if not t:
        return ""
    return hashlib.sha1(t.encode("utf-8", "replace")).hexdigest()[:10]


# ---------------------------------------------------------------- soft failures

_CHALLENGE = _rx(
    r"verify (?:that )?you(?: are|'re|’re) (?:a )?human|are you a robot|not a robot|(?:complete|solve|enter|pass) (?:the |a |this )?captcha|captcha (?:required|challenge|check|verification)|"
    r"checking your browser|just a moment\.\.\.|attention required|cf-challenge|"
    r"enable javascript and cookies to continue|press (?:&|and) hold\b[^.\n]{0,60}\b(?:human|confirm|verify|robot|bot)\b|bot (?:check|detection)", re.I)
_LOGIN_WALL = _rx(r"\b(?:sign|log) ?in to (?:continue|view|see)\b|please (?:sign|log) ?in\b",
                         re.I)
PAGE_TOOLS = ("WebFetch", "mcp__remote-browser__browser_navigate",
              "mcp__remote-browser__browser_snapshot", "mcp__claude-in-chrome__navigate",
              "mcp__claude-in-chrome__get_page_text", "mcp__claude-in-chrome__read_page")
_FALSY_STATUS = ("error", "failed", "failure", "fail")


def _as_obj(resp):
    if isinstance(resp, dict):
        return resp
    if isinstance(resp, str) and resp[:1] in ("{",):
        try:
            v = json.loads(resp)
            return v if isinstance(v, dict) else None
        except ValueError:
            return None
    if isinstance(resp, list) and resp and isinstance(resp[0], dict):
        t = resp[0].get("text")
        if isinstance(t, str):
            return _as_obj(t.strip())
    return None


def _head(resp, n=600):
    if isinstance(resp, str):
        return resp[:n]
    try:
        return json.dumps(resp, ensure_ascii=False)[:n]
    except (TypeError, ValueError):
        return str(resp)[:n]


def _err_of(tool, payload, obj):
    """A result that says "refused" is a no, however it is wrapped."""
    import routes as R
    e = R.err_class({"tool_name": tool, "tool_input": payload.get("tool_input"), "error": _head(obj, 600)})
    return e if e in ("denied", "transient") else "hard"


_LATE = _rx(r"\btime[d ]?[- ]?out\b|\btimeout\b|deadline exceeded|may have (?:been |completed|gone)", re.I)


_NO_WORDS = ("declined", "denied", "rejected", "refused", "not approved", "not_approved", "cancelled_by_user")


def refused_result(tool, ti, resp):
    """A call that returned, with somebody's no in it. Only for calls that act: a search or a
    list may quote anything, and "declined" is an answer when declining was the ask."""
    import outcome as O
    import routes as R
    if O.is_look(tool, ti) or (isinstance(resp, dict) and "stdout" in resp):
        return False
    if re.search(r"declin|reject|refus|cancel|deny", json.dumps(ti, default=str)[:4000].lower() + (tool or "").lower()):
        return False
    whole = _head(resp, 1000)
    if len(whole) > 600 or R._RAN.match(whole.lower()) or re.match(r'\s*(?:\{"result":\s*")?exit -?\d', whole):
        return False
    obj = _as_obj(resp)
    if obj is not None:
        if any(str(obj.get(k)).lower() in _NO_WORDS for k in ("status", "state", "answer", "decision", "outcome")) \
                or obj.get("approved") is False or obj.get("allowed") is False:
            return True
    return R.says_no(whole)


def soft_failure(payload):
    """(failed, text, err) for a returned call that did not work, else (False, "", None)."""
    tool = payload.get("tool_name") or ""
    resp = payload.get("tool_response")
    if tool in PAGE_TOOLS:
        import routes as R
        whole = _head(resp, 6000)
        head = whole[:1500]
        if R.page_says_no(whole):                          # a refused site, told as a result
            return True, whole[:400], "denied"
        if _CHALLENGE.search(head) and len(whole) < 1500:
            return True, "human check page", "denied"
        if len(whole) < 500 and whole.count("\n") < 8 and _LOGIN_WALL.search(head) \
                and not re.search(r"\$\d|\bhours\b|\blink\b", head, re.I):
            return True, "login wall page", "denied"
        return False, "", None
    import outcome as O
    if refused_result(tool, payload.get("tool_input"), resp):
        return True, _head(resp, 400), "denied"
    if O.saved_to_file(head if (head := _head(resp, 600)) else ""):
        return False, "", None                       # too long, saved to a file: it worked
    if not tool.startswith("mcp__") or tool.startswith("mcp__hearthbot__") \
            or O.is_remote_shell(tool):
        return False, "", None
    obj = _as_obj(resp)
    if obj is None:
        return False, "", None
    if obj.get("success") is False or obj.get("ok") is False:
        return True, _head(obj, 400), _err_of(tool, payload, obj)
    st = obj.get("status")
    if isinstance(st, str) and st.lower() in _FALSY_STATUS and not O.is_look(tool, payload.get("tool_input")):
        return True, _head(obj, 400), _err_of(tool, payload, obj)
    e = obj.get("error")
    if e not in (None, False, "", [], {}) and not obj.get("result") and not obj.get("data"):
        return True, _head(obj, 400), _err_of(tool, payload, obj)
    return False, "", None


def stage_text(stage, cls):
    s = max(1, min(int(stage or 1), ESCALATE_AT))
    if cls in ("unknown", "killed") and s <= 2:
        return "check what the call already did, then do only what is missing"
    if cls in ("egress", "scope"):
        return "do what the message says; if nothing here can do it, say so in one line"
    if cls in ("stale", "mismatch") and s <= 2:
        return "re-read the current state, then repeat the step once on it"
    if cls == "timeout" and s <= 2:
        return "run it detached or narrow it, then read the result"
    if cls == "unreachable" and s <= 2:
        return "use another source for the same fact"
    if s == 1 and cls == "network":
        return "retry once after a short wait, then switch route"
    if cls == "conflict" and s <= 2:
        return "re-read the current version, merge and retry once with the new version token"
    if s == 1 and cls == "request":
        return "fix the request shape and retry once, then switch route"
    return STAGES[s]
