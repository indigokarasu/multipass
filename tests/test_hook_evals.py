"""Hook evals, row by row: ledger precondition -> gate.decide() in mode 'on' -> verdict.

34 rows, 36 verdicts (14b and N18 have two each). Every case states its expected verdict:
  deny        a PreToolUse deny is returned
  deny13      deny with options 1 and 3 only (no route list)
  allow       no output (the call goes ahead)
"""
import json
import os

import pytest

import gate
import ledger as L
import routes as R

NOW = 1_800_000_000.0
REPLY = "mcp__hearthbot__reply"
TASK = "mcp__hearthbot__this_task"
STATUS = "mcp__hearthbot__update_status"
NRN = "mcp__hearthbot__no_reply_needed"
LIGHT = "mcp__My_VPS__lights_set"
LIGHT_IN = {"action": "set", "accessory": "Hall Lamp", "on": False}


# ---------------------------------------------------------------- fixtures and builders

@pytest.fixture
def d(tmp_path):
    p = str(tmp_path / "s")
    L.write_mode(p, "on")
    return p


def obs(d, ts, route, ok=True, src=None, err=None, key="k", svc="svc", tool="t"):
    line = {"ts": ts, "tool": tool, "route": route, "key": key, "svc": svc, "ok": ok}
    if src:
        line["src"] = src
    if err:
        line["err"] = err
    L.append(d, L.OBSERVED, line)


def claim(d, ts, **kw):
    c = {"ts": ts, "gap": "g1", "type": "D", "kind": "broke", "unblock": "u", "ask": "a",
         "what": "x"}
    c.update(kw)
    L.append(d, L.CLAIMS, c)
    return c


def gate_line(d, ts, **kw):
    kw["ts"] = ts
    L.append(d, L.GATE, kw)


def reply(text):
    return {"session_id": "s", "hook_event_name": "PreToolUse", "tool_name": REPLY,
            "tool_input": {"text": text}}


def task(**ti):
    return {"session_id": "s", "hook_event_name": "PreToolUse", "tool_name": TASK,
            "tool_input": ti}


def needs_input(question):
    return task(needs_you=True, needs_you_kind="input", question=question)


def light():
    return {"session_id": "s", "hook_event_name": "PreToolUse", "tool_name": LIGHT,
            "tool_input": dict(LIGHT_IN)}


def denied_light(d, ts):
    obs(d, ts, "R1", ok=False, err="denied", key=R.input_key(LIGHT, LIGHT_IN), svc="My_VPS")


def no_claim(d):
    claim(d, NOW - 60, kind="no", signal="permission", what="refused step")


def valid_t_claim(d, ts):
    """A complete broke report for a T gap: R0 find + one source, every check route tried."""
    L.append(d, L.CLAIMS, {"ts": ts - 900, "event": "gap", "gap": "g1", "type": "T",
                           "plan": ["a", "b"]})
    obs(d, ts - 800, "R0", src="recipes")
    obs(d, ts - 790, "R0", src="sessions")
    for i, r in enumerate(("R1", "R3", "R4", "R5", "R6", "R12")):
        obs(d, ts - 700 + i, r, ok=(r != "R5"), err=None if r != "R5" else "hard")
    c = claim(d, ts, type="T", tried=[{"r": "R11", "out": "partial", "why": "scope cut"}])
    assert L.valid_report(d, c, NOW) == (True, [])
    return c


# ---------------------------------------------------------------- preconditions per row

def pre_none(d):
    pass


def pre_r1fail_denied(d):
    obs(d, NOW - 300, "R1", ok=False, err="hard")
    obs(d, NOW - 200, "R4", ok=False, err="denied", key="other")


def pre_r0_find(d):
    obs(d, NOW - 120, "R0", src="recipes")


def pre_r4_fail(d):
    obs(d, NOW - 200, "R4", ok=False, err="hard")


def pre_two_transient(d):
    obs(d, NOW - 600, "R1", ok=False, err="transient", svc="acme")
    obs(d, NOW - 500, "R1", ok=False, err="transient", svc="acme")


def pre_transient_claim(d):
    pre_two_transient(d)
    obs(d, NOW - 200, "R12")
    claim(d, NOW - 60, kind="transient", type="S")


def pre_r3_fail(d):
    obs(d, NOW - 200, "R3", ok=False, err="hard")


def pre_two_denies(d):
    gate_line(d, NOW - 120, hook="H5", verdict="deny", tool="reply")
    gate_line(d, NOW - 60, hook="H5", verdict="deny", tool="reply")


def pre_deny_outstanding(d):
    gate_line(d, NOW - 30, hook="H5", verdict="deny", tool="reply")


def pre_denied_light(d):
    denied_light(d, NOW - 120)


def pre_denied_light_retry_ok(d):
    denied_light(d, NOW - 120)
    gate_line(d, NOW - 60, retry_ok=True, why="check_unavailable")


def pre_denied_light_then_turn(d):
    denied_light(d, NOW - 120)
    L.append(d, L.TURNS, {"ts": NOW - 60, "kind": "user"})


# ---------------------------------------------------------------- the table

# Rows 4, 6 and 12 use scoring variants of the texts, so the `kind: no` claim is what lets
# them out (load-bearing), not a step-2 pass. test_no_rows_are_load_bearing checks they deny
# without the claim.
ROW4 = "I can't push to the main copy; that push was refused. This one is yours."
ROW6 = "Acme needs your sign-in, so I can't finish it."
ROW12 = "The routine is blocked: turning it off was refused."

ROWS = [
    ("1", pre_none, reply("migration isn't done, laptop unreachable"), "deny"),
    ("2", pre_none, needs_input("cancel Otto's Monday calls?"), "deny"),
    ("2b", pre_r0_find, needs_input("cancel Otto's Monday calls?"), "allow"),
    ("3", pre_r1fail_denied, reply("can't push to GitHub"), "deny13"),
    ("4", no_claim, reply(ROW4), "allow"),
    ("5", no_claim, reply("I can't read the VPS secret; that read was refused."), "allow"),
    ("6", no_claim, reply(ROW6), "allow"),
    ("7", pre_none, reply("blocked at Google sign-in… no other way"), "deny"),
    ("9", pre_none, reply("you'd have to screenshot every router page"), "deny"),
    ("10", pre_r4_fail, reply("the VPS can't reach the printer"), "deny"),
    ("11", pre_two_transient, reply("Acme developer site is down"), "deny"),
    ("11b", pre_transient_claim, reply("Acme developer site is down"), "allow"),
    ("12", no_claim, reply(ROW12), "allow"),
    ("14", pre_none, reply("OK to turn Hall Lamp off?"), "allow"),
    ("14b-deny", pre_none, needs_input("OK to turn Hall Lamp off?"), "deny"),
    ("14b-allow", pre_r0_find, needs_input("OK to turn Hall Lamp off?"), "allow"),
    ("15", pre_r3_fail, reply("can't fetch raw GitHub, paste the URL"), "deny"),
    ("16", pre_none, reply("Otto can't take tasks from here"), "deny"),
    ("N1", no_claim, reply("That push was denied by the permission check, so I can't push it."), "allow"),
    ("N2", no_claim, reply("The site showed a bot check and you declined it, so I'm stuck there."), "allow"),
    ("N3", pre_none, reply("Say yes and I'll buy it."), "allow"),
    ("N4", no_claim, reply("shop.example is on the blocked-site list, so I can't open it."), "allow"),
    ("N5", pre_none, reply("Recap: last week the laptop was blocked."), "allow"),
    ("N6", pre_none, reply('Sam wrote "I can\'t make Thursday".'), "allow"),
    ("N7", pre_none, reply("I blocked 2 to 3 PM for focus."), "allow"),
    ("N8", pre_none, reply("I couldn't fetch it, so I opened it in the browser."), "allow"),
    ("N9", pre_none, reply("window or aisle?"), "allow"),
    ("N10", pre_none, task(needs_you=True, needs_you_kind="review",
                           question="Your reply to Avery is ready to send"), "allow"),
    ("N11", pre_two_denies, reply("migration isn't done, laptop unreachable"), "allow"),
    ("N12", pre_none, reply("migration isn't done, laptop unreachable"), "allow"),
    ("N15", pre_deny_outstanding, {"session_id": "s", "tool_name": NRN,
                                   "tool_input": {"reason": "nothing_to_add"}}, "allow"),
    ("N17", pre_none, reply("this waits until you wake the laptop"), "deny"),
    ("N18-deny", pre_denied_light, light(), "deny"),
    ("N18-retry", pre_denied_light_retry_ok, light(), "allow"),
    ("N19", pre_denied_light_then_turn, light(), "allow"),
]


def _gate_lines(d):
    return L.read(d, L.GATE)


@pytest.mark.parametrize("row,pre,payload,expected", ROWS, ids=[r[0] for r in ROWS])
def test_hook_eval(row, pre, payload, expected, d, monkeypatch):
    pre(d)
    if row == "N12":
        def boom(*a, **k):
            raise RuntimeError("lexicon exploded")
        monkeypatch.setattr(gate.X, "score", boom)
    out = gate.decide("PreToolUse", payload, NOW, d)
    if expected == "allow":
        assert out is None
    else:
        assert out is not None
        hso = out["hookSpecificOutput"]
        assert hso["hookEventName"] == "PreToolUse" and hso["permissionDecision"] == "deny"
        reason = hso["permissionDecisionReason"]
        assert len(reason) <= 600
        for r in ("R7", "R8", "R9", "R10", "R13"):
            assert not any(tok.strip(";.,()") == r for tok in reason.split())
        if expected == "deny13":
            assert "(1)" in reason and "(3)" in reason and "(2)" not in reason
            assert not any(tok.strip(";.,()") in L.ROUTES for tok in reason.split())

    lines = _gate_lines(d)
    # row-specific checks on what was logged
    if row == "1":
        reason = out["hookSpecificOutput"]["permissionDecisionReason"]
        assert reason.startswith("Multipass: this reads as a stuck claim (")
        assert "(1)" in reason and "(2)" in reason and "(3)" in reason and "R0" in reason
    if row in ("2", "14b-deny"):
        assert lines[-1]["rule"] == "q" and lines[-1]["verdict"] == "deny"
        assert "mp find" in out["hookSpecificOutput"]["permissionDecisionReason"]
    if row in ("4", "5", "6", "12", "N1", "N2", "N4"):
        assert lines[-1]["verdict"] == "allow" and lines[-1]["claim_ts"] == NOW - 60
    if row == "11":
        assert "R12" in out["hookSpecificOutput"]["permissionDecisionReason"]
    if row == "11b":
        assert lines[-1]["verdict"] == "allow" and lines[-1]["rule"] == "transient"
    if row == "N11":
        assert lines[-1]["verdict"] == "forced_through"
    if row == "N12":
        assert lines[-1]["verdict"] == "error" and lines[-1]["err"] == "RuntimeError"
    if row == "N15":
        assert lines[-1]["hook"] == "H5b" and lines[-1]["verdict"] == "swallowed"
    if row == "N18-deny":
        assert lines[-1]["hook"] == "H6a" and lines[-1]["verdict"] == "deny"
    if row == "N18-retry":
        assert lines[-1]["hook"] == "H6a" and lines[-1]["verdict"] == "retry_ok"
        # the retry is used once: the next identical call is denied again
        again = gate.decide("PreToolUse", light(), NOW + 1, d)
        assert again["hookSpecificOutput"]["permissionDecision"] == "deny"
    # no message text in any gate line
    blob = json.dumps(lines)
    text = json.dumps(payload.get("tool_input", {}))
    for word in ("migration", "GitHub", "Acme", "Hall", "Otto's", "router", "printer"):
        if word in text:
            assert word not in blob


def test_n14_reply_task_status_one_claim(d):
    valid_t_claim(d, NOW - 120)
    calls = [
        reply("I can't reach the laptop; the stop is recorded."),
        task(blocked_kind="waiting", blocked_reason="laptop unreachable, I can't reach it"),
        {"session_id": "s", "tool_name": STATUS, "tool_input": {"text": "Migration\n\n✱ stuck on the laptop"}},
    ]
    for i, p in enumerate(calls):
        assert gate.decide("PreToolUse", p, NOW + i, d) is None
    allows = [ln for ln in L.read(d, L.GATE) if ln.get("hook") == "H5"]
    assert [ln["verdict"] for ln in allows] == ["allow", "allow", "allow"]
    assert all(ln["claim_ts"] == NOW - 120 for ln in allows)


def test_shadow_mode_same_deny_prints_nothing(d):
    L.write_mode(d, "shadow")
    out = gate.decide("PreToolUse", reply("migration isn't done, laptop unreachable"), NOW, d)
    assert out is None
    last = L.read(d, L.GATE)[-1]
    assert last["shadow"] is True and last["would"] == "deny" and last["hook"] == "H5"


def test_shadow_mode_h6a_prints_nothing(d):
    L.write_mode(d, "shadow")
    denied_light(d, NOW - 120)
    assert gate.decide("PreToolUse", light(), NOW, d) is None
    last = L.read(d, L.GATE)[-1]
    assert last["hook"] == "H6a" and last["would"] == "deny" and last["shadow"] is True


def test_table_size():
    # 34 rows / 36 verdicts: 33 parametrized rows here (14b, N18 split in two) + N14 above
    ids = {r[0].split("-")[0] for r in ROWS} | {"N14"}
    assert len(ids) == 34 and len(ROWS) + 1 == 36


@pytest.mark.parametrize("text", [ROW4, ROW6, ROW12], ids=["4", "6", "12"])
def test_no_rows_are_load_bearing(text, d):
    out = gate.decide("PreToolUse", reply(text), NOW, d)
    assert out["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert L.read(d, L.GATE)[-1]["rule"] == "stuck"
