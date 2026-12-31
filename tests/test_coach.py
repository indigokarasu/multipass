"""Coaching at the moment a call fails (C1), what counts as a fix (C2), refusals stay stops, the
wording gate, `mp recipe add` and its flush to the shared store. Common stalls are at the bottom."""
import json
import os

import pytest

import coach as C
import gate
import ledger as L
import mp
import routes as R

NOW = 1_800_000_000.0
REPLY = "mcp__hearthbot__reply"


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


def user_turn(d, ts):
    L.append(d, L.TURNS, {"ts": ts, "kind": "user"})


# ---------------------------------------------------------------- C1 on failures

def test_failure_coaches_in_shadow_with_recipe_and_routes(d):
    out = gate.decide("PostToolUseFailure", bash_fail(
        "git push origin main", "Exit code 128\nremote: Permission to x denied. HTTP 403"), NOW, d)
    text = ctx(out)
    assert out["hookSpecificOutput"]["hookEventName"] == "PostToolUseFailure"
    assert "Don't report this or ask the user yet" in text
    assert "[gh-as-owner]" in text and "R4" in text
    assert "mp find" in text and "/var/lib" not in text      # no store set up: the local lookup
    c1 = gl(d, "C1")[-1]
    assert c1["event"] == "failed" and c1["err"] == "hard" and "gh-as-owner" in c1["routes"]
    assert "Permission" not in json.dumps(c1)            # no error text in the log


def test_failure_note_names_the_store_when_there_is_one(d, with_store):
    text = ctx(gate.decide("PostToolUseFailure", bash_fail("git push origin main", "Exit code 1: 403"), NOW, d))
    assert "/var/lib/multipass/bin/mp.py find" in text


def test_failure_coach_off_mode_silent(d):
    L.write_mode(d, "off")
    assert gate.decide("PostToolUseFailure", bash_fail("git push", "Exit code 1"), NOW, d) is None
    assert gl(d, "C1") == []


def test_config_coach_false_silences(d, monkeypatch):
    monkeypatch.setattr(C, "enabled", lambda: False)
    assert gate.decide("PostToolUseFailure", bash_fail("git push", "Exit code 1"), NOW, d) is None


def test_same_call_breaker_and_service_cooldown(d):
    p = bash_fail("git push origin main", "Exit code 1")
    first = ctx(gate.decide("PostToolUseFailure", p, NOW, d))
    assert "Known fixes" in first
    again = ctx(gate.decide("PostToolUseFailure", p, NOW + 30, d))  # the breaker
    assert "identical" in again and "third time" in again
    assert gate.decide("PostToolUseFailure", p, NOW + 40, d) is None          # said once
    q = bash_fail("git push origin other", "Exit code 1")
    short = ctx(gate.decide("PostToolUseFailure", q, NOW + 60, d))           # same svc, < 5 min
    assert "failed again" in short and "Known fixes" not in short and len(short) < 400
    long = ctx(gate.decide("PostToolUseFailure", bash_fail("git push x y", "Exit code 1"),
                           NOW + 400, d))                                    # cooldown over
    assert "Don't report this" in long


def test_transient_says_retry_once(d):
    p = {"tool_name": "WebFetch", "tool_input": {"url": "https://example.com/a"},
         "error": "HTTP 503 service unavailable"}
    assert "Retry once" in ctx(gate.decide("PostToolUseFailure", p, NOW, d))


def test_interrupt_not_coached(d):
    p = bash_fail("git push", "boom") | {"is_interrupt": True}
    assert gate.decide("PostToolUseFailure", p, NOW, d) is None


def test_refusal_is_a_stop_not_a_route(d):
    p = {"tool_name": "WebFetch", "tool_input": {"url": "https://example.com"},
         "error": "Permission to use WebFetch has been denied by the auto mode classifier"}
    text = ctx(gate.decide("PostToolUseFailure", p, NOW, d))
    assert "was refused" in text and "mp stop --kind no" in text
    assert "Known fixes" not in text and "Routes not yet tried" not in text
    assert [ln["event"] for ln in gl(d, "C1")] == ["refused", "delivered"]


def test_permission_denied_logs_refused_without_output(d):
    p = {"tool_name": "mcp__hearthbot__send_message", "tool_input": {"message": "do the setup"}}
    assert gate.decide("PermissionDenied", p, NOW, d) is None
    assert gl(d, "C1")[-1]["event"] == "refused"


def test_own_deny_failure_not_coached(d):
    L.write_mode(d, "on")
    p = {"tool_name": "mcp__My_VPS__run_command", "tool_input": {"command": "cat /root/.s"}}
    gate.decide("PermissionDenied", p, NOW - 10, d)
    gate.decide("PreToolUse", p, NOW - 5, d)                     # H6a deny
    assert gate.decide("PostToolUseFailure", p | {"error": "x"}, NOW, d) is None


def test_store_nonzero_exit_counts_as_failure(d):
    p = {"tool_name": "mcp__My_VPS__run_command", "tool_input": {"command": "git push"},
         "tool_response": {"result": "exit 1\nfatal: Authentication failed"}}
    text = ctx(gate.decide("PostToolUse", p, NOW, d))
    assert text and "run_command failed (auth)" in text
    obs = L.read(d, L.OBSERVED)[-1]
    assert obs["ok"] is False and obs["err"] == "hard"


def test_store_zero_exit_is_success(d):
    p = {"tool_name": "mcp__My_VPS__run_command", "tool_input": {"command": "ls"},
         "tool_response": {"result": "exit 0\nfile"}}
    assert gate.decide("PostToolUse", p, NOW, d) is None
    assert L.read(d, L.OBSERVED)[-1]["ok"] is True


def test_mcp_error_result(d):
    p = {"tool_name": "mcp__Google_Drive__search_files", "tool_input": {"q": "x"},
         "tool_response": {"isError": True, "content": [{"text": "Error: quota"}]}}
    assert ctx(gate.decide("PostToolUse", p, NOW, d))


def test_hearthbot_results_never_coached(d):
    p = {"tool_name": "mcp__hearthbot__fetch_thread", "tool_input": {},
         "tool_response": "Error: something"}
    assert gate.decide("PostToolUse", p, NOW, d) is None


def test_coach_text_capped(d, monkeypatch):
    big = {"id": "x" * 50, "goal": "g" * 300, "keywords": ["push", "git"],
           "steps": ["s" * 400] * 4, "status": "active"}
    monkeypatch.setattr(C, "recipes", lambda _d: [big, dict(big, id="y" * 50)])
    text = ctx(gate.decide("PostToolUseFailure", bash_fail("git push", "Exit code 1"), NOW, d))
    assert len(text) <= C.COACH_MAX


# ---------------------------------------------------------------- C2 cleared

def test_cleared_without_user_by_known_recipe_saves_no_draft(d):
    gate.decide("PostToolUseFailure", bash_fail("git push origin main", "Exit code 1"), NOW, d)
    ok = {"tool_name": "mcp__My_VPS__run_command", "tool_input": {"command": "git push"},
          "tool_response": {"result": "exit 0\ndone"}}
    assert gate.decide("PostToolUse", ok, NOW + 120, d) is None    # gh-as-owner credited
    assert not [ln for ln in gl(d, "mp") if ln.get("event") == "recipe_draft"]
    c2 = gl(d, "C2")[-1]
    assert c2["user_between"] is False and c2["from_route"] == "R5" and c2["route"] == "R4"
    assert c2["dt"] == 120
    # one clear per coach
    assert gate.decide("PostToolUse", ok, NOW + 130, d) is None


def test_cleared_after_user_turn_logged_not_nudged(d):
    gate.decide("PostToolUseFailure", bash_fail("git push origin main", "Exit code 1"), NOW, d)
    user_turn(d, NOW + 50)
    ok = {"tool_name": "mcp__My_VPS__run_command",          # same goal (push)
          "tool_input": {"command": "cd /r && git push origin main"},
          "tool_response": {"result": "exit 0\n   8ffa00b..94970da  main -> main"}}
    assert gate.decide("PostToolUse", ok, NOW + 100, d) is None
    assert gl(d, "C2")[-1]["user_between"] is True


def test_r0_lookup_is_not_a_fix(d):
    gate.decide("PostToolUseFailure", bash_fail("git push", "Exit code 1"), NOW, d)
    find = {"tool_name": "mcp__My_VPS__run_command",
            "tool_input": {"command": "/var/lib/multipass/bin/mp.py find \"git\""},
            "tool_response": {"result": "exit 0\n{}"}}
    assert gate.decide("PostToolUse", find, NOW + 5, d) is None
    assert gl(d, "C2") == []


def test_success_long_after_coach_not_counted(d):
    gate.decide("PostToolUseFailure", bash_fail("git push", "Exit code 1"), NOW, d)
    ok = {"tool_name": "WebSearch", "tool_input": {"query": "x"}}
    assert gate.decide("PostToolUse", ok, NOW + C.CLEAR_WINDOW + 10, d) is None
    assert gl(d, "C2") == []


# ---------------------------------------------------------------- demoted wording gate

@pytest.mark.shipped_gate
def test_stuck_wording_without_failure_passes(d):
    L.write_mode(d, "on")
    out = gate.decide("PreToolUse", {"tool_name": REPLY, "tool_input": {
        "text": "migration isn't done, laptop unreachable"}}, NOW, d)
    assert out is None
    last = gl(d, "H5")[-1]
    assert last["verdict"] == "pass" and last["rule"] == "no_failure" and last["old"] == "deny"


@pytest.mark.shipped_gate
def test_stuck_wording_after_failure_still_denied(d):
    L.write_mode(d, "on")
    gate.decide("PostToolUseFailure", bash_fail("ssh air", "Exit code 255"), NOW - 60, d)
    out = gate.decide("PreToolUse", {"tool_name": REPLY, "tool_input": {
        "text": "migration isn't done, laptop unreachable"}}, NOW, d)
    assert out["hookSpecificOutput"]["permissionDecision"] == "deny"


@pytest.mark.shipped_gate
def test_old_failure_outside_window_passes(d):
    L.write_mode(d, "on")
    gate.decide("PostToolUseFailure", bash_fail("ssh air", "Exit code 255"),
                NOW - gate.FAILURE_WINDOW - 5, d)
    assert gate.decide("PreToolUse", {"tool_name": REPLY, "tool_input": {
        "text": "migration isn't done, laptop unreachable"}}, NOW, d) is None


@pytest.mark.shipped_gate
def test_mp_gap_counts_as_evidence(d):
    L.write_mode(d, "on")
    mp.main(["--state", d, "gap", "air migration", "--type", "H", "--plan", "a;b"])
    out = gate.decide("PreToolUse", {"tool_name": REPLY, "tool_input": {
        "text": "migration isn't done, laptop unreachable"}}, NOW + 1e9, d)  # gap ts is wall clock
    # far in the future the gap is outside the window: passes
    assert out is None


@pytest.mark.parametrize("text", [
    "Multipass logged 3 would-blocks; one was right, it couldn't have unstuck it.",
    "It would have blocked this reply too, though nothing here is stuck.",
    "In log-only mode the verdicts can't block anything.",
])
def test_messages_about_multipass_pass_even_after_failure(d, text):
    L.write_mode(d, "on")
    gate.decide("PostToolUseFailure", bash_fail("ssh air", "Exit code 255"), NOW - 60, d)
    assert gate.decide("PreToolUse", {"tool_name": REPLY, "tool_input": {"text": text}}, NOW, d) is None
    assert gl(d, "H5")[-1].get("rule", "meta") == "meta"


# ---------------------------------------------------------------- mp recipe add + flush

def test_recipe_add_used_by_coach_and_flushed(d, capsys):
    rc = mp.main(["--state", d, "recipe", "add", "--goal", "Convert HEIC photos with sips on the mini",
                  "--keywords", "heic,convert,sips", "--route", "R9", "--step", "run sips -s format jpeg"])
    assert rc == 0
    p = bash_fail("heif-convert a.heic a.jpg", "Exit code 127: heif-convert: not found")
    assert "convert-heic-photos" in ctx(gate.decide("PostToolUseFailure", p, NOW, d))
    capsys.readouterr()
    mp.main(["--state", d, "flush", "--store-cmd"])
    out = capsys.readouterr().out.strip()
    assert "/var/lib/multipass/bin/mp.py recipe add --id 'convert-heic-photos" in out
    assert "--route R9" in out and "--step 'run sips -s format jpeg'" in out
    mp.main(["--state", d, "flush", "--store-cmd"])
    assert "recipe add" not in capsys.readouterr().out          # flushed once


@pytest.mark.parametrize("bad", [
    ["--goal", "push", "--keywords", "a,b", "--route", "R4", "--step", "x"],            # short goal
    ["--goal", "Push the repo", "--keywords", "a", "--route", "R4", "--step", "x"],      # one kw
    ["--goal", "Push the repo", "--keywords", "a,b", "--route", "R99", "--step", "x"],
    ["--goal", "Push the repo", "--keywords", "a,b", "--route", "R4"],                  # no step
    ["--goal", "Push the repo", "--keywords", "a,b", "--route", "R4", "--step", "password=x"],
    ["--goal", "Mail robin@example.com", "--keywords", "a,b", "--route", "R4", "--step", "x"],
    ["--goal", "Push the repo", "--keywords", "a,b", "--route", "R4", "--step", "use ghp_abcdef123456"],
])
def test_recipe_add_rejects(d, bad):
    assert mp.main(["--state", d, "recipe", "add"] + bad) == 2


def test_recipe_quotes_survive_shell(d, capsys, tmp_path):
    mp.main(["--state", d, "recipe", "add", "--goal", "Robin's repo push via VPS",
             "--keywords", "git,push", "--route", "R4", "--step", "it's fine"])
    capsys.readouterr()
    mp.main(["--state", d, "flush", "--store-cmd"])
    out = capsys.readouterr().out.strip()
    import shlex
    toks = shlex.split(out.split("; ")[-1].replace(" >/dev/null", ""))
    assert toks[toks.index("--goal") + 1] == "Robin's repo push via VPS"
    assert toks[toks.index("--step") + 1] == "it's fine"


def test_gate_keys_for_c_lines_survive_allowlist(d):
    gate.decide("PostToolUseFailure", bash_fail("git push", "Exit code 1"), NOW, d)
    gate.decide("PostToolUse", {"tool_name": "mcp__My_VPS__run_command",
                                "tool_input": {"command": "git push origin main"},
                                "tool_response": {"result": "exit 0\n"}}, NOW + 5, d)
    c2 = gl(d, "C2")[-1]
    for k in ("c1_ts", "from_route", "user_between", "dt"):
        assert k in c2


# ---------------------------------------------------------------- H8 pushback

def test_pushback_adds_coach_line(d):
    prompt = ('<wake reason="mention"><project id="p"><thread ts="t"><message trigger="true" '
              'from="human">why didn\'t you try the VPS?</message></thread></project></wake>')
    text = ctx(gate.decide("UserPromptSubmit", {"prompt": prompt}, NOW, d))
    assert "the user pushed back" in text and "mp recipe add" in text


# ---------------------------------------------------------------- common stalls

def test_push_403_is_coached_to_the_account_that_owns_the_repo(d):
    """A sandbox push fails with 403 because another account is signed in. The coach names the route
    through the owner's account on the first failure, before anyone is asked to reconnect."""
    text = ctx(gate.decide("PostToolUseFailure", bash_fail(
        "git push https://github.com/example-owner/example-plugin feature:main",
        "Exit code 128\nremote: Permission to example-owner/example-plugin.git denied to "
        "example-bot.\nfatal: unable to access: The requested URL returned error: 403"), NOW, d))
    assert "[gh-as-owner]" in text and "gh auth switch" in text


def test_add_repo_without_access_is_coached(d):
    p = {"tool_name": "mcp__claude-code-remote__add_repo",
         "tool_input": {"repo": "example-owner/example-plugin"},
         "error": "you don't have access to example-owner/example-plugin"}
    assert R.err_class(p) == "hard"
    text = ctx(gate.decide("PostToolUseFailure", p, NOW, d))
    assert "[gh-as-owner]" in text


def test_no_copy_on_the_server_is_coached(d):
    p = {"tool_name": "mcp__My_VPS__run_command",
         "tool_input": {"command": "cd /srv/example-plugin && git push"},
         "tool_response": {"result": "exit 1\ncd: /srv/example-plugin: No such file or directory"}}
    text = ctx(gate.decide("PostToolUse", p, NOW, d))
    assert "[gh-as-owner]" in text or "[files-to-server]" in text


def test_a_page_closed_to_the_browser_is_a_stop(d):
    p = {"tool_name": "mcp__claude-in-chrome__navigate",
         "tool_input": {"url": "https://claude.ai/settings/plugins"},
         "error": "Navigation to this page is not allowed for Claude in Chrome"}
    text = ctx(gate.decide("PostToolUseFailure", p, NOW, d))
    assert "was refused" in text and "Known fixes" not in text


def test_a_refused_hand_off_is_logged_as_refused(d):
    p = {"tool_name": "mcp__hearthbot__message_thread", "tool_input": {"message": "set up VPS"}}
    gate.decide("PermissionDenied", p, NOW, d)
    assert gl(d, "C1")[-1]["event"] == "refused"
