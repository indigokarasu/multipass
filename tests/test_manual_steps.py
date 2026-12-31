"""A post that hands the user a manual step is held until a call re-checks or tries it.

The case behind it: a post passes on another session's report that one step is left for the user.
Nothing failed in the session that posts, so the hand-back rule (which needs a failed call) lets it
out, and the step may be out of date: the other session can have done it itself in the meantime.
"""
import json
import os
import subprocess
import sys
import time

import pytest

import denial as D
import gate
import ledger as L
import mp

NOW = time.time() - 900
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STORE = os.path.join(ROOT, "store", "bin", "mp.py")
HUMAN = ('<wake reason="mention"><project id="p"><thread ts="t"><message trigger="true" '
         'from="human">%s</message></thread></project></wake>')

CASE = ("One step is left for you. Harbor couldn't edit the \"Harbor nightly import\" scheduled "
        "task, so the change to read the newest export (add-only) needs pasting on "
        "claude.ai. It's in Harbor's project files as nightly_import_step2.txt, "
        "and it also adds two columns that the import never asked for. Until "
        "it's pasted, the next nightly run can drop the restored rows again.")
CORRECTION = "Already fixed, nothing for you to do. My earlier message was out of date."
PRODUCT = ("To switch it on, paste this into #research once:\n\n```\nEach hourly run, read the "
           "queue and research each new item.\n```")


@pytest.fixture
def d(tmp_path):
    p = str(tmp_path / "s")
    L.write_mode(p, "shadow")
    return p


def gl(d, hook=None):
    return [ln for ln in L.read(d, L.GATE) if hook is None or ln.get("hook") == hook]


def post(d, text, ts, tool="mcp__hearthbot__reply", key="text"):
    return gate.decide("PreToolUse", {"tool_name": tool, "tool_input": {key: text}}, ts, d)


def denied(out):
    return bool(out) and out["hookSpecificOutput"].get("permissionDecision") == "deny"


def reason(out):
    return out["hookSpecificOutput"]["permissionDecisionReason"]


def fetched(d, ts, tool="mcp__hearthbot__fetch_project_timeline"):
    return gate.decide("PostToolUse", {"tool_name": tool, "tool_input": {"project_id": "chan_x"},
                                       "tool_response": {"messages": []}}, ts, d)


# ---------------------------------------------------------------- the detector

@pytest.mark.parametrize("text", [
    CASE,
    PRODUCT,
    "The zip is ready for you to upload.",
    "Upload it on claude.ai to replace 0.1.7.",
    "Press Save plugin, then Continue, on the file card.",
    "Go to Settings and toggle it on.",
    "You'll need to paste the new prompt into the routine.",
    "To try it, run `ls` on your Mac.",
    "**Left for you:** the plugin upload is yours to do.",
])
def test_manual_step_is_seen(text):
    assert D.manual_step(text)


@pytest.mark.parametrize("text", [
    CORRECTION,
    "Once you approve it in Link, I'll place the order.",      # the user's by rule
    "Can you click Allow in the app?",
    "Harbor replaced the nightly import at 3:15 PM with a new one that has the fix built in.",
    "I ran the tests and pushed the branch. All 824 pass.",
    "I'll paste the fix into the routine now.",
    "Should I book Ortiz?",
    "Someone has to be home to sign for it on Thursday.",
    "Here is the doc. You can open it from the link.",
    "Run tests: all pass.",
    "The run finished at 9.",
    "No step is left for you; the routine is live.",
    "",
    None,
])
def test_no_manual_step(text):
    assert D.manual_step(text) is None


def test_relayed_report_is_marked():
    assert D.manual_step(CASE)["relayed"] is True
    assert D.manual_step("The thread reported that one step is left for you: upload it.")["relayed"]
    assert D.manual_step("The zip is ready for you to upload.")["relayed"] is False


# ---------------------------------------------------------------- the gate

def test_case_is_held_with_no_failure_in_shadow(d):
    out = post(d, CASE, NOW)
    assert denied(out)
    r = reason(out)
    assert "by hand" in r and "out of date" in r and "re-check the source" in r
    assert "needs_user" in r and len(r) <= gate.DENY_MAX
    ln = [x for x in gl(d, "H5") if x.get("rule") == "manual"][-1]
    assert ln["verdict"] == "deny" and ln["kind"] == "relayed" and "shadow" not in ln


def test_resend_after_a_recheck_goes_out(d):
    assert denied(post(d, CASE, NOW))
    fetched(d, NOW + 5)
    out = post(d, CASE, NOW + 10)
    assert not denied(out)
    assert gl(d, "H5")[-1]["rule"] == "manual_checked"


def test_resend_with_nothing_checked_is_held_again_then_forced_through(d):
    assert denied(post(d, CASE, NOW))
    out = post(d, CASE, NOW + 5)
    assert denied(out) and "Nothing was checked" in reason(out)
    out = post(d, CASE, NOW + 10)
    assert not denied(out)
    assert gl(d, "H5")[-1]["verdict"] in ("forced_through",)


def test_reworded_resend_counts_the_same_hold(d):
    assert denied(post(d, CASE, NOW))
    fetched(d, NOW + 5)
    assert not denied(post(d, "Still one step for you to do: paste the new prompt on claude.ai.",
                           NOW + 10))


def test_our_own_deny_is_not_a_recheck(d):
    assert denied(post(d, CASE, NOW))
    gate.decide("PostToolUseFailure", {"tool_name": "mcp__hearthbot__reply",
                                       "tool_input": {"text": CASE}, "error": "denied by hook"},
                NOW + 1, d)
    assert denied(post(d, CASE, NOW + 5))


def test_the_correction_goes_out(d):
    assert not denied(post(d, CORRECTION, NOW))


def test_needs_user_waiver_lets_it_out(d):
    t = time.time()
    assert denied(post(d, "The plugin upload is yours to do on claude.ai.", t))
    assert mp.main(["--state", d, "ok", "--why", "needs_user", "--because", "approval"]) == 0
    assert not denied(post(d, "The plugin upload is yours to do on claude.ai.", time.time() + 1))


def test_a_new_turn_holds_again(d):
    assert denied(post(d, CASE, NOW))
    fetched(d, NOW + 5)
    assert not denied(post(d, CASE, NOW + 10))
    gate.decide("UserPromptSubmit", {"prompt": HUMAN % "and the other one?"}, NOW + 20, d)
    assert denied(post(d, CASE, NOW + 30))


def test_a_later_post_after_a_send_is_held_again(d):
    assert denied(post(d, CASE, NOW))
    fetched(d, NOW + 5)
    assert not denied(post(d, CASE, NOW + 10))
    assert denied(post(d, PRODUCT, NOW + 20))


def test_this_task_question_is_held(d):
    out = post(d, "Paste the new prompt into the daily sync on claude.ai?", NOW,
               tool="mcp__hearthbot__this_task", key="question")
    assert denied(out)


def test_status_checklist_is_not_held(d):
    assert not denied(post(d, "Sync fix\n\n✓ Stage file\n○ Paste the prompt on claude.ai", NOW,
                           tool="mcp__hearthbot__update_status"))


def test_post_message_is_held(d):
    assert denied(post(d, CASE, NOW, tool="mcp__hearthbot__post_message"))


def test_mode_on_holds_too(tmp_path):
    p = str(tmp_path / "on")
    L.write_mode(p, "on")
    assert denied(post(p, CASE, NOW))


def test_mode_off_lets_it_out(tmp_path):
    p = str(tmp_path / "off")
    L.write_mode(p, "off")
    assert not denied(post(p, CASE, NOW))


def test_switch_off(d, monkeypatch):
    monkeypatch.setattr(gate, "_manual_live", lambda: False)
    assert not denied(post(d, CASE, NOW))


def test_after_a_failure_the_handback_rule_still_takes_it(d):
    gate.decide("PostToolUseFailure", {"tool_name": "mcp__My_VPS__run_command",
                                       "tool_input": {"command": "git push"},
                                       "error": "fatal: could not read from remote"}, NOW, d)
    out = post(d, "From your Mac, run: git push origin main", NOW + 5)
    assert denied(out)
    assert gl(d, "H5")[-1]["rule"] == "handback"


# ---------------------------------------------------------------- shipped files, store readout

def test_shipped_version_and_switch():
    pj = json.load(open(os.path.join(ROOT, ".claude-plugin", "plugin.json")))
    cfg = json.load(open(os.path.join(ROOT, "hooks", "config.json")))
    assert pj["version"] == cfg["version"] == "5.1.0"
    assert cfg["manual_hold"] is True and cfg["unfixed_hold"] is True


def test_store_mine_counts_manual_holds(tmp_path):
    lines = [{"hook": "H5", "verdict": "deny", "rule": "manual", "kind": "relayed", "ts": NOW},
             {"hook": "H5", "verdict": "deny", "rule": "manual", "kind": "own", "ts": NOW + 1},
             {"hook": "H5", "verdict": "allow", "rule": "manual_checked", "ts": NOW + 2},
             {"hook": "H9u", "verdict": "hold", "kind": "U1", "ts": NOW + 3}]
    r = subprocess.run([sys.executable, STORE, "--root", str(tmp_path), "ledger", "add"],
                       input="\n".join(json.dumps(x) for x in lines), capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    m = json.loads(subprocess.run([sys.executable, STORE, "--root", str(tmp_path), "mine"],
                                  capture_output=True, text=True).stdout)
    assert m["manual_steps_held"] == 2 and m["manual_steps_relayed"] == 1
    assert m["manual_steps_rechecked"] == 1 and m["unfixed_held"] == 1
