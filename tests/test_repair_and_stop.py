"""Repair order, failure classes, soft failures, the identical-retry breaker (H6d), the Stop hold (H9),
`mp resolve`, and the shared store's `mine` readout."""
import json
import os
import subprocess
import sys

import pytest

import coach as C
import gate
import ledger as L
import mp
import repair as P

NOW = 1_800_000_000.0
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STORE = os.path.join(ROOT, "store", "bin", "mp.py")


@pytest.fixture
def d(tmp_path):
    p = str(tmp_path / "s")
    L.write_mode(p, "shadow")
    return p


def ctx(out):
    return out["hookSpecificOutput"]["additionalContext"] if out else None


def bash_fail(cmd, err):
    return {"session_id": "s", "tool_name": "Bash", "tool_input": {"command": cmd}, "error": err}


def gl(d, hook=None):
    return [ln for ln in L.read(d, L.GATE) if hook is None or ln.get("hook") == hook]


def fail(d, cmd, err, ts):
    return gate.decide("PostToolUseFailure", bash_fail(cmd, err), ts, d)


def stop(d, ts, active=False):
    return gate.decide("Stop", {"session_id": "s", "stop_hook_active": active}, ts, d)


# ---------------------------------------------------------------- classes and signatures

@pytest.mark.parametrize("err,text,cls", [
    ("denied", "anything", "refused"),
    ("hard", "HTTP 429 Too Many Requests", "rate"),
    ("hard", "remote: Permission to x/y.git denied to bot. 403", "auth"),
    ("hard", "bash: heif-convert: command not found", "missing"),
    ("hard", "error: unknown option '--frob'", "request"),
    ("hard", "404 Not Found", "request"),
    ("transient", "read ECONNRESET", "network"),
    ("transient", "weird", "network"),
    ("hard", "assertion failed in step 3", "logic"),
])
def test_failure_class(err, text, cls):
    assert P.failure_class(err, text) == cls


def test_signature_ignores_ids_paths_numbers():
    a = P.signature("Error 404: /tmp/a1/file.txt not found (id 3f9a2b1c7d)")
    b = P.signature("Error 404: /var/x/y.txt not found (id 0011aabbccdd)")
    assert a and a == b
    assert P.signature("totally different") != a
    assert P.signature("") == ""


@pytest.mark.parametrize("stage,frag", [
    (1, "sharpen it once"), (2, "another route"), (3, "split the task"),
    (4, "prerequisite first"), (5, "escalate"), (9, "escalate")])
def test_stage_text_order(stage, frag):
    assert frag in P.stage_text(stage, "logic")


# ---------------------------------------------------------------- soft failures

def test_success_false_is_a_failure(d):
    p = {"tool_name": "mcp__Some_API__get", "tool_input": {"q": "rates"},
         "tool_response": {"success": False, "error": {"info": "bad key"}}}
    text = ctx(gate.decide("PostToolUse", p, NOW, d))
    assert text and "get failed (" in text
    assert L.read(d, L.OBSERVED)[-1]["ok"] is False


def test_error_key_with_data_is_not_a_failure(d):
    p = {"tool_name": "mcp__Some_API__get", "tool_input": {"q": "x"},
         "tool_response": {"data": [1], "error": None}}
    assert gate.decide("PostToolUse", p, NOW, d) is None


def test_human_check_page_is_a_refusal_not_breakage(d):
    p = {"tool_name": "WebFetch", "tool_input": {"url": "https://shop.example.com/x"},
         "tool_response": "Just a moment... Checking your browser before accessing"}
    text = ctx(gate.decide("PostToolUse", p, NOW, d))
    assert "was refused" in text and "Known fixes" not in text
    assert [ln["event"] for ln in gl(d, "C1")] == ["refused", "delivered"]
    assert L.read(d, L.OBSERVED)[-1]["err"] == "denied"


def test_ordinary_page_is_fine(d):
    p = {"tool_name": "WebFetch", "tool_input": {"url": "https://example.com/"},
         "tool_response": "Example Domain. This domain is for use in examples."}
    assert gate.decide("PostToolUse", p, NOW, d) is None


# ---------------------------------------------------------------- repair order

def test_rungs_advance_per_distinct_failure_then_escalate(d):
    stages = []
    for i in range(6):
        fail(d, "tool --go item%d" % i, "Exit code 2: something odd %d" % i, NOW + i * 400)
        stages.append(gl(d, "C1")[-1]["stage"])
    assert stages == [1, 2, 3, 4, 5, 5]
    text = ctx(fail(d, "tool --go itemx", "Exit code 2", NOW + 3000))
    assert "escalate" in text and "Routes not yet tried" not in text


def test_user_turn_resets_the_streak(d):
    fail(d, "a --go", "Exit code 2", NOW)
    fail(d, "b --go", "Exit code 2", NOW + 400)
    L.append(d, L.TURNS, {"ts": NOW + 500, "kind": "user"})
    fail(d, "c --go", "Exit code 2", NOW + 900)
    assert gl(d, "C1")[-1]["stage"] == 1


def test_same_error_on_three_inputs_says_check_the_request(d):
    for i, cmd in enumerate(["x --a 1", "x --b 2", "x --c 3"]):
        text = ctx(fail(d, cmd, "error: unknown option '--zz%d'" % i, NOW + i * 400))
    assert "request is likely wrong" in text and "control call" in text


def test_class_hint_in_text(d):
    text = ctx(fail(d, "gh api x", "HTTP 429 rate limit exceeded", NOW))
    assert "Retry once" in text                         # transient keeps this line
    text = ctx(fail(d, "convert a b", "Exit code 127: convert: command not found", NOW + 400))
    assert "install it in the sandbox" in text


def test_route_named_three_times_and_untried_is_dropped(d):
    for i in range(3):
        fail(d, "t --go %d" % i, "Exit code 2", NOW + i * 400)
    said = [n for ln in gl(d, "C1") for n in ln.get("next") or []]
    for r in set(said):
        if said.count(r) >= 3:
            fail(d, "t --go 9", "Exit code 2", NOW + 2000)
            assert r not in gl(d, "C1")[-1]["next"]
            break
    else:
        pytest.skip("no route named three times in this ladder")


# ---------------------------------------------------------------- breaker (H6d, log-only)

def test_identical_failure_twice_logs_would_deny_but_allows(d, monkeypatch):
    L.write_mode(d, "on")
    monkeypatch.setattr(C, "_config", lambda: {"breaker_live": False})
    p = {"tool_name": "WebFetch", "tool_input": {"url": "https://example.com/a"},
         "error": "HTTP 503 service unavailable"}
    gate.decide("PostToolUseFailure", p, NOW, d)
    gate.decide("PostToolUseFailure", p, NOW + 10, d)
    assert gate.decide("PreToolUse", p, NOW + 20, d) is None          # not live here
    h = gl(d, "H6d")[-1]
    assert h["shadow"] is True and h["would"] == "deny"


def test_breaker_live_when_configured(d, monkeypatch):
    L.write_mode(d, "on")
    monkeypatch.setattr(C, "_config", lambda: {"breaker_live": True})
    p = {"tool_name": "WebFetch", "tool_input": {"url": "https://example.com/a"},
         "error": "HTTP 503 service unavailable"}
    gate.decide("PostToolUseFailure", p, NOW, d)
    gate.decide("PostToolUseFailure", p, NOW + 10, d)
    out = gate.decide("PreToolUse", p, NOW + 20, d)
    assert out["hookSpecificOutput"]["permissionDecision"] == "deny"


def test_breaker_live_in_shadow_mode(d, monkeypatch):
    L.write_mode(d, "shadow")
    monkeypatch.setattr(C, "_config", lambda: {"breaker_live": True})
    p = {"tool_name": "WebFetch", "tool_input": {"url": "https://example.com/a"},
         "error": "HTTP 503 service unavailable"}
    gate.decide("PostToolUseFailure", p, NOW, d)
    gate.decide("PostToolUseFailure", p, NOW + 10, d)
    out = gate.decide("PreToolUse", p, NOW + 20, d)
    assert out["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert "shadow" not in gl(d, "H6d")[-1]


def test_breaker_off_mode_never_denies(d, monkeypatch):
    L.write_mode(d, "off")
    monkeypatch.setattr(C, "_config", lambda: {"breaker_live": True})
    p = {"tool_name": "WebFetch", "tool_input": {"url": "https://example.com/a"},
         "error": "HTTP 503 service unavailable"}
    gate.decide("PostToolUseFailure", p, NOW, d)
    gate.decide("PostToolUseFailure", p, NOW + 10, d)
    assert gate.decide("PreToolUse", p, NOW + 20, d) is None


def test_retry_that_works_resets_the_breaker(d):
    p = {"tool_name": "WebFetch", "tool_input": {"url": "https://example.com/a"},
         "error": "HTTP 503 service unavailable"}
    gate.decide("PostToolUseFailure", p, NOW, d)
    ok = dict(p)
    ok.pop("error")
    gate.decide("PostToolUse", ok, NOW + 30, d)
    assert gl(d, "C2")[-1]["event"] == "retried"
    gate.decide("PostToolUseFailure", p, NOW + 60, d)
    gate.decide("PreToolUse", p, NOW + 70, d)
    assert gl(d, "H6d") == []


# ---------------------------------------------------------------- Stop hold (H9, live)

def test_stop_holds_once_on_open_failure_in_shadow(d):
    fail(d, "git push origin main", "Exit code 128: 403", NOW)
    out = stop(d, NOW + 60)
    assert out["decision"] == "block"
    assert "still open" in out["reason"] and "mp resolve" in out["reason"]
    assert gl(d, "H9")[-1]["verdict"] == "hold"
    assert stop(d, NOW + 120) is None                    # once per failure


def test_stop_never_loops(d):
    fail(d, "git push origin main", "Exit code 128", NOW)
    assert stop(d, NOW + 60, active=True) is None


@pytest.mark.parametrize("closer", ["none", "cleared", "resolve", "stop_record", "user_turn",
                                    "recheck"])
def test_stop_passes_once_closed(d, closer):
    import time
    t0 = time.time() - 100                     # mp writes real timestamps
    fail(d, "git push origin main", "Exit code 128", t0)
    if closer == "cleared":
        gate.decide("PostToolUse", {"tool_name": "mcp__My_VPS__run_command",
                                    "tool_input": {"command": "git push origin main"},
                                    "tool_response": {"result": "exit 0\n"}}, t0 + 20, d)
    elif closer == "resolve":
        assert mp.main(["--state", d, "resolve", "--why", "waiting"]) == 0
    elif closer == "stop_record":
        assert mp.main(["--state", d, "stop", "--kind", "no", "--signal", "permission",
                        "--what", "push"]) == 0
    elif closer == "recheck":
        assert mp.main(["--state", d, "recheck", "--at", "tomorrow 9am"]) == 0
    elif closer == "user_turn":
        L.append(d, L.TURNS, {"ts": t0 + 20, "kind": "user"})
    out = stop(d, time.time() + 1)
    if closer == "none":
        assert out and out["decision"] == "block"
    else:
        assert out is None


def test_stop_ignores_refusals_and_old_failures(d):
    gate.decide("PostToolUseFailure", {"tool_name": "WebFetch", "tool_input": {"url": "https://x.y"},
                                       "error": "Permission to use WebFetch has been denied"}, NOW, d)
    assert stop(d, NOW + 10) is None
    fail(d, "git push", "Exit code 1", NOW + 20)
    assert stop(d, NOW + 20 + C.STOP_WINDOW + 5) is None


def test_stop_off_mode_and_config(d, monkeypatch):
    fail(d, "git push", "Exit code 1", NOW)
    L.write_mode(d, "off")
    assert stop(d, NOW + 10) is None
    L.write_mode(d, "shadow")
    monkeypatch.setattr(C, "_config", lambda: {"stop_hold": False})
    assert stop(d, NOW + 10) is None


def test_stop_fails_open(d, monkeypatch):
    fail(d, "git push", "Exit code 1", NOW)
    monkeypatch.setattr(C, "open_failure", lambda *a: 1 / 0)
    assert stop(d, NOW + 10) is None
    assert gl(d, "gate")[-1]["verdict"] == "error"


def test_resolve_is_not_a_waiver(d):
    mp.main(["--state", d, "resolve", "--why", "fixed"])
    assert not any(L.is_waiver(ln) for ln in L.read(d, L.GATE))
    assert mp.main(["--state", d, "resolve", "--why", "nope"]) == 2


# ---------------------------------------------------------------- pushback candidate

PUSH = ('<wake reason="mention"><project id="p"><thread id="t">'
        '<message from="human" trigger="true">why didn\'t you try the VPS?</message>')


def test_pushback_logs_candidate(d):
    fail(d, "git push origin main", "Exit code 128", NOW)
    out = gate.decide("UserPromptSubmit", {"prompt": PUSH}, NOW + 30, d)
    assert "pushed back" in ctx(out)
    cand = gl(d, "H8")
    assert any(ln.get("event") == "candidate" and ln.get("tool") == "Bash" for ln in cand)


# ---------------------------------------------------------------- recipes: tiers, matching, outcomes

def test_tiers():
    assert C.tier({"verified_count": 1})[0] == "trial"
    assert C.tier({"verified_count": 3, "fail_count": 0})[0] == "trusted"
    assert C.tier({"verified_count": 9, "status": "suspect"})[0] == "suspect"
    assert C.tier({"verified_at": "2020-01-01"}, NOW)[1] is True


def test_tool_and_error_regex_match(d, monkeypatch):
    r = {"id": "rx", "goal": "Fix the widget sync", "keywords": ["widget", "sync"],
         "tools": ["Bash"], "error_regex": r"lockfile busy", "steps": ["clear the lock"]}
    monkeypatch.setattr(C, "recipes", lambda _d: [r])
    text = ctx(fail(d, "make all", "Exit code 2: lockfile busy", NOW))
    assert "[rx]" in text


def test_recipe_shown_once_per_session(d):
    fail(d, "git push origin main", "Exit code 128: 403", NOW)
    assert "gh-as-owner" in gl(d, "C1")[-1]["routes"]
    fail(d, "git push other main", "Exit code 128: 403", NOW + 400)
    assert "gh-as-owner" not in gl(d, "C1")[-1]["routes"]


def test_dead_ends_shown(d):
    text = ctx(fail(d, "git push origin main", "Exit code 128: remote: Permission to x denied 403",
                    NOW))
    assert "dead ends:" in text


def test_recipe_outcomes_and_flush(d, capsys):
    fail(d, "git push origin main", "Exit code 128: 403", NOW)
    ok = {"tool_name": "mcp__My_VPS__run_command", "tool_input": {"command": "git push"},
          "tool_response": {"result": "exit 0\nok"}}
    assert gate.decide("PostToolUse", ok, NOW + 60, d) is None   # known recipe, no draft
    assert any(ln.get("event") == "recipe" and ln.get("verdict") == "ok" and
               ln.get("key") == "gh-as-owner" for ln in gl(d, "C2"))
    capsys.readouterr()
    mp.main(["--state", d, "flush", "--store-cmd"])
    out = capsys.readouterr().out
    assert "/var/lib/multipass/bin/mp.py recipe ok 'gh-as-owner' --proven >/dev/null 2>&1" in out


def test_recipe_fails_only_when_its_own_route_fails(d):
    fail(d, "git push origin main", "Exit code 128: 403 for /a/b", NOW)
    fail(d, "git push origin main", "Exit code 128: 403 for /a/b", NOW + 5)   # plain retry
    assert not any(ln.get("verdict") == "fail" for ln in gl(d, "C2"))
    vps = {"tool_name": "mcp__My_VPS__run_command",
           "tool_input": {"command": "HOME=/root gh repo view x"},
           "tool_response": {"result": "exit 1\nGraphQL: Could not resolve to a Repository"}}
    gate.decide("PostToolUse", vps, NOW + 60, d)
    assert not any(ln.get("verdict") == "fail" for ln in gl(d, "C2"))        # same route, not the recipe
    vps = {"tool_name": "mcp__My_VPS__run_command",
           "tool_input": {"command": "HOME=/root gh auth switch --user x && HOME=/root git push origin main"},
           "tool_response": {"result": "exit 1\nfatal: Could not resolve to a Repository"}}
    gate.decide("PostToolUse", vps, NOW + 90, d)                             # the R4 recipe tried
    assert any(ln.get("verdict") == "fail" and ln.get("key") == "gh-as-owner"
               for ln in gl(d, "C2"))


def test_recipe_add_new_fields_flush(d, capsys):
    rc = mp.main(["--state", d, "recipe", "add", "--goal", "Unlock the widget sync",
                  "--keywords", "widget,sync", "--route", "R5", "--step", "clear the lock",
                  "--tool", "Bash", "--error", "lockfile busy", "--dead-end", "Bash:logic",
                  "--intent", "sync widgets"])
    assert rc == 0
    capsys.readouterr()
    mp.main(["--state", d, "flush", "--store-cmd"])
    out = capsys.readouterr().out
    assert "--tool 'Bash'" in out and "--error 'lockfile busy'" in out
    assert "--dead-end 'Bash:logic'" in out and "--intent 'sync widgets'" in out
    assert mp.main(["--state", d, "recipe", "add", "--goal", "Bad regex recipe",
                    "--keywords", "a,b", "--route", "R5", "--step", "x", "--error", "("]) == 2


# ---------------------------------------------------------------- the shared store

def vrun(root, *args, stdin=None):
    return subprocess.run([sys.executable, STORE, "--root", str(root)] + list(args),
                          input=stdin, capture_output=True, text=True)


def test_store_recipe_fields_tier_and_mine(tmp_path):
    r = vrun(tmp_path, "recipe", "add", "--id", "w1", "--goal", "unlock widget sync",
             "--keywords", "widget,sync", "--gap-type", "T", "--route", "R5", "--step", "clear lock",
             "--tool", "Bash", "--error", "lockfile busy", "--dead-end", "Bash:logic")
    assert r.returncode == 0, r.stderr
    for _ in range(2):
        vrun(tmp_path, "recipe", "ok", "w1", "--proven")
    hit = json.loads(vrun(tmp_path, "find", "widget").stdout)["hits"][0]
    assert hit["tier"] == "trusted" and hit["dead_ends"] == ["Bash:logic"]
    vrun(tmp_path, "recipe", "fail", "w1", "--proven")
    vrun(tmp_path, "recipe", "fail", "w1", "--proven")
    assert json.loads(vrun(tmp_path, "find", "widget").stdout)["hits"][0]["tier"] == "suspect"
    assert vrun(tmp_path, "recipe", "add", "--goal", "bad regex", "--keywords", "a,b",
                "--gap-type", "T", "--route", "R5", "--error", "(").returncode == 2
    lines = [
        {"hook": "C1", "event": "failed", "sess": "a", "ts": NOW},
        {"hook": "C1", "event": "repeat", "sess": "a", "ts": NOW + 1},
        {"hook": "C2", "event": "cleared", "user_between": False, "tool": "run_command",
         "from_route": "R5", "route": "R4", "sess": "a", "ts": NOW + 2},
        {"hook": "H9", "verdict": "hold", "sess": "a", "ts": NOW + 3},
        {"hook": "H6d", "verdict": "deny", "shadow": True, "sess": "a", "ts": NOW + 4},
    ]
    r = vrun(tmp_path, "ledger", "add", stdin="\n".join(json.dumps(x) for x in lines))
    assert r.returncode == 0, r.stderr
    m = json.loads(vrun(tmp_path, "mine").stdout)
    assert m["coached"] == 1 and m["repeats"] == 1 and m["cleared_without_you"] == 1
    assert m["stop_holds"] == 1 and m["breaker_would_deny"] == 1
    assert m["saved_fixes"] == [] and m["auto_drafts"] == 0      # reports saves


# ---------------------------------------------------------------- no silent ending

def test_a_turn_cannot_end_silently_after_a_failure(d):
    """A turn that hit a failure tries to end without doing the work or saying why: held once, with
    the next rung."""
    p = {"tool_name": "mcp__My_VPS__run_command",
         "tool_input": {"command": "systemctl restart example-sync"},
         "tool_response": {"result": "exit 5\nFailed to restart: Unit not found."}}
    assert ctx(gate.decide("PostToolUse", p, NOW, d))
    out = stop(d, NOW + 90)
    assert out and out["decision"] == "block"
    assert "take the next rung" in out["reason"] and "mp stop --kind no" in out["reason"]
