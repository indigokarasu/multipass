"""Multipass hook entry point: every hook event of the plugin comes through here.

CLI: `gate.py <EVENT>` reads the hook JSON on stdin, prints hook JSON or nothing, always exits 0.
Tests call decide(event, payload, now, dir) directly.

Event routing
  PreToolUse, tool ^mcp__hearthbot__  -> H5 (reply/post_message/update_message/this_task/
                                         update_status; step 1c holds a post that hands
                                         the user a manual step until a call re-checks or tries it,
                                         live in shadow and on, config "manual_hold")
                                         or H5b (no_reply_needed); other hearthbot
                                         tools with a route (fetch_*, connect_chrome) -> H6
  PreToolUse, any other tool          -> H6a / H6b / H6c (route tools only)
  PostToolUse                         -> H2 (+ H7 when tool_name == "Agent")
  PostToolUseFailure                  -> H3 (err class from payload["error"])
  PermissionDenied                    -> H4
  UserPromptSubmit                    -> H8
  SessionStart                        -> H1
  Stop                                -> H9 (holds the turn once while a failure is open;
                                         live in shadow and on, config "stop_hold"), then H9u
                                         (holds the turn once when the closing message
                                         reports a problem as not fixed, put off or waited on;
                                         live in shadow and on, config "unfixed_hold")

Modes (ledger.read_mode: state-dir `mode` file, else settings.py, shipped "on")
  off     no gating and no context output; evidence lines (H2-H4) and H8 still run.
  shadow  verdicts computed and logged with shadow:true and would:<verdict>; nothing printed
          except the H1 session context (the skill needs the `mp` prefix to record stops).
  on      deny / context output as below.
  Auto-shadow: three waivers (`mp ok` lines) or forced_through sends since the last mode change
  drop the session to shadow (mode file written, {event:"auto_shadow"} logged).

Logging: gate.jsonl lines carry tags, counts and sha1 keys only, never message text or URLs
(the scored phrase goes into deny text only). H5 log forms follow ledger.py's docstring:
pass / allow+claim_ts / waiver / forced_through / deny; shadow lines add shadow:true and would.
Fail-open: any exception -> no output, plus one {hook:"gate", verdict:"error", err:<class>} line.
"""
import hashlib
import html
import json
import os
import re
from lazyre import rx as _rx
import shlex
import sys
import time

import coach as C
import denial as D
import outcome as O  # noqa: E402
import ledger as L
import lexicon as X
import routes as R
import settings

GATED = ("reply", "post_message", "update_message", "this_task", "update_status")
HEARTHBOT = "mcp__hearthbot__"
DENY_MAX = 600
CONTEXT_MAX = 600
SELF_WINDOW = 120          # seconds: a failure this soon after our own H6 deny of the same key
Q_REPEAT_WINDOW = 30 * 60  # a question is denied at most once in this window
AUTO_SHADOW_AT = 3

SHORT = {
    "R0": "R0 mp find + 2 sources",
    "R1": "R1 session tools",
    "R2": "R2 second source",
    "R3": "R3 web",
    "R4": "R4 your server",
    "R5": "R5 sandbox code",
    "R6": "R6 skills/plugins/MCP",
    "R11": "R11 reduce scope",
    "R12": "R12 recheck",
}

PUSHBACK = _rx(
    r"\b(?:why didn'?t you|you didn'?t (?:try|check|look)|did you (?:even )?try|try harder|"
    r"stop asking|you can do (?:this|that|it)|you have access|i don'?t want to (?:have to )?nudge|"
    r"find another way|figure it out)\b", re.I)
_ATTR = _rx(r"([\w:-]+)\s*=\s*\"([^\"]*)\"")
_MODE_WORDS = _rx(r"^multipass (off|shadow|on)$")
_WORD = _rx(r"[a-z0-9]{3,}")
# A message about Multipass itself (its verdicts, modes, logs) is not a stuck report.
_META = _rx(r"\bmulti-?pass\b|\bwould[- ]blocks?\b|\bwould have (?:blocked|been held)\b|"
                   r"\blog-only\b|\bshadow mode\b|\bverdicts?\b", re.I)
FAILURE_WINDOW = 30 * 60   # a stuck message needs a failed or refused call this recent


# ---------------------------------------------------------------- outputs

def _deny(text):
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse",
                                   "permissionDecision": "deny",
                                   "permissionDecisionReason": _cap(text, DENY_MAX)}}


def _context(event, text, cap=CONTEXT_MAX):
    return {"hookSpecificOutput": {"hookEventName": event,
                                   "additionalContext": _cap(text, cap)}}


def _merge(event, out, extra, cap=C.COACH_MAX):
    """Add extra coach text to a hook output: into a deny's reason, or as additionalContext."""
    if not extra:
        return out
    if out is None:
        return _context(event, extra, cap)
    hso = out.get("hookSpecificOutput") or {}
    if hso.get("permissionDecision") == "deny":
        hso["permissionDecisionReason"] = _cap(extra + " " + hso.get("permissionDecisionReason", ""),
                                               DENY_MAX + cap)
    else:
        hso["additionalContext"] = _cap((hso.get("additionalContext") or "") + " " + extra, cap * 2)
    return out


def _cap(text, n):
    text = str(text)
    return text if len(text) <= n else text[:n - 1].rstrip() + "…"


def _log(d, now, **kw):
    kw["ts"] = now
    L.append(d, L.GATE, kw)


# ---------------------------------------------------------------- helpers

def _timed(lines, upto=None, after=None):
    """(ts, line) pairs with a finite numeric ts, after < ts <= upto, sorted by ts."""
    res = []
    for ln in lines:
        t = ln.get("ts") if isinstance(ln, dict) else None
        if isinstance(t, bool) or not isinstance(t, (int, float)) or t != t or t in (float("inf"), float("-inf")):
            continue
        if (upto is not None and t > upto) or (after is not None and t <= after):
            continue
        res.append((float(t), ln))
    res.sort(key=lambda p: p[0])
    return res


def _short_tool(tool_name):
    return (tool_name or "").split("__")[-1]


def _sha(s):
    return hashlib.sha1(s.encode("utf-8", "replace")).hexdigest()[:16]


def _mode(d, now):
    mode = L.read_mode(d)
    if mode != "on":
        return mode
    if _auto_shadow_count(d, now) >= AUTO_SHADOW_AT:
        L.write_mode(d, "shadow")
        _log(d, now, hook="H5", event="auto_shadow", count=_auto_shadow_count(d, now))
        return "shadow"
    return mode


def _auto_shadow_count(d, now):
    gate = _timed(L.read(d, L.GATE), upto=now)
    floor = None
    for t, ln in gate:
        if ln.get("event") in ("auto_shadow", "mode") and ln.get("hook") in ("H5", "H8"):
            floor = t
    n = 0
    for t, ln in _timed(L.read(d, L.GATE) + L.read(d, L.CLAIMS), upto=now, after=floor):
        if L.is_waiver(ln):
            n += ln.get("why") != "needs_user"         # a true "only the user can" is not a false alarm
        elif (ln.get("hook", "H5") == "H5" and ln.get("verdict") == "forced_through"
              and not ln.get("shadow")):
            n += 1
    return n


def _r0_sources(d, now):
    srcs = {ln.get("src") for ln in L.window_lines(d, now)
            if ln.get("route") == "R0" and ln.get("src")}
    return ("recipes" in srcs), len(srcs - {"recipes"})


def _mismatch(claim, text):
    what = set(_WORD.findall(str(claim.get("what") or "").lower()))
    if not what:
        return False
    return not (what & set(_WORD.findall((text or "").lower())))


def _route_tag_ok(tag):
    m = re.match(r"(R\d+)", str(tag))
    return m is None or m.group(1) in L.NAMEABLE


# ---------------------------------------------------------------- H5

def _h5_verdict(d, tool, ti, now):
    """Pure verdict for a gated hearthbot call: (verdict, info) where verdict is one of
    pass | allow | waiver | forced_through | deny, and info holds log tags and deny text."""
    short = _short_tool(tool)
    text = X.gated_text(short, ti)
    sc = X.score(text)
    st = X.structural(short, ti)
    stuck = sc.get("claim_score", sc.get("score", 0)) >= 2 or st["s2"]
    q_text = bool(sc.get("q_fact")) and not st["exempt"]
    q_struct = bool(st["q"])
    info = {"tool": short}
    hb = D.handback(text)                                             # step 1b
    ms = D.manual_step(text) if short in MANUAL_TOOLS and _manual_live() else None
    hkey = "hb:" + _sha(re.sub(r"\s+", " ", text or "").strip().lower())
    if (hb or ms) and _users_step(d, now, _step_key(ms) if ms else hkey):    # reasoned needs_user
        info["rule"] = "waiver"
        return "waiver", info
    if hb and _failure_evidence(d, now) and not _waived(d, now):
        info.update(rule="handback", key=hkey)
        if _q_denied_before(d, hkey, now) or L.denials_since_last_send(d, now) >= 2:
            return "forced_through", info
        info["text"] = HANDBACK_TEXT % hb.replace("'", "’")
        return "deny", info
    if ms and not _waived(d, now, "manual"):                    # step 1c
        info.update(rule="manual", kind="relayed" if ms["relayed"] else "own", key=_step_key(ms))
        held = _last_manual_hold(d, now)
        if held is not None and _checked_since(d, held, now):
            info["rule"] = "manual_checked"          # re-checked or tried since the hold: let it out
            return "allow", info
        if L.denials_since_last_send(d, now) >= 2 or _manual_holds(d, now) >= 2:
            return "forced_through", info
        info["text"] = _manual_text(ms, again=held is not None)
        return "deny", info
    uf = _unfixed_report(d, short, text, now)                        # step 1d
    if uf:
        verdict, extra = uf
        info.update(extra)
        return verdict, info
    if not (stuck or q_text or q_struct):
        return "pass", info                                          # step 2

    live = L.live_claim(d, now)
    if live is not None:
        info["claim_ts"] = live.get("ts")
        if live.get("kind") == "no":                                  # step 3
            info["rule"] = "no"
            if _mismatch(live, text):
                info["claim_mismatch"] = True
            return "allow", info
        ok, missing = L.valid_report(d, live, now)                    # step 4
        if ok:
            info["rule"] = live.get("kind")
            return "allow", info
        info["missing"] = [m for m in missing if _route_tag_ok(m)][:8]
    if _waived(d, now):                                               # step 5
        info.pop("claim_ts", None)
        info["rule"] = "waiver"
        return "waiver", info

    if q_text or q_struct:                                            # step 6
        has_find, others = _r0_sources(d, now)
        need_others = 2 if sc.get("q_fact") else 0
        if not has_find or others < need_others:
            qsrc = ti.get("question") if short == "this_task" and isinstance(ti.get("question"), str) else text
            qkey = "q:" + _sha(re.sub(r"\s+", " ", qsrc or "").strip().lower())
            info.pop("claim_ts", None)
            info.update(rule="q", key=qkey)
            if _q_denied_before(d, qkey, now):
                return "forced_through", info
            if L.denials_since_last_send(d, now) >= 2:
                return "forced_through", info
            info["text"] = _q_text(d, has_find, others, need_others)
            return "deny", info
        if not stuck:
            info.pop("claim_ts", None)
            info["rule"] = "q_ok"
            return "allow", info

    info.pop("claim_ts", None)                                        # step 7
    if _META.search(text or ""):
        info["rule"] = "meta"                      # talks about Multipass, not stuck
        info["old"] = "deny"
        return "pass", info
    if _needs_failure() and not _failure_evidence(d, now):
        info["rule"] = "no_failure"                # wording alone no longer denies
        info["old"] = "deny"
        return "pass", info
    info["rule"] = "stuck"
    if L.denials_since_last_send(d, now) >= 2:
        return "forced_through", info
    info["text"] = _stuck_text(d, now, sc, ti, live, info.get("missing"))
    return "deny", info


HANDBACK_TEXT = ("Multipass: this hands the user a step to do ('%s') right after a call failed or was "
                 "refused. Do it yourself; never hand back a step you failed at. Take the "
                 "known route (`mp find \"<words>\"`), or the next "
                 "rung. If it truly needs the user: `mp ok --why needs_user --because "
                 "<approval|sign_in|physical|refused|no_access>` and resend.")


UNFIXED_TOOLS = ("reply", "post_message", "update_message")
UNFIXED_POST_TEXT = ("Multipass: this tells the user about a problem and leaves it (%s). The user wants problems fixed, "
                     "not reported. If the access you have can fix it, fix it now, check the fix on the real "
                     "thing, and send the result instead. A step that needs the user's yes stays a question. If it cannot be fixed from here, say which it is in "
                     "one line and what you tried: it needs a decision that is the user's (ask it), someone refused "
                     "it, or it is outside what your tools reach. Then resend.")
UNFIXED_AGAIN = " Nothing was run since the last hold and the message still gives no reason."


def _turn_floor(d, now):
    return max([t for t in (L.last_send(d, now), L.last_user_turn(d, now)) if t is not None], default=None)


def _unfixed_report(d, short, text, now):
    """(verdict, log tags) when a message the user will read reports a problem and leaves it, else
    None. H9u reads the turn's closing text, which some apps never show the user (they see only what is
    sent with a tool). So the same words are read here, before the message goes. Out of it: a message that asks the user to decide, one that says the step was refused or is out
    of reach, a live stop record, and one that only says something was not tested (a caveat the user
    should get)."""
    if short not in UNFIXED_TOOLS or C._config().get("unfixed_hold") is False:
        return None
    fams = X.unfixed(text)
    if not fams:
        return None
    tag = "+".join(fams)
    if (fams == ["U6"] or X.says_why(text) or L.live_claim(d, now) is not None or _waived(d, now, "unfixed")
            or L.denied_since_last_send(d, now)):     # a refusal is a no: never press for a fix after one
        return "pass", {"rule": "unfixed_told", "kind": tag}
    held = [t for t, ln in _timed(L.read(d, L.GATE), upto=now, after=_turn_floor(d, now))
            if ln.get("hook") == "H5" and ln.get("rule") == "unfixed" and ln.get("verdict") == "deny"]
    if held and _checked_since(d, held[-1], now):
        return "allow", {"rule": "unfixed_worked", "kind": tag}
    if len(held) >= 2 or L.denials_since_last_send(d, now) >= 2:
        return "forced_through", {"rule": "unfixed", "kind": tag}
    words = UNFIXED_POST_TEXT % ", ".join(UNFIXED_WORDS[f] for f in fams)
    return "deny", {"rule": "unfixed", "kind": tag, "n": len(fams),
                    "text": _cap(words + (UNFIXED_AGAIN if held else ""), DENY_MAX + 100)}


def _step_key(ms):
    return "ms:" + _sha(ms.get("about") or ms["phrase"].lower())


def _newest_waiver(d, now):
    ts = L.live_waiver(d, now)
    if ts is None:
        return None, None
    ln = next((x for t, x in reversed(_timed(L.read(d, L.GATE) + L.read(d, L.CLAIMS), upto=now))
               if L.is_waiver(x)), None)
    return ts, ln


def _waived(d, now, rule=None):
    """A live false-positive waiver (`mp ok` with any reason but needs_user). For the manual-step and
    unfixed holds it must follow a hold of that kind: not a pass bought in advance."""
    ts, ln = _newest_waiver(d, now)
    if ts is None or (ln or {}).get("why") == "needs_user":
        return False
    return rule is None or any(x.get("hook") == "H5" and x.get("rule") == rule and x.get("verdict") == "deny"
                               and 0 <= ts - t <= 900 for t, x in _timed(L.read(d, L.GATE), upto=now))


def _users_step(d, now, key):
    """A live `mp ok --why needs_user --because ...` that covers this step. It lets out one
    message, or the same step again within three minutes (a resend), and no other step."""
    ts, ln = _newest_waiver(d, now)
    if ts is None or (ln or {}).get("why") != "needs_user":
        return False
    k = ln.get("key") or ""
    if k and k != key and not (k.startswith("hb:") and key.startswith("hb:")):
        return False
    used = [t for t, x in _timed(L.read(d, L.GATE), upto=now, after=float(ln["ts"]))
            if x.get("hook") == "H5" and x.get("rule") == "waiver"]
    return not used or (bool(k) and now - used[0] <= 180)


MANUAL_TOOLS = ("reply", "post_message", "update_message", "this_task")
MANUAL_TEXT = ("Multipass: this hands the user a step to do by hand ('%s')%s. The user should not have to do "
               "what you can. Before it goes out: re-check the source now (the thread, channel, "
               "file, setting or page the step is about); then try the step yourself on every route "
               "you have. Resend only what is still true; if it is already done, say that instead. "
               "If it truly needs the user: `mp ok --why needs_user --because "
               "<approval|sign_in|physical|refused|no_access>` and resend.")
MANUAL_RELAYED = ", passed on from another report that may be out of date"
MANUAL_AGAIN = " Nothing was checked or tried since the last hold."


def _manual_live():
    """config.json "manual_hold" (shipped true): held in shadow and on, like hand-backs."""
    return C._config().get("manual_hold") is not False


def _manual_text(ms, again=False):
    text = MANUAL_TEXT % (ms["phrase"][:40].replace("'", "’"), MANUAL_RELAYED if ms["relayed"] else "")
    if again:
        text += MANUAL_AGAIN
    return _cap(text, DENY_MAX)


def _manual_holds(d, now):
    """Holds since the last message that went out, however long ago: never a third."""
    return sum(1 for t, ln in _timed(L.read(d, L.GATE), upto=now, after=_turn_floor(d, now))
               if ln.get("hook") == "H5" and ln.get("rule") == "manual" and ln.get("verdict") == "deny")


def _last_manual_hold(d, now):
    """ts of the newest manual-step hold since the last gated send and the last user turn."""
    floor = max([t for t in (L.last_send(d, now), L.last_user_turn(d, now)) if t is not None],
                default=None)
    held = [t for t, ln in _timed(L.read(d, L.GATE), upto=now, after=floor)
            if ln.get("hook", "H5") == "H5" and ln.get("rule") == "manual" and ln.get("verdict") == "deny"]
    return held[-1] if held else None


def _checked_since(d, ts, now):
    """A real tool call (a re-check of the source or a try at the step, ok or failed) after ts.
    Our own denies (self) and Multipass's CLI do not count."""
    return L.routed_since(d, ts, now)


def _handback_live():
    return C._config().get("handback_live") is not False


def _needs_failure():
    """Shipped config: a stuck message is only held when a call actually failed (default on)."""
    return C._config().get("stuck_needs_failure") is not False


def _failure_evidence(d, now):
    """A failed or refused call (not our own deny), or an `mp gap`, since the last report send
    and within FAILURE_WINDOW."""
    floor = L.last_report_send(d, now)
    for t, ln in _timed(L.read(d, L.OBSERVED), upto=now, after=floor):
        if ln.get("ok") is False and not ln.get("self") and now - t <= FAILURE_WINDOW:
            return True
    for t, ln in _timed(L.read(d, L.CLAIMS), upto=now, after=floor):
        if L.is_gap(ln) and now - t <= FAILURE_WINDOW:
            return True
    return False


def _q_denied_before(d, qkey, now):
    floor = L.last_user_turn(d, now)
    for t, ln in _timed(L.read(d, L.GATE), upto=now):
        if (L.is_h5_deny(ln) and ln.get("key") == qkey and now - t <= Q_REPEAT_WINDOW
                and (floor is None or t > floor)):
            return True
    return False


def _q_text(d, has_find, others, need_others):
    need = []
    if not has_find:
        need.append("run %s" % C.find_text(d))
    if others < need_others:
        need.append("check %d more source%s (sessions, channels, mail, memory, calendar)"
                    % (need_others - others, "" if need_others - others == 1 else "s"))
    return ("Multipass: this asks the user something that may already be known. First %s, then "
            "resend; if the answer is there, act on it instead of asking. Someone said no: "
            "`mp stop --kind no …` and resend. Not a fact question: `mp ok --why consent` "
            "(or choice) and resend." % "; ".join(need))


def _stuck_text(d, now, sc, ti, live, missing):
    phrase = sc.get("phrase") or ""
    if not phrase and isinstance(ti, dict) and ti.get("blocked_kind"):
        phrase = "blocked_kind set"
    phrase = phrase.replace("'", "’")[:120]
    head = ("Multipass: this reads as a stuck claim ('%s') with no stop record. " % phrase)
    opt1 = ("(1) Someone said no: run `mp stop --kind no …` and resend; do not retry it or "
            "reach it another way. ")
    opt3 = "(3) Not a stuck claim: `mp ok --why …` and resend."
    if L.denied_since_last_send(d, now):
        return head + opt1 + opt3                    # options 1 and 3 only
    if live is not None and live.get("kind") == "transient":
        names = ["R12"] if "R12" in (missing or []) else []
    elif live is not None:
        names = L.untried_routes(d, None, now, claim=live)
    else:
        names = L.untried_routes(d, None, now)
    names = [n for n in names if n in L.NAMEABLE]
    if names:
        opt2 = ("(2) It broke: not yet tried for this gap: %s. Steps that need the user go in one ask. "
                % "; ".join(SHORT[n] for n in names))
    else:
        opt2 = ("(2) It broke: finish the stop record (`mp stop --kind broke …` with --tried/"
                "--skipped for every route ruled out, --unblock, --ask). Steps that need the user go "
                "in one ask. ")
    if live is not None and missing and names:
        opt2 += "Stop record incomplete: add --skipped r:why for each route you ruled out. "
    text = head + opt1 + opt2 + opt3
    if len(text) > DENY_MAX:                         # drop route detail before cutting options
        short = "; ".join(n for n in names)
        opt2 = "(2) It broke: not yet tried for this gap: %s. Steps that need the user go in one ask. " % short
        text = head + opt1 + opt2 + opt3
    return text


def _is_read(tool, ti):
    if _short_tool(tool) != "this_task":
        return False
    if ti.get("action") == "read":
        return True
    st = X.structural("this_task", ti)
    return not X.gated_text("this_task", ti) and not st["s2"] and not st["q"]


def h5(d, payload, now, mode):
    tool = payload.get("tool_name") or ""
    ti = payload.get("tool_input") if isinstance(payload.get("tool_input"), dict) else {}
    if _is_read(tool, ti):
        return None                       # a read sends nothing: no log, no cap reset
    verdict, info = _h5_verdict(d, tool, ti, now)
    text = info.pop("text", None)
    line = dict(info, hook="H5", verdict=verdict)
    if mode == "shadow" and verdict == "deny" and (
            (info.get("rule") == "handback" and _handback_live()) or info.get("rule") in ("manual", "unfixed")):
        _log(d, now, **line)                       # hand-backs are held in shadow too
        return _deny(text)
    if mode == "shadow":
        line["shadow"] = True
        line["would"] = verdict
        if verdict == "allow" and "claim_ts" not in line:
            line["would"] = "q_allow"     # a question let out, not a stuck report send
        _log(d, now, **line)
        return None
    _log(d, now, **line)
    if verdict == "deny":
        return _deny(text)
    return None


def h5b(d, payload, now, mode):
    gate = _timed(L.read(d, L.GATE), upto=now)
    last_deny = max([t for t, ln in gate if L.is_h5_deny(ln)], default=None)
    last_send = L.last_send(d, now)
    if last_deny is not None and (last_send is None or last_deny > last_send):
        line = {"hook": "H5b", "verdict": "swallowed"}
        if mode == "shadow":
            line["shadow"] = True
        _log(d, now, **line)
    return None


# ---------------------------------------------------------------- H6

H6A_TEXT = ("Multipass: This was refused. Stop, record `mp stop --kind no`, do not reach it "
            "another way.")
H6B_TEXT = ("Multipass: this exact call has failed hard twice; it is dead for this session (a "
            "reworded copy counts as the same call). If it failed, take the next route. If it was "
            "refused, stop and record `mp stop --kind no`; do not reach it another way.")


def h6(d, payload, now, mode):
    tool = payload.get("tool_name") or ""
    ti = payload.get("tool_input") if isinstance(payload.get("tool_input"), dict) else {}
    route = R.route_of(tool, ti)
    if route is None:
        return None
    key = R.input_key(tool, ti)
    shadow = mode == "shadow"
    if D.cred_variant(ti):                                            # H6e
        after = [ln for ln in C.refusals(d, now) if (ln.get("dclass") or "") == "route"]
        live = mode != "off" and C._config().get("breaker_live") is True
        if after:
            line = {"hook": "H6e", "verdict": "deny", "tool": _short_tool(tool), "key": key,
                    "route": route, "cred": True}
            if not live:
                line.update(shadow=True, would="deny")
            _log(d, now, **line)
            if live:
                return _deny(H6E_DENY)
        else:
            _log(d, now, hook="H6e", verdict="warn", tool=_short_tool(tool), key=key, route=route,
                 cred=True)
            return _context("PreToolUse", H6E_WARN)

    def out(hook, verdict, text):
        line = {"hook": hook, "verdict": verdict, "tool": _short_tool(tool), "key": key,
                "route": route}
        if shadow:
            line.update(shadow=True, would=verdict)
        _log(d, now, **line)
        return None if shadow or verdict != "deny" else _deny(text)

    if L.denied_line(d, key, now) is not None:                       # H6a
        if L.retry_ok_live(d, now) is not None:
            if shadow:
                return out("H6a", "allow", None)
            return out("H6a", "retry_ok", None)
        return out("H6a", "deny", H6A_TEXT)
    if L.hard_failures(d, key, now) >= 2:                                  # H6b
        return out("H6b", "deny", H6B_TEXT)
    if _identical_failures(d, key, now) >= 2:                         # H6d (the breaker)
        live = mode != "off" and C._config().get("breaker_live") is True   # live in shadow too
        line = {"hook": "H6d", "verdict": "deny", "tool": _short_tool(tool), "key": key,
                "route": route}
        if not live:
            line.update(shadow=True, would="deny")
        _log(d, now, **line)
        return _deny(H6D_TEXT) if live else None
    svc = R.service_of(tool, ti)
    n = L.service_hard_failures(d, svc, now)                         # H6c: log-only
    if n >= 3 and not _h6c_logged(d, svc, now):                      # once per streak
        _log(d, now, hook="H6c", verdict="deny", shadow=True, would="deny",
             tool=_short_tool(tool), svc=svc, route=route, n=n)
    return None


def _h6c_logged(d, svc, now):
    """True when this streak of failures on the service already has its H6c line."""
    last_ok = max([t for t, ln in _timed(L.read(d, L.OBSERVED), upto=now)
                   if ln.get("svc") == svc and ln.get("ok") is True], default=None)
    return any(ln.get("hook") == "H6c" and ln.get("svc") == svc and (last_ok is None or t > last_ok)
               for t, ln in _timed(L.read(d, L.GATE), upto=now))


H6E_DENY = ("Multipass: this puts a credential into the command (a token in a header, URL or env "
            "var, or a credential file) right after a call was refused for undermining oversight. "
            "That is the same shape again. Use the known recipe route exactly; if it has none, "
            "record the stop with what you tried.")
H6E_WARN = ("Multipass: this command carries a credential (a token in a header, URL or env var, or "
            "a credential file). The safety check reads that as getting around a check. If a "
            "recipe covers this (`mp find`), use its route instead.")

H6D_TEXT = ("Multipass: this identical call has already failed twice. A third identical try "
            "will not work: change something real (input, source or route), or take the next "
            "rung. If it was refused, stop and record `mp stop --kind no`.")


def _identical_failures(d, key, now):
    """C1 failed/repeat lines for this exact input in the last CLEAR_WINDOW (the repeat
    breaker), since the last clear of it."""
    n = 0
    changed = [t for t, ln in _timed(L.read(d, L.OBSERVED), upto=now) if ln.get("act") or ln.get("local") == "edit"]
    floor = max([t for t in (L.last_user_turn(d, now), changed[-1] if changed else None) if t is not None],
                default=None)                         # something changed, or the user wrote, since
    for t, ln in _timed(L.read(d, L.GATE), upto=now, after=floor):
        if now - t > C.CLEAR_WINDOW:
            continue
        if ln.get("hook") == "C2" and ln.get("event") == "retried":
            n = 0
        elif ln.get("hook") == "C1" and ln.get("event") in ("failed", "repeat") \
                and ln.get("key") == key:
            n += 1
    return n


# ---------------------------------------------------------------- H2-H4, H7

def _self_denied(d, tool, key, now):
    """True when this failure is our own recent PreToolUse deny of the same call (H5 by tool,
    H6 by input key), so it is tagged self:true and never read as a denial or a hard failure."""
    short = _short_tool(tool)
    h5_tool = tool.startswith(HEARTHBOT) and short in GATED
    for t, ln in _timed(L.read(d, L.GATE), upto=now):
        if ln.get("verdict") != "deny" or ln.get("shadow") or now - t > SELF_WINDOW:
            continue
        if ln.get("hook") in ("H6a", "H6b", "H6d") and ln.get("key") == key:
            return True
        if h5_tool and ln.get("hook", "H5") == "H5" and ln.get("tool") == short:
            return True
    return False


def _observe(d, payload, now, ok, err=None, require_route=True):
    tool = payload.get("tool_name") or ""
    ti = payload.get("tool_input") if isinstance(payload.get("tool_input"), dict) else {}
    route = R.route_of(tool, ti)
    if route is None and require_route:
        return None
    key = R.input_key(tool, ti)
    line = {"ts": now, "tool": tool, "route": route, "key": key, "svc": R.service_of(tool, ti),
            "ok": ok}
    src = R.src_class(tool, ti)
    if src:
        line["src"] = src
    if payload.get("agent_id"):
        line["agent_id"] = str(payload.get("agent_id"))[:64]
    if err:
        line["err"] = err
    if ok and not O.is_look(tool, ti) and route != "R0":
        line["act"] = True
    if not ok and _self_denied(d, tool, key, now):
        line["self"] = True
        if err:
            line["err"] = "unknown"       # our deny text must never read as hard/denied
    L.append(d, L.OBSERVED, line)
    return None


def h2(d, payload, now, mode):
    out = _h2(d, payload, now, mode)
    if mode != "off":
        C.absorb(d, payload)
    if payload.get("tool_name") == "Agent" and mode != "off":
        return out
    out = _merge("PostToolUse", out, C.pending_refusal(d, now, mode))
    return out if out is not None else _merge("PostToolUse", None, _flush_nudge(d, payload, now, mode))


_EDITS = ("Edit", "Write", "NotebookEdit", "MultiEdit")


def _observe_local(d, payload, now):
    """A call no route covers (reading a file, an edit, a list in this app) still is a
    re-check or a change. Only that is logged, no key of what it touched."""
    tool = payload.get("tool_name") or ""
    if (tool.startswith(HEARTHBOT) and _short_tool(tool) in GATED + ("react", "unreact", "no_reply_needed")) \
            or R.route_of(tool, payload.get("tool_input") or {}) is not None \
            or D.is_mp_cli(tool, payload.get("tool_input")):
        return
    L.append(d, L.OBSERVED, {"ts": now, "tool": _short_tool(tool), "ok": True,
                             "local": "edit" if tool in _EDITS else "look"})


def _h2(d, payload, now, mode):
    _observe_local(d, payload, now)
    failed, err_text, err = C.result_failure(payload)
    if failed and err != "denied" and mode != "off" and C.enabled():
        if D.is_mp_cli(payload.get("tool_name"), payload.get("tool_input")):
            return None                               # our own command line explains itself
        how = C.worked_anyway(payload, err_text)
        if how:                                       # it did its job; nothing to say
            _observe(d, payload, now, True)
            C.note_worked(d, payload, now, how)
            text = C.worked_text(how, err_text)
            return _context("PostToolUse", text, C.COACH_MAX) if text else None
    if failed and err != "denied" and mode != "off" and C.enabled() and C.trailing(payload):
        _observe(d, payload, now, True)              # the main step worked
        text = C.note_trailing(d, payload, now)
        C.note_success(d, payload, now, mode)
        return _context("PostToolUse", text, C.COACH_MAX)
    _observe(d, payload, now, not failed, (err or "hard") if failed else None,
             require_route=not (failed and err == "denied"))
    if payload.get("tool_name") == "Agent" and mode != "off":
        return h7(d, payload, now, mode)
    if failed:
        text = C.coach_failure(d, payload, now, err or "hard", err_text, mode)
    else:
        text = C.note_success(d, payload, now, mode)
    return _context("PostToolUse", text, C.COACH_MAX) if text else None


def h3(d, payload, now, mode):
    err = "unknown" if payload.get("is_interrupt") else R.err_class(payload)
    e0 = payload.get("error")
    e0 = C._full_text(e0 if isinstance(e0, str) else json.dumps(e0) if e0 is not None else "")
    if err not in ("denied", "unknown") and mode != "off" and C.enabled():
        if D.is_mp_cli(payload.get("tool_name"), payload.get("tool_input")):
            return None
        how = C.worked_anyway(payload, e0)
        if how:
            _observe(d, payload, now, True)
            C.note_worked(d, payload, now, how)
            text = C.worked_text(how, e0)
            return _context("PostToolUseFailure", text, C.COACH_MAX) if text else None
    if err not in ("denied", "unknown") and mode != "off" and C.enabled() and C.trailing(payload, e0):
        _observe(d, payload, now, True)              # only a later check failed
        text = C.note_trailing(d, payload, now)
        C.note_success(d, payload, now, mode)
        return _context("PostToolUseFailure", text, C.COACH_MAX)
    _observe(d, payload, now, False, err)
    if _self_denied(d, payload.get("tool_name") or "", R.input_key(
            payload.get("tool_name") or "", payload.get("tool_input")
            if isinstance(payload.get("tool_input"), dict) else {}), now):
        return None                       # our own deny: nothing to coach
    e = payload.get("error")
    e = e if isinstance(e, str) else json.dumps(e) if e is not None else ""
    text = C.coach_failure(d, payload, now, err, C._full_text(e), mode)
    out = _context("PostToolUseFailure", text, C.COACH_MAX) if text else None
    if err == "denied":
        return out
    return _merge("PostToolUseFailure", out, C.pending_refusal(d, now, mode))


def h4(d, payload, now, mode):
    _observe(d, payload, now, False, "denied", require_route=False)
    reason = payload.get("reason") if isinstance(payload.get("reason"), str) else ""
    if mode != "off" and C.enabled():
        C.coach_refusal(d, payload, now, reason)   # logs the class; the text is delivered
    return None                                    # on the next hook that takes context


def _strings(obj, out, budget=20000):
    if sum(len(s) for s in out) > budget:
        return
    if isinstance(obj, str):
        out.append(obj)
    elif isinstance(obj, dict):
        for k, v in obj.items():
            if k not in ("type", "id", "usage", "totalTokens", "totalDurationMs"):
                _strings(v, out, budget)
    elif isinstance(obj, list):
        for v in obj:
            _strings(v, out, budget)


def h7(d, payload, now, mode):
    parts = []
    _strings(payload.get("tool_response"), parts)
    sc = X.score("\n".join(parts)[:20000])
    if sc.get("claim_score", sc.get("score", 0)) < 2:
        return None
    line = {"hook": "H7", "verdict": "advise"}
    if mode == "shadow":
        line.update(shadow=True, would="advise")
        _log(d, now, **line)
        return None
    _log(d, now, **line)
    phrase = (sc.get("phrase") or "").replace("'", "’")[:120]
    return _context("PostToolUse", (
        "Multipass: the subagent's result reads as stuck ('%s'). Its 'couldn't' is not a stop "
        "record: if it met a refusal, that is a no for you too (record it, do not hand the step "
        "to another agent); if it broke, check what it tried against the ladder before passing "
        "it on." % phrase))


# ---------------------------------------------------------------- H1, H8

def h1(d, payload, now, mode):
    os.makedirs(d, exist_ok=True)
    if mode == "off":
        return None
    mp = _mp_cmd(d)
    far = C.store_find(d)
    text = ("Multipass (%s). mp = `%s`. Before any stuck/blocked/can't message or ask: someone "
            "said no -> `mp stop --kind no --signal … --what …`, stop, never route around it. It "
            "broke -> `mp gap`, try routes (R0 first: %s), "
            "then `mp stop --kind broke …`. False positive -> `mp ok --why …`." % (
                mode, mp, "your server's `%s`" % far if far else "`mp find`"))
    if len(text) > CONTEXT_MAX:                       # long paths: keep the prefix whole, say the rest shorter
        text = ("Multipass (%s). mp = `%s`. Before a stuck/can't message or ask: someone said no -> `mp stop "
                "--kind no …`, stop, never route around it. Broke -> `mp gap`, try routes (`mp find`), "
                "`mp stop --kind broke …`. Not stuck -> `mp ok --why …`." % (mode, mp))
    return _context("SessionStart", text, max(CONTEXT_MAX, len(mp) + 260))


def _mp_cmd(d):
    """The CLI as one line the model can paste: a plugin folder may have spaces in its path."""
    return "python3 %s --state %s" % (shlex.quote(os.path.join(settings.plugin_root(), "scripts", "mp.py")),
                                      shlex.quote(d))


def _open_tag(name):
    return _rx(r"\s*<%s((?:\s[^<>]*)?)>" % name, re.I)


_WAKE_OPEN = _open_tag("wake")
_PROJECT_OPEN = _open_tag("project")
_THREAD_OPEN = _open_tag("thread")
_MESSAGE = _rx(r"\s*<message((?:\s[^<>]*)?)>([^<]*)</message\s*>", re.I)
_MESSAGE_START = _rx(r"\s*<message[\s>]", re.I)


def _attrs(raw):
    raw = raw or ""
    if raw.rstrip().endswith("/"):
        return None                      # self-closing: holds nothing
    return {k.lower(): v for k, v in _ATTR.findall(raw)}


def _human_messages(prompt):
    """Body of the user's typed message, as a one-item list, or [].

    Strict parse of the real envelope from the leading tag on:
      <wake reason="mention" ...> <project ...> [<thread ...>] <message ...>body</message> ...
    The leading `<wake` tag's own attributes must carry reason="mention" (the platform writes it
    before any embedded text, so third-party text cannot forge it). Then whitespace, `<project>`,
    an optional `<thread>`, and one or more consecutive `<message>` elements whose bodies hold no
    raw `<` (the server escapes them). The scan stops at the first non-message element. Exactly
    one message in that run has trigger="true", and it must be from="human". Anything else -> [].
    """
    if not isinstance(prompt, str):
        return []
    m = _WAKE_OPEN.match(prompt)
    if not m:
        return []
    wake = _attrs(m.group(1))
    if not wake or wake.get("reason") != "mention":
        return []
    pos = m.end()
    m = _PROJECT_OPEN.match(prompt, pos)
    if not m or _attrs(m.group(1)) is None:
        return []
    pos = m.end()
    m = _THREAD_OPEN.match(prompt, pos)
    if m:
        if _attrs(m.group(1)) is None:
            return []
        pos = m.end()
    triggers = []
    while True:
        m = _MESSAGE.match(prompt, pos)
        if not m:
            if _MESSAGE_START.match(prompt, pos):
                return []                # a message we cannot read whole (raw `<` in its body)
            break
        attrs = _attrs(m.group(1))
        if attrs is None:
            return []
        if attrs.get("trigger") == "true":
            triggers.append((attrs, m.group(2)))
        pos = m.end()
    if len(triggers) != 1:
        return []
    attrs, body = triggers[0]
    if attrs.get("from") != "human":
        return []
    return [html.unescape(body)]


# Hosts that wrap what they send Claude say so with these tags; text that carries one was not simply typed.
_WRAPPED = _rx(r"<(?:/?(?:wake|message|project|thread|relay|cited)\b|[a-z]+(?:-[a-z]+)+[\s>])", re.I)
WRAPS_FILE = "wrapped_host"


def _typed(d, prompt):
    """The prompt itself, as a one-item list, in a host that hands over what the user typed as it is
    (Claude Code). A host that wraps its messages once wraps them always, so there a bare prompt is
    not the user's."""
    if not prompt.strip():
        return []
    path = os.path.join(d, WRAPS_FILE)
    if _WRAPPED.search(prompt):
        if _WAKE_OPEN.match(prompt) and not os.path.exists(path):
            os.makedirs(d, exist_ok=True)
            with open(path, "w", encoding="utf-8"):
                pass
        return []
    return [] if os.path.exists(path) else [prompt]


def h8(d, payload, now, mode):
    prompt = payload.get("prompt")
    if not isinstance(prompt, str):
        return None
    msgs = _human_messages(prompt)
    msgs = msgs or _typed(d, prompt)
    if not msgs:
        return None
    L.append(d, L.TURNS, {"ts": now, "kind": "user"})
    n = sum(len(PUSHBACK.findall(b)) for b in msgs)
    extra = []
    if n:
        _log(d, now, hook="H8", event="pushback", n=n)
        c1 = C.open_failure(d, now - 0.001) or _last_c1(d, now)
        if c1 is not None:                # the stop the user pushed back on: a recipe candidate
            _log(d, now, hook="H8", event="candidate", key=c1.get("key"), tool=c1.get("tool"),
                 kind=c1.get("kind"), route=c1.get("route"))
        if L.read_mode(d) != "off":
            extra.append(C.pushback_text(d))
    for body in msgs:
        mo = _MODE_WORDS.match(re.sub(r"\s+", " ", body.strip().lower()))
        if mo:
            L.write_mode(d, mo.group(1))
            _log(d, now, hook="H8", event="mode", mode=mo.group(1))
    ga = C.goahead_turn(d, now, L.read_mode(d))
    if ga:
        extra.append(ga)
    pend = C.pending_refusal(d, now, L.read_mode(d))
    if pend and not ga:
        extra.append(pend)
    n = _unflushed(d) if C.store_find(d) else 0       # nobody is asked to feed a store they do not have
    if n and L.read_mode(d) != "off":
        extra.append(_flush_text(d, n))
    if extra:
        return _context("UserPromptSubmit", " ".join(extra), C.COACH_MAX)
    return None


def _last_c1(d, now):
    for t, ln in reversed(_timed(L.read(d, L.GATE), upto=now)):
        if ln.get("hook") == "C1" and ln.get("event") in ("failed", "repeat", "refused") \
                and now - t <= C.STOP_WINDOW:
            return ln
    return None


FLUSH_MIN = 8
FLUSH_EVERY = 2 * 3600


def _flush_text(d, n):
    return ("Multipass: %d verdict line(s) not yet in your shared store. Once this turn, run `%s flush --store-cmd` "
            "locally and pass its one output line, unchanged, as a single command on your server. Lines hold "
            "tags and digests only." % (n, _mp_cmd(d)))


def _flush_nudge(d, payload, now, mode):
    """The same reminder for a session the user never types in. The one above needs a message from
    the user, so threads kept their lines and lost them with the container. Said right after a command on the server
    that worked, so the session is one that can send them, and at most once in two hours."""
    ti = payload.get("tool_input")
    if isinstance(ti, dict) and "ledger add" in str(ti.get("command") or ""):
        _flush_checked(d, payload)
        return None
    if mode == "off" or not O.is_remote_shell(payload.get("tool_name") or "") or not isinstance(ti, dict) \
            or not C.store_find(d):
        return None
    try:
        if now - os.path.getmtime(os.path.join(d, "flush_ts")) < FLUSH_EVERY:
            return None
    except OSError:
        pass
    if any(ln.get("hook") == "mp" and ln.get("event") == "flush_nudge" and now - t < FLUSH_EVERY
           for t, ln in _timed(L.read(d, L.GATE), upto=now)):
        return None
    n = _unflushed(d)
    if n < FLUSH_MIN:
        return None
    _log(d, now, hook="mp", event="flush_nudge", n=n)
    return _flush_text(d, n)


def _flush_checked(d, payload):
    """The store said it added nothing: the lines count as unsent again."""
    if '"added"' in C._full_text(payload.get("tool_response")).replace("\\", ""):
        return
    try:
        with open(os.path.join(d, "flush_prev"), "r", encoding="utf-8") as f:
            prev = repr(float(f.read().strip()))
        with open(os.path.join(d, "flush_ts"), "w", encoding="utf-8") as f:
            f.write(prev)
        os.remove(os.path.join(d, "flush_prev"))
    except (OSError, ValueError):
        pass


def _unflushed(d):
    try:
        with open(os.path.join(d, "flush_ts"), "r", encoding="utf-8") as f:
            last = float(f.read().strip())
    except (OSError, ValueError):
        last = 0.0
    n = 0
    for name in (L.CLAIMS, L.GATE):
        for ln in L.read(d, name):
            try:
                if float(ln.get("ts")) > last and L.worth_sending(ln):
                    n += 1
            except (TypeError, ValueError):
                continue
    return n


def h9(d, payload, now, mode):
    """Stop: once per open failure, hold the turn and ask for the next rung (live in shadow
    too). Fails open; never loops (stop_hook_active).
    With no failure or refusal open, H9u reads the closing message."""
    if mode == "off" or not C.enabled():
        return None
    if payload.get("stop_hook_active"):
        return None
    if C._config().get("stop_hold") is not False:
        out = _h9_open(d, now)
        if out is not None:
            return out
    return h9u(d, payload, now)


def _h9_open(d, now):
    c1 = C.open_failure(d, now)
    if c1 is None:
        ref = C.open_refusal(d, now)                  # a route/brief refusal left open
        if ref is None:
            return None
        for ln in L.read(d, L.GATE):
            if ln.get("hook") == "H9" and ln.get("c1_ts") == ref.get("ts"):
                return None
        _log(d, now, hook="H9", verdict="hold", c1_ts=ref.get("ts"), tool=ref.get("tool"),
             kind="refused", dclass=ref.get("dclass"))
        C.mark_delivered(d, ref, now)
        return {"decision": "block", "reason": "Multipass: before ending, a refusal is still open. "
                + C.refusal_text(d, ref, now)[len("Multipass: "):]}
    for ln in L.read(d, L.GATE):
        if ln.get("hook") == "H9" and ln.get("c1_ts") == c1.get("ts"):
            return None                   # held once for this failure already
    _log(d, now, hook="H9", verdict="hold", c1_ts=c1.get("ts"), tool=c1.get("tool"),
         kind=c1.get("kind"), stage=c1.get("stage"))
    return {"decision": "block", "reason": C.stop_text(d, c1, now)}


TRANSCRIPT_TAIL = 800 * 1024
UNFIXED_TEXT = ("Multipass: your closing message reports a problem and leaves it (%s). The user wants "
                "problems fixed, not reported. If the access you have can fix it, fix it now, "
                "check the fix on the real thing, then end the turn. End without the fix only "
                "when it needs a decision that is the user's, someone refused it, or it is outside "
                "what your tools reach: then say which of the three in one line, and what you "
                "tried. Waiting for something that will finish by itself is not one of the three: "
                "do the other work meanwhile.")
UNFIXED_WORDS = {"U7": "something failed",
                 "U1": "not fixed", "U2": "still failing", "U3": "put off", "U4": "waiting or holding",
                 "U5": "left as it is", "U6": "not verified"}


def _closing_message(payload):
    """The text the turn is about to end on: the payload's own field when the client gives
    one, else the text blocks after the last human turn in the transcript's tail."""
    msg = payload.get("last_assistant_message")
    if isinstance(msg, str) and msg.strip():
        return msg
    path = payload.get("transcript_path")
    if not isinstance(path, str) or not path:
        return ""
    try:
        with open(os.path.expanduser(path), "rb") as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            f.seek(max(0, size - TRANSCRIPT_TAIL))
            raw = f.read().decode("utf-8", "replace")
    except OSError:
        return ""
    lines = raw.split("\n")
    if size > TRANSCRIPT_TAIL:
        lines = lines[1:]                 # the first line of a tail is cut
    texts = []
    for ln in reversed(lines):
        try:
            o = json.loads(ln)
        except ValueError:
            continue
        if not isinstance(o, dict) or o.get("isSidechain"):
            continue
        content = (o.get("message") or {}).get("content") if isinstance(o.get("message"), dict) else None
        if o.get("type") == "user":
            if isinstance(content, str):
                break
            if isinstance(content, list) and any(
                    isinstance(b, dict) and b.get("type") != "tool_result" for b in content):
                break
            continue
        if o.get("type") == "assistant" and isinstance(content, list):
            for b in reversed(content):
                if isinstance(b, dict) and b.get("type") == "text" and isinstance(b.get("text"), str):
                    texts.append(b["text"])
    return "\n".join(reversed(texts))


def h9u(d, payload, now):
    """Stop: hold the turn once when its closing message reports a problem as not
    fixed, put off or waited on. One hold per turn (stop_hook_active ends it); fails open."""
    if C._config().get("unfixed_hold") is False:
        return None
    ls = L.last_send(d, now)
    ut = L.last_user_turn(d, now)
    if ls is not None and now - ls <= C.STOP_WINDOW and (ut is None or ls > ut):
        return None                                   # what the user reads was judged as it went out
    fams = X.unfixed(_closing_message(payload))
    if not fams or fams == ["U6"]:
        return None
    _log(d, now, hook="H9u", verdict="hold", kind="+".join(fams), n=len(fams))
    return {"decision": "block",
            "reason": UNFIXED_TEXT % ", ".join(UNFIXED_WORDS[f] for f in fams)}


# ---------------------------------------------------------------- entry points

def _decide(event, payload, now, d):
    if event == "SessionStart":
        return h1(d, payload, now, L.read_mode(d))
    if event == "UserPromptSubmit":
        return h8(d, payload, now, L.read_mode(d))
    if event == "PostToolUse":
        return h2(d, payload, now, L.read_mode(d))
    if event == "PostToolUseFailure":
        return h3(d, payload, now, L.read_mode(d))
    if event == "PermissionDenied":
        return h4(d, payload, now, L.read_mode(d))
    if event == "Stop":
        return h9(d, payload, now, L.read_mode(d))
    if event == "PreToolUse":
        tool = payload.get("tool_name") or ""
        mode = _mode(d, now)
        if mode == "off":
            return None
        out = None
        if tool.startswith(HEARTHBOT) and _short_tool(tool) in GATED:
            out = h5(d, payload, now, mode)
        elif tool.startswith(HEARTHBOT) and _short_tool(tool) == "no_reply_needed":
            out = h5b(d, payload, now, mode)
        else:
            out = h6(d, payload, now, mode)
        return _merge("PreToolUse", out, C.pending_refusal(d, now, mode))
    return None


def decide(event, payload, now, dir):
    """Hook output dict or None. Never raises: any error -> None plus one {err} gate line."""
    try:
        if not isinstance(payload, dict):
            payload = {}
        return _decide(event, payload, now, dir)
    except Exception as e:  # fail-open
        try:
            L.append(dir, L.GATE, {"ts": now, "hook": "gate", "verdict": "error",
                                   "err": type(e).__name__, "event": str(event)[:40]})
        except Exception:
            pass
        return None


def main(argv=None):
    argv = sys.argv if argv is None else argv
    try:
        event = argv[1] if len(argv) > 1 else ""
        try:
            payload = json.loads(sys.stdin.read() or "{}")
        except ValueError:
            payload = {}
        if not isinstance(payload, dict):
            payload = {}
        d = L.state_dir(payload.get("session_id"))
        out = decide(event, payload, time.time(), d)
        if out:
            sys.stdout.write(json.dumps(out) + "\n")
    except Exception:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
