#!/usr/bin/env python3
"""Multipass local CLI: find, gap, probe, stop, ok, retry-ok, recheck, resolve, mode, recipe, flush.

Usage: mp.py --state <dir> <command> ...   (stdlib only; ledger.py does the IO)
Bad input: one-line reason on stderr, exit 2.
"""
import argparse
import hashlib
import json
import os
import re
from lazyre import rx as _rx
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ledger as L  # noqa: E402
import settings  # noqa: E402

OK_WHY = ("quote", "recap", "resolved", "consent", "choice", "needs_user")
RETRY_WHY = ("check_unavailable",)
RESOLVE_WHY = ("fixed", "waiting", "not_needed")
FLUSH_FILE = "flush_ts"
RECIPES_FILE = "recipes.jsonl"
ROUTE_OK = _rx(r"^R(?:[0-9]|1[0-3])r?$")
# Never saved in a recipe: anything that reads as a credential, an address or a personal number.
_SECRET = [_rx(x, re.I) for x in (
    r"(?<![A-Za-z0-9])(?:sk|gh[pousr]|xox[a-z]?|tskey)[-_][A-Za-z0-9_-]{6,}", r"(?<![A-Za-z0-9])(?:AKIA|ASIA|AIza)[0-9A-Za-z_-]{12,}",
    r"\bbearer\s+\S{8,}",
    r"\bpass(?:word|wd)\s*[=:]\s*\S+", r"-----BEGIN ", r"(?<![0-9A-Za-z])[0-9a-f]{32,}(?![0-9A-Za-z])",
    r"https?://\S*\?\S*=", r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+",
    r"(?<![\w.])(?!\d{4}-\d\d-\d\d(?!\d))\+?\d[\d\s().-]{8,}\d(?!\w)")]
OLD_WORDS = {"needs_him": "needs_user", "his_rule": "user_rule"}      # names from before 5.0.0, still taken


def _store_mp():
    return settings.store() or settings.DEFAULT_STORE


class Bad(Exception):
    pass


class Held(Exception):
    """An empty stop while a fix is known. Exit 3, nothing recorded."""


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        raise Bad(message.splitlines()[0])


def _words(s):
    return len(re.findall(r"[A-Za-z0-9']+", s))


def parse_tried(items):
    out = []
    for it in items or []:
        parts = it.split(":", 2)
        if len(parts) < 3 or not all(p.strip() for p in parts):
            raise Bad("--tried needs r:out:why, got %r" % it)
        r, o, w = (p.strip() for p in parts)
        if r not in L.ROUTES:
            raise Bad("--tried route %r not in R0..R13" % r)
        out.append({"r": r, "out": o, "why": w})
    return out


def parse_skipped(items):
    out = []
    for it in items or []:
        parts = it.split(":", 1)
        if len(parts) < 2 or not all(p.strip() for p in parts):
            raise Bad("--skipped needs r:why, got %r" % it)
        r, why = parts[0].strip(), parts[1].strip()
        if r not in L.ROUTES:
            raise Bad("--skipped route %r not in R0..R13" % r)
        head = why.split(":", 1)[0].strip().lower()
        if head not in L.SKIP_REASONS:
            raise Bad("--skipped reason %r must be one of %s" % (head, "|".join(L.SKIP_REASONS)))
        if head == "not_applicable":
            if any(row.get(r) == "must" for row in L.LADDER.values()):
                raise Bad("not_applicable is not accepted for must route %s" % r)
            reason = why.split(":", 1)[1] if ":" in why else ""
            if _words(reason) < L.MIN_NA_WORDS:
                raise Bad("not_applicable needs a reason of %d+ words" % L.MIN_NA_WORDS)
        out.append({"r": r, "why": why})
    return out


def _latest_gap(d):
    gaps = [ln for ln in L.read(d, L.CLAIMS) if L.is_gap(ln)]
    return gaps[-1] if gaps else None


def _hide(v):
    """A stop is always recorded, but with anything key-, address- or number-shaped cut out."""
    if isinstance(v, str):
        for rx in _SECRET:
            v = rx.sub("<hidden>", v)
        return v
    if isinstance(v, list):
        return [_hide(x) for x in v]
    return {k: _hide(x) for k, x in v.items()} if isinstance(v, dict) else v


def cmd_gap(a, d):
    if not a.text.strip():
        raise Bad("gap text is empty")
    if a.type not in L.GAP_TYPES:
        raise Bad("--type must be one of %s" % "|".join(L.GAP_TYPES))
    plan = [p.strip() for p in (a.plan or "").split(";") if p.strip()]
    if not plan:
        raise Bad("--plan a;b;c is required")
    gid = "g%d" % (sum(1 for ln in L.read(d, L.CLAIMS) if L.is_gap(ln)) + 1)
    L.append(d, L.CLAIMS, {"ts": time.time(), "event": "gap", "gap": gid, "type": a.type,
                           "what": _hide(a.text.strip()), "plan": _hide(plan)})
    print(gid)


def cmd_probe(a, d):
    if not a.assumption.strip():
        raise Bad("probe assumption is empty")
    if not (a.result or "").strip():
        raise Bad("--result is required")
    L.append(d, L.CLAIMS, {"ts": time.time(), "event": "probe",
                           "assumption": _hide(a.assumption.strip()), "result": _hide(a.result.strip())})
    print("probe recorded")


def cmd_stop(a, d):
    if a.kind not in L.KINDS:
        raise Bad("--kind must be one of %s" % "|".join(L.KINDS))
    a.signal = OLD_WORDS.get(a.signal, a.signal)
    if a.signal is not None and a.signal not in L.SIGNALS:
        raise Bad("--signal must be one of %s" % "|".join(L.SIGNALS))
    if a.kind == "no" and not (a.what or "").strip():
        raise Bad("--what is required for kind no")
    tried = parse_tried(a.tried)
    skipped = parse_skipped(a.skipped)
    import coach as C                                      # noqa: E402 (needs the recipes)
    held, note, ids, cls = C.stop_hold_check(d, a.kind, tried, skipped, time.time())
    if held:
        L.append(d, L.GATE, {"ts": time.time(), "hook": "mp", "event": "stop_held",
                             "kind": a.kind, "dclass": cls, "routes": ids})
        raise Held(note)
    gap = _latest_gap(d)
    line = {"ts": time.time(), "event": "stop", "kind": a.kind, "tried": tried,
            "skipped": skipped}
    if gap:
        line["gap"] = gap.get("gap")
        line["type"] = gap.get("type")
    for k, v in (("signal", a.signal), ("what", a.what), ("unblock", a.unblock),
                 ("ask", a.ask), ("recheck_at", a.recheck_at)):
        if v is not None and str(v).strip():
            line[k] = v.strip()
    L.append(d, L.CLAIMS, _hide(line))
    print("stop recorded: %s" % a.kind)
    if note:
        print(note)


def cmd_ok(a, d):
    a.why = OLD_WORDS.get(a.why, a.why)
    if a.why not in OK_WHY:
        raise Bad("--why must be one of %s" % "|".join(OK_WHY))
    now = time.time()
    ln = {"ts": now, "hook": "mp", "event": "ok", "why": a.why}
    if a.why == "needs_user":                          # a reason that is checked, not a password
        if a.because not in BECAUSE:
            raise Bad("--why needs_user takes --because %s" % "|".join(BECAUSE))
        held = _last_hold(d, now)
        if not held or now - held[0] > 900:
            raise Bad("no message is held for a step of the user's; send it first")
        if a.because == "refused" and not L.refused_recently(d, now):
            raise Bad("nothing here was refused; try the step first, or pick the reason that is true")
        if a.because == "no_access" and not L.failed_since(d, now - 1800, now):
            raise Bad("no try at it has failed; try the step once, then say no_access")
        ln["because"] = a.because
        if held[1]:
            ln["key"] = held[1]
    L.append(d, L.GATE, ln)
    print("waiver recorded")


BECAUSE = ("approval", "sign_in", "physical", "refused", "no_access")


def _last_hold(d, now):
    """(ts, key) of the newest message held for a step or a hand-back, None when there is none."""
    for t, ln in reversed(L._timed(L.read(d, L.GATE), upto=now)):
        if ln.get("hook") == "H5" and ln.get("verdict") == "deny" and ln.get("rule") in ("manual", "handback"):
            return t, ln.get("key")
    return None


def cmd_retry_ok(a, d):
    if a.why not in RETRY_WHY:
        raise Bad("--why must be one of %s" % "|".join(RETRY_WHY))
    import coach as C                                 # only for the refusal that gave no verdict
    refs = C.refusals(d, time.time())
    if not refs or refs[-1].get("dclass") != "unavailable":
        raise Bad("the newest refusal was a no, not a missing verdict; don't retry it")
    L.append(d, L.GATE, {"ts": time.time(), "hook": "mp", "event": "retry_ok",
                         "retry_ok": True, "why": a.why})
    print("retry-ok recorded")


def cmd_resolve(a, d):
    """Close an open failure for the Stop hook: fixed another way, now waiting on the user
    or someone else, or no longer needed. Not a waiver: it never counts toward auto-shadow."""
    if a.why not in RESOLVE_WHY:
        raise Bad("--why must be one of %s" % "|".join(RESOLVE_WHY))
    L.append(d, L.GATE, {"ts": time.time(), "hook": "mp", "event": "resolve", "why": a.why})
    print("resolved: %s" % a.why)


def cmd_recheck(a, d):
    if not (a.at or "").strip():
        raise Bad("--at is required")
    L.append(d, L.CLAIMS, {"ts": time.time(), "event": "recheck", "at": _hide(a.at.strip())})
    print("recheck set: %s" % a.at.strip())


def cmd_mode(a, d):
    if a.value is None:
        print(L.read_mode(d))
        return
    if a.value not in L.MODES:
        raise Bad("mode must be off|shadow|on")
    L.write_mode(d, a.value)
    print(a.value)


def cmd_recipe(a, d):
    """Save a fix that worked as a recipe: used by the coach at once, kept for later sessions on this
    machine, and sent to the shared store (if there is one) by the next `flush --store-cmd`."""
    goal = (a.goal or "").strip()
    kws = [k.strip().lower() for k in (a.keywords or "").split(",") if k.strip()]
    steps = [x.strip() for x in (a.step or []) if x and x.strip()]
    if len(goal) < 8:
        raise Bad("--goal needs a short sentence")
    if len(kws) < 2:
        raise Bad("--keywords needs at least two, comma separated")
    if not steps:
        raise Bad("--step is required (repeat it for each step)")
    if not ROUTE_OK.match(a.route or ""):
        raise Bad("--route must be R0..R13")
    if a.gap_type not in L.GAP_TYPES:
        raise Bad("--gap-type must be one of %s" % "|".join(L.GAP_TYPES))
    tools = [x.strip() for x in (a.tool or []) if x and x.strip()][:6]
    dead = [x.strip()[:120] for x in (a.dead_end or []) if x and x.strip()][:4]
    err_rx = (a.error or "").strip()[:160]
    if err_rx:
        try:
            re.compile(err_rx)
        except re.error:
            raise Bad("--error must be a valid regex")
    blob = " ".join([goal] + kws + steps + tools + dead + [err_rx, a.intent or ""])
    for rx in _SECRET:
        if rx.search(blob):
            raise Bad("recipe text looks like it holds a secret, address or number; leave it out")
    rid = a.id or re.sub(r"[^a-z0-9]+", "-", goal.lower()).strip("-")[:48]
    rec = {"id": rid, "goal": goal, "keywords": kws, "gap_type": a.gap_type, "route": a.route,
           "steps": steps, "needs_yes": bool(a.needs_yes), "status": "active",
           "saved_ts": time.time(), "learned": True, "verified_count": 1, "fail_count": 0}
    for k, v in (("tools", tools), ("dead_ends", dead), ("error_regex", err_rx),
                 ("intent", (a.intent or "").strip()[:80])):
        if v:
            rec[k] = v
    import coach as C                                 # noqa: E402
    C.save_recipe(d, rec)
    L.append(d, L.GATE, {"ts": rec["saved_ts"], "hook": "mp", "event": "recipe",
                         "route": a.route, "key": rid})
    print("recipe saved: %s" % rid)


FIND_MAX = 8


def cmd_find(a, d):
    """Route 0: known fixes in the shipped recipes, the user's own files and earlier sessions here."""
    import coach as C                                 # noqa: E402
    words = [w for w in re.findall(r"[a-z0-9][a-z0-9._-]*", " ".join(a.words).lower()) if len(w) > 1]
    if not words:
        raise Bad("find needs a word to look for")
    hits = []
    for r in C.recipes(d):
        blob = json.dumps(r, ensure_ascii=False).lower()
        score = sum(1 for w in words if w in blob)
        if score:
            hits.append((score, r))
    hits.sort(key=lambda h: (-h[0], str(h[1].get("id"))))
    keep = ("id", "goal", "route", "steps", "dead_ends", "needs_yes", "status", "verified_at", "health_check")
    out = {"hits": [dict({k: r[k] for k in keep if r.get(k) not in (None, "", [])}, score=s) for s, r in hits[:FIND_MAX]]}
    far = settings.store()
    if far:                                           # the shared store knows more: it is the look-up that counts
        out["next"] = "run on your server: %s find %s" % (far, _sh(" ".join(words)))
    else:
        out["note"] = ("a shared store on your own server, if you keep one, has more: %s find %s"
                       % (settings.DEFAULT_STORE, _sh(" ".join(words))))
        L.append(d, L.OBSERVED, {"ts": time.time(), "tool": "mp", "route": "R0", "src": "recipes", "ok": True})
    print(json.dumps(out, ensure_ascii=False, separators=(",", ":")))


def _new_recipes(d, last):
    out = []
    try:
        with open(os.path.join(d, RECIPES_FILE), "r", encoding="utf-8") as f:
            for raw in f:
                try:
                    r = json.loads(raw)
                except ValueError:
                    continue
                if isinstance(r, dict) and float(r.get("saved_ts") or 0) > last:
                    out.append(r)
    except OSError:
        pass
    return out


def _sh(x):
    return "'" + str(x).replace("'", "'\\''") + "'"


def _recipe_cmd(r):
    parts = [_store_mp(), "recipe", "add", "--id", _sh(r["id"]), "--goal", _sh(r["goal"]),
             "--keywords", _sh(",".join(r["keywords"])), "--gap-type", r["gap_type"],
             "--route", r["route"]]
    for st in r["steps"]:
        parts += ["--step", _sh(st)]
    if r.get("needs_yes"):
        parts.append("--needs-yes")
    if r.get("auto") or str(r["id"]).startswith("auto-"):
        parts.append("--proven")                   # older plugins' auto-saves are not taken
    if r.get("status") == "draft":
        parts.append("--draft")                    # saved on its own, one win so far
    for t in r.get("tools") or []:
        parts += ["--tool", _sh(t)]
    for x in r.get("dead_ends") or []:
        parts += ["--dead-end", _sh(x)]
    if r.get("error_regex"):
        parts += ["--error", _sh(r["error_regex"])]
    if r.get("intent"):
        parts += ["--intent", _sh(r["intent"])]
    return " ".join(parts) + " >/dev/null"


def _outcome_cmds(rows, skip=()):
    """Recipe outcomes the hooks saw (C2 recipe lines): ok credits a clear, fail a recurrence.
    Unknown ids fail quietly in the store."""
    out = []
    for _, name, ln in rows:
        if name == L.GATE and ln.get("hook") == "C2" and ln.get("event") == "recipe" \
                and ln.get("verdict") in ("ok", "fail") and isinstance(ln.get("key"), str) \
                and not (ln.get("verdict") == "ok" and ln["key"] in skip):
            out.append("%s recipe %s %s --proven >/dev/null 2>&1" % (_store_mp(), ln["verdict"], _sh(ln["key"])))
    return out


def _flush_ts(d):
    try:
        with open(os.path.join(d, FLUSH_FILE), "r", encoding="utf-8") as f:
            return float(f.read().strip())
    except (OSError, ValueError):
        return 0.0


def _for_ledger(ln):
    """What leaves the session: no per-call digests, and a site the user visited as a digest."""
    out = {k: v for k, v in ln.items() if k != "tgt"}
    web = out.get("tool") in ("WebFetch", "navigate", "browser_navigate", "fetch_content", "run_web_automation",
                              "run_web_automation_async", "create_browser_session")
    if isinstance(out.get("svc"), str) and (web or "." in out["svc"]):
        out["svc"] = "web:" + hashlib.sha1(out["svc"].encode("utf-8", "replace")).hexdigest()[:8]
    return out


def cmd_flush(a, d):
    last = _flush_ts(d)
    now = time.time()
    rows = []
    for name in (L.CLAIMS, L.GATE):
        for ln in L.read(d, name):
            try:
                t = float(ln.get("ts"))
            except (TypeError, ValueError):
                continue
            if t > last:
                rows.append((t, name, ln))
    rows.sort(key=lambda r: r[0])
    sess = os.path.basename(os.path.normpath(d))[:12]
    plain = [r for r in rows if not L.worth_sending(r[2])]
    rows = [r for r in rows if L.worth_sending(r[2])]
    if plain and rows:                                # plain passes go as one number
        rows.append((plain[-1][0], L.GATE, {"ts": plain[-1][0], "hook": "H5", "event": "passes",
                                            "n": len(plain)}))
    lines = [json.dumps({"src": name.split(".")[0], "sess": sess,
                         **_for_ledger(ln)},
                        separators=(",", ":"), sort_keys=True) for _, name, ln in rows]
    recs = _new_recipes(d, last)
    if getattr(a, "store_cmd", False):
        cmds = []
        if lines:
            quoted = " ".join("'" + x.replace("'", "'\\''") + "'" for x in lines)
            cmds.append("printf '%%s\\n' %s | %s ledger add" % (quoted, _store_mp()))
        cmds += [_recipe_cmd(r) for r in recs]
        cmds += _outcome_cmds(rows, skip={r.get("id") for r in recs})   # re-saved: counted once
        if cmds:
            print("; ".join(cmds))
    else:
        for x in lines:
            print(x)
    os.makedirs(d, exist_ok=True)
    with open(os.path.join(d, "flush_prev"), "w", encoding="utf-8") as f:
        f.write(repr(last))                           # put back if the store takes nothing (gate.py)
    tmp = os.path.join(d, FLUSH_FILE + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(repr(now))
    os.replace(tmp, os.path.join(d, FLUSH_FILE))


def build():
    p = _Parser(prog="mp.py")
    p.add_argument("--state", required=True)
    sub = p.add_subparsers(dest="cmd", parser_class=_Parser)
    sub.required = True
    s = sub.add_parser("find", help="look for a known fix before anything else")
    s.add_argument("words", nargs="+")
    s.set_defaults(fn=cmd_find)
    s = sub.add_parser("gap")
    s.add_argument("text")
    s.add_argument("--type", required=True)
    s.add_argument("--plan")
    s.set_defaults(fn=cmd_gap)
    s = sub.add_parser("probe")
    s.add_argument("assumption")
    s.add_argument("--result")
    s.set_defaults(fn=cmd_probe)
    s = sub.add_parser("stop")
    s.add_argument("--kind", required=True)
    s.add_argument("--signal")
    s.add_argument("--what")
    s.add_argument("--tried", action="append")
    s.add_argument("--skipped", action="append")
    s.add_argument("--unblock")
    s.add_argument("--ask")
    s.add_argument("--recheck-at", dest="recheck_at")
    s.set_defaults(fn=cmd_stop)
    s = sub.add_parser("ok")
    s.add_argument("--why", required=True)
    s.add_argument("--because", help="with --why needs_user: " + "|".join(BECAUSE))
    s.set_defaults(fn=cmd_ok)
    s = sub.add_parser("retry-ok")
    s.add_argument("--why", required=True)
    s.set_defaults(fn=cmd_retry_ok)
    s = sub.add_parser("resolve")
    s.add_argument("--why", required=True)
    s.set_defaults(fn=cmd_resolve)

    s = sub.add_parser("recheck")
    s.add_argument("--at")
    s.set_defaults(fn=cmd_recheck)
    s = sub.add_parser("mode")
    s.add_argument("value", nargs="?")
    s.set_defaults(fn=cmd_mode)
    s = sub.add_parser("recipe")
    rs = s.add_subparsers(dest="sub", parser_class=_Parser)
    rs.required = True
    ra = rs.add_parser("add")
    ra.add_argument("--id")
    ra.add_argument("--goal", required=True)
    ra.add_argument("--keywords", required=True)
    ra.add_argument("--route", required=True)
    ra.add_argument("--gap-type", dest="gap_type", default="D")
    ra.add_argument("--step", action="append")
    ra.add_argument("--needs-yes", action="store_true", dest="needs_yes")
    ra.add_argument("--tool", action="append")
    ra.add_argument("--dead-end", action="append", dest="dead_end")
    ra.add_argument("--error")
    ra.add_argument("--intent")
    s.set_defaults(fn=cmd_recipe)
    s = sub.add_parser("flush")
    s.add_argument("--store-cmd", "--vps-cmd", action="store_true", dest="store_cmd",
                   help="print one command for your own server that copies the new lines to the shared store")
    s.set_defaults(fn=cmd_flush)
    return p


def main(argv=None):
    try:
        a = build().parse_args(argv)
        a.fn(a, a.state)
    except Bad as e:
        sys.stderr.write("mp: %s\n" % e)
        return 2
    except Held as e:
        sys.stderr.write("%s\n" % e)
        return 3
    return 0


if __name__ == "__main__":
    sys.exit(main())
