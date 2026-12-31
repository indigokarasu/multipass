import datetime
import importlib.util
import json
import os
import subprocess
import sys

import pytest

ROOT_REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MP = os.path.join(ROOT_REPO, "store", "bin", "mp.py")

spec = importlib.util.spec_from_file_location("vps_mp", MP)
vmp = importlib.util.module_from_spec(spec)
spec.loader.exec_module(vmp)


def run(root, *args, today=None):
    cmd = [sys.executable, MP, "--root", str(root)]
    if today:
        cmd += ["--today", today]
    r = subprocess.run(cmd + list(args), capture_output=True, text=True)
    return r


def jl(path):
    return [json.loads(x) for x in open(path).read().splitlines() if x.strip()]


GOOD_SRC = "denial:sess-1:2026-11-15T10:00:00Z"
WORDS_SRC = "words:2026-12-01:chat:leave the lamp alone"


def seeded(tmp_path):
    """A store with one of everything, invented."""
    root = tmp_path / "mp"
    (root / "recipes").mkdir(parents=True)
    base = {"keywords": ["x"], "gap_type": "A", "preconditions": [], "steps": ["do <it>"], "needs_yes": False, "health_check": "true",
            "verified_at": "2026-12-01", "verified_count": 1, "fail_count": 0, "status": "active"}
    rows = [dict(base, id="gh-on-server", goal="Run gh push on the server", target="server", route="R4"),
            dict(base, id="print-queue", goal="Queue a print job", target="printer", route="R1"),
            dict(base, id="merged-check", goal="Fold checks into one routine run", target="routines", route="R11")]
    (root / "recipes" / "index.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    (root / "stops.jsonl").write_text(json.dumps({"target": "server", "effect": "read a GitHub credential file", "signal": "classifier",
                                                  "date": "2026-12-01", "source": WORDS_SRC, "alternative": "run gh itself"}) + "\n")
    (root / "asks.jsonl").write_text(json.dumps({"id": "a001", "text": "sign in to the printer connector", "subject": "printer", "channel": "home",
                                                 "asked": "2026-12-01", "re_asked": 0, "state": "open", "answer": None, "acted": None}) + "\n")
    return root


def test_find_empty_root(tmp_path):
    r = run(tmp_path, "find", "anything")
    assert r.returncode == 0
    assert json.loads(r.stdout) == {"hits": []}


def test_find_seeds(tmp_path):
    root = seeded(tmp_path)
    h = json.loads(run(root, "find", "gh push github", today="2026-12-02").stdout)["hits"]
    assert any(x["src"] == "recipe" and x["id"] == "gh-on-server" for x in h)
    assert any(x["src"] == "stop" and "credential" in x["effect"] for x in h)
    h = json.loads(run(root, "find", "print queue", today="2026-12-02").stdout)["hits"]
    assert h[0]["id"] == "print-queue"
    h = json.loads(run(root, "find", "printer connector sign in").stdout)["hits"]
    assert any(x["src"] == "ask" and x["state"] == "open" for x in h)


def test_find_target_filter(tmp_path):
    root = seeded(tmp_path)
    h = json.loads(run(root, "find", "routine", "--target", "printer").stdout)["hits"]
    assert all(x.get("target") in (None, "printer") for x in h)
    assert not any(x.get("id") == "merged-check" for x in h)


def test_find_ledger(tmp_path):
    (tmp_path / "ledger").mkdir()
    (tmp_path / "ledger" / "2026-12.jsonl").write_text(json.dumps({"ts": 1, "kind": "no", "what": "cancelled monday calls"}) + "\n")
    h = json.loads(run(tmp_path, "find", "monday calls").stdout)["hits"]
    assert h and h[0]["src"] == "ledger"


def test_stop_requires_valid_source(tmp_path):
    base = ["stop", "add", "--target", "x-site", "--effect", "post", "--signal", "classifier"]
    for bad in ("", "denial:onlyone", "words:2026-12-01:chan", "they said so", "words:12-01:chan:quote"):
        r = run(tmp_path, *base, "--source", bad)
        assert r.returncode == 2, bad
    assert not (tmp_path / "stops.jsonl").exists()
    for i, good in enumerate((GOOD_SRC, "words:2026-11-30:chat:don't touch the lamp")):
        r = run(tmp_path, "stop", "add", "--target", "t%d" % i, "--effect", "e", "--signal", "classifier", "--source", good)
        assert r.returncode == 0, r.stderr
    assert len(jl(tmp_path / "stops.jsonl")) == 2


def test_stop_add_and_dedupe(tmp_path):
    a = ["stop", "add", "--target", "t1", "--effect", "e1", "--signal", "permission", "--source", GOOD_SRC]
    assert run(tmp_path, *a).returncode == 0
    assert run(tmp_path, *a).returncode == 0
    assert len(jl(tmp_path / "stops.jsonl")) == 1


def test_find_ignores_stop_without_valid_source(tmp_path):
    (tmp_path / "stops.jsonl").write_text(
        json.dumps({"target": "lamp", "effect": "switch lamp", "signal": "x", "date": "d", "source": ""}) + "\n"
        + json.dumps({"target": "lamp", "effect": "switch lamp", "signal": "x", "date": "d", "source": "free text"}) + "\n"
        + json.dumps({"target": "oven", "effect": "switch oven", "signal": "x", "date": "d", "source": GOOD_SRC}) + "\n")
    assert json.loads(run(tmp_path, "find", "lamp").stdout)["hits"] == []
    assert len(json.loads(run(tmp_path, "find", "oven").stdout)["hits"]) == 1


def test_ask_lifecycle(tmp_path):
    r = run(tmp_path, "ask", "add", "--text", "cancel Otto's Monday calls?", "--subject", "otto-monday", "--channel", "errands", today="2026-11-26")
    a = json.loads(r.stdout)
    assert a["state"] == "open" and a["id"] == "a001"
    # re-ask of an open ask bumps re_asked, no duplicate
    b = json.loads(run(tmp_path, "ask", "add", "--text", "again", "--subject", "otto-monday", "--channel", "errands").stdout)
    assert b["re_asked"] == 1 and len(jl(tmp_path / "asks.jsonl")) == 1
    r = run(tmp_path, "ask", "answer", "a001", "--answer", "yes 11-26", "--acted", "cancelled by Otto")
    assert r.returncode == 0
    h = json.loads(run(tmp_path, "find", "monday calls cancel").stdout)["hits"]
    assert h[0]["state"] == "answered" and h[0]["acted"] == "cancelled by Otto"
    run(tmp_path, "ask", "drop", "a001")
    assert jl(tmp_path / "asks.jsonl")[0]["state"] == "dropped"
    assert run(tmp_path, "ask", "drop", "zzz").returncode == 1


def add_recipe(root, rid="r1", today="2026-12-01"):
    return run(root, "recipe", "add", "--id", rid, "--goal", "do the thing", "--keywords", "thing,widget",
               "--gap-type", "T", "--route", "R4", "--step", "run <tool> on <host>", today=today)


def test_recipe_fail_progression(tmp_path):
    assert add_recipe(tmp_path).returncode == 0
    st = []
    for _ in range(3):
        st.append(json.loads(run(tmp_path, "recipe", "fail", "r1", "--proven").stdout)["status"])
    assert st == ["active", "suspect", "retired"]
    r = jl(tmp_path / "recipes" / "index.jsonl")[0]
    assert r["fail_count"] == 3
    run(tmp_path, "recipe", "ok", "r1", "--proven")
    r = jl(tmp_path / "recipes" / "index.jsonl")[0]
    assert r["status"] == "active" and r["fail_count"] == 0 and r["verified_count"] == 2
    assert run(tmp_path, "recipe", "fail", "nope").returncode == 1


def test_recipe_health_reminder(tmp_path):
    add_recipe(tmp_path, today="2026-10-01")
    old = json.loads(run(tmp_path, "find", "widget", today="2026-12-01").stdout)["hits"][0]
    assert old["health_check_due"] is True
    fresh = json.loads(run(tmp_path, "find", "widget", today="2026-10-20").stdout)["hits"][0]
    assert "health_check_due" not in fresh


@pytest.mark.parametrize("bad", [
    "sk-abcdefghijklmnop1234", "ghp_abcdefghijklmnopqrstuvwx", "xoxb-1234-abcd-efgh", "AKIAIOSFODNN7EXAMPLE",
    "a" * 32 + "0", "0123456789abcdef0123456789abcdef", "aB3" * 12,
    "https://example.com/x?token=abc", "call +1 415 555 0134 now", "(415) 555-0134", "me@example.com",
])
def test_writer_rejects(tmp_path, bad):
    r = run(tmp_path, "recipe", "add", "--id", "bad", "--goal", "g " + bad, "--keywords", "k",
            "--gap-type", "T", "--route", "R4")
    assert r.returncode == 2 and "rejected" in r.stderr
    assert not (tmp_path / "recipes" / "index.jsonl").exists()
    r = run(tmp_path, "ask", "add", "--text", bad, "--subject", "s", "--channel", "c")
    assert r.returncode == 2
    r = run(tmp_path, "stop", "add", "--target", "t", "--effect", bad, "--signal", "s", "--source", GOOD_SRC)
    assert r.returncode == 2


@pytest.mark.parametrize("ok", [
    "run <tool> on <host>", "https://api.github.com/repos/<owner>/<repo>", "/var/lib/multipass/recipes/index.jsonl",
    "rendered-view-before-reporting-page-content", "task-queue ask-first", "2026-11-15T10:00:00Z",
])
def test_writer_allows_normal_text(ok):
    assert vmp.reject_reason({"x": ok}) is None


def test_shipped_recipes_are_valid_and_generic():
    rows = jl(os.path.join(ROOT_REPO, "recipes", "index.jsonl"))
    assert len({r["id"] for r in rows}) == len(rows) >= 4
    for r in rows:
        assert r["goal"] and r["steps"] and r["keywords"] and r["status"] == "active" and r["fail_count"] == 0
        assert vmp.reject_reason(r) is None, r


def test_find_gives_a_session_what_it_needs_to_keep_a_recipe(tmp_path):
    h = json.loads(run(seeded(tmp_path), "find", "gh push", today="2026-12-02").stdout)["hits"]
    r = next(x for x in h if x["id"] == "gh-on-server")
    assert r["keywords"] and r["gap_type"] == "A" and r["verified_count"] == 1


def test_denial_source_is_guarded(tmp_path):
    for src in ("denial:x:ghp_abcdefghijklmnopqrstuvwxyz123456", "denial:x:https://h/x?token=abc"):
        r = run(tmp_path / "r", "stop", "add", "--target", "t", "--effect", "e", "--signal", "s", "--source", src)
        assert r.returncode != 0
        assert not (tmp_path / "r" / "stops.jsonl").exists() or "ghp_" not in (tmp_path / "r" / "stops.jsonl").read_text()
    r = run(tmp_path / "r", "stop", "add", "--target", "t", "--effect", "e", "--signal", "s", "--source", "denial:sess-1:1764561600")
    assert r.returncode == 0, r.stderr


@pytest.mark.parametrize("txt", ["asked 2026-12-01 04:08 UTC", "window 2026-11-26 2026-12-01", "1764561600",
                                 "yes 2026-11-26 10:30", "mcp__My_VPS__run_command2x"])
def test_ordinary_strings_allowed(txt):
    assert vmp.reject_reason({"a": txt}) is None


def test_phone_still_rejected():
    assert vmp.reject_reason({"a": "call 415-555-0134"}) == "phone number"
    assert vmp.reject_reason({"a": "4155550134"}) == "phone number"


def test_usage_error_exits_1(tmp_path):
    assert run(tmp_path / "r", "bogus").returncode == 1


# ---------------------------------------------------------------- more secret shapes

@pytest.mark.parametrize("bad", [
    "tskey-auth-kAbcd1234EXAMPLE-xyz", "Authorization: Bearer abcdef0123456789.xyz",
    "password=hunter2", "PASSWORD = s3cret", "-----BEGIN OPENSSH PRIVATE KEY-----",
    "-----BEGIN CERTIFICATE-----",
])
def test_writer_rejects_more_secret_shapes(tmp_path, bad):
    assert vmp.reject_reason({"x": bad}) is not None
    r = run(tmp_path, "ask", "add", "--text", bad, "--subject", "s", "--channel", "c")
    assert r.returncode == 2 and "rejected" in r.stderr


@pytest.mark.parametrize("ok", ["the password prompt was declined", "bearer of bad news", "PEM files"])
def test_writer_still_allows_plain_words(ok):
    assert vmp.reject_reason({"x": ok}) is None


def _ledger_add(root, text, today="2026-12-01"):
    return subprocess.run([sys.executable, MP, "--root", str(root), "--today", today, "ledger", "add"],
                          input=text, capture_output=True, text=True)


def test_ledger_add_guarded_append(tmp_path):
    lines = [
        {"src": "claims", "ts": 1796097567.5, "kind": "no", "signal": "permission", "what": "push to main"},
        {"src": "gate", "ts": 1796097568.0, "hook": "H6a", "verdict": "deny",
         "key": "0123456789abcdef0123456789abcdef01234567", "route": "R7"},
        {"src": "gate", "ts": 1796097569.0, "hook": "H5", "verdict": "deny", "key": "q:0123456789abcdef"},
    ]
    r = _ledger_add(tmp_path, "\n".join(json.dumps(x) for x in lines) + "\n")
    assert r.returncode == 0, r.stderr
    got = jl(tmp_path / "ledger" / "2026-12.jsonl")
    assert [g["src"] for g in got] == ["claims", "gate", "gate"]
    assert got[1]["key"] == "0123456789ab" and got[2]["key"] == "q:0123456789ab"
    hits = json.loads(run(tmp_path, "find", "push main").stdout)["hits"]
    assert any(h["src"] == "ledger" for h in hits)


def test_ledger_add_rejects_whole_batch_on_secret(tmp_path):
    good = json.dumps({"src": "claims", "ts": 1.0, "what": "ok"})
    bad = json.dumps({"src": "claims", "ts": 2.0, "what": "token tskey-auth-abcdef123"})
    r = _ledger_add(tmp_path, good + "\n" + bad + "\n")
    assert r.returncode == 2 and "rejected" in r.stderr
    assert not (tmp_path / "ledger").exists()
    r = _ledger_add(tmp_path, "not json\n")
    assert r.returncode == 2


def test_ledger_add_accepts_coach_lines(tmp_path):
    lines = [
        {"src": "gate", "sess": "abc", "ts": 1796400000.25, "hook": "C1", "event": "failed",
         "err": "hard", "tool": "Bash", "route": "R5", "svc": "Bash",
         "key": "0123456789abcdef0123456789abcdef01234567", "n": 1, "routes": ["gh-as-owner"]},
        {"src": "gate", "sess": "abc", "ts": 1796400120.5, "hook": "C2", "event": "cleared",
         "c1_ts": 1796400000.25, "route": "R4", "from_route": "R5", "tool": "run_command",
         "user_between": False, "dt": 120},
        {"src": "gate", "sess": "abc", "ts": 1796400130.0, "hook": "mp", "event": "recipe",
         "route": "R4", "key": "gh-as-owner"},
    ]
    r = _ledger_add(tmp_path, "\n".join(json.dumps(x) for x in lines) + "\n")
    assert r.returncode == 0, r.stderr
    got = jl(tmp_path / "ledger" / "2026-12.jsonl")
    assert [g["hook"] for g in got] == ["C1", "C2", "mp"]
