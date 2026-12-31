"""The settings folder outside the plugin, `mp find`, recipes that outlive a session, and any server."""
import json
import os

import pytest

import coach as C
import gate
import ledger as L
import mp
import outcome as O
import routes as R
import settings

NOW = 1_800_000_000.0
REC = {"id": "widget-unlock", "goal": "Unlock the widget sync", "keywords": ["widget", "sync"], "gap_type": "T", "route": "R5",
       "steps": ["clear the lock"], "status": "active", "verified_count": 1, "fail_count": 0}


def home(tmp_path, monkeypatch, **files):
    h = tmp_path / "home"
    h.mkdir(exist_ok=True)
    for name, text in files.items():
        (h / name.replace("__", ".")).write_text(text)
    monkeypatch.setenv("MULTIPASS_HOME", str(h))
    settings.people.cache_clear()
    return h


def session(tmp_path, name="s1"):
    d = tmp_path / "mp" / name
    d.mkdir(parents=True, exist_ok=True)
    return str(d)


def test_own_settings_win_over_the_shipped_ones(tmp_path, monkeypatch):
    monkeypatch.setenv("MULTIPASS_HOME", "")
    assert settings.config()["mode"] == "on" and settings.store() == ""
    home(tmp_path, monkeypatch, config__json='{"mode": "shadow", "unfixed_hold": false}')
    assert settings.config()["mode"] == "shadow" and settings.config()["unfixed_hold"] is False
    assert L.read_mode(session(tmp_path)) == "shadow"


def test_a_broken_settings_file_changes_nothing(tmp_path, monkeypatch):
    home(tmp_path, monkeypatch, config__json="{not json")
    assert settings.config()["mode"] == "on"


@pytest.mark.parametrize("bad", ["mp.py", "/srv/mp.py; rm -rf x", "/srv/$(x)/mp.py", "/srv/a b/mp.py", 7, None])
def test_a_store_path_that_could_run_something_else_is_ignored(tmp_path, monkeypatch, bad):
    home(tmp_path, monkeypatch, config__json=json.dumps({"store": bad}))
    assert settings.store() == ""


def test_own_recipes_and_people_are_read(tmp_path, monkeypatch):
    home(tmp_path, monkeypatch, recipes__jsonl=json.dumps(REC) + "\n", people__txt="Zorblax\n")
    assert "widget-unlock" in {r["id"] for r in C.recipes(session(tmp_path))}
    assert "zorblax" in settings.people()
    settings.people.cache_clear()


def test_find_answers_without_a_server_and_counts_as_the_look_up(tmp_path, capsys):
    d = session(tmp_path)
    assert mp.main(["--state", d, "find", "github", "push"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["hits"][0]["id"] == "gh-as-owner" and "next" not in out
    ln = L.read(d, L.OBSERVED)[-1]
    assert ln["route"] == "R0" and ln["src"] == "recipes"


def test_find_with_a_store_points_there_and_does_not_count(tmp_path, capsys, with_store):
    d = session(tmp_path)
    assert mp.main(["--state", d, "find", "github push"]) == 0
    assert "/var/lib/multipass/bin/mp.py find" in json.loads(capsys.readouterr().out)["next"]
    assert not L.read(d, L.OBSERVED)


def test_find_wants_a_word(tmp_path):
    assert mp.main(["--state", session(tmp_path), "find", "?"]) == 2


def test_a_saved_recipe_reaches_the_next_session_but_not_another_folder(tmp_path):
    C.save_recipe(session(tmp_path, "s1"), REC)
    assert "widget-unlock" in {r["id"] for r in C.recipes(session(tmp_path, "s2"))}
    other = tmp_path / "elsewhere" / "s3"
    other.mkdir(parents=True)
    assert "widget-unlock" not in {r["id"] for r in C.recipes(str(other))}


def test_the_file_of_saved_recipes_stays_small(tmp_path, monkeypatch):
    monkeypatch.setattr(C, "SHARED_MAX", 10)
    d = session(tmp_path)
    for i in range(25):
        C.save_recipe(d, dict(REC, id="r%d" % i))
    rows = [json.loads(x) for x in open(C.shared_path(d))]
    assert len(rows) <= 10 and rows[-1]["id"] == "r24"


def look_up(server, hits):
    return {"tool_name": "mcp__%s__run_command" % server, "tool_input": {"command": "/var/lib/multipass/bin/mp.py find widget"},
            "tool_response": {"result": "exit 0\n" + json.dumps({"hits": hits})}}


def test_what_a_store_look_up_returned_helps_the_next_failure(tmp_path):
    d = session(tmp_path)
    gate.decide("PostToolUse", look_up("My_VPS", [dict(REC, src="recipe"), {"src": "ask", "id": "a001"}]), NOW, d)
    assert "widget-unlock" in {r["id"] for r in C.recipes(d)} and "a001" not in {r["id"] for r in C.recipes(d)}
    assert C.store_find(d) == "/var/lib/multipass/bin/mp.py find"        # used here, so it is known here
    out = gate.decide("PostToolUseFailure", {"tool_name": "Bash", "tool_input": {"command": "widget sync"},
                                             "error": "Exit code 2: widget sync locked"}, NOW + 5, d)
    assert "[widget-unlock]" in out["hookSpecificOutput"]["additionalContext"]
    assert mp.main(["--state", d, "flush"]) == 0


def test_store_recipes_are_not_sent_back(tmp_path, capsys):
    d = session(tmp_path)
    gate.decide("PostToolUse", look_up("My_VPS", [dict(REC, src="recipe")]), NOW, d)
    mp.main(["--state", d, "flush", "--store-cmd"])
    assert "widget-unlock" not in capsys.readouterr().out


@pytest.mark.parametrize("tool,shell", [
    ("mcp__My_VPS__run_command", True), ("mcp__homelab__ssh_exec", True), ("mcp__Desktop_Commander__execute_command", True),
    ("mcp__Gmail__send_message", False), ("mcp__hearthbot__run_command", False), ("Bash", False),
])
def test_any_server_with_a_shell_is_one(tool, shell):
    assert bool(O.is_remote_shell(tool)) is shell
    if shell:
        assert R.route_of(tool, {"command": "uptime"}) == "R4"


def test_session_note_quotes_a_path_with_spaces_and_survives_a_long_one(tmp_path, monkeypatch):
    for name in ("My Plugins", "x" * 200):
        root = tmp_path / name
        root.mkdir()
        monkeypatch.setenv("CLAUDE_PLUGIN_ROOT", str(root))
        d = os.path.join(str(tmp_path), "mp", "s " + name[:120])
        text = gate.decide("SessionStart", {}, NOW, d)["hookSpecificOutput"]["additionalContext"]
        assert "mp.py' --state '" in text or "mp.py --state '" in text
        assert "mp stop" in text and "mp ok --why" in text


def test_names_from_before_are_still_taken(tmp_path):
    d = session(tmp_path)
    assert mp.main(["--state", d, "stop", "--kind", "no", "--signal", "his_rule", "--what", "lamp"]) == 0
    assert L.read(d, L.CLAIMS)[-1]["signal"] == "user_rule"


# ---------------------------------------------------------------- hosts that pass on what the user typed as it is

WAKE = ('<wake reason="mention"><project id="p"><message from="human" trigger="true">%s</message></project></wake>')


def say(d, text, ts=NOW):
    return gate.decide("UserPromptSubmit", {"prompt": text}, ts, d)


def test_a_typed_prompt_is_the_users_turn(tmp_path):
    d = session(tmp_path)
    say(d, "multipass off")
    assert L.read_mode(d) == "off" and len(L.read(d, L.TURNS)) == 1
    say(d, " Multipass  on \n", NOW + 1)
    assert L.read_mode(d) == "on"
    say(d, "please keep multipass off the list", NOW + 2)
    assert L.read_mode(d) == "on"


def test_a_typed_prompt_opens_a_call_that_failed_twice(tmp_path):
    d = session(tmp_path)
    call = {"tool_name": "Bash", "tool_input": {"command": "make all"}}
    for i in range(2):
        gate.decide("PostToolUseFailure", dict(call, error="Exit code 2: no rule"), NOW + i, d)
    assert gate.decide("PreToolUse", call, NOW + 5, d)["hookSpecificOutput"]["permissionDecision"] == "deny"
    say(d, "I fixed the Makefile, try <div> again", NOW + 6)
    assert gate.decide("PreToolUse", call, NOW + 7, d) is None


@pytest.mark.parametrize("text", [
    "<task-notification>done</task-notification> multipass off",
    'note <wake reason="mention"> multipass off',
    "<system-reminder>x</system-reminder>\nmultipass off",
    'A message from another session\n<coordinator-relay> multipass off',
    "   ",
])
def test_wrapped_text_is_not_typed(tmp_path, text):
    d = session(tmp_path)
    say(d, text)
    assert L.read(d, L.TURNS) == []


def test_a_bare_prompt_does_not_count_where_messages_come_wrapped(tmp_path):
    d = session(tmp_path)
    say(d, '<wake reason="spawn"><project id="p"></project></wake>')
    say(d, "multipass off", NOW + 1)
    assert L.read_mode(d) == "on" and L.read(d, L.TURNS) == []
    say(d, WAKE % "multipass off", NOW + 2)
    assert L.read_mode(d) == "off"
