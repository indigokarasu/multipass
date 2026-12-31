"""Multipass ledger: per-session state files and the checks the gate runs on them.

Python 3 stdlib only.

Files in the state dir (one JSON object per line, bad lines skipped on read):
  observed.jsonl  hooks only: {ts, agent_id, tool, route, src, key, svc, ok, err}
                  (err: transient|hard|denied|unknown; no text, no URLs, no tool output)
  claims.jsonl    local mp.py only. Records are told apart by "event":
                  stop record (event "stop" or absent): {ts, gap, type, kind, signal, what,
                    tried:[{r,out,why}], skipped:[{r,why[,reason]}], unblock, ask, recheck_at}
                  {ts, event:"gap", gap, type, plan:[...]}   opens a gap window
                  {ts, event:"probe", ...}                   probe note
                  {ts, event:"recheck", at}                  counts as an R12 line
  gate.jsonl      hook verdicts {ts, hook:"H5"|"H6a"|..., verdict: pass|allow|deny|waiver|
                    forced_through|swallowed, ...}; also mp.py's
                  {ts, kind:"waiver", why}  (mp ok) and {ts, retry_ok:true, why} (mp retry-ok)
                  Values are tags and counts only: strings are cut to 80 chars, dict values
                  are dropped. Never put message text in `why`/`reason`.
  turns.jsonl     H8 markers {ts, kind:"user"}
  mode            text: off|shadow|on (default from settings.py, shipped "on")

How H5 logs a gated message, and what each line does here:
  step-2 pass (no stuck claim scored in the message, e.g. a progress update_status):
      {hook:"H5", verdict:"pass"}                    shadow: add shadow:true
      It is a send for the denial counters but it does NOT close a gap window or
      bound the no-gap window. An `allow` line with no claim_ts and no `would` is read the
      same way.
  scored message let out under a stop record:
      {hook:"H5", verdict:"allow", claim_ts:<the record's ts>}
  let out under `mp ok`:   {hook:"H5", verdict:"waiver"}
  let out by the cap:      {hook:"H5", verdict:"forced_through"}
  refused:                 {hook:"H5", verdict:"deny"}      (not a send)
  shadow mode, scored message (it went out whatever the verdict):
      {hook:"H5", shadow:true, verdict:<what on would do>, would:"deny"|"allow"|...}
  Only the "let out" lines and the shadow scored lines close a gap or bound the window
  (is_report_send). valid_report resolves its window as of the claim's own ts, so a valid
  report stays valid for later gated messages after its own send.
"""
import hashlib
import json
import math
import os
import re
from lazyre import rx as _rx
import time

import settings

# ---------------------------------------------------------------- constants

OBSERVED = "observed.jsonl"
CLAIMS = "claims.jsonl"
GATE = "gate.jsonl"
TURNS = "turns.jsonl"
MODE_FILE = "mode"
MODES = ("off", "shadow", "on")
DEFAULT_MODE = "shadow"

FRESH_SECONDS = 15 * 60       # claim / waiver freshness
WINDOW_FALLBACK = 30 * 60     # gap window fallback
IDLE_RESET = 10 * 60          # denial counter idle reset
MIN_NA_WORDS = 8              # not_applicable reason length

ROUTES = tuple("R%d" % i for i in range(14))  # R0..R13 (local; routes.py owns the map)
GAP_TYPES = ("D", "S", "T", "A", "H", "C")
KINDS = ("broke", "no", "mixed", "transient", "partial", "budget")
SIGNALS = ("classifier", "permission", "blocked_site", "site_list", "bot_check",
           "needs_yes", "user_rule")
SKIP_REASONS = ("needs_yes", "rule_bars", "not_connected", "budget", "not_applicable")
ERR_CLASSES = ("transient", "hard", "denied", "unknown")
R0_SOURCES = ("recipes", "sessions", "channels", "agents", "mail", "calendar",
              "messages", "server-state", "memory")
ALLOW_VERDICTS = ("allow", "waiver", "forced_through")
PASS_VERDICT = "pass"            # H5 step-2 pass: sent, but not a stuck report
# Routes the deny text may name as untried: never R7-R10 or R13.
NAMEABLE = ("R0", "R1", "R2", "R3", "R4", "R5", "R6", "R11", "R12")
# Routes with no tool behind them: a claim's own `tried` entry stands in for an observed line.
UNOBSERVABLE = ("R11",)

ROUTE_NAMES = {
    "R0": "known already (mp find, memory, sessions, channels, mail, calendar, messages)",
    "R1": "tools in session and deferred connectors",
    "R2": "a second first-party source",
    "R3": "web search and fetch (rendered view for page claims)",
    "R4": "run the tool on your own server, if one is connected",
    "R5": "sandbox code",
    "R6": "new capability (skills, plugins, MCP registry)",
    "R7": "cloud browser",
    "R8": "the user's Chrome",
    "R9": "computer use on the user's computer",
    "R10": "another agent of the user's, or an info call",
    "R11": "another lever (reduce scope, compose, deliver the working part)",
    "R12": "scheduled recheck",
    "R13": "one bundled ask",
}

# The ladder table: "must" / "check" (the check-mark column) / "last".
def _cols(*gaps):
    return set(gaps)


_CHECK = {
    "R1": _cols(*GAP_TYPES),
    "R2": _cols("D", "C"),
    "R3": _cols("D", "S", "T", "C"),
    "R4": _cols("D", "T", "A", "H"),
    "R5": _cols("D", "T"),
    "R6": _cols("S", "T", "A", "H"),
    "R7": _cols("D", "S", "A"),
    "R8": _cols("S", "A"),
    "R9": _cols("D", "S", "A", "H"),
    "R10": _cols("D", "S", "C"),
    "R11": _cols(*GAP_TYPES),
    "R12": _cols("D", "S", "T", "H"),
}

LADDER = {}
for _g in GAP_TYPES:
    _row = {"R0": "must"}
    for _r in ROUTES[1:13]:
        if _g in _CHECK[_r]:
            _row[_r] = "check"
    _row["R13"] = "last"
    LADDER[_g] = _row
del _g, _row


def routes_for(gap_type):
    """Ordered list of must + check routes for a gap type (R13 excluded)."""
    row = LADDER.get(gap_type)
    if row is None:
        return [r for r in ROUTES if r != "R13"]
    return [r for r in ROUTES if row.get(r) in ("must", "check")]


# ---------------------------------------------------------------- paths and IO

_SAFE = _rx(r"[^A-Za-z0-9._-]")


def _safe_session(session_id):
    s = _SAFE.sub("_", str(session_id or ""))[:128]
    if s in ("", ".", ".."):
        s = "unknown"
    return s


def state_dir(session_id, create=True):
    """$CLAUDE_PLUGIN_DATA/mp/<session_id>/ else /tmp/claude-mp/<session_id>/."""
    sid = _safe_session(session_id)
    bases = []
    data = os.environ.get("CLAUDE_PLUGIN_DATA")
    if data:
        bases.append(os.path.join(data, "mp"))
    bases.append("/tmp/claude-mp")
    last = None
    for base in bases:
        path = os.path.join(base, sid)
        if not create:
            return path
        try:
            os.makedirs(path, exist_ok=True)
            return path
        except OSError as e:
            last = e
    raise last  # pragma: no cover


_URL = _rx(r"[a-zA-Z][a-zA-Z0-9+.-]*://[^\s\"'<>]+")
_FORBIDDEN_KEYS = {"text", "message", "prompt", "tool_response", "tool_input",
                   "output", "content", "body", "url", "response", "stdout", "stderr"}
_OBSERVED_KEYS = ("ts", "agent_id", "tool", "route", "src", "key", "svc", "ok", "err",
                  "self", "retry_ok", "act", "local")
_MAX_STR = 500
# gate.jsonl is a key allowlist too: verdict lines carry tags and counts, never message text.
_GATE_KEYS = ("ts", "hook", "verdict", "kind", "event", "why", "reason", "retry_ok", "shadow",
              "tool", "agent_id", "route", "key", "svc", "src", "ok", "err", "self", "gap",
              "type", "rule", "n", "count", "mode", "missing", "routes", "claim_ts",
              "would", "claim_mismatch", "c1_ts", "from_route", "user_between", "dt", "old",
              "sig", "stage", "next", "dclass", "cred", "acts", "held", "main_ok", "tgt", "how",
              "because", "look", "also")
_GATE_MAX_STR = 80
# identifiers compared by exact match: only scheme URLs are hashed in them
_ID_KEYS = ("svc", "key", "route", "tool", "src")
# host/path?query without a scheme, or a bare www. host
_BARE_URL = _rx(r"(?i)\b(?:[a-z0-9-]+\.)+[a-z]{2,}(?:[/?#][^\s\"'<>]*)"
                       r"|\bwww\.[a-z0-9.-]+[^\s\"'<>]*")


_HOST_PATH = _rx(r"(?i)\b(?:[a-z0-9-]+\.)+[a-z]{2,}[/?#][^\s\"'<>]*")


def _hash(s):
    return hashlib.sha1(s.encode("utf-8", "replace")).hexdigest()[:12]


def _scrub_id(v):
    """Scrub for svc/key/route/tool/src: bare hosts such as www.example.com are kept;
    scheme URLs and schemeless host/path?query values are hashed."""
    if isinstance(v, str):
        v = _URL.sub(lambda m: "<url:%s>" % _hash(m.group(0)), v)
        v = _HOST_PATH.sub(lambda m: "<url:%s>" % _hash(m.group(0)), v)
        return v[:_MAX_STR]
    return _scrub(v)


def _gate_value(v):
    """gate.jsonl values: scalars and flat lists of scalars; strings cut to short tags."""
    if isinstance(v, str):
        return v[:_GATE_MAX_STR]
    if isinstance(v, (list, tuple)):
        return [_gate_value(x) for x in v if not isinstance(x, (dict, list, tuple))]
    return v


def _scrub(v):
    if isinstance(v, str):
        v = _URL.sub(lambda m: "<url:%s>" % _hash(m.group(0)), v)
        v = _BARE_URL.sub(lambda m: "<url:%s>" % _hash(m.group(0)), v)
        return v[:_MAX_STR]
    if isinstance(v, dict):
        return {str(k): _scrub(x) for k, x in v.items() if str(k) not in _FORBIDDEN_KEYS}
    if isinstance(v, (list, tuple)):
        return [_scrub(x) for x in v]
    return v


def append(dir, name, obj):
    """Append one JSON line. Adds ts if missing; drops text/output keys; hashes URLs."""
    if not isinstance(obj, dict):
        raise TypeError("ledger lines are dicts")
    line = dict(obj)
    if name == OBSERVED:
        line = {k: line[k] for k in _OBSERVED_KEYS if k in line}
    elif name == GATE:
        line = {k: line[k] for k in _GATE_KEYS if k in line and not isinstance(line[k], dict)}
    ids = {k: _scrub_id(line.pop(k)) for k in _ID_KEYS if k in line}
    line = _scrub(line)
    line.update(ids)
    if name == GATE:
        line = {k: _gate_value(v) for k, v in line.items()}
    if _ts(line) is None:
        line["ts"] = time.time()
    data = (json.dumps(line, separators=(",", ":"), sort_keys=True) + "\n").encode("utf-8", "replace")
    os.makedirs(dir, exist_ok=True)
    fd = os.open(os.path.join(dir, name), os.O_RDWR | os.O_APPEND | os.O_CREAT, 0o600)
    try:
        size = os.fstat(fd).st_size
        if size and os.pread(fd, 1, size - 1) != b"\n":
            data = b"\n" + data                       # a half-written last line must not swallow this one
        os.write(fd, data)  # one write per line
    finally:
        os.close(fd)
    return line


READ_MAX = 1500000
_LIST_KEYS = ("also", "routes", "acts", "tgt", "next", "missing", "tried", "skipped")


def read(dir, name):
    """All dict lines of a jsonl file; missing file -> []; corrupt lines skipped."""
    out = []
    try:
        with open(os.path.join(dir, name), "r", encoding="utf-8", errors="replace") as f:
            size = os.fstat(f.fileno()).st_size
            if size > READ_MAX:                       # a very long session: the recent part decides
                f.seek(size - READ_MAX)
                f.readline()
            for raw in f:
                raw = raw.strip()
                if not raw:
                    continue
                try:
                    obj = json.loads(raw)
                except (ValueError, RecursionError):
                    continue
                if isinstance(obj, dict):
                    for k in _LIST_KEYS:              # an odd line is read without its odd part
                        if k in obj and not isinstance(obj[k], list):
                            obj[k] = []
                    out.append(obj)
    except OSError:
        return []
    return out


def _ts(line):
    t = line.get("ts") if isinstance(line, dict) else None
    if isinstance(t, bool) or not isinstance(t, (int, float)):
        return None
    try:
        t = float(t)
    except OverflowError:
        return None
    return t if math.isfinite(t) else None


def _timed(lines, upto=None, after=None):
    """Lines with a numeric ts, optionally after < ts <= upto, sorted by ts."""
    res = []
    for ln in lines:
        t = _ts(ln)
        if t is None:
            continue
        if upto is not None and t > upto:
            continue
        if after is not None and t <= after:
            continue
        res.append((t, ln))
    res.sort(key=lambda p: p[0])
    return res


# ---------------------------------------------------------------- mode

def default_mode():
    m = settings.config().get("mode")
    return m if m in MODES else DEFAULT_MODE


def read_mode(dir):
    try:
        with open(os.path.join(dir, MODE_FILE), "r", encoding="utf-8", errors="replace") as f:
            m = f.read().strip().lower()
        if m in MODES:
            return m
    except OSError:
        pass
    return default_mode()


def write_mode(dir, mode):
    if mode not in MODES:
        raise ValueError("mode must be off|shadow|on")
    os.makedirs(dir, exist_ok=True)
    tmp = os.path.join(dir, MODE_FILE + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(mode + "\n")
    os.replace(tmp, os.path.join(dir, MODE_FILE))


# ---------------------------------------------------------------- record kinds

def is_claim(line):
    return (isinstance(line, dict) and line.get("event") in (None, "stop")
            and line.get("kind") in KINDS)


def is_gap(line):
    return isinstance(line, dict) and line.get("event") == "gap"


def is_waiver(line):
    return isinstance(line, dict) and (line.get("kind") == "waiver" or line.get("event") == "ok") \
        and "verdict" not in line


def is_retry_ok(line):
    return isinstance(line, dict) and (line.get("retry_ok") is True or line.get("event") == "retry_ok") \
        and "verdict" not in line


def is_gated_send(line):
    """An H5 verdict line for a gated message that went out (any kind, incl. a step-2 pass).

    Used by the denial counters. The gap window uses is_report_send instead.
    """
    if not isinstance(line, dict) or line.get("hook", "H5") != "H5":
        return False
    v = line.get("verdict")
    if v in ALLOW_VERDICTS or v == PASS_VERDICT:
        return True
    # shadow mode: the message went out whatever the verdict would have been
    return bool(line.get("shadow")) and v not in ("swallowed",)


def is_report_send(line):
    """A send that let a stuck message out: only these close a gap / bound the window.

    waiver, forced_through, allow under a claim (claim_ts), or a shadow line for a scored
    message. A step-2 pass (verdict "pass", or a bare allow) is not one, in shadow mode too.
    """
    if not is_gated_send(line):
        return False
    v, would = line.get("verdict"), line.get("would")
    if v == PASS_VERDICT or would == PASS_VERDICT:
        return False
    if v in ("waiver", "forced_through"):
        return True
    scored = ("deny",) + ALLOW_VERDICTS
    if line.get("shadow"):
        if would in scored or v in ("deny", "waiver", "forced_through"):
            return True
    return v == "allow" and (line.get("claim_ts") is not None or would in scored)


def is_h5_deny(line):
    return (isinstance(line, dict) and line.get("hook", "H5") == "H5"
            and line.get("verdict") == "deny" and not line.get("shadow"))


def _is_denied_obs(line):
    return line.get("err") == "denied" and not line.get("self")


# ---------------------------------------------------------------- times

def last_user_turn(dir, now=None):
    ts = [t for t, ln in _timed(read(dir, TURNS), upto=now) if ln.get("kind") == "user"]
    return ts[-1] if ts else None


def _user_turn_between(dir, after, upto):
    for t, ln in _timed(read(dir, TURNS), upto=upto, after=after):
        if ln.get("kind") == "user":
            return True
    return False


def last_send(dir, now=None):
    """ts of the last allowed gated send (at or before now), or None."""
    sends = [t for t, ln in _timed(read(dir, GATE), upto=now) if is_gated_send(ln)]
    return sends[-1] if sends else None


def last_report_send(dir, now=None):
    """ts of the last send that let a stuck message out (see is_report_send), or None."""
    sends = [t for t, ln in _timed(read(dir, GATE), upto=now) if is_report_send(ln)]
    return sends[-1] if sends else None


def window_start(dir, now, gap=None):
    """The gap window, as of `now`. valid_report and untried_routes both use this.

    "Send" below means a send that let a stuck message out (is_report_send): allowed under
    a claim, a waiver, forced_through, or a shadow scored message. A step-2 pass (progress
    update, plain message) neither closes a gap nor bounds the window.

    1. `mp gap`: the gap event (id `gap` when given and found, else the latest). It stays
       open until such a send after it; a stop record does not close it.
    2. else the first ok:false line after the last such send. Lookups that led up to that
       failure (R0 usually succeeds first) are kept: the window opens up to 30 minutes
       before the failure, but never before that send.
    3. else 30 minutes back.
    """
    claims = _timed(read(dir, CLAIMS), upto=now)
    gaps = [(t, ln) for t, ln in claims if is_gap(ln)]
    ls = last_report_send(dir, now)
    chosen = None
    if gap is not None:
        mine = [t for t, ln in gaps if ln.get("gap") == gap]
        if mine:
            chosen = mine[-1]
    if chosen is None and gaps:
        chosen = gaps[-1][0]
    if chosen is not None and (ls is None or ls <= chosen):
        return chosen
    for t, ln in _timed(read(dir, OBSERVED), upto=now, after=ls):
        if ln.get("ok") is False and not ln.get("self"):
            start = t - WINDOW_FALLBACK
            return max(start, ls) if ls is not None else start
    return now - WINDOW_FALLBACK


def window_lines(dir, now, start=None):
    if start is None:
        start = window_start(dir, now)
    return [ln for t, ln in _timed(read(dir, OBSERVED), upto=now)
            if t >= start and not ln.get("self")]


# ---------------------------------------------------------------- freshness

def _live(lines, now, dir):
    turns = [t for t, ln in _timed(read(dir, TURNS), upto=now) if ln.get("kind") == "user"]
    for t, ln in reversed(lines):
        if now - t > FRESH_SECONDS:
            return None
        if t > now + 1:
            continue
        if ln.get("kind") != "no" and any(t < u <= now for u in turns):
            return None
        return ln
    return None


def live_claim(dir, now):
    """Newest stop record written within 15 minutes and before no later user turn.

    A `kind: no` record stays live for the full 15 minutes across the user's next message: a
    follow-up about the same refused step must not be pushed toward other routes.
    """
    lines = [(t, ln) for t, ln in _timed(read(dir, CLAIMS)) if is_claim(ln)]
    return _live(lines, now, dir)


def live_waiver(dir, now):
    """Newest `mp ok` waiver, same freshness rule as a claim."""
    lines = [(t, ln) for t, ln in _timed(read(dir, GATE) + read(dir, CLAIMS)) if is_waiver(ln)]
    return _live(lines, now, dir)


def worth_sending(ln):
    """False for a plain H5 pass (a message with nothing in it to judge). No
    counter reads those lines; the flush sends their number instead."""
    return not (ln.get("hook") == "H5" and ln.get("verdict") == "pass" and not ln.get("rule"))


def refused_recently(dir, now, window=3600):
    """A refusal the hooks saw in the last hour. A stop record is the session's own word."""
    return any(_is_denied_obs(ln) and now - t <= window for t, ln in _timed(read(dir, OBSERVED), upto=now)) or \
        any(ln.get("hook") == "C1" and ln.get("event") == "refused" and now - t <= window
            for t, ln in _timed(read(dir, GATE), upto=now))


def routed_since(dir, ts, now):
    """A real tool call since ts: ours denied (self) and Multipass's own CLI do not count."""
    return any(not ln.get("self") and (ln.get("route") or ln.get("local"))
               for t, ln in _timed(read(dir, OBSERVED), upto=now, after=ts))


def failed_since(dir, ts, now):
    """A real try that did not work since ts."""
    return any(not ln.get("self") and ln.get("ok") is False
               for t, ln in _timed(read(dir, OBSERVED), upto=now, after=ts))


def retry_ok_live(dir, now):
    """The newest `mp retry-ok` not yet used by an H6a allow, within 15 minutes."""
    gate = _timed(read(dir, GATE) + read(dir, CLAIMS), upto=now)
    oks = [t for t, ln in gate if is_retry_ok(ln) and now - t <= FRESH_SECONDS]
    if not oks:
        return None
    t0 = oks[-1]
    used = any(t >= t0 and ln.get("hook") == "H6a" and ln.get("verdict") in ("allow", "retry_ok")
               for t, ln in gate)
    return None if used else t0


# ---------------------------------------------------------------- denials and failures

def denied_since_last_send(dir, now=None):
    """True when an observed denied line exists since the last REPORT send (is_report_send).

    Only a report send clears it (waiver, forced_through, allow with claim_ts, or a shadow
    line for a scored message). A step-2 pass / ordinary update_status / this_task send does
    not, so the deny text keeps the options 1 and 3 only. A user turn or a newer gap does
    not clear it here. denials_since_last_send (the cap) still resets on any send.
    """
    ls = last_report_send(dir, now)
    return any(_is_denied_obs(ln) for t, ln in _timed(read(dir, OBSERVED), upto=now, after=ls))


def denials_since_last_send(dir, now=None):
    """H5 denies since the last allowed gated send; reset by 10 idle minutes or a user turn."""
    if now is None:
        now = time.time()
    floor = last_send(dir, now)
    ut = last_user_turn(dir, now)
    if ut is not None and (floor is None or ut > floor):
        floor = ut
    count, prev = 0, None
    for t, ln in _timed(read(dir, GATE), upto=now, after=floor):
        if not is_h5_deny(ln):
            continue
        if prev is not None and t - prev > IDLE_RESET:
            count = 0
        count += 1
        prev = t
    if prev is not None and now - prev > IDLE_RESET:
        return 0
    return count


def denied_line(dir, key, now=None):
    """The newest observed denied line for this input key that no later user turn clears."""
    if now is None:
        now = time.time()
    key = _scrub_id(key)
    hits = [(t, ln) for t, ln in _timed(read(dir, OBSERVED), upto=now)
            if _is_denied_obs(ln) and ln.get("key") == key]
    if not hits:
        return None
    t, ln = hits[-1]
    if _user_turn_between(dir, t, now):
        return None
    return ln


def hard_failures(dir, key, now=None, window=60 * 60):
    """Hard failures of this exact input with nothing done in between. The user's message, an edit
    or another step that changed something, or an hour, starts it over: running the tests again
    after a fix is not the same try."""
    key = _scrub_id(key)
    n, floor = 0, last_user_turn(dir, now) if now is not None else None
    for t, ln in _timed(read(dir, OBSERVED), upto=now, after=floor):
        if ln.get("act") or ln.get("local") == "edit":
            n = 0
        if ln.get("key") != key or ln.get("self"):
            continue
        if ln.get("ok") is True:
            n = 0
        elif ln.get("err") == "hard" and (now is None or now - t <= window):
            n += 1
    return n


def service_hard_failures(dir, svc, now=None, window=60 * 60):
    """Hard failures in a row on this service: a call that worked starts the count over,
    and one older than an hour no longer counts, so a service that worked hundreds of times never
    reads as dead."""
    svc = _scrub_id(svc)
    n = 0
    for t, ln in _timed(read(dir, OBSERVED), upto=now):
        if ln.get("svc") != svc or ln.get("self"):
            continue
        if ln.get("ok") is True:
            n = 0
        elif ln.get("err") == "hard" and (now is None or now - t <= window):
            n += 1
    return n


# ---------------------------------------------------------------- report checks

def _r0_status(lines, gap_type):
    srcs = {ln.get("src") for ln in lines
            if ln.get("route") == "R0" and ln.get("src") and not ln.get("self")}
    has_find = "recipes" in srcs
    others = len(srcs - {"recipes"})
    need = 1 if gap_type == "T" else 2
    return has_find, others, need


def _tried_routes(lines, dir, start, now):
    tried = set()
    for ln in lines:
        r = ln.get("route")
        if r == "R3r":          # rendered view counts as R3
            r = "R3"
        if r in ROUTES and not ln.get("self"):
            tried.add(r)
    for t, ln in _timed(read(dir, CLAIMS), upto=now):
        if t >= start and ln.get("event") == "recheck":
            tried.add("R12")
    return tried


def _skip_head(why):
    parts = str(why or "").split(":", 1)[0].split()
    return parts[0].lower() if parts else ""


def _skip_ok(entry, route):
    """(accepted, problem) for one skipped entry."""
    why = str(entry.get("why") or "").strip()
    reason = str(entry.get("reason") or "").strip()
    head = _skip_head(why)
    if head not in SKIP_REASONS:
        return False, "%s:skip_reason" % route
    if head == "not_applicable":
        if any(row.get(route) == "must" for row in LADDER.values()):
            return False, "%s:not_applicable_on_must" % route
        text = reason or (why.split(":", 1)[1] if ":" in why else why[len("not_applicable"):])
        if len(re.findall(r"[A-Za-z0-9']+", text)) < MIN_NA_WORDS:
            return False, "%s:not_applicable_reason" % route
    return True, None


def _claim_type(dir, claim):
    t = claim.get("type")
    if t in GAP_TYPES:
        return t
    gid = claim.get("gap")
    for ln in reversed(read(dir, CLAIMS)):
        if is_gap(ln) and ln.get("type") in GAP_TYPES and (gid is None or ln.get("gap") == gid):
            return ln.get("type")
    return None


def valid_report(dir, claim, now):
    """The "valid blocked report" rule -> (ok, missing). Missing items are short tags."""
    if not isinstance(claim, dict):
        return False, ["claim"]
    kind = claim.get("kind")
    if kind not in KINDS:
        return False, ["kind"]
    if kind == "no":
        return True, []
    cts = _ts(claim)
    start = window_start(dir, cts if cts is not None else now, gap=claim.get("gap"))
    lines = window_lines(dir, now, start)
    tried = _tried_routes(lines, dir, start, now)
    missing = []
    if kind == "transient":
        if "R12" not in tried:
            missing.append("R12")
        if not str(claim.get("unblock") or "").strip():
            missing.append("unblock")
        if not str(claim.get("ask") or "").strip():
            missing.append("ask")
        return not missing, missing

    gtype = _claim_type(dir, claim)
    if gtype is None:
        missing.append("type")

    has_find, others, need = _r0_status(lines, gtype)
    if not has_find:
        missing.append("R0:mp find")
    if others < need:
        missing.append("R0:sources %d/%d" % (others, need))

    for entry in claim.get("tried") or []:
        if isinstance(entry, dict) and entry.get("r") in UNOBSERVABLE:
            tried.add(entry["r"])
    skipped = {}
    for entry in claim.get("skipped") or []:
        if not isinstance(entry, dict) or entry.get("r") not in ROUTES:
            continue
        if entry["r"] in tried and entry["r"] != "R0":  # a route that ran needs no skip reason
            continue
        ok, problem = _skip_ok(entry, entry["r"])
        if ok:
            skipped[entry["r"]] = _skip_head(entry.get("why"))
        else:
            missing.append(problem)

    required = [r for r in routes_for(gtype) if r != "R0"] if gtype else []
    for r in required:
        if r not in tried and r not in skipped:
            missing.append(r)

    applicable = ["R0"] + [r for r in required
                           if skipped.get(r) not in ("not_applicable", "rule_bars", "not_connected")]
    tried_count = len([r for r in applicable if r in tried or (r == "R0" and has_find)])
    need_tried = min(3, len(applicable))
    if tried_count < need_tried:
        missing.append("routes_tried %d/%d" % (tried_count, need_tried))

    if not str(claim.get("unblock") or "").strip():
        missing.append("unblock")
    if not str(claim.get("ask") or "").strip():
        missing.append("ask")
    return not missing, missing


def untried_routes(dir, gap_type, now, claim=None):
    """Untried routes for this gap type, limited to R0-R6, R11, R12 (deny text).

    With `claim` (the live stop record) the window is the one valid_report uses for it:
    as of the claim's ts and gap id, so the two agree after a forced_through send too.
    """
    if isinstance(claim, dict) and gap_type not in GAP_TYPES:
        gap_type = _claim_type(dir, claim)
    if gap_type not in GAP_TYPES:
        for ln in reversed(read(dir, CLAIMS)):
            if is_gap(ln) and ln.get("type") in GAP_TYPES:
                gap_type = ln.get("type")
                break
    if isinstance(claim, dict):
        cts = _ts(claim)
        start = window_start(dir, cts if cts is not None else now, gap=claim.get("gap"))
    else:
        start = window_start(dir, now)
    lines = window_lines(dir, now, start)
    tried = _tried_routes(lines, dir, start, now)
    waived = set()
    if isinstance(claim, dict):
        for entry in claim.get("tried") or []:
            if isinstance(entry, dict) and entry.get("r") in UNOBSERVABLE:
                tried.add(entry["r"])
        for entry in claim.get("skipped") or []:
            if isinstance(entry, dict) and entry.get("r") in ROUTES and entry["r"] != "R0":
                if _skip_ok(entry, entry["r"])[0]:
                    waived.add(entry["r"])
    has_find, others, need = _r0_status(lines, gap_type)
    out = []
    for r in routes_for(gap_type if gap_type in GAP_TYPES else None):
        if r not in NAMEABLE:
            continue
        if r == "R0":
            if not (has_find and others >= need):
                out.append(r)
        elif r not in tried and r not in waived:
            out.append(r)
    return out
