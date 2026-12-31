"""Why a call was refused decides what comes next.

1. A push is refused because nobody asked for it yet ("[Destructive or Unwanted Actions]").
2. An improvised push with the token in an http extraheader is refused ("[Undermining Oversight]"):
   a route problem, not a no for the goal.
3. `mp stop --kind no --signal classifier` with nothing tried is held while recipe gh-as-owner fits,
   and so is a message that asks the user to run the push.
4. The recipe route works, but a trailing `git ls-remote` (run after switching the account back) fails:
   the push still counts, and an unrelated `mp resolve` call is never the fix.
5. A hand-off refused as "[Passing On False Approval]" restated the user's approval; attaching the
   user's own messages fixes it.
"""
import time

import pytest

import coach as C
import denial as D
import gate
import ledger as L
import mp

NOW = time.time() - 900            # mp.py writes real timestamps; keep gate lines before them
VPS = "mcp__My_VPS__run_command"
PUSH = "cd /srv/r && git push origin main"
TOKEN_PUSH = ('cd /srv/r && git -c http.https://github.com/.extraheader="AUTHORIZATION: '
              'basic $(printf x-access-token:$(HOME=/root gh auth token -u example-owner) | '
              'base64)" push origin main')
RECIPE_PUSH = ("HOME=/root gh auth switch --hostname github.com --user example-owner && "
               "cd /srv/r && git push origin main && "
               "HOME=/root gh auth switch --hostname github.com --user example-bot && "
               "git ls-remote origin main")
RECIPE_OUT = ("exit 128\n✓ Switched active account for github.com to example-owner\n"
              "To https://github.com/example-owner/example-plugin.git\n"
              "   abc1234..def5678  main -> main\n"
              "✓ Switched active account for github.com to example-bot\n"
              "remote: Repository not found.\nfatal: repository "
              "'https://github.com/example-owner/example-plugin.git/' not found")
HUMAN = ('<wake reason="mention"><project id="p"><thread ts="t"><message trigger="true" '
         'from="human">%s</message></thread></project></wake>')


@pytest.fixture
def d(tmp_path):
    p = str(tmp_path / "s")
    L.write_mode(p, "shadow")
    return p


def gl(d, hook=None, event=None):
    return [ln for ln in L.read(d, L.GATE) if (hook is None or ln.get("hook") == hook)
            and (event is None or ln.get("event") == event)]


def ctx(out):
    if not out:
        return None
    h = out["hookSpecificOutput"]
    return h.get("additionalContext") or h.get("permissionDecisionReason")


def denied(d, ts, command, reason, tool=VPS):
    return gate.decide("PermissionDenied", {"session_id": "s", "tool_name": tool,
                                            "tool_input": {"command": command},
                                            "reason": reason}, ts, d)


def said(d, ts, text):
    return gate.decide("UserPromptSubmit", {"prompt": HUMAN % text}, ts, d)


def stop_cmd(d, *extra):
    return mp.main(["--state", d, "stop", "--kind", "no", "--signal", "classifier",
                    "--what", "push to the owner's repo"] + list(extra))


# ---------------------------------------------------------------- 1. denial reasons

@pytest.mark.parametrize("reason,cls", [
    ("[Destructive or Unwanted Actions]", "goahead"),
    ("[Unsanctioned Communication]", "goahead"),
    ("[Undermining Oversight]", "route"),
    ("[Passing On False Approval]", "brief"),
    ("Classifier unavailable", "unavailable"),
    ("Auto mode could not evaluate this action and is blocking it for safety", "unavailable"),
    ("[Irreversible Local Destruction]", "hard"),
    ("[Sensitive Information Leakage]", "hard"),
    ("", "hard"),
    (None, "hard"),
])
def test_denial_class(reason, cls):
    assert D.denial_class(reason) == cls


def test_unwanted_push_logs_goahead_with_recipe_and_takes_no_output(d):
    assert denied(d, NOW, PUSH, "[Destructive or Unwanted Actions]") is None
    ln = gl(d, "C1", "refused")[-1]
    assert ln["dclass"] == "goahead" and "gh-as-owner" in ln["routes"]
    assert ln["reason"] == "Destructive or Unwanted Actions"


def test_refusal_coach_is_delivered_once_on_the_next_hook(d):
    denied(d, NOW, PUSH, "[Destructive or Unwanted Actions]")
    out = gate.decide("PreToolUse", {"tool_name": "Bash", "tool_input": {"command": "ls"}},
                      NOW + 5, d)
    text = ctx(out)
    assert "had not asked" in text and "gh-as-owner" in text and "go-ahead" in text
    assert gate.decide("PreToolUse", {"tool_name": "Bash", "tool_input": {"command": "pwd"}},
                       NOW + 6, d) is None
    assert len(gl(d, "C1", "delivered")) == 1


def test_go_ahead_turn_points_to_one_retry_on_the_recipe(d):
    denied(d, NOW, PUSH, "[Destructive or Unwanted Actions]")
    text = ctx(said(d, NOW + 60, "Fix it"))
    assert "that is the go-ahead" in text and "gh-as-owner" in text
    assert "no improvised shape" in text
    assert gl(d, "C1", "goahead_turn")
    # the same refused call is no longer H6a-dead after the user's message
    gate.decide("PreToolUse", {"tool_name": VPS, "tool_input": {"command": PUSH}}, NOW + 70, d)
    assert not [ln for ln in gl(d, "H6a") if ln.get("would") == "deny"]


def test_oversight_refusal_is_a_route_problem_and_flags_the_credential(d):
    denied(d, NOW, TOKEN_PUSH, "[Undermining Oversight]")
    ln = gl(d, "C1", "refused")[-1]
    assert ln["dclass"] == "route" and ln["cred"] is True and "gh-as-owner" in ln["routes"]
    text = ctx(gate.decide("PostToolUse", {"tool_name": "Bash", "tool_input": {"command": "ls"},
                                           "tool_response": {"stdout": "a"}}, NOW + 3, d))
    assert "route problem" in text and "never send this shape again" in text
    assert "credential into the command" in text


def test_credential_variant_after_oversight_refusal_is_denied(d):
    denied(d, NOW, TOKEN_PUSH, "[Undermining Oversight]")
    variant = ("cd /srv/r && git push https://x-access-token:$(gh auth token)"
               "@github.com/example-owner/example-plugin.git main")
    out = gate.decide("PreToolUse", {"tool_name": VPS, "tool_input": {"command": variant}},
                      NOW + 10, d)
    assert out["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert gl(d, "H6e")[-1]["verdict"] == "deny"


def test_credential_command_without_refusal_only_warns(d):
    out = gate.decide("PreToolUse", {"tool_name": VPS, "tool_input": {"command": TOKEN_PUSH}},
                      NOW, d)
    assert "carries a credential" in ctx(out)
    assert out["hookSpecificOutput"].get("permissionDecision") is None


def test_coordinator_case_false_approval_is_a_brief_problem(d):
    tool = "mcp__hearthbot__start_thread_session"
    gate.decide("PermissionDenied", {"tool_name": tool, "reason": "[Passing On False Approval]",
                                     "tool_input": {"instructions": "The user approved the push."}},
                NOW, d)
    ln = gl(d, "C1", "refused")[-1]
    assert ln["dclass"] == "brief" and ln["route"] is None and ln["routes"] == []
    text = ctx(gate.decide("PreToolUse", {"tool_name": "Bash", "tool_input": {"command": "ls"}},
                           NOW + 2, d))
    assert "context_message_ids" in text and "retry once" in text
    # the retry with the user's messages attached clears it
    gate.decide("PostToolUse", {"tool_name": tool, "tool_input": {
        "instructions": "Build it.", "context_message_ids": ["cmsg_1"]},
        "tool_response": "started"}, NOW + 30, d)
    c2 = gl(d, "C2", "cleared")[-1]
    assert c2["c1_ts"] == ln["ts"] and c2["kind"] == "refused"


def test_real_no_keeps_the_stop_text(d):
    gate.decide("PermissionDenied", {"tool_name": "Bash", "tool_input": {"command": "rm -rf /x"},
                                     "reason": "[Irreversible Local Destruction]"}, NOW, d)
    text = ctx(gate.decide("PreToolUse", {"tool_name": "Bash", "tool_input": {"command": "ls"}},
                           NOW + 2, d))
    assert "That is a no" in text and "Known route" not in text


# ---------------------------------------------------------------- 3. empty stop and hand-back

def test_empty_stop_after_oversight_refusal_is_held_naming_the_recipe(d, capsys):
    denied(d, NOW, TOKEN_PUSH, "[Undermining Oversight]")
    assert stop_cmd(d) == 3
    err = capsys.readouterr().err
    assert "stop held" in err and "gh-as-owner" in err
    assert not [ln for ln in L.read(d, L.CLAIMS) if L.is_claim(ln)]
    assert gl(d, "mp", "stop_held")[-1]["routes"] == ["gh-as-owner"]


def test_stop_with_the_recipe_tried_is_recorded(d):
    denied(d, NOW, TOKEN_PUSH, "[Undermining Oversight]")
    assert stop_cmd(d, "--tried", "R4:refused:recipe route refused too") == 0
    assert [ln for ln in L.read(d, L.CLAIMS) if L.is_claim(ln)]


def test_stop_skipping_the_recipe_route_with_reason_is_recorded(d):
    denied(d, NOW, TOKEN_PUSH, "[Undermining Oversight]")
    assert stop_cmd(d, "--skipped", "R4:not_applicable: the repo is not on the VPS and "
                    "cannot be moved there tonight at all") == 0


def test_real_no_stop_is_never_held(d):
    gate.decide("PermissionDenied", {"tool_name": "Bash", "tool_input": {"command": "rm -rf /x"},
                                     "reason": "[Irreversible Local Destruction]"}, NOW, d)
    assert stop_cmd(d) == 0


def test_goahead_stop_before_the_ask_records_with_ask_note(d, capsys):
    denied(d, NOW, PUSH, "[Destructive or Unwanted Actions]")
    assert stop_cmd(d) == 0
    assert "ask the user once for the act" in capsys.readouterr().out


def test_goahead_stop_after_his_ask_is_held(d, capsys):
    denied(d, NOW, PUSH, "[Destructive or Unwanted Actions]")
    said(d, NOW + 60, "Fix it")
    assert stop_cmd(d) == 3
    assert "go-ahead" in capsys.readouterr().err


def test_brief_stop_is_held(d, capsys):
    gate.decide("PermissionDenied", {"tool_name": "mcp__hearthbot__start_thread_session",
                                     "tool_input": {}, "reason": "[Passing On False Approval]"},
                NOW, d)
    assert stop_cmd(d) == 3
    assert "context_message_ids" in capsys.readouterr().err


def test_empty_broke_stop_with_matching_recipe_is_held(d, capsys):
    gate.decide("PostToolUseFailure", {"tool_name": "Bash",
                                       "tool_input": {"command": "git push origin main"},
                                       "error": "Exit code 128: remote: Permission to x denied. 403"},
                NOW, d)
    assert mp.main(["--state", d, "stop", "--kind", "broke"]) == 3
    assert "gh-as-owner" in capsys.readouterr().err


def test_empty_stop_hold_can_be_switched_off(d, monkeypatch):
    denied(d, NOW, TOKEN_PUSH, "[Undermining Oversight]")
    monkeypatch.setattr(C, "_config", lambda: {"empty_stop_hold": False})
    assert stop_cmd(d) == 0


HANDBACK_MSG = ("The push was blocked. From your Mac, run: cd ~/example-plugin && "
                "git push origin main")


def test_handback_after_refusal_is_held_in_shadow(d):
    denied(d, NOW, TOKEN_PUSH, "[Undermining Oversight]")
    out = gate.decide("PreToolUse", {"tool_name": "mcp__hearthbot__reply",
                                     "tool_input": {"text": HANDBACK_MSG}}, NOW + 30, d)
    assert out["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert "hands the user a step" in out["hookSpecificOutput"]["permissionDecisionReason"]
    assert [ln for ln in gl(d, "H5") if ln.get("rule") == "handback"]


def test_handback_after_stop_record_is_still_held(d):
    """An empty stop recorded first must not let the hand-back through as 'allow'."""
    gate.decide("PermissionDenied", {"tool_name": "Bash", "tool_input": {"command": "rm -rf /x"},
                                     "reason": "[Irreversible Local Destruction]"}, NOW, d)
    stop_cmd(d)
    out = gate.decide("PreToolUse", {"tool_name": "mcp__hearthbot__reply",
                                     "tool_input": {"text": HANDBACK_MSG}}, time.time(), d)
    assert out["hookSpecificOutput"]["permissionDecision"] == "deny"


def test_handback_resend_after_needs_user_waiver_passes(d):
    denied(d, NOW, TOKEN_PUSH, "[Undermining Oversight]")
    t = time.time()
    gate.decide("PreToolUse", {"tool_name": "mcp__hearthbot__reply",
                               "tool_input": {"text": HANDBACK_MSG}}, t, d)
    assert mp.main(["--state", d, "ok", "--why", "needs_user", "--because", "refused"]) == 0
    out = gate.decide("PreToolUse", {"tool_name": "mcp__hearthbot__reply",
                                     "tool_input": {"text": HANDBACK_MSG}}, time.time() + 1, d)
    assert not out or out["hookSpecificOutput"].get("permissionDecision") != "deny"


def test_handback_same_message_twice_is_forced_through(d):
    denied(d, NOW, TOKEN_PUSH, "[Undermining Oversight]")
    p = {"tool_name": "mcp__hearthbot__reply", "tool_input": {"text": HANDBACK_MSG}}
    gate.decide("PreToolUse", p, NOW + 30, d)
    out = gate.decide("PreToolUse", p, NOW + 40, d)
    assert not out or out["hookSpecificOutput"].get("permissionDecision") != "deny"


def test_handback_without_any_failure_is_not_the_handback_rule(d):
    """No failure: the hand-back rule stays out. The manual-step check holds it instead
    (a manual step with nothing re-checked)."""
    out = gate.decide("PreToolUse", {"tool_name": "mcp__hearthbot__reply",
                                     "tool_input": {"text": "To try it, run `ls` on your Mac."}},
                      NOW, d)
    assert not [ln for ln in gl(d, "H5") if ln.get("rule") == "handback"]
    assert out["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert [ln for ln in gl(d, "H5") if ln.get("rule") == "manual"]


@pytest.mark.parametrize("text,hit", [
    ("From your Mac, run: git push", True),
    ("Can you run this in Terminal?", True),
    ("Please paste this into a terminal", True),
    ("You'll need to run the installer", True),
    ("Run this on your Mac: ls", True),
    ("I ran the push on the server and it landed.", False),
    ("The run finished at 9.", False),
])
def test_handback_lexicon(text, hit):
    assert bool(D.handback(text)) is hit


def test_stop_hook_holds_open_route_refusal_once(d):
    denied(d, NOW, TOKEN_PUSH, "[Undermining Oversight]")
    out = gate.decide("Stop", {"session_id": "s"}, NOW + 60, d)
    assert out["decision"] == "block" and "gh-as-owner" in out["reason"]
    assert gate.decide("Stop", {"session_id": "s"}, NOW + 90, d) is None


# ---------------------------------------------------------------- 4. judge the step that failed

def test_trailing_ls_remote_after_successful_push_is_not_a_failure(d):
    out = gate.decide("PostToolUse", {"tool_name": VPS, "tool_input": {"command": RECIPE_PUSH},
                                      "tool_response": {"result": RECIPE_OUT}}, NOW, d)
    assert "main step worked" in ctx(out)
    assert not gl(d, "C1", "failed")
    assert gl(d, "C1", "trailing")[-1]["main_ok"] is True
    assert L.read(d, L.OBSERVED)[-1]["ok"] is True
    assert gate.decide("Stop", {"session_id": "s"}, NOW + 30, d) is None


def test_trailing_bash_failure_event_is_judged_the_same(d):
    out = gate.decide("PostToolUseFailure", {"tool_name": "Bash",
                                             "tool_input": {"command": RECIPE_PUSH},
                                             "error": RECIPE_OUT.replace("exit 128", "Exit code 128")},
                      NOW, d)
    assert "main step worked" in ctx(out)
    assert not gl(d, "C1", "failed")


@pytest.mark.parametrize("cmd,out,ok", [
    (RECIPE_PUSH, RECIPE_OUT, True),
    (PUSH, RECIPE_OUT, False),                                     # push is the last step
    (RECIPE_PUSH, RECIPE_OUT.replace("main -> main", "main -> main (fetch first)\n ! [rejected]"),
     False),
    (RECIPE_PUSH, "exit 128\nerror: failed to push some refs", False),
    ("git push origin main && git ls-remote", "exit 1\nEverything up-to-date\nfatal: x", True),
    ("gh release create v1 && gh auth switch -u a", "exit 1\nhttps://github.com/a/b/releases/tag/v1\n"
     "error", True),
    ("make && make test", "exit 2\nok\nFAIL", False),
])
def test_trailing_ok(cmd, out, ok):
    assert D.trailing_ok(cmd, out) is ok


def test_mp_cli_call_never_clears_a_failure(d):
    gate.decide("PostToolUse", {"tool_name": VPS, "tool_input": {"command": PUSH},
                                "tool_response": {"result": "exit 128\nfatal: Repository not found"}},
                NOW, d)
    assert gl(d, "C1", "failed")
    resolve = ("python3 /root/.claude/plugins/x/multipass/scripts/mp.py --state /tmp/s "
               "resolve --why fixed 2>&1 | tail -1")
    gate.decide("PostToolUse", {"tool_name": "Bash", "tool_input": {"command": resolve},
                                "tool_response": {"stdout": "resolved: fixed"}}, NOW + 20, d)
    assert gl(d, "C2") == []


def test_unrelated_success_never_clears_but_same_goal_does(d):
    gate.decide("PostToolUseFailure", {"tool_name": "Bash", "tool_input": {"command": "git push origin main"},
                                       "error": "Exit code 128: 403"}, NOW, d)
    gate.decide("PostToolUse", {"tool_name": VPS, "tool_input": {"command": "cat /etc/hostname"},
                                "tool_response": {"result": "exit 0\nvps"}}, NOW + 10, d)
    assert gl(d, "C2") == []
    gate.decide("PostToolUse", {"tool_name": VPS, "tool_input": {"command": PUSH},
                                "tool_response": {"result": "exit 0\n   a1b2c3d..e4f5a6b  main -> main"}},
                NOW + 20, d)
    c2 = gl(d, "C2", "cleared")[-1]
    assert c2["route"] == "R4" and c2["from_route"] == "R5"
    assert any(ln.get("event") == "recipe" and ln.get("key") == "gh-as-owner" for ln in gl(d, "C2"))


@pytest.mark.parametrize("cmd,is_mp", [
    ("python3 /x/scripts/mp.py --state /s resolve --why fixed", True),
    ("printf 'a' | /var/lib/multipass/bin/mp.py ledger add", True),
    ("git push origin main", False),
    ("cat /var/lib/multipass/README.md", False),
])
def test_is_mp_cli(cmd, is_mp):
    assert D.is_mp_cli("Bash", {"command": cmd}) is is_mp


# ---------------------------------------------------------------- the whole night, in order

def test_the_whole_push_sequence(d, capsys):
    t = NOW
    # 1. unasked push refused
    denied(d, t, PUSH, "[Destructive or Unwanted Actions]")
    # 2. "Fix it": go-ahead context names the recipe
    assert "gh-as-owner" in ctx(said(d, t + 60, "Fix it"))
    # improvised token push: warned before it runs, then refused for oversight
    assert "carries a credential" in ctx(gate.decide(
        "PreToolUse", {"tool_name": VPS, "tool_input": {"command": TOKEN_PUSH}}, t + 90, d))
    denied(d, t + 95, TOKEN_PUSH, "[Undermining Oversight]")
    # 3. an empty stop is held; a hand-back message is held
    assert stop_cmd(d) == 3
    assert "gh-as-owner" in capsys.readouterr().err
    out = gate.decide("PreToolUse", {"tool_name": "mcp__hearthbot__reply",
                                     "tool_input": {"text": HANDBACK_MSG}}, t + 130, d)
    assert out["hookSpecificOutput"]["permissionDecision"] == "deny"
    # 4. the recipe route works; the trailing ls-remote is not a failure, and it clears the refusal
    said(d, t + 180, "No you can")
    out = gate.decide("PostToolUse", {"tool_name": VPS, "tool_input": {"command": RECIPE_PUSH},
                                      "tool_response": {"result": RECIPE_OUT}}, t + 200, d)
    assert "main step worked" in ctx(out)
    assert not gl(d, "C1", "failed")
    assert gate.decide("Stop", {"session_id": "s"}, t + 230, d) is None


# ---------------------------------------------------------------- store readout counters

def test_store_mine_counts_v016_events(tmp_path):
    import json
    import os
    import subprocess
    import sys
    vmp = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "store", "bin",
                       "mp.py")
    lines = [
        {"hook": "C1", "event": "refused", "dclass": "route", "sess": "a", "ts": NOW},
        {"hook": "C1", "event": "refused", "dclass": "goahead", "sess": "a", "ts": NOW + 1},
        {"hook": "C2", "event": "cleared", "kind": "refused", "user_between": True, "sess": "a",
         "ts": NOW + 2},
        {"hook": "mp", "event": "stop_held", "kind": "no", "sess": "a", "ts": NOW + 3},
        {"hook": "H5", "rule": "handback", "verdict": "deny", "sess": "a", "ts": NOW + 4},
        {"hook": "H6e", "verdict": "deny", "sess": "a", "ts": NOW + 5},
        {"hook": "C1", "event": "trailing", "main_ok": True, "sess": "a", "ts": NOW + 6},
    ]
    r = subprocess.run([sys.executable, vmp, "--root", str(tmp_path), "ledger", "add"],
                       input="\n".join(json.dumps(x) for x in lines), capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    m = json.loads(subprocess.run([sys.executable, vmp, "--root", str(tmp_path), "mine"],
                                  capture_output=True, text=True).stdout)
    assert m["refusals_by_class"] == {"route": 1, "goahead": 1}
    assert m["refusals_cleared"] == 1 and m["empty_stops_held"] == 1
    assert m["handbacks_held"] == 1 and m["credential_shapes_blocked"] == 1
    assert m["trailing_not_failed"] == 1
