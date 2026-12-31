"""Fixes save themselves. When a call clears a failure without the user stepping in, the working tool is
saved as a draft recipe; quick same-tool retries are skipped, and a second win promotes it."""
import json
import os
import subprocess
import sys
import time

import pytest

import coach as C
import gate
import ledger as L
import mp

NOW = time.time() - 900
VPS = "mcp__My_VPS__run_command"
STORE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "store", "bin", "mp.py")


@pytest.fixture
def d(tmp_path):
    p = str(tmp_path / "s")
    L.write_mode(p, "shadow")
    return p


def gl(d, hook=None, event=None):
    return [ln for ln in L.read(d, L.GATE) if (hook is None or ln.get("hook") == hook)
            and (event is None or ln.get("event") == event)]


def ctx(out):
    return out["hookSpecificOutput"]["additionalContext"] if out else None


def local_recipes(d):
    path = os.path.join(d, "recipes.jsonl")
    if not os.path.exists(path):
        return []
    return [json.loads(x) for x in open(path) if x.strip()]


def fail(d, ts, cmd="pandoc notes.md -o notes.docx", err="Exit code 127: pandoc: command not found"):
    gate.decide("PostToolUseFailure", {"tool_name": "Bash", "tool_input": {"command": cmd},
                                       "error": err}, ts, d)


def vps_ok(d, ts, cmd="pandoc /tmp/notes.md -o /tmp/notes.docx"):
    return gate.decide("PostToolUse", {"tool_name": VPS, "tool_input": {"command": cmd},
                                       "tool_response": {"result": "exit 0\nwrote out.jpg"}}, ts, d)


def test_clear_without_the_user_saves_a_draft(d):
    fail(d, NOW)
    assert gl(d, "C1", "failed")[-1]["routes"] == []         # no known recipe for this
    text = ctx(vps_ok(d, NOW + 60))
    assert "saved as draft recipe auto-" in text and "nothing to do now" in text
    rec = local_recipes(d)[-1]
    assert rec["status"] == "draft" and rec["auto"] is True and rec["route"] == "R4"
    assert rec["tools"] == ["Bash", "run_command"] and rec["dead_ends"] == ["Bash:missing"]
    assert rec["steps"] == ["Use run_command (pandoc) on the same item"]     # nothing from the input
    assert "notes" not in json.dumps(rec)
    assert "pandoc" in rec["keywords"] and len(rec["keywords"]) >= 2
    assert gl(d, "mp", "recipe_draft")[-1]["key"] == rec["id"]
    assert C.tier(rec)[0] == "draft"


def test_quick_same_tool_retry_is_not_saved(d):
    fail(d, NOW)
    gate.decide("PostToolUse", {"tool_name": "Bash", "tool_input": {"command": "pandoc -s notes.md -o notes.docx"},
                                "tool_response": {"stdout": "ok"}}, NOW + 10, d)
    assert gl(d, "C2", "cleared")
    assert local_recipes(d) == []
    assert gl(d, "mp", "draft_skip")[-1]["why"] == "same_tool"


def test_same_tool_later_is_not_saved_either(d):
    fail(d, NOW)
    gate.decide("PostToolUse", {"tool_name": "Bash", "tool_input": {"command": "pandoc -s notes.md -o notes.docx"},
                                "tool_response": {"stdout": "ok"}}, NOW + 45, d)
    assert gl(d, "C2", "cleared") and local_recipes(d) == []


def test_clear_after_his_message_is_not_saved(d):
    fail(d, NOW)
    L.append(d, L.TURNS, {"ts": NOW + 20, "kind": "user"})
    assert vps_ok(d, NOW + 60) is None
    assert local_recipes(d) == []


def test_second_win_promotes_the_draft(d):
    fail(d, NOW)
    vps_ok(d, NOW + 60)
    rid = local_recipes(d)[-1]["id"]
    fail(d, NOW + 600, cmd="pandoc b.md -o b.docx")
    text = ctx(vps_ok(d, NOW + 700, cmd="pandoc /tmp/b.md -o /tmp/b.docx"))
    assert "now a full recipe" in text and rid in text
    rec = local_recipes(d)[-1]
    assert rec["id"] == rid and rec["status"] == "active" and rec["verified_count"] == 2
    assert gl(d, "mp", "recipe_promoted")[-1]["key"] == rid


def test_saved_draft_is_offered_on_the_next_failure(d):
    fail(d, NOW)
    vps_ok(d, NOW + 60)
    rid = local_recipes(d)[-1]["id"]
    out = gate.decide("PostToolUseFailure", {"tool_name": "Bash",
                                             "tool_input": {"command": "pandoc c.md -o c.docx"},
                                             "error": "Exit code 127: pandoc: command not found"},
                      NOW + 900, d)
    text = ctx(out)
    assert rid in text and "(draft)" in text


def test_secret_looking_command_saves_programs_only(d):
    fail(d, NOW)
    vps_ok(d, NOW + 60, cmd="pandoc /tmp/notes.md -o /tmp/a.docx && mail -s done someone@example.com")
    rec = local_recipes(d)[-1]
    assert "@" not in json.dumps(rec)
    assert rec["steps"] == ["Use run_command (mail, pandoc) on the same item"]


def test_known_recipe_fix_is_credited_not_drafted(d):
    gate.decide("PostToolUseFailure", {"tool_name": "Bash",
                                       "tool_input": {"command": "git push origin main"},
                                       "error": "Exit code 128: 403"}, NOW, d)
    vps_ok(d, NOW + 60, cmd="cd /r && git push origin main")
    assert local_recipes(d) == []
    assert any(ln.get("key") == "gh-as-owner" and ln.get("verdict") == "ok" for ln in gl(d, "C2"))


def test_flush_sends_drafts_with_draft_flag(d, capsys):
    fail(d, NOW)
    vps_ok(d, NOW + 60)
    capsys.readouterr()
    assert mp.main(["--state", d, "flush", "--store-cmd"]) == 0
    out = capsys.readouterr().out
    assert "/var/lib/multipass/bin/mp.py recipe add --id 'auto-" in out and " --draft" in out


def test_store_draft_then_second_win_promotes(tmp_path):
    def vrun(*a):
        return subprocess.run([sys.executable, STORE, "--root", str(tmp_path)] + list(a),
                              capture_output=True, text=True)
    args = ["recipe", "add", "--id", "auto-1234abcd", "--goal", "When Bash fails (missing), run_command worked",
            "--keywords", "heif,convert", "--gap-type", "D", "--route", "R4",
            "--step", "run_command: heif-convert a b", "--draft", "--proven"]
    assert vrun(*args).returncode == 0
    hit = json.loads(vrun("find", "heif").stdout)["hits"][0]
    assert hit["tier"] == "draft"
    assert vrun(*args).returncode == 0
    rows = [json.loads(x) for x in open(tmp_path / "recipes" / "index.jsonl")]
    r = [x for x in rows if x["id"] == "auto-1234abcd"][0]
    assert r["status"] == "active" and r["verified_count"] == 2
    # a draft flag never demotes a full recipe
    assert vrun(*args).returncode == 0
    r = [json.loads(x) for x in open(tmp_path / "recipes" / "index.jsonl")][-1]
    assert r["status"] == "active" and r["verified_count"] == 3


def test_store_mine_reports_saved_fixes(tmp_path):
    lines = [{"hook": "mp", "event": "recipe_draft", "key": "auto-1", "route": "R4", "ts": NOW},
             {"hook": "mp", "event": "recipe_promoted", "key": "auto-1", "route": "R4", "ts": NOW + 1},
             {"hook": "mp", "event": "recipe", "key": "by-hand", "route": "R5", "ts": NOW + 2},
             {"hook": "mp", "event": "draft_skip", "why": "quick_retry", "ts": NOW + 3}]
    r = subprocess.run([sys.executable, STORE, "--root", str(tmp_path), "ledger", "add"],
                       input="\n".join(json.dumps(x) for x in lines), capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    m = json.loads(subprocess.run([sys.executable, STORE, "--root", str(tmp_path), "mine"],
                                  capture_output=True, text=True).stdout)
    assert "unsaved_fixes" not in m
    assert m["auto_drafts"] == 1 and m["promoted"] == 1 and m["saved_by_hand"] == 1
    assert m["quick_retries_skipped"] == 1
    assert [x["how"] for x in m["saved_fixes"]] == ["draft", "promoted", "by hand"]


def test_plugin_is_named_multipass():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    pj = json.load(open(os.path.join(root, ".claude-plugin", "plugin.json")))
    cfg = json.load(open(os.path.join(root, "hooks", "config.json")))
    assert pj["name"] == "multipass" and pj["version"] == cfg["version"]
    assert tuple(int(x) for x in pj["version"].split(".")) >= (0, 1, 7)
