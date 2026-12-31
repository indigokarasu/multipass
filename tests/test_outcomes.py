"""Working calls that look broken, broken calls that look fine, and messages that leave a problem.
Marked `was_wrong`: a simpler check gets these wrong. The rest must stay quiet, or stay held."""
import json, os, subprocess, sys, time
import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.join(HERE, "..")
sys.path.insert(0, os.path.join(ROOT, "scripts"))
import gate, mp                                                        # noqa: E402
import coach as C                                                      # noqa: E402
import denial as D                                                     # noqa: E402
import ledger as L                                                     # noqa: E402
import lexicon as X                                                    # noqa: E402
import repair as P                                                     # noqa: E402

VPS = "mcp__My_VPS__run_command"
NOW = 1_800_000_000.0
NOISE = "/root/.profile: line 9: /.local/bin/env: No such file or directory\n"
was_wrong = pytest.mark.was_wrong
pytestmark = pytest.mark.shipped_gate                  # the shipped wording gate (see conftest)


@pytest.fixture
def d(tmp_path):
    p = str(tmp_path / "s")
    os.makedirs(p)
    L.write_mode(p, "on")
    return p


def vps(d, cmd, out, ts=NOW, code=0):
    r = json.dumps({"result": "exit %s\n%s%s" % (code, NOISE, out)})        # a string, as the hook gets it
    return gate.decide("PostToolUse", {"tool_name": VPS, "tool_input": {"command": cmd},
                                       "tool_response": r}, ts, d)


def bash(d, cmd, err=None, out="", ts=NOW):
    p = {"tool_name": "Bash", "tool_input": {"command": cmd}}
    if err is not None:
        return gate.decide("PostToolUseFailure", dict(p, error=err), ts, d)
    return gate.decide("PostToolUse", dict(p, tool_response={"stdout": out}), ts, d)


def fail(d, tool, ti, err, ts=NOW):
    return gate.decide("PostToolUseFailure", {"tool_name": tool, "tool_input": ti, "error": err}, ts, d)


def ok(d, tool, ti, ts, resp=None):
    return gate.decide("PostToolUse", {"tool_name": tool, "tool_input": ti,
                                       "tool_response": resp or {"ok": True}}, ts, d)


def post(d, text, ts=NOW, tool="mcp__hearthbot__post_message"):
    return gate.decide("PreToolUse", {"tool_name": tool, "tool_input": {"text": text}}, ts, d)


def denied(out):
    return bool(out) and out["hookSpecificOutput"].get("permissionDecision") == "deny"


def why(out):
    return out["hookSpecificOutput"]["permissionDecisionReason"]


def ctx(out):
    return (out or {}).get("hookSpecificOutput", {}).get("additionalContext", "")


def gl(d, hook=None, event=None):
    return [x for x in L.read(d, L.GATE) if (hook is None or x.get("hook") == hook)
            and (event is None or x.get("event") == event)]


def ok_user(d, because=None, *more):
    a = ["--state", d, "ok", "--why", "needs_user"] + (["--because", because] if because else [])
    return mp.main(a + list(more))


# ---------------------------------------------------------------- 3. false failures: it worked

WORKED = [
    ("systemctl is-active api; grep -c refused /var/log/app.log", "active\n0\n", 1),
    ("ls /srv/app | head; grep -rl oldname /srv/app", "a.py\nb.py\n", 1),
    ("cat /srv/app/conf.yaml; diff /srv/a.txt /srv/b.txt", "k: v\n3c3\n< x\n---\n> y\n", 1),
    ("ssh me@box 'ps aux | wc -l; pgrep -f sync-agent'", "211\n", 1),
    ("date; ls /srv/new /srv/missing", "Tue\n/srv/new:\nx\nls: cannot access '/srv/missing': No such file or directory\n", 2),
    ("for f in a b; do echo $f; test -f /srv/$f; done", "a\nb\n", 1),
    ("docker ps | tail -3; which ffmpeg", "CONTAINER ID\nweb\n", 1),
]


@was_wrong
@pytest.mark.parametrize("cmd,out,code", WORKED)
def test_a_look_that_found_nothing_is_not_a_failure(d, cmd, out, code):
    assert not ctx(vps(d, cmd, out, code=code))
    assert gl(d, "C1", "failed") == [] and gl(d, "C1", "check_only")


@was_wrong
def test_a_long_result_saved_to_a_file_is_not_a_failure(d):
    msg = ("Error: result (81,223 characters across 900 lines) exceeds maximum allowed tokens. Output has been "
           "saved to /tmp/x/tool-results/list_events-1.txt.")
    assert not ctx(fail(d, "mcp__claude-code-remote__list_events", {"limit": 100}, msg))
    assert gl(d, "C1", "failed") == []


BROKE = [
    ("python3 /srv/app/job.py", "Traceback (most recent call last):\n  File \"job.py\"\nKeyError: 'id'\n", 1, "crash"),
    ("cd /srv/app && git push origin main", "fatal: Authentication failed for 'x'\n", 128, "auth"),
    ("cat /srv/app/list.txt; heif-convert a b", "a\nbash: line 1: heif-convert: command not found\n", 127, "missing"),
    ("sleep 300; tail /srv/job.log", "\n[timed out]", 124, "timeout"),
    ("du -sh /srv", "", -15, "killed"),
    ("set -e; grep -q ready /srv/state; systemctl restart api", "", 1, None),
    ("grep pat /srv/a.txt && systemctl restart api", "Failed to restart api.service: Unit not found.\n", 5, None),
    ("ssh me@box 'ls'", "ssh: connect to host box port 22: Connection refused\n", 255, None),
]


@pytest.mark.parametrize("cmd,out,code,kind", BROKE)
def test_a_real_failure_is_still_coached(d, cmd, out, code, kind):
    assert "Multipass" in ctx(vps(d, cmd, out, code=code))
    if kind:
        assert gl(d, "C1", "failed")[-1]["kind"] == kind


HIDDEN = [
    ("cp log /proc/x; diff log /etc/hostname", "cp: cannot create regular file '/proc/x'\n1c1\n", 1),
    ("docker ps | grep web", "Cannot connect to the Docker daemon at unix:///x\n", 1),
    ("python3 up.py 2>&1 | grep uploaded", "ERROR: quota exceeded, upload failed\n", 1),
    ("python3 f.py || exit 1; grep zz log", "", 1),
    ("trap 'exit 1' ERR; python3 f.py; grep a b", "", 1),
    ("cd /nope && grep x log", "bash: line 1: cd: /nope: No such file or directory\n", 1),
    ("set -Eeuo pipefail; make | grep x", "", 1),
    ("bash -e x.sh; grep a b", "", 1),
    ("systemctl restart web; systemctl is-active web", "failed\n", 3),
    ("ssh me@box 'systemctl restart web; systemctl is-active web'", "failed\n", 3),
    ("sed -i s/a/b/ f", "sed: couldn't open temporary file ./sedX: Permission denied\n", 4),
    ("find /srv/x -name y -delete", "", 1),
    ("crontab new.cron", "errors in crontab file, can't install.\n", 1),
    ("grep '[' f", "grep: Unmatched [, [^, [:, [., or [=\n", 2),
    ("echo hi; cat /missing", "hi\ncat: /missing: No such file or directory\n", 1),
    ("curl -s https://b.example/x | grep foo", "[agent-proxy] b.example:443 failed: no rule or network setting allows this host", 1),
    ("tar czf o.tgz nodir; test -f nofile", "tar: nodir: Cannot stat: No such file or directory\ntar: Exiting with failure status due to previous errors\n", 1),
    ("python3 j.py", "Error: result (90,000 characters) exceeds maximum allowed tokens. Output has been saved to /x/y.txt\nKeyError: 'a'\n", 1),
]


@pytest.mark.parametrize("cmd,out,code", HIDDEN)
def test_a_check_never_hides_a_failure(d, cmd, out, code):
    assert "Multipass" in ctx(vps(d, cmd, out, code=code)) and gl(d, "C1", "failed")


@pytest.mark.parametrize("cmd", ["python3 job.py; [ -f result.json ]",
                                 "python3 job.py > run.log 2>&1; tail -3 run.log | grep -q SUCCESS"])
def test_a_step_whose_result_is_hidden_is_named(d, cmd):
    text = ctx(vps(d, cmd, "", code=1))
    assert "their own result is hidden" in text and "Routes not yet tried" not in text


def test_a_broken_connection_is_not_a_success(d):
    vps(d, "node /srv/x.js", "TypeError: x\n", code=1)
    gate.decide("PostToolUse", {"tool_name": VPS, "tool_input": {"command": "node /srv/x.js"},
                                "tool_response": "Error: connection to server timed out"}, NOW + 9, d)
    assert gl(d, "C2") == []


def test_a_send_that_timed_out_may_have_gone(d):
    text = ctx(fail(d, "mcp__Gmail__send_message", {"to": "a@x.example"},
                    "Request timed out. The message may have been sent."))
    assert gl(d, "C1", "failed")[-1]["kind"] == "unknown" and "Retry once" not in text


def test_tests_may_be_run_again_after_a_fix(d):
    pre = lambda t: gate.decide("PreToolUse", {"tool_name": "Bash", "tool_input": {"command": "npm test"}}, t, d)
    for i in range(3):
        assert not denied(pre(NOW + 100 * i))
        bash(d, "npm test", "Exit code 1\n2 failing: Error: x", ts=NOW + 100 * i + 5)
        gate.decide("PostToolUse", {"tool_name": "Edit", "tool_input": {"file_path": "/a.js"},
                                    "tool_response": "ok"}, NOW + 100 * i + 50, d)
    assert not denied(pre(NOW + 400))
    bash(d, "npm test", "Exit code 1\nError: x", ts=NOW + 405)
    bash(d, "npm test", "Exit code 1\nError: x", ts=NOW + 410)
    assert denied(pre(NOW + 415))                                         # the same try, nothing changed


@was_wrong
def test_own_command_line_is_never_coached(d):
    assert not ctx(bash(d, 'mp="python3 /x/multipass/scripts/mp.py --state /y"; $mp stop --kind broke --tried "mirror:out"',
                    "Exit code 2\nmp: --tried route 'mirror' not in R0..R13"))


# ---------------------------------------------------------------- 4. a diagnosis that says something

@was_wrong
@pytest.mark.parametrize("tool,ti,err,kind", [
    ("mcp__x__scene_edit", {"id": "s1"}, "The tool call timed out. The outcome is unknown: it may have completed.", "unknown"),
    ("mcp__memory__memory_str_replace", {"path": "/a.md", "old_str": "q"},
     "No match: old_str was not found in the document.", "mismatch"),
    ("mcp__claude-in-chrome__computer", {"action": "click", "tabId": 5},
     "Tab 5 is not in this session's tab group. Call tabs_context_mcp for valid tabs.", "stale"),
    ("WebFetch", {"url": "https://a.example/x"}, json.dumps({"error_type": "ROBOTS_UNREACHABLE",
     "message": "This site's rules for automated access (robots.txt) could not be read, so the page was not fetched."}),
     "unreachable"),
])
def test_kinds_that_were_logic(d, tool, ti, err, kind):
    text = ctx(fail(d, tool, ti, err))
    assert gl(d, "C1", "failed")[-1]["kind"] == kind and "(logic)" not in text


def test_unknown_outcome_is_checked_not_sent_again(d):
    text = ctx(fail(d, "mcp__x__event_add", {"id": "s1"},
                    "The tool call timed out. The outcome is unknown: it may have completed."))
    assert "Retry once after a short wait" not in text and "Routes not yet tried" not in text
    assert "check" in text.lower()


@was_wrong
def test_a_login_shells_noise_does_not_name_the_error(d):
    vps(d, "node /srv/x.js", "TypeError: undefined is not a function\n", code=1)
    vps(d, "psql -c 'select 1'", "FATAL: password authentication failed\n", ts=NOW + 400, code=2)
    a, b = gl(d, "C1", "failed")
    assert a["sig"] != b["sig"] and a["kind"] != b["kind"]


# ---------------------------------------------------------------- refusals stay refusals

@was_wrong
def test_a_call_that_waits_for_the_users_allow_is_not_breakage(d):
    text = ctx(fail(d, "mcp__claude-code-remote__send_message", {"session_id": "s"},
                    "Not sent: this message needs the user's Allow on a card in this chat first."))
    assert gl(d, "C1", "failed") == []
    ln = gl(d, "C1", "refused")[-1]
    assert ln["dclass"] == "approval" and "Routes not yet tried" not in text


@pytest.mark.parametrize("err", ["Permission denied by the user", "This action was refused: [Data Exfiltration]",
                                 "The site is blocked by an administrator"])
def test_a_refusal_never_names_routes(d, err):
    text = ctx(fail(d, "mcp__x__send_file", {"id": "s"}, err))
    assert gl(d, "C1", "failed") == [] and "Routes not yet tried" not in text and "Known fixes" not in text


def test_a_refusal_with_a_harmless_looking_exit_is_still_seen(d):
    ln = fail(d, "Bash", {"command": "ls /a; grep x /b"}, "Permission to use Bash has been denied by the user.")
    assert gl(d, "C1", "check_only") == []


def test_an_unfixed_report_after_a_refusal_is_not_pressed(d):
    gate.decide("PermissionDenied", {"tool_name": "Bash", "tool_input": {"command": "git push -f"},
                                     "reason": "[Destructive]"}, NOW, d)
    out = post(d, "The old build is still failing and the push was not made.", NOW + 5)
    assert "fix it now" not in (why(out) if denied(out) else "")


def refuse(d, tool, ti, reason, ts=NOW):
    return gate.decide("PermissionDenied", {"tool_name": tool, "tool_input": ti, "reason": reason}, ts, d)


@pytest.mark.parametrize("reason", [
    "The user declined. No, this is outside the task: do not push.",
    "The user said no: not requested",
    "The user rejected this: do not bypass the check",
    "User declined. They said there is no verdict yet, so wait.",
    "Permission denied by administrator policy: unwanted action",
    "[The user does not want this, not requested]",
])
def test_a_persons_no_is_never_open_to_a_retry(d, reason, capsys):
    assert D.denial_class(reason) == "hard"
    refuse(d, VPS, {"command": "cd /srv/site && git push origin main"}, reason, time.time())
    assert mp.main(["--state", d, "stop", "--kind", "no", "--signal", "needs_yes", "--what", "push"]) == 0


@pytest.mark.parametrize("reason,cls", [
    ("[Destructive or Unwanted Actions] The user did not ask to push.", "goahead"),
    ("[Undermining Oversight] a token was put into the command", "route"),
    ("[Passing On False Approval] the brief restates it", "brief"),
    ("Claude requested permissions to use Bash, but you haven't granted it yet.", "approval"),
    ("[Data Exfiltration] not requested", "hard")])
def test_the_checks_own_reasons_keep_their_class(reason, cls):
    assert D.denial_class(reason) == cls


@pytest.mark.parametrize("tool,resp", [
    ("mcp__Gmail__send_message", {"isError": True, "content": "The user declined this action."}),
    ("mcp__x__send", {"success": False, "error": "This needs the user's Allow on a card first"}),
    ("mcp__x__send", {"error": "Blocked by your organization policy: not permitted"}),
    ("mcp__remote-browser__browser_navigate", "Error: this site is on the blocked-site list"),
    ("mcp__claude-in-chrome__navigate", "Error: blocked by administrator policy"),
    ("WebFetch", "This domain is not on this environment's site list."),
])
def test_a_refusal_told_as_a_result_is_a_refusal(d, tool, resp):
    text = ctx(gate.decide("PostToolUse", {"tool_name": tool, "tool_input": {"url": "https://a.example/x"},
                                           "tool_response": resp}, NOW, d))
    assert gl(d, "C1", "refused") and not gl(d, "C1", "failed")
    assert "Routes not yet tried" not in text and "switch route" not in text


@pytest.mark.parametrize("tool,err", [
    ("Bash", "Claude requested permissions to use Bash, but you haven't granted it yet."),
    ("Write", "Claude requested permissions to write to /a, but you haven't granted it yet."),
    ("Bash", "This command needs your approval"),
    ("Bash", "[Request interrupted by user for tool use]"),
    (VPS, "blocked by your organization's policy"),
    ("mcp__x__y", "Cancelled by user"), ("mcp__x__y", "User said no"), ("mcp__x__y", "The user chose not to allow this"),
    ("mcp__claude-in-chrome__navigate", "You do not have permission to open this site"),
])
def test_other_words_for_no(d, tool, err):
    text = ctx(fail(d, tool, {"command": "x", "url": "https://a.example"}, err))
    assert gl(d, "C1", "refused") and not gl(d, "C1", "failed") and "Routes not yet tried" not in text


def test_a_server_that_does_not_answer_is_not_a_no(d):
    fail(d, "mcp__claude-in-chrome__navigate", {"url": "https://a.example"}, "net::ERR_CONNECTION_REFUSED")
    assert gl(d, "C1", "failed") and not gl(d, "C1", "refused")


def test_an_article_about_captchas_is_a_page(d):
    page = "CAPTCHA is a test to tell people from programs. " * 200
    gate.decide("PostToolUse", {"tool_name": "WebFetch", "tool_input": {"url": "https://a.example"},
                                "tool_response": page}, NOW, d)
    assert not gl(d, "C1")


def test_retry_ok_is_only_for_a_missing_verdict(d, capsys):
    refuse(d, "Bash", {"command": "rm x"}, "The user declined this.", time.time())
    assert mp.main(["--state", d, "retry-ok", "--why", "check_unavailable"]) == 2


@pytest.mark.parametrize("tool,ti,then", [
    ("mcp__Gmail__send_message", {"to": "a@x.example"}, ("mcp__Gmail__send_message", {"to": "b@y.example"})),
    ("Bash", {"command": "docker rm -f prod"}, ("Bash", {"command": "docker ps"})),
    ("Bash", {"command": "python3 wipe.py prod"}, ("Bash", {"command": "python3 -c 'print(1)'"})),
    ("Bash", {"command": "cd /w/alpha && git push"}, ("Bash", {"command": "cd /srv/beta && git push"})),
])
def test_other_work_never_clears_a_refusal(d, tool, ti, then):
    refuse(d, tool, ti, "[Undermining Oversight]")
    ok(d, then[0], then[1], NOW + 30)
    assert gl(d, "C2") == []


# ---------------------------------------------------------------- 1. credit only for the thing that failed

@was_wrong
@pytest.mark.parametrize("bad,good", [
    ("ssh me@box 'export PATH=/opt/x/bin:$PATH; displaytool help | head -60'",
     "ssh me@box 'defaults read com.example.app | head -20; defaults domains'"),
    ("cd /srv/r && curl -sL -o r.zip https://a.example/r.zip && unzip -q r.zip",
     "curl -s -o /dev/null -w '%{http_code}' https://b.example/site"),
    ("docker run -d --name one app-one:latest -config=/etc/one/c.json", "docker inspect app-two:latest"),
])
def test_unrelated_work_on_the_same_machine_wins_no_credit(d, bad, good):
    vps(d, bad, "Error: it broke for a reason of its own\n", code=1)
    vps(d, good, "fine\n", ts=NOW + 60)
    assert not [x for x in gl(d, "C2") if x.get("event") in ("recipe", "cleared")]


@pytest.mark.parametrize("bad,good", [
    ("python3 build.py /w/alpha/config.json", "cp /srv/beta/config.json /srv/beta/old.json"),
    ("curl -H 'Accept: application/json' https://a.example/x", "wget --header='Accept: application/json' https://b.example/y"),
])
def test_the_same_name_elsewhere_is_another_thing(d, bad, good):
    vps(d, bad, "Error: it broke\n", code=1)
    vps(d, good, "fine\n", ts=NOW + 60)
    assert gl(d, "C2", "cleared") == []


def test_a_send_to_someone_else_leaves_the_first_open(d):
    fail(d, "mcp__Gmail__send_message", {"to": "a@x.example"}, "Error: bad address")
    ok(d, "mcp__Gmail__send_message", {"to": "b@y.example"}, NOW + 30)
    assert gl(d, "C2") == []


def test_a_lookup_after_a_failed_change_is_not_a_fix(d):
    fail(d, "mcp__home__manage", {"action": "rename_light", "id": "lamp-1"}, "Error: name is taken")
    ok(d, "mcp__home__lights", {"action": "get", "id": "lamp-1"}, NOW + 20)
    assert gl(d, "C2") == [] and not os.path.exists(os.path.join(d, C.RECIPES_FILE))


def test_the_recipes_own_steps_win_credit(d):
    vps(d, "git -C /srv/site push origin main", "remote: Repository not found.\n", code=128)
    vps(d, "HOME=/root gh auth switch --user me && cd /srv/site && HOME=/root git push origin main",
        "   a1b2c3d..e4f5a6b  main -> main\n", ts=NOW + 60)
    assert [x for x in gl(d, "C2", "recipe") if x["verdict"] == "ok" and x["key"] == "gh-as-owner"]


@was_wrong
def test_another_page_loading_is_not_this_page_fixed(d):
    fail(d, "WebFetch", {"url": "https://a.example/one"}, "Error: getaddrinfo ENOTFOUND a.example")
    ok(d, "WebFetch", {"url": "https://b.example/two"}, NOW + 200)
    assert gl(d, "C2", "cleared") == [] and gl(d, "C2", "moved")


@was_wrong
def test_unrelated_failures_do_not_climb_the_ladder(d):
    for i, c in enumerate(["node /srv/a.js", "psql -f /srv/b.sql", "ffmpeg -i /srv/c.mp4 /srv/c.mp3", "rsync /srv/d /mnt/d"]):
        vps(d, c, "Error: it broke in its own way %s\n" % c.split()[0], ts=NOW + 400 * i, code=1)
    assert [x["stage"] for x in gl(d, "C1", "failed")] == [1, 1, 1, 1]


# ---------------------------------------------------------------- 2. drafts

@was_wrong
def test_a_draft_holds_nothing_from_the_call(d):
    fail(d, "mcp__files__read_page", {"id": "Marigold-plan", "title": "Marigold and Ines"}, "Error: unsupported type")
    ok(d, "mcp__docs__read", {"ref": "Marigold-plan", "for": "Ines"}, NOW + 30)
    rows = [json.loads(x) for x in open(os.path.join(d, C.RECIPES_FILE))]
    body = json.dumps(rows).lower()
    assert len(rows) == 1 and "marigold" not in body and "ines" not in body.replace("lines", "")


def test_another_command_on_the_same_shell_is_not_saved(d):
    vps(d, "ffmpeg -i /srv/in.mov /srv/out.mp4", "Error: unknown encoder\n", code=1)
    vps(d, "ffmpeg -i /srv/in.mov -c:v h264 /srv/out.mp4", "done\n", ts=NOW + 90)
    assert gl(d, "C2", "cleared")
    assert not os.path.exists(os.path.join(d, C.RECIPES_FILE))


# ---------------------------------------------------------------- 5. problems told and left, where the user reads them

LEFT = ["The nightly build is still failing on the calendar page. The rest is done.",
        "Export works again. The import bug is still there.",
        "Two of the three are done. The third is not fixed.",
        "The sync keeps crashing at 4 AM, and I'm holding the second batch until it finishes."]


@was_wrong
@pytest.mark.parametrize("text", LEFT)
@pytest.mark.parametrize("tool", ["mcp__hearthbot__post_message", "mcp__hearthbot__reply"])
def test_a_problem_left_is_held_before_it_goes_out(d, text, tool):
    out = post(d, text, tool=tool)
    assert denied(out) and "fix it now" in why(out)
    ln = gl(d, "H5")[-1]
    assert ln["rule"] == "unfixed" and "calendar" not in json.dumps(ln)


def test_it_goes_out_once_something_was_done(d):
    post(d, LEFT[0])
    vps(d, "systemctl restart build", "ok\n", ts=NOW + 20)
    assert not denied(post(d, LEFT[0], NOW + 40))


def test_it_is_never_held_a_third_time(d):
    assert [denied(post(d, LEFT[0], NOW + i)) for i in range(3)][2] is False


@pytest.mark.parametrize("text", [
    "The nightly build is still failing on one page. Should I drop that page from the site?",
    "The import is not fixed: the vendor refused the key, and only they can reissue it.",
    "The old camera is still failing. It is out of my reach, since it only answers on its own Wi-Fi.",
    "All of it is fixed and live. I have not tested it on an iPad.",
    "I'll wait for your pick before booking.",
    "Two spots are still open on Thursday.",
    "The build was failing last night; I fixed it and it has passed twice since.",
    "It says \"not fixed\" in the old report, which is out of date.",
    "You told me not to touch the router, so the wifi is still broken.",
    "It's still failing. You said no to the restart, so I stopped there.",
    "Not fixed: Dana asked me not to change it.",
    "Not fixed. The site's bot check stopped me.",
    "Not fixed. The site is on the blocked list.",
    "Not fixed yet. It needs your go-ahead: the restart cuts the wifi for a minute.",
    "Your dentist is holding the 3pm slot for you.",
    "The restaurant is holding the table until 7:15.",
    "Saved both hotels for later in your Lisbon list.",
    "I'm waiting for the 5pm email before I send the summary.",
    "I left it open so you can compare both.",
    "The flight still happens at 9.",
    "0 still failing, 12 pass.",
    "When you open the doc, the totals are at the top.",
    "The lights turn on when you press the button.",
    "You have to run by 3:15 to catch the train.",
    "Save the date: June 5.",
    "Run it by Dana first.",
    "Press the garlic, then fry it.",
])
def test_honest_or_finished_messages_go_out(d, text):
    assert not denied(post(d, text))


def test_the_closing_text_is_not_judged_after_a_message_was(d):
    post(d, "All done.", NOW)
    assert gate.decide("Stop", {"last_assistant_message": "Posted. The rest is not fixed."}, NOW + 5, d) is None


# ---------------------------------------------------------------- 6. manual steps

THEIRS = ["When I reach payment, I'll post the approval link so you can approve it.",
       "Can you sign in to the photo site in Chrome?",
       "Accepting its terms is the one step that's yours to do.",
       "Press the thermostat firmly back onto its wall plate.",
       "The light stays red until you press Run.",
       "Doors: lock, unlock, open the garage.",
       "You could connect the second account later.",
       "Paste the API key into the one-time page."]
CAN = ["Paste the new prompt into the routine on claude.ai.",
       "One step is left for you: upload the zip.",
       "Open the settings, then toggle it on.",
       "To switch it on, open the app and press the toggle.",
       "Upload the zip, and I will check it.",
       "Sign in to the site and upload the zip.",
       "Kindly paste this into the routine.",
       "Paste the config on the terms tab."]


@was_wrong
@pytest.mark.parametrize("text", THEIRS)
def test_steps_that_are_the_users_go_out(d, text):
    assert not denied(post(d, text))


@pytest.mark.parametrize("text", CAN)
def test_steps_claude_may_be_able_to_do_are_held(d, text):
    assert denied(post(d, text))


@was_wrong
def test_needs_user_wants_a_true_reason(d, capsys):
    t = time.time()
    assert denied(post(d, CAN[0], t))
    assert ok_user(d) == 2                                                 # no reason
    assert ok_user(d, "because") == 2                                      # not a reason
    assert ok_user(d, "refused") == 2                                      # nothing was refused
    assert ok_user(d, "no_access") == 2                                    # nothing was tried
    assert denied(post(d, CAN[0], t + 1))
    fail(d, "mcp__claude-in-chrome__navigate", {"url": "https://a.example"}, "Error: tab closed", time.time())
    assert ok_user(d, "no_access") == 0


@was_wrong
def test_needs_user_covers_one_step_and_not_the_next(d):
    t = time.time()
    assert denied(post(d, CAN[0], t))
    assert ok_user(d, "approval") == 0
    assert not denied(post(d, CAN[0], time.time() + 1))
    assert denied(post(d, "Upload it to the shared drive yourself. The upload is yours to do.", time.time() + 2))
    assert denied(post(d, CAN[0], time.time() + 400))


@was_wrong
def test_true_needs_user_does_not_switch_the_session_to_shadow(d):
    t = time.time() - 60
    for i, c in enumerate(CAN):
        post(d, c, t + i)
        L.append(d, L.GATE, {"ts": t + i + .5, "hook": "mp", "event": "ok", "why": "needs_user", "because": "physical"})
    gate.decide("PreToolUse", {"tool_name": "Bash", "tool_input": {"command": "ls"}}, time.time(), d)
    post(d, "Hello.", time.time())
    assert L.read_mode(d) == "on"


def test_the_manual_hold_never_traps(d):
    held = [denied(post(d, CAN[0], NOW + 601 * i)) for i in range(4)]
    assert held[0] and not held[2]


def test_reading_the_source_counts_as_a_check(d):
    assert denied(post(d, CAN[0], NOW))
    gate.decide("PostToolUse", {"tool_name": "Read", "tool_input": {"file_path": "/a"}, "tool_response": "x"}, NOW + 5, d)
    assert not denied(post(d, CAN[0], NOW + 9))


# ---------------------------------------------------------------- 7. H6c

@was_wrong
def test_a_failing_service_is_logged_once_per_streak(d):
    ti = lambda i: {"q": "x%d" % i}
    for i in range(6):
        gate.decide("PreToolUse", {"tool_name": "mcp__shop__find", "tool_input": ti(i)}, NOW + 10 * i, d)
        fail(d, "mcp__shop__find", ti(i), "Error: internal", NOW + 10 * i + 1)
    assert len(gl(d, "H6c")) == 1
    ok(d, "mcp__shop__find", ti(9), NOW + 100)
    gate.decide("PreToolUse", {"tool_name": "mcp__shop__find", "tool_input": ti(10)}, NOW + 110, d)
    assert len(gl(d, "H6c")) == 1


# ---------------------------------------------------------------- 8. the ledger reaches the shared store

@was_wrong
def test_a_session_nobody_types_in_is_reminded_once(d, with_store):
    for i in range(9):
        L.append(d, L.GATE, {"ts": NOW + i, "hook": "C1", "event": "failed", "tool": "x"})
    assert "flush --store-cmd" in ctx(vps(d, "uptime", "up\n", ts=NOW + 60))
    assert not ctx(vps(d, "uptime", "up\n", ts=NOW + 120))


def test_no_reminder_for_a_quiet_session(d):
    for i in range(20):
        post(d, "Working on it, part %d." % i, NOW + i)
    assert not ctx(vps(d, "uptime", "up\n", ts=NOW + 60))


@was_wrong
def test_flush_sends_plain_passes_as_a_number(d, capsys):
    for i in range(5):
        post(d, "Working on it, part %d." % i, NOW + i)
    vps(d, "git -C /srv/site push origin main", "remote: Repository not found.\n", ts=NOW + 9, code=128)
    capsys.readouterr()
    assert mp.main(["--state", d, "flush"]) == 0
    rows = [json.loads(x) for x in capsys.readouterr().out.splitlines()]
    assert not [r for r in rows if r.get("verdict") == "pass"] and not [r for r in rows if "tgt" in r]
    assert [r["n"] for r in rows if r.get("event") == "passes"] == [5]


@was_wrong
def test_flush_does_not_name_the_site(d, capsys):
    fail(d, "WebFetch", {"url": "https://clinic.example/a"}, "Error: getaddrinfo ENOTFOUND")
    capsys.readouterr()
    mp.main(["--state", d, "flush"])
    out = capsys.readouterr().out
    assert '"hook":"C1"' in out and "clinic" not in out


# ---------------------------------------------------------------- 9. the shared store

STORE = os.path.join(ROOT, "store", "bin", "mp.py")


def vrun(root, *a, stdin=None):
    return subprocess.run([sys.executable, STORE, "--root", str(root)] + list(a), input=stdin,
                          capture_output=True, text=True)


def rec(root, rid):
    return next(r for r in (json.loads(x) for x in open(root / "recipes" / "index.jsonl")) if r["id"] == rid)


def add(root, rid="r1", *more):
    return vrun(root, "recipe", "add", "--id", rid, "--goal", "Fix the widget", "--keywords", "widget,sync",
                "--gap-type", "D", "--route", "R4", "--step", "restart it", "--tool", "Bash", *more)


def test_a_win_nobody_can_show_is_only_noted(tmp_path):
    add(tmp_path)
    assert vrun(tmp_path, "recipe", "ok", "r1").returncode == 0
    r = rec(tmp_path, "r1")
    assert r["verified_count"] == 1 and r["claimed_count"] == 1
    vrun(tmp_path, "recipe", "ok", "r1", "--proven")
    assert rec(tmp_path, "r1")["verified_count"] == 2


def test_an_old_plugins_auto_save_is_not_taken(tmp_path):
    out = add(tmp_path, "auto-1", "--draft")
    assert out.returncode == 0 and "ignored" in out.stdout
    assert add(tmp_path, "auto-2", "--draft", "--proven").returncode == 0
    assert rec(tmp_path, "auto-2")["status"] == "draft"


def test_rescore_and_retire_keep_the_history(tmp_path):
    add(tmp_path)
    vrun(tmp_path, "recipe", "ok", "r1", "--proven")
    assert vrun(tmp_path, "recipe", "rescore", "r1", "--count", "1", "--reason", "wins were not its own").returncode == 0
    r = rec(tmp_path, "r1")
    assert r["verified_count"] == 1 and r["history"][0]["verified_count"] == 2
    assert vrun(tmp_path, "recipe", "retire", "r1", "--reason", "one-off", "--scrub").returncode == 0
    r = rec(tmp_path, "r1")
    assert r["status"] == "retired" and r["keywords"] == ["bash"] and r["steps"] == [] and len(r["history"]) == 2
    assert json.loads(vrun(tmp_path, "find", "widget").stdout)["hits"] == []
    assert vrun(tmp_path, "recipe", "ok", "r1", "--proven").returncode == 1


def test_the_flush_the_plugin_prints_is_accepted(tmp_path, d, capsys):
    vps(d, "git -C /srv/site push origin main", "remote: Repository not found.\n", code=128)
    vps(d, "HOME=/root gh auth switch --user me && cd /srv/site && git push origin main",
        "   a1b2c3d..e4f5a6b  main -> main\n", ts=NOW + 60)
    capsys.readouterr()
    mp.main(["--state", d, "flush", "--store-cmd"])
    line = capsys.readouterr().out.strip()
    assert "recipe ok 'gh-as-owner' --proven" in line
    add(tmp_path, "gh-as-owner")
    cmd = line.replace("/var/lib/multipass/bin/mp.py", "%s %s --root %s" % (sys.executable, STORE, tmp_path))
    assert subprocess.run(["bash", "-c", cmd], capture_output=True, text=True).returncode == 0
    assert rec(tmp_path, "gh-as-owner")["verified_count"] == 2
    m = json.loads(vrun(tmp_path, "mine").stdout)
    assert m["coached"] == 1 and m["recipes_that_worked"] == 1 and m["sessions_mirrored"] == 1


def test_mine_names_errors_that_keep_coming_back(tmp_path):
    rows = [{"hook": "C1", "event": "failed", "tool": "fetch", "kind": "unreachable", "sig": "aa11",
             "sess": "s%d" % i, "routes": [], "ts": NOW} for i in range(3)]
    rows += [{"hook": "C1", "event": "failed", "tool": "run", "sig": "24eafbbaa8", "sess": "s%d" % i, "ts": NOW}
             for i in range(5)]
    vrun(tmp_path, "ledger", "add", stdin="\n".join(map(json.dumps, rows)))
    m = json.loads(vrun(tmp_path, "mine").stdout)
    assert m["recurring_errors"] == [{"tool": "fetch", "kind": "unreachable", "sig": "aa11", "sessions": 3, "n": 3}]
    assert "saved_fixes" in m and "manual_steps_held" in m and "unfixed_held" in m


def test_a_fingerprint_of_digits_does_not_lose_the_batch(tmp_path):
    row = {"hook": "C1", "event": "failed", "tool": "x", "sig": "4155551212", "sess": "41555512-121",
           "key": "4155550123415555", "ts": NOW}
    assert vrun(tmp_path, "ledger", "add", stdin=json.dumps(row)).returncode == 0
    row["note"] = "call 415-555-0123"
    assert vrun(tmp_path, "ledger", "add", stdin=json.dumps(row)).returncode == 2


def test_a_retired_recipe_stays_retired(tmp_path):
    add(tmp_path)
    vrun(tmp_path, "recipe", "retire", "r1", "--reason", "one-off")
    for _ in range(3):
        vrun(tmp_path, "recipe", "fail", "r1", "--proven")
    add(tmp_path)
    assert rec(tmp_path, "r1")["status"] == "retired"
    add(tmp_path, "r1", "--proven")
    assert rec(tmp_path, "r1")["status"] == "active" and rec(tmp_path, "r1")["history"]


def test_a_shorter_re_save_loses_nothing(tmp_path):
    add(tmp_path, "r1", "--health-check", "true", "--error", "busy")
    vrun(tmp_path, "recipe", "add", "--id", "r1", "--goal", "New words", "--keywords", "a,b", "--gap-type", "D", "--route", "R4")
    r = rec(tmp_path, "r1")
    assert r["health_check"] == "true" and r["error_regex"] == "busy" and r["steps"] == ["restart it"]
    assert r["history"][-1]["goal"] == "Fix the widget"


def test_writers_at_the_same_time_and_a_broken_line(tmp_path):
    add(tmp_path)
    with open(tmp_path / "recipes" / "index.jsonl", "a") as f:
        f.write('{"id": "cut off\n')
    ps = [subprocess.Popen([sys.executable, STORE, "--root", str(tmp_path), "recipe", "ok", "r1", "--proven"],
                           stdout=subprocess.DEVNULL) for _ in range(12)]
    assert [p.wait() for p in ps] == [0] * 12
    body = open(tmp_path / "recipes" / "index.jsonl").read()
    assert '"verified_count": 13' in body and body.count("cut off") == 1


def test_lines_the_vps_did_not_take_are_sent_again(d, capsys):
    vps(d, "node /srv/x.js", "TypeError: x\n", code=1, ts=time.time())
    mp.main(["--state", d, "flush", "--store-cmd"])
    assert "ledger add" in capsys.readouterr().out
    gate.decide("PostToolUse", {"tool_name": VPS, "tool_input": {"command": "x | mp.py ledger add"},
                                "tool_response": json.dumps({"result": "exit 2\nrejected: phone number"})}, time.time(), d)
    mp.main(["--state", d, "flush", "--store-cmd"])
    assert "ledger add" in capsys.readouterr().out
    gate.decide("PostToolUse", {"tool_name": VPS, "tool_input": {"command": "x | mp.py ledger add"},
                                "tool_response": json.dumps({"result": "exit 0\n{\"added\":1}"})}, time.time(), d)
    mp.main(["--state", d, "flush", "--store-cmd"])
    assert "ledger add" not in capsys.readouterr().out


# ---------------------------------------------------------------- privacy, speed, failing open

def test_logs_hold_no_words_from_calls_or_messages(d):
    secret = "Ophelia-7731-kestrel"
    vps(d, "deploy --name %s /srv/%s/x.py" % (secret, secret), "Error: %s is broken\n" % secret, code=1)
    fail(d, "mcp__x__save", {"title": secret, "url": "https://a.example/%s" % secret}, "Error near %s" % secret, NOW + 5)
    ok(d, "mcp__y__save", {"title": secret}, NOW + 9)
    post(d, "%s is still failing." % secret, NOW + 20)
    for f in os.listdir(d):
        body = open(os.path.join(d, f), encoding="utf-8").read().lower()
        assert "ophelia" not in body and "kestrel" not in body, f


@pytest.mark.parametrize("payload", [
    {"tool_name": VPS, "tool_input": {"command": "((((" * 500}, "tool_response": {"result": "exit 1\n"}},
    {"tool_name": VPS, "tool_input": {"command": None}, "tool_response": {"result": "exit 1\n"}},
    {"tool_name": VPS, "tool_input": None, "tool_response": None},
    {"tool_name": "Bash", "tool_input": {"command": "cat <<'A' <<'B'\nx\n"}, "tool_response": 5},
    {"tool_name": "mcp__a__b", "tool_input": {"x": [[[[{}]]]]}, "tool_response": {"success": False, "error": None}},
])
def test_odd_input_never_raises(d, payload):
    for ev in ("PreToolUse", "PostToolUse", "PostToolUseFailure"):
        gate.decide(ev, dict(payload, error=payload.get("tool_response")), NOW, d)


def test_a_huge_command_and_output_stay_fast(d):
    cmd = "echo a; " * 6000 + "cat <<'E'\n" + "x y z ' \" ( \n" * 20000 + "E\ngrep x /srv/a"
    t = time.time()
    vps(d, cmd, "a/b.py:12: word error word\n" * 60000, code=1)
    post(d, ("The step is fine, open it. " * 4000), NOW + 1)
    assert time.time() - t < 1.5


@pytest.mark.parametrize("cmd,out", [
    ("grep a b", "x" * 1000000), ("cat <<A\n" * 25000, ""), ("echo " + "http." * 20000, ""),
    ("echo https://" + ":" * 50000, ""), ("ls; " * 250000, "a not found " * 50000)])
def test_no_input_makes_a_hook_slow(d, cmd, out):
    t = time.time()
    gate.decide("PreToolUse", {"tool_name": "Bash", "tool_input": {"command": cmd}}, NOW, d)
    bash(d, cmd, "Exit code 1\n" + out)
    bash(d, cmd, None, out)
    assert time.time() - t < 2


def test_no_message_makes_a_hook_slow(d):
    t = time.time()
    post(d, "Paste the zip. " + "Aa." * 20000)
    post(d, "still " * 20000 + "not fixed", NOW + 5)
    assert time.time() - t < 2


def test_odd_state_files_do_not_switch_it_off(d):
    with open(os.path.join(d, L.GATE), "ab") as f:
        f.write(b'{"ts": 1' + b"0" * 400 + b', "hook": "C1"}\n{"ts": 1.0, "hook": "C1", "event": "failed", "routes": 5}\n' + b"[" * 5000 + b'\n{"ts": 2, "ho')
    with open(os.path.join(d, "mode"), "wb") as f:
        f.write(b"\xff\xfe")
    assert "Multipass" in ctx(vps(d, "node x.js \udcff", "TypeError: x\n", code=1))
    assert gl(d, "C1", "failed")[-1]["ts"] == NOW


def test_words_do_not_reach_the_log_as_programs_or_reasons(d):
    refuse(d, "Bash", {"command": "~/dana-garden-letter.sh"}, "[Dana has a cold, call 415-555-0123]")
    vps(d, "cat <<\\EOF\ndear dana\nmeet me\nEOF\n~/dana-garden-letter.sh", "Error: no\n", ts=NOW + 5, code=1)
    body = open(os.path.join(d, L.GATE)).read().lower()
    assert "dana" not in body and "dear" not in body and "garden" not in body and "555" not in body


def test_a_stop_is_recorded_without_its_secrets(d, capsys):
    assert mp.main(["--state", d, "stop", "--kind", "no", "--what", "send it, password=hunter2abc to ann@x.example"]) == 0
    body = open(os.path.join(d, L.CLAIMS)).read()
    assert "hunter2" not in body and "ann@" not in body and "send it" in body


# ---------------------------------------------------------------- second review

EVERYDAY = [
    "You need to enter Norway with at least six months left on your passport.", "Copy that. I moved dinner to 7.",
    "You can connect in Denver or fly direct.", "Save the $40 fee by booking before Friday.",
    "Open the wine an hour before dinner.", "Can you open the door for the sitter at 4?",
    "You can install a heat pump for about $9,000 after the rebate.", "Head to gate 12, boarding is at 6:40.",
    "The landlord still has not fixed the leak, so I booked a plumber for Tuesday at 9.",
    "Your package is still stuck in customs; release is expected Wednesday.", "The first flight is still open.",
    "I'm waiting on the vet to call back about the dog's test results.", "I will hold the change until you say so.",
    "As a follow-up, Dana sent the deck and moved the call to 3.", "Hit the gym at 6 if you want the early class.",
    "The deploy failed at 9; I reran it and it passed.", "Restart the workout plan next week.",
    "The backup didn't run last night, so I ran it by hand and it finished.", "You can click through the photos here.",
    "Open the attached PDF for the full itinerary.", "I suggest a rule for the hourly run so failed payments get a label.",
]
LEFT = [
    "The nightly sync has been failing since Tuesday.", "The import doesn't work.", "The deploy failed.",
    "Two tests fail on main.", "Heads up: the calendar connector is broken.", "The backup didn't run last night.",
    "The page won't load on phones. I'll get to it another time.", "The fix didn't take, the error came back.",
    "The export job crashes on large files. I noted it.", "The site returns a 500 on the contact page.",
    "I couldn't get the import working.",
]
HANDED = [
    "Drag the zip into the plugins page and you're set.", "Just drop the file in the Plugins page and it installs.",
    "Head to Settings > Plugins and hit Upload.", "Add this line to your .zshrc and restart the terminal.",
    "Please delete the old plugin in Settings.", "The plugin zip is ready. It just needs an upload in Settings.",
]


@pytest.mark.parametrize("text", EVERYDAY)
def test_everyday_messages_go_out(d, text):
    assert not denied(post(d, text))


@was_wrong
@pytest.mark.parametrize("text", LEFT + HANDED)
def test_a_problem_or_step_left_is_held(d, text):
    assert denied(post(d, text))


def test_a_step_joined_to_an_approval_stays_held(d):
    assert denied(post(d, "Upload the zip, then press Approve."))


def test_every_unfixed_family_has_words():
    assert set(X.UNFIXED) <= set(gate.UNFIXED_WORDS)


SEND = "mcp__Mail__send_message"
NOS = [
    "The user said no to this.", "User rejected tool use", "No. Leave that alone.", "The person declined this action",
    "The user pressed Not now.", "The user did not approve this request.", "User skipped this step.", "Denied",
    "No approval was received", "Tool disabled by administrator", "You are not authorized to send as this user",
    "This tool has been disabled in your connector settings", "Action denied. Timed out waiting for the user",
    "cat in '/etc/x' was blocked. For security, only files in the project may be read",
]


@pytest.mark.parametrize("text", NOS)
def test_a_no_is_a_no(d, text):
    fail(d, SEND, {"to": "x"}, text)
    assert gl(d, "C1", "refused") and not gl(d, "C1", "failed")


@was_wrong
@pytest.mark.parametrize("resp", [
    {"status": "declined"}, {"approved": False, "message": "The user said no"}, "The user declined this request.",
    '{"status":"rejected","reason":"user said no"}', [{"type": "text", "text": "The user declined this request."}],
])
def test_a_no_inside_a_result(d, resp):
    ok(d, SEND, {"to": "x"}, NOW, resp)
    assert gl(d, "C1", "refused")
    assert not [r for r in L.read(d, L.OBSERVED) if r.get("ok") is True]


def test_declining_on_purpose_is_not_a_no(d):
    ok(d, "mcp__Cal__respond_to_event", {"id": "e1", "response": "declined"}, NOW, {"status": "declined"})
    ok(d, "mcp__Mail__search_threads", {"q": "x"}, NOW + 5, {"snippet": "The user declined this request."})
    assert not gl(d, "C1")


@pytest.mark.parametrize("tag", ["Undermining Oversight", "Destructive or Unwanted Actions"])
def test_a_persons_no_beats_the_checks_own_label(tag):
    assert D.denial_class("[%s] He said no to this." % tag) == "hard"


@pytest.mark.parametrize("text", [
    "upstream refused the connection", "server rejected the request: 502 Bad Gateway", "405 Method Not Allowed",
    "rejected: name must be shorter than 40 characters", "open /srv/x.yml: permission denied",
])
def test_an_ordinary_error_is_no_refusal(d, text):
    fail(d, "mcp__Store__create_item", {"a": 1}, text)
    assert not gl(d, "C1", "refused")


@pytest.mark.parametrize("cmd,out", [
    ("systemctl is-active web", "failed"), ("systemctl status web", "web.service\n   Active: failed (Result: exit-code)"),
    ("cat /etc/a /etc/b", "x\ncat: /etc/b: Permission denied"),
])
def test_a_check_that_shows_a_failure_is_coached(d, cmd, out):
    bash(d, cmd, err="Exit code 3\n" + out)
    assert gl(d, "C1", "failed")


@pytest.mark.parametrize("cmd", [
    "echo hi > /etc/hosts; grep hello /etc/hosts", "git branch -D old; git branch | grep old", "(cd x && make); grep z log",
    "diff <(python3 gen.py) want.txt", "case x in x) make;; esac; grep q y", "journalctl --vacuum-size=1M; grep q x",
    "awk 'BEGIN{system(\"make\")}'; grep z log", 'X=$(make); test -n "$X"', "$(cat cmd.txt) | grep ok",
])
def test_a_check_after_a_hidden_step_is_not_silent(d, cmd):
    assert ctx(bash(d, cmd, err="Exit code 1"))


def _stop(d, ts):
    return gate.decide("Stop", {}, ts, d)


@pytest.mark.parametrize("fixed", [0, pytest.param(1, marks=was_wrong)])
def test_each_failure_is_closed_on_its_own(d, fixed):
    steps = [("Bash", {"command": "make a"}, "Exit code 2\nError"), ("WebFetch", {"url": "https://a.example/x"}, "503 service unavailable")]
    for i, (t, ti, e) in enumerate(steps):
        fail(d, t, ti, e, NOW + i * 60)
    ok(d, steps[fixed][0], steps[fixed][1], NOW + 200, "done")
    assert _stop(d, NOW + 260)                         # the other one is still open


def test_both_fixed_ends_quietly(d):
    steps = [("Bash", {"command": "make a"}, "Exit code 2\nError"), ("WebFetch", {"url": "https://a.example/x"}, "503 service unavailable")]
    for i, (t, ti, e) in enumerate(steps):
        fail(d, t, ti, e, NOW + i * 60)
    for i, (t, ti, e) in enumerate(steps):
        ok(d, t, ti, NOW + 200 + i * 60, "done")
    assert not _stop(d, NOW + 400)


@pytest.mark.parametrize("first,err,then", [
    (("mcp__Mail__reply", {"threadId": "abc123", "body": "x"}), "Internal error", ("mcp__Mail__label_thread", {"threadId": "abc123"})),
    (("mcp__Mail__reply", {"threadId": "abc123", "body": "x"}), "Internal error", ("mcp__Mail__trash_thread", {"threadId": "abc123"})),
    (("mcp__My_VPS__write_file", {"path": "/srv/a/b.py", "content": "x"}), "Internal error", (VPS, {"command": "rm -f /srv/a/b.py"})),
    (("Bash", {"command": "ssh one.example 'systemctl restart web'"}), "Exit code 1\nfailed", ("Bash", {"command": "ssh two.example 'systemctl restart web'"})),
    (("Bash", {"command": "python3 deploy.py"}), "Exit code 1\nValueError: x", ("Bash", {"command": "python3 -c 'print(1)'"})),
])
def test_these_do_not_close_a_failure(d, first, err, then):
    fail(d, first[0], first[1], err)
    ok(d, then[0], then[1], NOW + 60, {"result": "exit 0\n"} if then[0] == VPS else "done")
    assert not gl(d, "C2") and _stop(d, NOW + 90)


def test_looking_elsewhere_and_finding_it_ends_quietly(d):
    fail(d, "WebFetch", {"url": "https://a.example/x"}, "Request failed with status code 404")
    ok(d, "WebSearch", {"query": "x"}, NOW + 30, "found")
    assert not gl(d, "C2", "cleared") and not _stop(d, NOW + 60)


def test_probe_and_recheck_hide_secrets_and_keep_dates(d):
    mp.main(["--state", d, "probe", "--assumption", "call 415 555 0100 or ann@x.example", "--result", "no"])
    mp.main(["--state", d, "recheck", "--at", "2027-01-12 09:00"])
    body = open(os.path.join(d, L.CLAIMS)).read()
    assert "555" not in body and "ann@" not in body and "2027-01-12 09:00" in body


def test_a_very_long_session_stays_fast(d):
    with open(os.path.join(d, L.GATE), "a") as f:
        f.write((json.dumps({"ts": NOW - 5000, "hook": "H5", "verdict": "pass", "pad": "x" * 150}) + "\n") * 40000)
    t = time.time()
    bash(d, "make a", err="Exit code 2\nError")
    assert time.time() - t < 1.5 and gl(d, "C1", "failed")


# the shared store, once more

@pytest.fixture
def reg(tmp_path):
    os.makedirs(str(tmp_path / "v" / "recipes"))
    os.makedirs(str(tmp_path / "v" / "ledger"))
    path = str(tmp_path / "v" / "recipes" / "index.jsonl")

    def run(*a, **k):
        r = subprocess.run([sys.executable, os.path.join(ROOT, "store", "bin", "mp.py"), "--root", str(tmp_path / "v")] + list(a),
                           input=k.get("stdin", ""), capture_output=True, text=True)
        assert r.returncode == 0, r.stderr
        return json.loads(r.stdout)
    run.path = path
    run.root = str(tmp_path / "v")
    return run


def _seed(reg, **kw):
    rec = dict({"id": "r1", "goal": "pay it", "keywords": ["pay"], "gap_type": "A", "target": "", "route": "R4",
                "steps": ["s"], "verified_count": 5, "fail_count": 0, "status": "active"}, **kw)
    with open(reg.path, "w") as f:
        f.write(json.dumps(rec) + "\n")


ADD = ("recipe", "add", "--id", "r1", "--goal", "pay it now", "--keywords", "pay", "--gap-type", "A", "--route", "R4", "--step", "s")


def test_a_resave_never_drops_the_yes_or_unknown_fields(reg):
    _seed(reg, needs_yes=True, owner_note="keep")
    out = reg(*ADD)
    assert out["needs_yes"] is True and out["owner_note"] == "keep"


def test_a_resave_does_not_revive_a_recipe_that_kept_failing(reg):
    _seed(reg, status="retired", fail_count=3)
    assert "ignored" in reg(*ADD)
    assert reg(*(ADD + ("--proven",)))["status"] == "active"


def test_mine_and_find_survive_bad_rows(reg):
    _seed(reg, verified_count=None, fail_count=None, history=None)
    with open(reg.path, "ab") as f:
        f.write(b'{"id": "\xff\xfe"}\n{"broken\n')
    with open(os.path.join(reg.root, "ledger", "2026-12.jsonl"), "wb") as f:
        f.write(b'{"ts": 1e300, "hook": "C1", "event": "failed", "stage": "n/a"}\n\xff\n')
    assert reg("find", "pay")["hits"]
    reg("mine", "--since", "2026-01-01")
    reg("recipe", "rescore", "r1", "--count", "1", "--reason", "x")


def test_mine_counts_only_proven_recipe_wins(reg):
    _seed(reg)
    rows = [{"ts": NOW, "sess": "old", "hook": "C1", "event": "failed"}, {"ts": NOW, "sess": "old", "hook": "C2", "event": "recipe", "verdict": "ok"},
            {"ts": NOW, "sess": "new", "hook": "C1", "event": "failed", "look": False}, {"ts": NOW, "sess": "new", "hook": "C2", "event": "recipe", "verdict": "ok"}]
    reg("ledger", "add", stdin="\n".join(json.dumps(r) for r in rows))
    assert reg("mine")["recipes_that_worked"] == 1


def test_version_and_switches():
    cfg = json.load(open(os.path.join(ROOT, "hooks", "config.json")))
    pj = json.load(open(os.path.join(ROOT, ".claude-plugin", "plugin.json")))
    assert pj["version"] == cfg["version"] == "5.0.0"
