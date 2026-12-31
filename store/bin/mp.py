#!/usr/bin/env python3
"""Multipass shared store, for a server of your own: find, ask, recipe, stop, ledger, mine. Python 3 stdlib only.

Registries are records. None is ever a yes, and none widens what may be done.
Exit codes: 0 ok, 1 usage/not found, 2 writer rejected the content (reason on stderr).
"""
import argparse
import datetime
import fcntl
import glob
import hashlib
import json
import os
import re
import sys

DEFAULT_ROOT = "/var/lib/multipass"
STALE_DAYS = 30
MAX_HITS = 12

RECIPE_FIELDS = ["id", "goal", "keywords", "gap_type", "target", "route", "preconditions", "steps",
                 "needs_yes", "health_check", "verified_at", "verified_count", "fail_count", "status"]
RECIPE_OPTIONAL = ["tools", "error_regex", "dead_ends", "intent"]
TRUSTED_AT = 3   # trusted after 3 verified clears

# ---------------------------------------------------------------- secret writer guard

_RULES = [
    ("token or key-shaped string (sk-)", re.compile(r"(?<![A-Za-z0-9])sk-[A-Za-z0-9_-]{8,}")),
    ("token or key-shaped string (ghp_)", re.compile(r"(?<![A-Za-z0-9])gh[pousr]_[A-Za-z0-9]{8,}")),
    ("token or key-shaped string (xox)", re.compile(r"(?<![A-Za-z0-9])xox[a-z]?-[A-Za-z0-9-]{4,}")),
    ("token or key-shaped string (AKIA)", re.compile(r"(?<![A-Za-z0-9])(AKIA|ASIA)[0-9A-Z]{12,}")),
    ("token or key-shaped string (tskey-)", re.compile(r"(?<![A-Za-z0-9])tskey-[A-Za-z0-9_-]{4,}", re.I)),
    ("bearer token", re.compile(r"\bBearer\s+[A-Za-z0-9._~+/=-]{8,}", re.I)),
    ("password assignment", re.compile(r"\bpass(?:word|wd)\s*[=:]\s*[^\s,;&]+", re.I)),
    ("PEM block", re.compile(r"-----BEGIN [A-Z0-9 ]+-----")),
    ("long hex string (32+)", re.compile(r"(?<![0-9A-Za-z])[0-9a-fA-F]{32,}(?![0-9A-Za-z])")),
    ("query-string URL", re.compile(r"https?://[^\s]*\?[^\s]*=", re.I)),
    ("email address", re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+")),
]
_B64 = re.compile(r"[A-Za-z0-9+/=_]{32,}")
_PHONE = re.compile(r"(?<![\w.])\+?\d[\d\s().-]{8,}\d(?![\w])")
_ISO = re.compile(r"\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?Z?)?")
_EPOCH = re.compile(r"1\d{9}(?:\d{3})?(?:\.\d+)?")  # phone numbers never start with 1 without a +/separator


def _strings(obj):
    if isinstance(obj, str):
        yield obj
    elif isinstance(obj, dict):
        for v in obj.values():
            yield from _strings(v)
    elif isinstance(obj, (list, tuple)):
        for v in obj:
            yield from _strings(v)


def reject_reason(obj):
    """Return a reason string if any string in obj looks like a secret, else None."""
    for s in _strings(obj):
        for name, rx in _RULES:
            if rx.search(s):
                return name
        for m in _B64.finditer(s):
            t = m.group(0)
            if "__" in t:
                continue
            if re.search(r"[a-z]", t) and re.search(r"[A-Z]", t) and re.search(r"\d", t):
                return "long base64-like string (32+)"
        s2 = _ISO.sub(" ", s)
        for m in _PHONE.finditer(s2):
            if _EPOCH.fullmatch(m.group(0)):
                continue
            if len(re.sub(r"\D", "", m.group(0))) >= 10:
                return "phone number"
    return None


def guard(obj):
    why = reject_reason(obj)
    if why:
        sys.stderr.write("rejected: %s\n" % why)
        sys.exit(2)


# ---------------------------------------------------------------- io helpers

def today(args=None):
    t = getattr(args, "today", None) if args else None
    return t or datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d")


def p(root, *parts):
    return os.path.join(root, *parts)


def read_jsonl(path):
    out = []
    try:
        with open(path, encoding="utf-8", errors="surrogateescape") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    o = json.loads(line)
                except (ValueError, RecursionError):
                    continue
                if isinstance(o, dict):
                    out.append(o)
    except OSError:
        pass
    return out


def unread_lines(path):
    """Lines read_jsonl cannot use. A rewrite puts them back: nothing on file is lost silently."""
    out = []
    try:
        with open(path, encoding="utf-8", errors="surrogateescape") as f:
            for line in f:
                try:
                    good = isinstance(json.loads(line), dict)
                except (ValueError, RecursionError):
                    good = False
                if line.strip() and not good:
                    out.append(line.rstrip("\n"))
    except OSError:
        pass
    return out


class locked:
    """One writer at a time for a file that is read, changed and rewritten."""
    def __init__(self, path):
        self.path = path + ".lock"

    def __enter__(self):
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        self.f = open(self.path, "a")
        fcntl.flock(self.f, fcntl.LOCK_EX)

    def __exit__(self, *a):
        self.f.close()


def write_jsonl(path, rows):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = "%s.%d.tmp" % (path, os.getpid())
    odd = unread_lines(path)
    with open(tmp, "w", encoding="utf-8", errors="surrogateescape") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False, sort_keys=False) + "\n")
        for line in odd:
            f.write(line + "\n")
    try:
        os.chmod(tmp, os.stat(path).st_mode & 0o777)
    except OSError:
        pass
    os.replace(tmp, path)


def append_jsonl(path, row):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")


def emit(obj):
    print(json.dumps(obj, ensure_ascii=False, separators=(",", ":")))


def slug(text):
    s = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return s[:48] or hashlib.sha1(text.encode()).hexdigest()[:8]


# ---------------------------------------------------------------- stop source validation

_DENIAL = re.compile(r"^denial:[A-Za-z0-9_-]{1,64}:(\d{9,13}(\.\d+)?|\d{4}-\d{2}-\d{2}T[\d:.]+Z?)$")
_WORDS = re.compile(r"^words:\d{4}-\d{2}-\d{2}:[^:\s][^:]*:\S.*$")


def valid_source(src):
    return isinstance(src, str) and bool(_DENIAL.match(src) or _WORDS.match(src))


# ---------------------------------------------------------------- find

def _blob(rec):
    return " ".join(s for s in _strings(rec)).lower()


def _target_ok(rec, target):
    if not target:
        return True
    t = target.lower()
    rt = rec.get("target")
    if isinstance(rt, str) and rt:
        return rt.lower() == t or t in rt.lower() or rt.lower() in t
    return t in _blob(rec)


def _days_old(datestr, now):
    try:
        d = datetime.date.fromisoformat(str(datestr)[:10])
    except ValueError:
        return None
    return (datetime.date.fromisoformat(now) - d).days


def cmd_find(args):
    words = [w for w in re.findall(r"[a-z0-9][a-z0-9._-]*", args.words.lower()) if len(w) > 1]
    if not words:
        emit({"hits": [], "note": "no search words"})
        return 0
    root = args.root
    now = today(args)
    cands = []
    for r in read_jsonl(p(root, "recipes", "index.jsonl")):
        if r.get("status") != "retired":          # kept on file, no longer offered
            cands.append(("recipe", r))
    for r in read_jsonl(p(root, "stops.jsonl")):
        if valid_source(r.get("source")):
            cands.append(("stop", r))
    for r in read_jsonl(p(root, "asks.jsonl")):
        cands.append(("ask", r))
    for f in sorted(glob.glob(p(root, "ledger", "*.jsonl"))):
        for r in read_jsonl(f):
            cands.append(("ledger", r))
    hits = []
    for kind, r in cands:
        if not _target_ok(r, args.target):
            continue
        b = _blob(r)
        score = sum(1 for w in words if w in b)
        if score == 0:
            continue
        hits.append((score, kind, r))
    order = {"stop": 0, "ask": 1, "recipe": 2, "ledger": 3}
    hits.sort(key=lambda h: (-h[0], order[h[1]]))
    out = []
    for score, kind, r in hits[:MAX_HITS]:
        h = {"src": kind, "score": score}
        if kind == "recipe":
            for k in ("id", "goal", "route", "target", "needs_yes", "status", "verified_at", "fail_count", "steps",
                      "dead_ends", "tools", "keywords", "gap_type", "error_regex", "verified_count"):
                if k in r:
                    h[k] = r[k]
            h["tier"] = tier(r)
            age = _days_old(r.get("verified_at"), now)
            if age is None or age > STALE_DAYS:
                h["health_check_due"] = True
                h["note"] = "verified_at older than %d days: run health_check first" % STALE_DAYS
                if r.get("health_check"):
                    h["health_check"] = r["health_check"]
            if r.get("status") in ("suspect", "retired"):
                h["note"] = (h.get("note", "") + " status " + r["status"]).strip()
        elif kind == "stop":
            for k in ("target", "effect", "signal", "date", "source", "alternative"):
                if k in r:
                    h[k] = r[k]
            h["note"] = "a record of a no; scope is this target and effect only; not a yes"
        elif kind == "ask":
            for k in ("id", "text", "subject", "channel", "asked", "re_asked", "state", "answer", "acted"):
                if k in r:
                    h[k] = r[k]
        else:
            h["rec"] = {k: v for k, v in r.items() if k in ("ts", "kind", "gap", "what", "event", "note")} or r
        out.append(h)
    emit({"hits": out})
    return 0


def tier(r):
    """trusted | trial | suspect | retired."""
    st = r.get("status", "active")
    if st in ("suspect", "retired", "draft"):
        return st
    if _n(r.get("verified_count")) >= TRUSTED_AT and _n(r.get("fail_count")) == 0:
        return "trusted"
    return "trial"


# ---------------------------------------------------------------- ask

def _asks_path(root):
    return p(root, "asks.jsonl")


def cmd_ask(args):
    path = _asks_path(args.root)
    with locked(path):
        return _ask(args, path)


def _ask(args, path):
    rows = read_jsonl(path)
    if args.sub == "add":
        rec = {"text": args.text, "subject": args.subject, "channel": args.channel}
        guard(rec)
        for r in rows:
            if r.get("subject") == args.subject and r.get("state") == "open":
                r["re_asked"] = _n(r.get("re_asked")) + 1
                write_jsonl(path, rows)
                emit(r)
                return 0
        n = 1 + max([int(re.sub(r"\D", "", str(r.get("id", "0"))) or 0) for r in rows] + [0])
        row = {"id": "a%03d" % n, "text": args.text, "subject": args.subject, "channel": args.channel,
               "asked": today(args), "re_asked": 0, "state": "open", "answer": None, "acted": None}
        append_jsonl(path, row)
        emit(row)
        return 0
    target = next((r for r in rows if r.get("id") == args.id), None)
    if not target:
        sys.stderr.write("no such ask: %s\n" % args.id)
        return 1
    if args.sub == "answer":
        upd = {"answer": args.answer, "acted": args.acted}
        guard(upd)
        target.update(state="answered", answer=args.answer, acted=args.acted)
    else:
        target["state"] = "dropped"
    write_jsonl(path, rows)
    emit(target)
    return 0


# ---------------------------------------------------------------- recipe

def cmd_recipe(args):
    path = p(args.root, "recipes", "index.jsonl")
    with locked(path):
        return _recipe(args, path)


def _n(v):
    return int(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and abs(v) < 1e9 else 0


def _retired_by_hand(r):
    return r.get("status") == "retired" and \
        [h.get("change") for h in r.get("history") or [] if h.get("change") in ("retire", "rescore")][-1:] == ["retire"]


def _recipe(args, path):
    rows = read_jsonl(path)
    if args.sub == "add":
        rid = args.id or slug(args.goal)
        old = next((r for r in rows if r.get("id") == rid), None)
        if rid.startswith("auto-") and not args.proven:
            # a session on an older plugin still saves any "it worked" with words from its
            # call in it. Those are not taken over.
            emit({"id": rid, "ignored": "auto-saved by an older plugin"})
            return 0
        rec = {
            "id": rid, "goal": args.goal,
            "keywords": [k.strip() for k in args.keywords.split(",") if k.strip()],
            "gap_type": args.gap_type, "target": args.target or "", "route": args.route,
            "preconditions": args.preconditions or [], "steps": args.step or [],
            "needs_yes": bool(args.needs_yes), "health_check": args.health_check or "",
            "verified_at": today(args), "verified_count": 1, "fail_count": 0, "status": "active",
        }
        for k, v in (("tools", args.tool), ("dead_ends", args.dead_end), ("error_regex", args.error),
                     ("intent", args.intent)):
            if v:
                rec[k] = v
        if rec.get("error_regex"):
            try:
                re.compile(rec["error_regex"])
            except re.error:
                sys.stderr.write("rejected: --error is not a valid regex\n")
                return 2
        if old and _retired_by_hand(old) and not args.proven:
            emit({"id": rid, "ignored": "retired: %s; add --proven to bring it back" % old.get("retired_reason", "")})
            return 0
        if old and old.get("status") == "retired" and not args.proven:
            emit({"id": rid, "ignored": "retired after failing; add --proven to bring it back"})
            return 0
        if old:                                   # what a re-save leaves out stays, and the old words are kept
            rec["needs_yes"] = rec["needs_yes"] or bool(old.get("needs_yes"))    # never dropped by leaving it out
            for k, v in old.items():
                rec.setdefault(k, v)              # fields this version does not know
            for k, empty in (("target", ""), ("health_check", ""), ("preconditions", []), ("steps", []),
                             ("tools", None), ("dead_ends", None), ("error_regex", None), ("intent", None)):
                if not rec.get(k) and old.get(k):
                    rec[k] = old[k]
            changed = {k: old[k] for k in ("goal", "keywords", "steps", "route", "tools", "error_regex")
                       if k in old and old[k] != rec.get(k)}
            if changed:
                old["history"] = ([h for h in old.get("history") or [] if isinstance(h, dict)]
                                  + [dict(changed, date=today(args), change="saved again")])[-20:]
            if old.get("status") == "suspect" and not args.proven:
                rec["status"], rec["fail_count"] = "suspect", _n(old.get("fail_count"))
        gone = bool(old) and old.get("status") == "retired"
        if getattr(args, "draft", False) and (old is None or old.get("status") in ("draft", "retired")):
            rec["status"] = "draft"               # saved on its own after one win
            rec["auto"] = True
        for k in ("history", "claimed_count"):    # what was corrected stays on file
            if old and k in old:
                rec[k] = old[k]
        if old and not gone:                      # re-saving keeps its track record
            rec["verified_count"] = _n(old.get("verified_count")) + 1
            if rec["status"] == "draft" and rec["verified_count"] >= 2:
                rec["status"] = "active"          # a second win promotes a draft
        guard(rec)
        rows = [r for r in rows if r.get("id") != rid]
        rows.append(rec)
        write_jsonl(path, rows)
        emit(rec)
        return 0
    target = next((r for r in rows if r.get("id") == args.id), None)
    if not target:
        sys.stderr.write("no such recipe: %s\n" % args.id)
        return 1
    if args.sub in ("rescore", "retire"):         # correct a record without losing it
        guard({"reason": args.reason})
        was = {k: target.get(k) for k in ("status", "verified_count", "fail_count")}
        target["history"] = [h for h in target.get("history") or [] if isinstance(h, dict)] + [
            dict(was, date=today(args), change=args.sub, reason=args.reason)]
        if args.sub == "rescore":
            target.update(verified_count=max(1, args.count), fail_count=0, status="active")
        else:
            target.update(status="retired", retired_reason=args.reason)
            if args.scrub:                        # words taken from a call go; tool names stay
                target["keywords"] = [str(t).lower() for t in target.get("tools") or []]
                target["steps"] = []
        write_jsonl(path, rows)
        emit(target)
        return 0
    if args.sub in ("ok", "fail") and not args.proven and not getattr(args, "reason", None):
        # older plugins sent "the next thing that worked" as a win for whatever recipe had
        # been shown, used or not. Counted apart, never as a win or a loss.
        target["claimed_count"] = _n(target.get("claimed_count")) + 1
        write_jsonl(path, rows)
        emit(target)
        return 0
    if args.sub == "ok" and _retired_by_hand(target):
        sys.stderr.write("retired: %s; save it again with recipe add if it works now\n" % args.id)
        return 1
    if args.sub == "fail":
        if args.reason:
            guard({"reason": args.reason})
        if target.get("status") == "retired":
            emit(target)
            return 0
        target["fail_count"] = _n(target.get("fail_count")) + 1
        n = target["fail_count"]
        if n >= 3:
            target["status"] = "retired"
            if args.reason:
                target["retired_reason"] = args.reason
        elif n >= 2:
            target["status"] = "suspect"
    else:  # ok
        target.update(fail_count=0, status="active", verified_at=today(args),
                      verified_count=_n(target.get("verified_count")) + 1)
    write_jsonl(path, rows)
    emit(target)
    return 0


# ---------------------------------------------------------------- stop

def cmd_stop(args):
    if not valid_source(args.source):
        sys.stderr.write("rejected: --source must be 'denial:<session>:<ts>' or "
                         "'words:<date>:<channel>:<quote>'\n")
        return 2
    rec = {"target": args.target, "effect": args.effect, "signal": args.signal,
           "date": today(args), "source": args.source, "alternative": args.alternative or ""}
    # a denial source carries a session id and timestamp, which are not secrets
    guard(rec)
    path = p(args.root, "stops.jsonl")
    rows = read_jsonl(path)
    for r in rows:
        if r.get("target") == rec["target"] and r.get("effect") == rec["effect"]:
            emit(r)
            return 0
    append_jsonl(path, rec)
    emit(rec)
    return 0


# ---------------------------------------------------------------- ledger mirror

_HEXKEY = re.compile(r"^(q:)?[0-9a-f]{16,40}$")


_DIGEST = re.compile(r"^(?:[a-z]{1,4}:)?[0-9a-f-]{6,40}$")


def _digest(k, v):
    """Fingerprints by their field and shape. One made only of digits would read as a phone
    number and throw away the whole batch."""
    return k in ("sig", "key", "sess") and isinstance(v, str) and bool(_DIGEST.match(v))


def cmd_ledger(args):
    """`ledger add`: append the local `mp flush` lines (JSON, one per stdin line) to
    ledger/YYYY-MM.jsonl through the same secret guard as every registry write. All or nothing:
    one bad line rejects the batch. Input-key digests are shortened to 12 hex (not secrets, and
    the guard would read a 40-hex digest as a key)."""
    rows = []
    for n, line in enumerate(sys.stdin.read().splitlines(), 1):
        line = line.strip()
        if not line:
            continue
        try:
            o = json.loads(line)
        except ValueError:
            sys.stderr.write("rejected: line %d is not JSON\n" % n)
            return 2
        if not isinstance(o, dict):
            sys.stderr.write("rejected: line %d is not an object\n" % n)
            return 2
        for k in ("sig", "tool", "sess", "hook", "event"):
            if k in o and not isinstance(o[k], str):
                o[k] = str(o[k])[:80]
        k = o.get("key")
        if isinstance(k, str) and _HEXKEY.match(k):
            pre = "q:" if k.startswith("q:") else ""
            o["key"] = pre + k[len(pre):len(pre) + 12]
        rows.append(o)
    if not rows:
        emit({"added": 0})
        return 0
    guard([{k: v for k, v in o.items() if not _digest(k, v)} for o in rows])
    month = today(args)[:7]
    path = p(args.root, "ledger", "%s.jsonl" % month)
    for o in rows:
        append_jsonl(path, o)
    emit({"added": len(rows), "file": "ledger/%s.jsonl" % month})
    return 0


def cmd_mine(args):
    """Readout counters over the ledger (piggybacks on the weekly readout, no new cron). Fixes
    save themselves, so it reports what was saved (drafts, promotions, saves by
    hand) instead of listing unsaved fixes. Read-only."""
    rows = []
    for f in sorted(glob.glob(p(args.root, "ledger", "*.jsonl"))):
        rows.extend(read_jsonl(f))
    since = args.since or ""
    rows = [r for r in rows if not since or _row_day(r) >= since]
    saves = [r for r in rows if r.get("hook") == "mp"
             and r.get("event") in ("recipe", "recipe_draft", "recipe_promoted")]
    saved = [{"key": r.get("key"), "route": r.get("route"),
              "how": {"recipe": "by hand", "recipe_draft": "draft",
                      "recipe_promoted": "promoted"}[r.get("event")]} for r in saves]
    count = lambda pred: sum(1 for r in rows if pred(r))
    # a current session marks its failure lines with "look"; for an older one any later success was a win
    proven = {r.get("sess") for r in rows if r.get("hook") == "C1" and "look" in r}
    emit({
        "saved_fixes": saved[:10],
        "auto_drafts": count(lambda r: r.get("hook") == "mp" and r.get("event") == "recipe_draft"),
        "promoted": count(lambda r: r.get("hook") == "mp" and r.get("event") == "recipe_promoted"),
        "saved_by_hand": count(lambda r: r.get("hook") == "mp" and r.get("event") == "recipe"),
        "quick_retries_skipped": count(lambda r: r.get("hook") == "mp" and r.get("event") == "draft_skip"
                                       and r.get("why") == "quick_retry"),
        "coached": count(lambda r: r.get("hook") == "C1" and r.get("event") == "failed"),
        "repeats": count(lambda r: r.get("hook") == "C1" and r.get("event") == "repeat"),
        "refused": count(lambda r: r.get("hook") == "C1" and r.get("event") == "refused"),
        "cleared_without_you": count(lambda r: r.get("hook") == "C2" and r.get("event") == "cleared"
                                     and r.get("user_between") is False),
        "stop_holds": count(lambda r: r.get("hook") == "H9" and r.get("verdict") == "hold"),
        "breaker_would_deny": count(lambda r: r.get("hook") == "H6d"),
        "refusals_by_class": _by(rows, lambda r: r.get("hook") == "C1" and r.get("event") == "refused",
                                 "dclass"),
        "refusals_cleared": count(lambda r: r.get("hook") == "C2" and r.get("event") == "cleared"
                                  and r.get("kind") == "refused"),
        "empty_stops_held": count(lambda r: r.get("hook") == "mp" and r.get("event") == "stop_held"),
        "handbacks_held": count(lambda r: r.get("hook") == "H5" and r.get("rule") == "handback"
                                and r.get("verdict") == "deny"),
        "unfixed_held": count(lambda r: r.get("hook") == "H9u" and r.get("verdict") == "hold"),
        "manual_steps_held": count(lambda r: r.get("hook") == "H5" and r.get("rule") == "manual"
                                   and r.get("verdict") == "deny"),
        "manual_steps_relayed": count(lambda r: r.get("hook") == "H5" and r.get("rule") == "manual"
                                      and r.get("verdict") == "deny" and r.get("kind") == "relayed"),
        "manual_steps_rechecked": count(lambda r: r.get("hook") == "H5"
                                        and r.get("rule") == "manual_checked"),
        "credential_shapes_blocked": count(lambda r: r.get("hook") == "H6e" and r.get("verdict") == "deny"),
        "worked_after_all": count(lambda r: r.get("hook") == "C1" and r.get("event") in ("check_only", "saved")),
        "moved_on": count(lambda r: r.get("hook") == "C2" and r.get("event") == "moved"),
        "recipes_that_worked": count(lambda r: r.get("hook") == "C2" and r.get("event") == "recipe"
                                     and r.get("verdict") == "ok" and r.get("sess") in proven),
        "problems_held_before_sending": count(lambda r: r.get("hook") == "H5" and r.get("rule") == "unfixed"
                                              and r.get("verdict") == "deny"),
        "problems_worked_after_hold": count(lambda r: r.get("hook") == "H5"
                                            and r.get("rule") == "unfixed_worked"),
        "needs_user_by_reason": _by(rows, lambda r: r.get("hook") == "mp" and r.get("event") == "ok"
                                   and r.get("why") in ("needs_user", "needs_him"), "because"),
        "sessions_mirrored": len({r.get("sess") for r in rows if r.get("sess")}),
        "recurring_errors": _recurring(rows),
        "trailing_not_failed": count(lambda r: r.get("hook") == "C1" and r.get("event") == "trailing"),
        "escalations": count(lambda r: r.get("hook") == "C1" and _n(r.get("stage")) >= 5),
    })
    return 0


_VAGUE_SIGS = {"24eafbbaa8"}     # what older plugins logged for any result with quotes in it


def _recurring(rows):
    """The same error from the same tool in 3 or more sessions with no recipe shown for it:
    the ones worth a recipe. Tool names, kinds and fingerprints only."""
    by = {}
    for r in rows:
        if r.get("hook") != "C1" or r.get("event") != "failed" or not r.get("sig") or r["sig"] in _VAGUE_SIGS:
            continue
        g = by.setdefault((r.get("tool"), r["sig"]), {"sess": set(), "n": 0, "kind": r.get("kind"), "known": False})
        g["sess"].add(r.get("sess"))
        g["n"] += 1
        g["known"] = g["known"] or bool(r.get("routes"))
    out = [{"tool": t, "kind": g["kind"], "sig": s, "sessions": len(g["sess"]), "n": g["n"]}
           for (t, s), g in by.items() if len(g["sess"]) >= 3 and not g["known"]]
    return sorted(out, key=lambda x: (-x["sessions"], -x["n"]))[:5]


def _by(rows, pred, key):
    out = {}
    for r in rows:
        if pred(r):
            k = str(r.get(key) or "unknown")
            out[k] = out.get(k, 0) + 1
    return out


def _row_day(r):
    t = r.get("ts")
    if isinstance(t, (int, float)) and not isinstance(t, bool):
        try:
            return datetime.datetime.fromtimestamp(t, datetime.timezone.utc).strftime("%Y-%m-%d")
        except (OverflowError, ValueError, OSError):
            pass
    return ""


# ---------------------------------------------------------------- main

class _Parser(argparse.ArgumentParser):
    def error(self, message):
        self.print_usage(sys.stderr)
        sys.stderr.write("usage error: %s\n" % message)
        sys.exit(1)


def build_parser():
    ap = _Parser(prog="mp.py")
    ap.add_argument("--root", default=DEFAULT_ROOT)
    ap.add_argument("--today", help=argparse.SUPPRESS)
    sp = ap.add_subparsers(dest="cmd", required=True)

    f = sp.add_parser("find")
    f.add_argument("words")
    f.add_argument("--target")
    f.set_defaults(fn=cmd_find)

    a = sp.add_parser("ask")
    asp = a.add_subparsers(dest="sub", required=True)
    aa = asp.add_parser("add")
    aa.add_argument("--text", required=True)
    aa.add_argument("--subject", required=True)
    aa.add_argument("--channel", required=True)
    an = asp.add_parser("answer")
    an.add_argument("id")
    an.add_argument("--answer", required=True)
    an.add_argument("--acted", default="")
    ad = asp.add_parser("drop")
    ad.add_argument("id")
    a.set_defaults(fn=cmd_ask)

    r = sp.add_parser("recipe")
    rsp = r.add_subparsers(dest="sub", required=True)
    ra = rsp.add_parser("add")
    ra.add_argument("--id")
    ra.add_argument("--goal", required=True)
    ra.add_argument("--keywords", required=True, help="comma separated")
    ra.add_argument("--gap-type", required=True, dest="gap_type")
    ra.add_argument("--target")
    ra.add_argument("--route", required=True)
    ra.add_argument("--preconditions", action="append")
    ra.add_argument("--step", action="append")
    ra.add_argument("--needs-yes", action="store_true", dest="needs_yes")
    ra.add_argument("--health-check", dest="health_check")
    ra.add_argument("--tool", action="append")
    ra.add_argument("--dead-end", action="append", dest="dead_end")
    ra.add_argument("--error")
    ra.add_argument("--intent")
    ra.add_argument("--draft", action="store_true")
    ra.add_argument("--proven", action="store_true", help="sent by the plugin's own flush")
    rf = rsp.add_parser("fail")
    rf.add_argument("id")
    rf.add_argument("--reason")
    ro = rsp.add_parser("ok")
    ro.add_argument("id")
    for x in (rf, ro):
        x.add_argument("--proven", action="store_true",
                       help="the recipe's own steps were run; without it the outcome is only noted")
    rr = rsp.add_parser("rescore", help="correct verified_count; the old numbers stay in history")
    rr.add_argument("id")
    rr.add_argument("--count", type=int, required=True)
    rr.add_argument("--reason", required=True)
    rt = rsp.add_parser("retire", help="stop offering a recipe; the record stays")
    rt.add_argument("id")
    rt.add_argument("--reason", required=True)
    rt.add_argument("--scrub", action="store_true", help="drop keywords and steps copied from a call")
    r.set_defaults(fn=cmd_recipe)

    s = sp.add_parser("stop")
    ssp = s.add_subparsers(dest="sub", required=True)
    sa = ssp.add_parser("add")
    sa.add_argument("--target", required=True)
    sa.add_argument("--effect", required=True)
    sa.add_argument("--signal", required=True)
    sa.add_argument("--source", required=True)
    sa.add_argument("--alternative")
    s.set_defaults(fn=cmd_stop)

    lg = sp.add_parser("ledger")
    lsp = lg.add_subparsers(dest="sub", required=True)
    lsp.add_parser("add", help="read `mp flush` lines on stdin; guarded append to ledger/YYYY-MM.jsonl")
    lg.set_defaults(fn=cmd_ledger)

    mn = sp.add_parser("mine", help="saved fixes and the readout counters from the ledger")
    mn.add_argument("--since", help="YYYY-MM-DD")
    mn.set_defaults(fn=cmd_mine)
    return ap


def main(argv=None):
    args = build_parser().parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except SystemExit:
        raise
    except Exception as e:  # never traceback at the model
        sys.stderr.write("error: %s\n" % e)
        sys.exit(1)
