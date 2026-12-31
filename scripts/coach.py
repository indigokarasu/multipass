"""Multipass coach: push for the next rung at the moment a tool call fails.

The gate in gate.py judges messages. This module acts earlier, on the failure itself:

  C1  failed  PostToolUseFailure (transient / hard), a PostToolUse whose result is a failed remote
              command or an error result, or a soft failure (success:false, an error key).
              Injects additionalContext: the kind of failure, the next rung in the repair order,
              matching recipes, untried routes, where to look for more. Active in shadow and on (never
              in off). Never blocks anything.
      repeat  the identical call failed again: says so once and names the next rung.
  C1  check_only / saved   a non-zero exit that only says "no match" or "not there", or
              a result too long for the reply that was saved to a file: the call worked, so it is
              logged and nothing is said.
  C2  retried  the same call, or the same tool on the same service, worked.
      cleared  a different call worked ON THE SAME THING (a shared path, address or id). Only this
              counts as a fix: it logs whether a user turn came in between (cleared_without_user is
              the metric) and credits a recipe that was shown and whose own steps the call used.
      moved   the same kind of call worked on something else: the failure is no longer open, and
              nothing is credited: an unrelated script does not "fix" a failed `wc`.
  refused     a refusal (or a human-check / login-wall page) is never coached toward another
              route: the context says stop.

Repair order: sharper retry -> another route ->
split -> prerequisite first -> escalate. The rung is the number of distinct failed calls since
the last user turn or clear. Five rungs with nothing cleared means escalate.

Recipes come from the shipped file (recipes/index.jsonl), the user's own files (settings.py), what
earlier sessions on this machine saved, and this session's `mp recipe add`. In a match, tools weigh 2,
an error regex 3, keywords 1 each, with at least min(2, n) keyword hits unless a tool or the
error regex matched. At most MAX_RECIPES per failure, each shown once per session. Trust tiers
are: trial until verified 3 times, then trusted; suspect
and stale recipes are marked; retired ones are never shown.

Gate lines carry tags, counts and ids only; recipe ids are the only names logged.
"""
import datetime
import hashlib
import json
import os
import re
from lazyre import rx as _rx

import denial as D
import ledger as L
import outcome as O
import repair as P
import routes as R
import settings

COACH_MAX = 1400
SVC_COOLDOWN = 5 * 60          # a second failure on a service this soon gets the short form
CLEAR_WINDOW = 45 * 60         # a success this long after a coach can count as its fix
STOP_WINDOW = 2 * 60 * 60      # the Stop hook looks back this far within the turn
MAX_RECIPES = 3
SUGGEST_MAX = 3                # a route named this many times and still untried is dropped
TRUSTED_AT = 3                 # verified this many times (and active) -> trusted
STALE_DAYS = 30
RECIPES_FILE = "recipes.jsonl"
SHARED_FILE = "shared-recipes.jsonl"

_TOKEN = _rx(r"[a-z][a-z0-9-]{2,}")
_STOP = {
    "the", "and", "for", "with", "this", "that", "from", "mcp", "true", "false", "null", "none",
    "root", "home", "user", "tmp", "var", "lib", "bin", "usr", "python3", "python", "command",
    "result", "exit", "code", "error", "failed", "tool", "input", "json", "text", "http", "https",
    "www", "com", "not", "you", "your", "was", "has", "have", "are", "can", "cannot", "could",
}
# Results that read as a failure although the tool call itself succeeded.
_SHELL_EXIT = _rx(r'^\s*(?:\{\s*"result"\s*:\s*")?exit (-?\d+)\b')
_ERROR_HEAD = _rx(r"^\s*(?:\{\s*\"(?:error|result)\"\s*:\s*\")?(?:error|fatal)\b[:\s]", re.I)
_FAIL_EVENTS = ("failed", "repeat")


# ---------------------------------------------------------------- recipe sources

def _read_jsonl(path):
    out = []
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            for raw in f:
                raw = raw.strip()
                if not raw:
                    continue
                try:
                    obj = json.loads(raw)
                except ValueError:
                    continue
                if isinstance(obj, dict):
                    out.append(obj)
    except OSError:
        pass
    return out


def recipes(d):
    """The shipped recipes, the user's own files, what earlier sessions on this machine saved and
    this session's; later ids replace earlier ones, and a retired one takes the id out."""
    files = [os.path.join(settings.plugin_root(), "recipes", "index.jsonl")] + settings.recipe_files()
    shared = shared_path(d)
    files += ([shared] if shared else []) + [os.path.join(d, RECIPES_FILE)]
    rows = {}
    for path in files:
        for r in _read_jsonl(path):
            rid = r.get("id")
            if not isinstance(rid, str) or not rid:
                continue
            if r.get("status", "active") == "retired":
                rows.pop(rid, None)
            else:
                rows[rid] = r
    return list(rows.values())


def shared_path(d):
    """The file next to the session folders that keeps saved recipes for the next session, or None
    when d is not one of the hooks' own session folders."""
    base = os.path.dirname(os.path.abspath(d))
    return os.path.join(base, SHARED_FILE) if os.path.basename(base) in ("mp", "claude-mp") else None


SHARED_MAX = 400


def save_recipe(d, rec):
    """Append a recipe to this session's file and to the one the next sessions read."""
    line = json.dumps(rec, ensure_ascii=False, separators=(",", ":")) + "\n"
    os.makedirs(d, exist_ok=True)
    with open(os.path.join(d, RECIPES_FILE), "a", encoding="utf-8") as f:
        f.write(line)
    path = shared_path(d)
    if not path:
        return
    try:
        rows = _read_jsonl(path)
        if len(rows) < SHARED_MAX:
            with open(path, "a", encoding="utf-8") as f:
                f.write(line)
            return
        last = {r.get("id"): r for r in rows + [rec]}  # one line per recipe, the newest kept
        tmp = "%s.%d.tmp" % (path, os.getpid())
        with open(tmp, "w", encoding="utf-8") as f:
            for r in list(last.values())[-SHARED_MAX // 2:]:
                f.write(json.dumps(r, ensure_ascii=False, separators=(",", ":")) + "\n")
        os.replace(tmp, path)
    except OSError:
        pass                                          # this session still has it


# ---------------------------------------------------------------- the shared store on a server

def store_find(d):
    """How to ask the shared store on the user's own server, or "" when there is none that we know
    of: named in the settings, or already used in this session."""
    path = settings.store()
    if not path and store_seen(d):
        path = settings.DEFAULT_STORE
    return "%s find" % path if path else ""


def store_seen(d):
    return any(ln.get("src") == "recipes" and ln.get("tool") != "mp" and ln.get("ok") is True
               for ln in L.read(d, L.OBSERVED))


def find_text(d):
    far = store_find(d)
    return "`mp find \"<words>\"`" + (" and, on your server, `%s \"<words>\"`" % far if far else "")


_ABSORB = ("id", "goal", "keywords", "gap_type", "route", "steps", "dead_ends", "tools", "error_regex", "needs_yes",
           "status", "verified_at", "verified_count", "fail_count", "intent")


def absorb(d, payload):
    """Recipes that a look-up in the shared store returned are kept for this session, so that the next
    failure shows them without another look-up. They came from the store: never sent back to it."""
    tool = payload.get("tool_name") or ""
    if not O.is_remote_shell(tool) or R.src_class(tool, payload.get("tool_input")) != "recipes":
        return 0
    text = O.shell_result(_full_text(payload.get("tool_response"), head=200000, tail=0))[1]
    try:
        hits = json.loads(text.strip() or "{}").get("hits")
    except (ValueError, AttributeError):
        return 0
    have = {r.get("id") for r in recipes(d)}
    n = 0
    for h in hits if isinstance(hits, list) else []:
        if not isinstance(h, dict) or h.get("src") != "recipe" or h.get("status", "active") not in ("active", "suspect") \
                or not isinstance(h.get("id"), str) or h["id"] in have:
            continue
        rec = {k: h[k] for k in _ABSORB if k in h}
        if not rec.get("keywords"):                    # an older store leaves them out
            words = _TOKEN.findall((h["id"].replace("-", " ") + " " + str(h.get("goal") or "")).lower())
            rec["keywords"] = [w for w in dict.fromkeys(words) if w not in _STOP][:12]
        rec.update(saved_ts=0, from_store=True)
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, RECIPES_FILE), "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False, separators=(",", ":")) + "\n")
        have.add(rec["id"])
        n += 1
    return n


def _days_old(datestr, now):
    try:
        then = datetime.datetime.strptime(str(datestr)[:10], "%Y-%m-%d")
    except ValueError:
        return None
    return (datetime.datetime.fromtimestamp(now, datetime.timezone.utc).replace(tzinfo=None) - then).days


def _int(v):
    return int(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and abs(v) < 1e9 else 0


def tier(r, now=None):
    """trusted | trial | suspect, plus a stale flag (verified longer ago than STALE_DAYS)."""
    st = r.get("status", "active")
    if st == "suspect":
        t = "suspect"
    elif st == "draft":                            # saved on its own, one win so far
        t = "draft"
    elif _int(r.get("verified_count")) >= TRUSTED_AT and _int(r.get("fail_count")) == 0:
        t = "trusted"
    else:
        t = "trial"
    stale = False
    if now is not None and r.get("verified_at"):
        age = _days_old(r.get("verified_at"), now)
        stale = age is not None and age > STALE_DAYS
    return t, stale


def _strings(obj, out, budget=4000):
    if sum(len(s) for s in out) > budget:
        return
    if isinstance(obj, str):
        out.append(obj[:1000])
    elif isinstance(obj, dict):
        for v in obj.values():
            _strings(v, out, budget)
    elif isinstance(obj, (list, tuple)):
        for v in obj:
            _strings(v, out, budget)


_BODY_KEYS = {"content", "new_str", "old_str", "new_string", "old_string", "text", "body",
              "message", "payload", "card", "data", "html", "markdown", "patch"}
RETRY_WINDOW = 10 * 60         # the same tool working this soon after its failure is the retry


def words_of(payload, err_text=""):
    """Lower-case tokens from the tool name, its input and the error, for recipe matching.
    Free-text fields (file content, a message body, an edit's old/new text) are left out: they
    are what the call carries, not what it is trying to do."""
    tool = payload.get("tool_name") or ""
    ti = payload.get("tool_input")
    if O.is_shell(tool):
        # the programs run and their plain arguments, not the tool's own name (a server's name alone
        # would make one recipe fit every failure on it) and not heredoc text or searched-for words.
        parts = []
        cmd = ti.get("command") if isinstance(ti, dict) and isinstance(ti.get("command"), str) else ""
        for prog, args in O.simple_commands(cmd):
            parts.append(prog)
            if prog not in O._LOOK_PROGS and prog != "ssh" and not O.inline_code(prog, args):
                parts += [a for a in args[:12] if len(a) <= 80]
    else:
        parts = [tool.replace("__", " ").replace("_", " ")]
        if isinstance(ti, dict):
            ti = {k: v for k, v in ti.items() if str(k).lower() not in _BODY_KEYS}
        _strings(ti, parts)
    parts.append(err_text or "")
    toks = set()
    for p in parts:
        for t in _TOKEN.findall(p.lower()):
            if t not in _STOP:
                toks.add(t)
            if "-" in t:                               # heif-convert -> heif, convert
                toks.update(x for x in t.split("-") if len(x) >= 3 and x not in _STOP)
    return toks


def _tool_hit(r, tool):
    names = [str(x) for x in (r.get("tools") or []) if isinstance(x, str)]
    if not names or not tool:
        return False
    short = tool.split("__")[-1]
    return any(n == tool or n == short for n in names)


def _err_hit(r, err_text):
    rx = r.get("error_regex")
    if not isinstance(rx, str) or not rx or not err_text:
        return False
    try:
        return re.search(rx, err_text, re.I) is not None
    except re.error:
        return False


def match(d, toks, limit=MAX_RECIPES, tool="", err_text="", skip=(), now=None, kind=""):
    """Best recipes: 2*tool + 3*error regex + keyword hits (+1 trusted, -1 stale/suspect).
    Needs min(2, n) keyword hits, or one keyword hit plus a tool or error-regex match."""
    scored = []
    for r in recipes(d):
        if r.get("id") in skip:
            continue
        kws = {str(k).lower() for k in (r.get("keywords") or []) if isinstance(k, str)}
        kw_hits = len(kws & toks)
        th, eh = _tool_hit(r, tool), _err_hit(r, err_text)
        if r.get("auto") and kind and "%s:%s" % (_short(tool), kind) in (r.get("dead_ends") or []):
            eh = True                                  # saved from this very kind of failure
        need = min(2, len(kws)) if kws else 1
        named = th and not O.is_shell(tool)         # "it was a shell call" says nothing
        if not (kw_hits >= need or (kw_hits >= 1 and (named or eh)) or (th and eh)):
            continue
        goal = set(_TOKEN.findall(str(r.get("goal") or "").lower())) - _STOP
        t, stale = tier(r, now)
        s = 2 * th + 3 * eh + 2 * kw_hits + len(goal & toks)
        s += 1 if t == "trusted" else -1 if t in ("suspect", "draft") else 0
        s -= 1 if stale else 0
        scored.append((s, r))
    scored.sort(key=lambda p: (-p[0], str(p[1].get("id"))))
    return [r for _, r in scored[:limit]]


# ---------------------------------------------------------------- failure-looking results

def _full_text(resp, head=2000, tail=8000):
    """All text of a result, its middle cut when long: an error usually stands at the end."""
    out, stack = [], [resp]
    while stack:
        v = stack.pop(0)
        if isinstance(v, str):
            out.append(v)
        elif isinstance(v, dict):
            stack[:0] = list(v.values())
        elif isinstance(v, (list, tuple)):
            stack[:0] = list(v)
    t = "\n".join(out)
    return t if len(t) <= head + tail else t[:head] + "\n…\n" + t[-tail:]


def worked_anyway(payload, text):
    """"saved", "check_only", "check_after" or None. A call that reads as a failure although
    it did its job: a result saved to a file, or a last step that only looked and found nothing
    (check_after: an earlier step did something, and its own result is not known)."""
    if O.saved_to_file(text):
        return "saved"
    tool = payload.get("tool_name") or ""
    if O.is_shell(tool) and not R.says_no(text):
        ti = payload.get("tool_input") if isinstance(payload.get("tool_input"), dict) else {}
        code, out = O.shell_result(text)
        if code is not None:
            return {"look": "check_only", "after": "check_after"}.get(O.check_only(ti.get("command"), code, out))
    return None


CHECK_AFTER = ("Multipass: the last step only looked and found nothing (exit %s), so this may be fine. Earlier "
               "steps also did something, and their own result is hidden: check that they did it.")


def worked_text(how, text):
    return CHECK_AFTER % O.shell_result(text)[0] if how == "check_after" else None


def note_worked(d, payload, now, how):
    tool = payload.get("tool_name") or ""
    ti = payload.get("tool_input") if isinstance(payload.get("tool_input"), dict) else {}
    L.append(d, L.GATE, {"ts": now, "hook": "C1", "event": how, "tool": _short(tool),
                         "route": R.route_of(tool, ti), "key": R.input_key(tool, ti)})


def _said(payload, text):
    """The class of an error that came back as a result. A refusal
    in it must not be coached as breakage, with other routes named."""
    e = R.err_class({"tool_name": payload.get("tool_name"), "tool_input": payload.get("tool_input"),
                     "error": text})
    return e if e in ("denied", "transient") else "hard"


def result_failure(payload):
    """(failed, err_text, err) for a PostToolUse whose call succeeded but whose result is a
    failure: a remote command that exited non-zero, a result that opens with an error, a soft
    failure (success:false and the like), or a human-check / login-wall page (err "denied")."""
    tool = payload.get("tool_name") or ""
    resp = payload.get("tool_response")
    parts = []
    _strings(resp, parts, budget=2000)
    head = (parts[0] if parts else "")[:400]
    if O.is_remote_shell(tool):
        m = _SHELL_EXIT.match(head)
        if m and m.group(1) != "0":
            return (True, _full_text(resp), "hard")
        if m:
            return (False, "", None)
    is_error = isinstance(resp, dict) and resp.get("isError") is True
    if P.refused_result(tool, payload.get("tool_input"), resp):
        return (True, _full_text(resp)[:600], "denied")
    if tool.startswith("mcp__hearthbot__"):
        return (True, head, _said(payload, head)) if is_error else (False, "", None)
    if tool.startswith("mcp__"):
        looks = O.is_look(tool, payload.get("tool_input")) and len(_full_text(resp)) > 600
        if is_error or (_ERROR_HEAD.match(head) and not looks):    # a long page may open with "Error:"
            text = _full_text(resp)
            return (True, text, _said(payload, text))
    soft, text, err = P.soft_failure(payload)
    if soft:
        return (True, text, err)
    return (False, "", None)


# ---------------------------------------------------------------- C1 / C2 helpers

def _ok_ts(t):
    return isinstance(t, (int, float)) and not isinstance(t, bool)


def _recent(d, now, pred):
    for ln in reversed(L.read(d, L.GATE)):
        t = ln.get("ts")
        if _ok_ts(t) and t <= now and pred(t, ln):
            return ln
    return None


def _short(tool):
    return (tool or "").split("__")[-1] or "tool"


def _floor(d, now, gate=None):
    """Start of the current failure streak: the last user turn or the last C2 clear."""
    gate = L.read(d, L.GATE) if gate is None else gate
    fl = L.last_user_turn(d, now)
    for ln in gate:
        t = ln.get("ts")
        if ln.get("hook") == "C2" and ln.get("event") in CLOSED and _ok_ts(t) \
                and t <= now and (fl is None or t > fl):
            fl = t
    return fl


CLOSED = ("cleared", "retried", "moved")


def _closed(gate):
    """Times of every failure or refusal that a later call closed."""
    out = set()
    for ln in gate:
        if ln.get("hook") == "C2" and ln.get("event") in CLOSED:
            out.add(ln.get("c1_ts"))
            out.update(t for t in ln.get("also") or [] if _ok_ts(t))
    return out


def related(ln, tool, svc, acts, tgt):
    """Whether an earlier failure line is about the same thing as this call: a shared target, or
    the same service (for a shell, the same program or action, since its service is any host)."""
    if O.same_thing(tgt, ln.get("tgt")):
        return True
    if not svc or ln.get("svc") != svc:
        return False
    return D.same_goal(ln.get("acts"), acts) if O.is_shell(tool) else True


def streak(d, now, gate=None):
    """C1 failed/repeat lines since the floor and within CLEAR_WINDOW, oldest first."""
    gate = L.read(d, L.GATE) if gate is None else gate
    fl = _floor(d, now, gate)
    out = []
    for ln in gate:
        t = ln.get("ts")
        if ln.get("hook") != "C1" or ln.get("event") not in _FAIL_EVENTS or not _ok_ts(t):
            continue
        if t > now or now - t > CLEAR_WINDOW or (fl is not None and t <= fl):
            continue
        out.append(ln)
    return out


def _shown(gate):
    shown = set()
    for ln in gate:
        if ln.get("hook") == "C1":
            for rid in ln.get("routes") or []:
                shown.add(rid)
    return shown


def _step_line(r, now):
    steps = [s for s in (r.get("steps") or []) if isinstance(s, str)]
    body = " → ".join(steps[:4])
    goal = str(r.get("goal") or "")
    t, stale = tier(r, now)
    tag = t + (", stale: one read-only probe first" if stale else "")
    line = "[%s] (%s) %s: %s" % (r.get("id"), tag, goal[:90], body[:320])
    dead = [str(x) for x in (r.get("dead_ends") or []) if isinstance(x, str)][:4]
    if dead:
        line += " (dead ends: %s)" % "; ".join(x[:60] for x in dead)
    return line


def enabled():
    """config.json "coach" (shipped true); false turns C1/C2 context and logging off."""
    return _config().get("coach") is not False


def _config():
    return settings.config()


def _route_names(d, now, route, lines):
    said = {}
    for ln in lines:
        for n in ln.get("next") or []:
            said[n] = said.get(n, 0) + 1
    names = [n for n in L.untried_routes(d, None, now) if n in L.NAMEABLE and n != route]
    return [n for n in names if said.get(n, 0) < SUGGEST_MAX]


def _routes_text(names):
    return "Routes not yet tried here: %s." % ", ".join(
        "%s %s" % (n, L.ROUTE_NAMES.get(n, "").split(" (")[0]) for n in names[:6])


def _cap(text):
    return text if len(text) <= COACH_MAX else text[:COACH_MAX - 1].rstrip() + "…"


def _recipe_used(r, tool, ti):
    """Whether this call follows the recipe's own steps. Working on the same route is not
    enough: every command on one server shares it, so unrelated work would score as wins."""
    short = _short(tool)
    steps = " ".join(x for x in (r.get("steps") or []) if isinstance(x, str))
    if not O.is_shell(tool):
        if r.get("auto") or str(r.get("id") or "").startswith("auto-"):
            return short == (r.get("tools") or [""])[-1]
        return re.search(r"(?<![\w])%s(?![\w])" % re.escape(short), steps) is not None
    for prog, args in O.simple_commands((ti or {}).get("command") or ""):
        if prog in O._LOOK_PROGS - {"sha256sum"} or prog in ("ssh", "python", "python3", "bash", "sh", "curl"):
            continue
        sub_ = next((a for a in args if re.match(r"^[a-z][a-z-]*$", a)), "")
        if prog in D._SUBCMD:
            if re.search(r"(?<![\w-])%s (?:%s\b|<)" % (re.escape(prog), re.escape(sub_ or "\0")), steps):
                return True
        elif re.search(r"(?<![\w-])%s(?![\w-])" % re.escape(prog), steps):
            return True
    return False


def _recipe_failures(d, now, lines, route, tool, ti):
    """A recipe shown earlier in this streak whose own route has now failed: logged once as a
    failed outcome, and only when the recipe was actually tried: a self-report is not evidence."""
    if route is None:
        return
    by_id = {r.get("id"): r for r in recipes(d)}
    done = {ln.get("key") for ln in L.read(d, L.GATE)
            if ln.get("hook") == "C2" and ln.get("event") == "recipe" and ln.get("verdict") == "fail"}
    for ln in lines:
        for rid in ln.get("routes") or []:
            r = by_id.get(rid)
            if r and r.get("route") == route and rid not in done and _recipe_used(r, tool, ti):
                L.append(d, L.GATE, {"ts": now, "hook": "C2", "event": "recipe", "key": rid,
                                     "verdict": "fail"})
                done.add(rid)


# ---------------------------------------------------------------- C1

# For these the same fingerprint on other inputs is expected and says nothing about the request.
_SIG_SAYS_NOTHING = ("timeout", "killed", "unknown", "rate", "unreachable", "silent", "network", "crash")


def coach_failure(d, payload, now, err, err_text, mode):
    """C1: additionalContext text for a failed call, or None. Logs one C1 gate line."""
    if mode == "off" or err in ("unknown",) or not enabled():
        return None
    tool = payload.get("tool_name") or ""
    ti = payload.get("tool_input") if isinstance(payload.get("tool_input"), dict) else {}
    route = R.route_of(tool, ti)
    key = R.input_key(tool, ti)
    svc = R.service_of(tool, ti)
    acts, tgt = D.acts(tool, ti), O.targets(tool, ti)
    raw = O.unwrap(err_text)
    err_text = P.error_head(err_text)                 # quoted content is not the error
    code, out = O.shell_result(raw) if O.is_shell(tool) else (None, "")
    if code is not None and err != "denied":          # a program's error is at its end
        cls, err_text = P.shell_failure(ti.get("command") or "", code, out)
    else:
        cls = P.failure_class(err, raw)
    if cls in ("network", "timeout", "logic") and not O.is_shell(tool) and P._LATE.search(raw[:2000]) \
            and not O.is_look(tool, ti) and tool not in P.PAGE_TOOLS:
        cls = "unknown"                               # a send or a save that timed out may have gone through
    if err != "denied" and route is None:
        return None
    if err == "denied":
        return coach_refusal(d, payload, now, err_text, deliver=True)
    gate = L.read(d, L.GATE)
    lines = [ln for ln in streak(d, now, gate) if related(ln, tool, svc, acts, tgt)]
    sig = P.signature(err_text)
    _recipe_failures(d, now, lines, route, tool, ti)
    same = [ln for ln in gate if ln.get("hook") == "C1" and ln.get("event") in _FAIL_EVENTS
            and ln.get("key") == key and _ok_ts(ln.get("ts")) and now - ln["ts"] <= CLEAR_WINDOW
            and ln["ts"] <= now]
    keys = []
    for ln in lines:
        if ln.get("key") not in keys:
            keys.append(ln.get("key"))
    if key not in keys:
        keys.append(key)
    stage = min(len(keys), P.ESCALATE_AT)
    names = _route_names(d, now, route, lines) if stage < P.ESCALATE_AT and cls not in P.NO_ROUTES else []
    base = {"ts": now, "hook": "C1", "err": err, "kind": cls, "tool": _short(tool),
            "route": route, "svc": svc, "key": key, "sig": sig, "stage": stage,
            "next": names[:6], "acts": acts, "tgt": tgt, "look": O.is_look(tool, ti)}

    if same:                                           # identical call failed again
        n = sum(1 for ln in same if ln.get("event") == "repeat") + 1
        L.append(d, L.GATE, dict(base, event="repeat", n=n, routes=[]))
        if n > 1:
            return None                                # said once; H6d logs the would-deny
        text = ("Multipass: the identical %s call failed again. Don't send it a third time; "
                "change something real. Next (rung %d of 5): %s." % (
                    _short(tool), stage, P.stage_text(max(stage, 2), cls)))
        if names:
            text += " " + _routes_text(names)
        return _cap(text)

    cooled = _recent(d, now, lambda t, ln: ln.get("hook") == "C1" and ln.get("svc") == svc
                     and now - t < SVC_COOLDOWN and ln.get("event") == "failed")
    shown = _shown(gate)
    hits = [] if cooled or cls in ("scope", "egress", "unknown") else match(d, words_of(payload, err_text), tool=tool,
                                   err_text=err_text + "\n" + out[-500:],
                                   skip=shown, now=now, kind=cls)
    same_sig = 0 if cls in _SIG_SAYS_NOTHING else sum(
        1 for ln in lines if sig and ln.get("sig") == sig and ln.get("key") != key
        and ln.get("tool") == _short(tool))
    L.append(d, L.GATE, dict(base, event="failed", n=len(hits),
                             routes=[r.get("id") for r in hits]))
    step = P.stage_text(stage, cls)
    if cooled:                                         # short form: the long one was just given
        text = ("Multipass: %s failed again (%s). Next (rung %d of 5): %s." % (
            _short(tool), cls, stage, step))
        if cls in P.HINTS and cls in P.NEW_KINDS:
            text += " " + P.HINTS[cls]
        if same_sig >= 2:
            text += (" Same error on 3 different inputs: the request is likely wrong. Run one "
                     "known-good control call and re-read the tool's docs for the shape.")
        return _cap(text)

    parts = ["Multipass: %s failed (%s)." % (_short(tool), cls)]
    if cls not in ("scope", "egress"):                 # those two may well be the user's to hear
        parts[0] += " Don't report this or ask the user yet."
    if cls in P.NEW_KINDS:
        parts.append(P.HINTS[cls])
    elif err == "transient":
        parts.append("Retry once after a short wait; if it fails again, take another route.")
    elif cls in P.HINTS:
        parts.append(P.HINTS[cls])
    parts.append("Next (rung %d of 5): %s." % (stage, step))
    if same_sig >= 2:
        parts.append("Same error on 3 different inputs: the request is likely wrong. Run one "
                     "known-good control call and re-read the tool's docs for the shape.")
    if hits:
        parts.append("Known fixes: " + " | ".join(_step_line(r, now) for r in hits) + ".")
    if cls not in P.NO_ROUTES:
        parts.append("More fixes and past refusals: %s." % find_text(d))
    if names:
        parts.append(_routes_text(names))
    parts.append("Probes stay read-only (no send, post, pay or delete). A refusal is a no, never "
                 "a reason to route around.")
    return _cap(" ".join(parts))



# ---------------------------------------------------------------- refusals

REFUSAL_DEDUP = 15             # a second report of the same refusal this soon is the same one


def _refusal_recipes(d, payload, reason, cls, now):
    if cls not in ("goahead", "route"):
        return []
    tool = payload.get("tool_name") or ""
    hits = match(d, words_of(payload, ""), limit=1, tool=tool, err_text="", now=now)
    return [r for r in hits if r.get("status", "active") == "active"]


def refusal_text(d, ln, now):
    """Coach text for a logged refusal line: why it was refused, what clears it, the route."""
    cls = ln.get("dclass") or "hard"
    tool = ln.get("tool") or "the call"
    parts = ["Multipass: %s was refused%s." % (tool, " (%s)" % ln.get("reason")
                                               if ln.get("reason") else "")]
    parts.append(D.DENIAL_TEXT.get(cls, D.DENIAL_TEXT["hard"]))
    if ln.get("cred"):
        parts.append("The refused call put a credential into the command; no variant of that "
                     "(header, URL, env var, credential file) will pass.")
    if cls in D.RETRYABLE:
        parts.append("Don't record an empty `mp stop` while a route is known, and don't ask the user "
                     "to run it.")
    by_id = {r.get("id"): r for r in recipes(d)}
    rows = [by_id[rid] for rid in (ln.get("routes") or []) if rid in by_id]
    if rows and cls in ("goahead", "route"):
        parts.append("Known route: " + " | ".join(_step_line(r, now) for r in rows) + ".")
    return _cap(" ".join(parts))


def coach_refusal(d, payload, now, reason, deliver=False):
    """Log one C1 refused line (with the denial class, the recipes that fit and whether the call
    carried a credential) and return its coach text. PermissionDenied takes no context, so gate.py
    delivers the text on the next hook that does (pending_refusal)."""
    tool = payload.get("tool_name") or ""
    ti = payload.get("tool_input") if isinstance(payload.get("tool_input"), dict) else {}
    key = R.input_key(tool, ti)
    gate = L.read(d, L.GATE)
    for ln in reversed(gate):
        t = ln.get("ts")
        if ln.get("hook") == "C1" and ln.get("event") == "refused" and ln.get("key") == key \
                and _ok_ts(t) and 0 <= now - t <= REFUSAL_DEDUP:
            if reason and (ln.get("dclass") or "hard") == "hard" and D.denial_class(reason) != "hard":
                break                                  # the second report carries the reason
            mark_delivered(d, ln, now)
            return refusal_text(d, ln, now)
    cls = D.denial_class(reason)
    tag = D.reason_tag(reason)                         # one of the check's known reasons, or "other"
    hits = _refusal_recipes(d, payload, reason, cls, now)
    ln = L.append(d, L.GATE, {"ts": now, "hook": "C1", "event": "refused", "tool": _short(tool),
                              "route": R.route_of(tool, ti), "svc": R.service_of(tool, ti),
                              "key": key, "kind": "refused", "dclass": cls, "reason": tag,
                              "cred": D.cred_variant(ti), "acts": D.acts(tool, ti),
                              "tgt": O.targets(tool, ti),
                              "routes": [r.get("id") for r in hits]})
    if deliver:
        mark_delivered(d, ln, now)
    return refusal_text(d, ln, now)


def _delivered(gate):
    return {ln.get("c1_ts") for ln in gate if ln.get("hook") == "C1" and ln.get("event") == "delivered"}


def mark_delivered(d, ln, now):
    L.append(d, L.GATE, {"ts": now, "hook": "C1", "event": "delivered", "c1_ts": ln.get("ts")})


def pending_refusal(d, now, mode):
    """Coach text for the newest refusal whose text has not reached the model yet, or None.
    Marks it delivered."""
    if mode == "off" or not enabled():
        return None
    gate = L.read(d, L.GATE)
    done = _delivered(gate)
    for ln in reversed(gate):
        t = ln.get("ts")
        if ln.get("hook") != "C1" or ln.get("event") != "refused" or not _ok_ts(t) or t > now:
            continue
        if now - t > STOP_WINDOW or t in done:
            return None
        mark_delivered(d, ln, now)
        return refusal_text(d, ln, now)
    return None


def refusals(d, now, window=STOP_WINDOW):
    out = []
    for ln in L.read(d, L.GATE):
        t = ln.get("ts")
        if ln.get("hook") == "C1" and ln.get("event") == "refused" and _ok_ts(t) \
                and t <= now and now - t <= window:
            out.append(ln)
    return out


def goahead_turn(d, now, mode):
    """UserPromptSubmit after a not-asked refusal: the user's new message may be the go-ahead."""
    if mode == "off" or not enabled():
        return None
    gate = L.read(d, L.GATE)
    said = {ln.get("c1_ts") for ln in gate if ln.get("hook") == "C1" and ln.get("event") == "goahead_turn"}
    cleared = {ln.get("c1_ts") for ln in gate if ln.get("hook") == "C2"}
    for ln in reversed(refusals(d, now)):
        if (ln.get("dclass") or "hard") != "goahead":
            continue
        if ln.get("ts") in said or ln.get("ts") in cleared:
            return None
        L.append(d, L.GATE, {"ts": now, "hook": "C1", "event": "goahead_turn", "c1_ts": ln.get("ts"),
                             "tool": ln.get("tool")})
        by_id = {r.get("id"): r for r in recipes(d)}
        rows = [by_id[rid] for rid in (ln.get("routes") or []) if rid in by_id]
        text = ("Multipass: %s was refused earlier as not asked for. If the user's new message asks for "
                "that act, that is the go-ahead: retry it once on the canonical route, exactly; "
                "no improvised shape (no credential in a header, URL or env var). If it is "
                "refused again, read the new reason before anything else." % (
                    ln.get("tool") or "a call"))
        if rows:
            text += " Route: " + " | ".join(_step_line(r, now) for r in rows) + "."
        return _cap(text)
    return None


def open_refusal(d, now):
    """The newest route/brief refusal of this turn that nothing has cleared, or None."""
    fl = L.last_user_turn(d, now)
    gate = L.read(d, L.GATE)
    cleared = {ln.get("c1_ts") for ln in gate if ln.get("hook") == "C2"}
    resolved = [ln.get("ts") for ln in gate if ln.get("hook") == "mp" and ln.get("event") == "resolve"]
    claims = [ln.get("ts") for ln in L.read(d, L.CLAIMS) if L.is_claim(ln) and (ln.get("tried") or
                                                                              ln.get("skipped"))]
    for ln in reversed(refusals(d, now)):
        t = ln["ts"]
        if fl is not None and t <= fl:
            return None
        if (ln.get("dclass") or "hard") not in ("route", "brief"):
            continue
        if t in cleared or any(_ok_ts(x) and x >= t for x in resolved + claims):
            return None
        return ln
    return None


def stop_hold_check(d, kind, tried, skipped, now):
    """An `mp stop` that tried nothing while a fix is known is held.
    Returns (held, text, recipe_ids, dclass)."""
    if _config().get("empty_stop_hold") is False or not enabled() or L.read_mode(d) == "off":
        return False, "", [], None
    if tried:
        return False, "", [], None
    by_id = {r.get("id"): r for r in recipes(d)}
    skipped_routes = {str(x.get("r")) for x in (skipped or []) if isinstance(x, dict)}

    def live_ids(ids):
        out = []
        for rid in ids or []:
            r = by_id.get(rid)
            if r and r.get("route") not in skipped_routes:
                out.append(rid)
        return out

    if kind == "no":
        refs = refusals(d, now)
        if not refs:
            return False, "", [], None
        ref = refs[-1]
        cls = ref.get("dclass") or "hard"
        if (ref.get("reason") or "other") == "other":
            return False, "", [], cls                  # no known reason given: a no is recorded as told
        if cls in ("hard", "unavailable", "approval"):
            return False, "", [], cls
        ids = live_ids(ref.get("routes"))
        if cls == "brief":
            return True, ("Multipass: stop held. %s was refused because the hand-off restated the user's "
                          "approval; that is fixed by attaching the user's messages (context_message_ids), "
                          "not a no. Retry once that way. If that is refused too, record the stop "
                          "with --tried." % (ref.get("tool") or "The call")), ids, cls
        if cls == "goahead":
            if not L._user_turn_between(d, ref["ts"], now):
                return False, ("Multipass: recorded. This refusal needs the user's go-ahead, not a "
                               "workaround: ask the user once for the act in one line; don't call it "
                               "impossible."), ids, cls
            if not ids:
                return False, "", [], cls
        elif not ids:
            return False, "", [], cls
        steps = " | ".join(_step_line(by_id[i], now) for i in ids)
        why = ("the user wrote after it was refused as not asked for; if that was the go-ahead, retry "
               "once on the known route" if cls == "goahead" else
               "it was refused for its shape, not its goal; the known route fixes that")
        return True, _cap("Multipass: stop held: nothing tried, and %s: %s. Run it, then record "
                          "`--tried R…:out:why`. If it truly does not apply, add `--skipped "
                          "R…:not_applicable:<reason>`." % (why, steps)), ids, cls
    if kind == "broke":
        c1 = open_failure(d, now)
        if c1 is None:
            return False, "", [], None
        ids = live_ids(c1.get("routes"))
        if not ids:
            return False, "", [], None
        steps = " | ".join(_step_line(by_id[i], now) for i in ids)
        return True, _cap("Multipass: stop held: nothing tried, and a known fix matches the open "
                          "failure: %s. Run it, then record `--tried R…:out:why`, or `--skipped "
                          "R…:not_applicable:<reason>` if it truly does not apply." % steps), ids, None
    return False, "", [], None


# ---------------------------------------------------------------- trailing failures

def _all_text(resp, budget=20000):
    parts = []
    _strings(resp, parts, budget=budget)
    return "\n".join(parts)


def trailing(payload, output=None):
    """True when a shell call's non-zero exit came after its main action worked."""
    tool = payload.get("tool_name") or ""
    if not O.is_shell(tool):
        return False
    ti = payload.get("tool_input") if isinstance(payload.get("tool_input"), dict) else {}
    out = output if isinstance(output, str) else _all_text(payload.get("tool_response"))
    return D.trailing_ok(ti.get("command") if isinstance(ti.get("command"), str) else "", out)


def note_trailing(d, payload, now):
    tool = payload.get("tool_name") or ""
    ti = payload.get("tool_input") if isinstance(payload.get("tool_input"), dict) else {}
    L.append(d, L.GATE, {"ts": now, "hook": "C1", "event": "trailing", "tool": _short(tool),
                         "route": R.route_of(tool, ti), "key": R.input_key(tool, ti),
                         "acts": D.acts(tool, ti), "main_ok": True})
    return D.TRAILING_TEXT


# ---------------------------------------------------------------- C2

_DISTINCT_ACTS = {"push", "publish", "merge", "deploy"}


_AWAY = {"trash", "delete", "remove", "rm", "label", "unlabel", "archive", "mark", "react", "untrash", "close", "kill", "pkill"}


def _puts_away(tool, ti):
    """The call only files, deletes or closes the thing: done with it, not fixed."""
    if O.is_shell(tool):
        progs = {p for p, _ in O.simple_commands((ti or {}).get("command") or "")} - O._LOOK_PROGS
        return bool(progs) and progs <= {"rm", "rmdir", "kill", "pkill", "mv"}
    return bool(_AWAY & set(O.tool_words(tool)))


def _puts_away_line(ln):
    return bool(_AWAY & (set(O.tool_words(ln.get("tool"))) | {a.replace("p:", "") for a in ln.get("acts") or []}))


def evidence(ln, tool, ti, now):
    """How a call that worked relates to an open failure line: "retried" (the failed call itself),
    "fix" (another call worked on the same thing), "moved" (the same kind of call worked on
    something else), or None (says nothing about it)."""
    if ln.get("key") == R.input_key(tool, ti):
        return "retried"
    refused = ln.get("event") == "refused"
    svc, acts = R.service_of(tool, ti), D.acts(tool, ti)
    same_tool = ln.get("tool") == _short(tool)
    shell = O.is_shell(tool)
    look = O.is_look(tool, ti)
    tgt0, tgt = ln.get("tgt") or [], O.targets(tool, ti)
    apart = O.apart(tgt0, tgt)                         # the same command in two folders is two things
    same = O.same_thing(tgt0, tgt) and not apart
    if refused:                                        # only the same act on the same thing
        if look or apart:
            return None
        if same_tool and not shell:
            return "fix"
        verbs = {a for a in ln.get("acts") or [] if not a.startswith("p:")}
        return "fix" if (verbs & set(acts) if verbs else same and D.same_goal(ln.get("acts"), acts)) else None
    if same_tool and not shell and now - ln["ts"] <= RETRY_WINDOW:
        if apart and not (look or ln.get("look")):
            return None                                # sent to someone else: the first is still open
        return "retried" if svc == ln.get("svc") else "moved"
    if R.route_of(tool, ti) == "R0":
        return None                                   # lookups are not fixes
    if look and not ln.get("look"):
        return None                                   # a look after a failed step fixes nothing
    if same:
        return None if _puts_away(tool, ti) and not _puts_away_line(ln) else "fix"
    if apart and any(t[:1] == "h" for t in tgt):
        return None                                   # the same step on another machine
    if look and ln.get("look") and now - ln["ts"] <= RETRY_WINDOW:
        return "moved"                                # looked elsewhere and found it
    if _DISTINCT_ACTS & set(acts) & set(ln.get("acts") or []):
        where = lambda x: {t for t in x if t[:1] in "ph" and len(t) == 9}
        return "moved" if apart or bool(where(tgt0)) != bool(where(tgt)) else "fix"    # another push, or maybe
    if shell and any(O.inline_code(p, args) for p, args in O.simple_commands((ti or {}).get("command") or "")):
        return None                                   # a one-off snippet says nothing about the script that broke
    if shell or ln.get("acts"):
        return "moved" if D.same_goal(ln.get("acts"), acts) else None
    return "moved" if svc and svc == ln.get("svc") else None


def note_success(d, payload, now, mode):
    """C2: a successful call after an open C1 (a failure, or a route/brief/go-ahead refusal).
    Returns context or None. Multipass's own CLI calls never count. The newest open failure that
    this call has something to do with is the one it closes (see evidence)."""
    if mode == "off" or not enabled():
        return None
    tool = payload.get("tool_name") or ""
    ti = payload.get("tool_input") if isinstance(payload.get("tool_input"), dict) else {}
    if D.is_mp_cli(tool, ti):
        return None
    route = R.route_of(tool, ti)
    gate = L.read(d, L.GATE)
    closed = _closed(gate)
    open_c1 = how = None
    also = []
    for ln in reversed(gate):
        t, ev = ln.get("ts"), ln.get("event")
        if ln.get("hook") != "C1" or ev not in _FAIL_EVENTS + ("refused",) or not _ok_ts(t) or t > now:
            continue
        if now - t > CLEAR_WINDOW:
            break
        if t in closed:
            continue
        if ev == "refused" and (ln.get("dclass") or "hard") not in D.RETRYABLE:
            continue
        if route is None and not (ev == "refused" and ln.get("tool") == _short(tool)):
            continue
        h = evidence(ln, tool, ti, now)
        if h and open_c1 is None:
            open_c1, how = ln, h
        elif h:
            also.append(t)                             # earlier tries at the same thing close with it
    if open_c1 is None:
        return None
    refused = open_c1.get("event") == "refused"
    t0 = open_c1["ts"]
    if how in ("retried", "moved"):
        L.append(d, L.GATE, {"ts": now, "hook": "C2", "event": how, "c1_ts": t0, "route": route, "also": also[:20],
                             "from_route": open_c1.get("route"),
                             "user_between": L._user_turn_between(d, t0, now),
                             "tool": _short(tool), "dt": int(now - t0),
                             "kind": "refused" if refused else open_c1.get("kind")})
        return None
    acts, tgt = D.acts(tool, ti), O.targets(tool, ti)
    lines = [open_c1] if refused else [
        ln for ln in streak(d, t0, gate)
        if related(ln, tool, R.service_of(tool, ti), acts, tgt)] or [open_c1]
    user_between = L._user_turn_between(d, t0, now)
    by_id = {r.get("id"): r for r in recipes(d)}
    credited = []
    for rid in sorted({rid for ln in lines for rid in (ln.get("routes") or [])}):
        r = by_id.get(rid)
        if not r or r.get("route") != route or not _recipe_used(r, tool, ti):
            continue                                   # only a recipe this call really followed
        credited.append(rid)
        L.append(d, L.GATE, {"ts": now, "hook": "C2", "event": "recipe", "key": rid,
                             "verdict": "ok"})            # shown before the clear: credited
    L.append(d, L.GATE, {"ts": now, "hook": "C2", "event": "cleared", "c1_ts": t0, "also": also[:20],
                         "route": route, "from_route": open_c1.get("route"),
                         "tool": _short(tool), "user_between": user_between,
                         "dt": int(now - t0), "kind": "refused" if refused else None})
    for rid in credited:                                # a saved draft won again
        r = by_id.get(rid)
        if r and r.get("status") == "draft" and not user_between:
            _write_win(d, r, now)
            return ("Multipass: draft recipe %s worked again, so it is now a full recipe." % rid)
    if user_between or credited or refused:
        return None                                    # the user's fix, a known recipe, or a refusal (never a recipe)
    rid, promoted = auto_draft(d, open_c1, payload, now)
    if not rid:
        return None
    if promoted:
        return ("Multipass: %s worked again after a %s failure, so recipe %s is now a full "
                "recipe." % (
                    _short(tool), open_c1.get("tool") or "call", rid))
    return ("Multipass: %s worked on what %s failed on, so it was saved as draft recipe %s. It "
            "becomes a full recipe the next time it works; nothing to do now. If the step needs "
            "more detail, `mp recipe add --id %s …` replaces it." % (
                _short(tool), open_c1.get("tool") or "the call", rid, rid))


# ---------------------------------------------------------------- auto-saved fixes

def _draft_id(open_c1, tool, route):
    sig = "|".join([str(open_c1.get("tool")), str(open_c1.get("kind") or open_c1.get("err")),
                    _short(tool), str(route)])
    return "auto-" + hashlib.sha1(sig.encode("utf-8", "replace")).hexdigest()[:8]


def auto_draft(d, open_c1, payload, now):
    """Save a fix as a draft recipe, or count a second win on one saved before (which promotes it).
    Returns (recipe id or None, promoted).

    Only a change of tool is saved. "Another command on the same tool worked" cannot be
    said in general words, and saving the command itself kept one-off paths and, in keywords, words
    from what the user was working on. A recipe now holds tool names, programs and the kind of failure,
    nothing from the call's input."""
    tool = payload.get("tool_name") or ""
    ti = payload.get("tool_input") if isinstance(payload.get("tool_input"), dict) else {}
    route = R.route_of(tool, ti)
    short, failed = _short(tool), str(open_c1.get("tool") or "call")
    if failed == short:
        L.append(d, L.GATE, {"ts": now, "hook": "mp", "event": "draft_skip", "route": route,
                             "tool": short, "why": "same_tool"})
        return None, False
    if O.is_look(tool, ti) and not open_c1.get("look"):
        return None, False
    rid = _draft_id(open_c1, tool, route)
    old = {r.get("id"): r for r in recipes(d)}.get(rid)
    if old is not None:
        return rid, _write_win(d, old, now)
    kind = open_c1.get("kind") or open_c1.get("err") or "failed"
    progs = [a[2:] for a in D.acts(tool, ti) if a.startswith("p:") and a[2:3] != "#"][:4]
    step = "Use %s%s on the same item" % (short, " (%s)" % ", ".join(progs) if progs else "")
    kws = []
    for w in O.tool_words(failed) + O.tool_words(tool) + progs + [failed.lower(), short.lower()]:
        if w and len(w) > 2 and w not in kws and w not in ("mcp", "tool"):
            kws.append(w)
    rec = {"id": rid,
           "goal": "When %s fails (%s), %s on route %s worked on the same item" % (failed, kind, short, route),
           "keywords": kws[:8], "gap_type": "D", "route": route, "steps": [step], "needs_yes": False,
           "status": "draft", "saved_ts": now, "learned": True, "auto": True, "verified_count": 1,
           "fail_count": 0, "tools": [failed, short], "dead_ends": ["%s:%s" % (failed, kind)]}
    save_recipe(d, rec)
    L.append(d, L.GATE, {"ts": now, "hook": "mp", "route": route, "key": rid,
                         "event": "recipe_draft"})
    return rid, False


def _write_win(d, old, now):
    """A saved fix worked again: count it, and promote a draft on its second win. The new line
    replaces the old one for this session and flushes to the shared store (which counts it the same way).
    Returns True when a draft was promoted."""
    rec = dict(old)
    rec["verified_count"] = _int(old.get("verified_count")) + 1
    rec["saved_ts"] = now
    promoted = old.get("status") == "draft" and rec["verified_count"] >= 2
    if promoted:
        rec["status"] = "active"
    save_recipe(d, rec)
    L.append(d, L.GATE, {"ts": now, "hook": "mp", "route": rec.get("route"), "key": rec.get("id"),
                         "event": "recipe_promoted" if promoted else "recipe_rewin"})
    return promoted


# ---------------------------------------------------------------- Stop (H9)

def open_failure(d, now):
    """The latest C1 failure of this turn that nothing closed, or None. Each failure is closed on
    its own: by the call that settled it, or by a later `mp resolve`, `mp stop` or `mp recheck`."""
    gate = L.read(d, L.GATE)
    fl = L.last_user_turn(d, now)
    closed = _closed(gate)
    ends = [ln["ts"] for ln in gate if ln.get("hook") == "mp" and ln.get("event") == "resolve" and _ok_ts(ln.get("ts"))]
    ends += [ln["ts"] for ln in L.read(d, L.CLAIMS) if _ok_ts(ln.get("ts")) and ln["ts"] <= now
             and (L.is_claim(ln) or ln.get("event") == "recheck")]
    fl = max([t for t in [fl] + ends if t is not None and t <= now], default=None)
    for ln in reversed(gate):
        t = ln.get("ts")
        if ln.get("hook") == "C1" and ln.get("event") in _FAIL_EVENTS and _ok_ts(t) and t <= now \
                and now - t <= STOP_WINDOW and (fl is None or t > fl) and t not in closed:
            return ln
    return None


def stop_text(d, c1, now):
    mins = max(0, int((now - c1["ts"]) // 60))
    stage = int(c1.get("stage") or 1)
    nxt = P.stage_text(min(stage + 1, P.ESCALATE_AT), c1.get("kind") or "logic")
    names = [n for n in (c1.get("next") or []) if n in L.NAMEABLE]
    route_bit = (" Untried: %s." % ", ".join(names[:5])) if names else ""
    return _cap(
        "Multipass: a failure is still open: %s failed (%s) %d min ago and nothing has cleared "
        "it. Before ending this turn, take the next rung: %s.%s Stuck check: is it a no or "
        "breakage; is every untried rung tried or ruled out; does every 'can't' have a control "
        "call; is anything for the user in one bundled ask? If it is fixed another way: `mp resolve "
        "--why fixed`. If it now waits on the user or someone else: `mp resolve --why waiting`. If "
        "someone said no: `mp stop --kind no …`. Then end. Don't send another message unless "
        "something changed." % (c1.get("tool") or "a call", c1.get("kind") or c1.get("err") or
                                "failed", mins, nxt, route_bit))


def pushback_text(d):
    return ("Multipass: the user pushed back. Before answering, run the routes you skipped (start with "
            "%s); when one works, save it with `mp recipe add` so it isn't missed "
            "again." % find_text(d))
