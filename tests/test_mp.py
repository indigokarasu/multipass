import io
import json
import os
import subprocess
import sys

import pytest

import ledger as L
import mp

MP = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts", "mp.py")


def run(d, *args):
    return subprocess.run([sys.executable, MP, "--state", str(d), *args],
                          capture_output=True, text=True)


def test_state_required():
    r = subprocess.run([sys.executable, MP, "mode"], capture_output=True, text=True)
    assert r.returncode == 2 and len(r.stderr.strip().splitlines()) == 1


def test_gap_and_probe(tmp_path):
    r = run(tmp_path, "gap", "cannot reach x", "--type", "D", "--plan", "a;b;c")
    assert r.returncode == 0 and r.stdout.strip() == "g1"
    g = L.read(str(tmp_path), L.CLAIMS)[0]
    assert g["event"] == "gap" and g["type"] == "D" and g["plan"] == ["a", "b", "c"]
    assert L.is_gap(g)
    assert run(tmp_path, "gap", "x", "--type", "Z", "--plan", "a").returncode == 2
    assert run(tmp_path, "gap", "x", "--type", "D").returncode == 2
    assert run(tmp_path, "probe", "assume y", "--result", "works").returncode == 0
    assert L.read(str(tmp_path), L.CLAIMS)[-1]["event"] == "probe"
    assert run(tmp_path, "probe", "assume y").returncode == 2


def test_stop_no(tmp_path):
    assert run(tmp_path, "stop", "--kind", "no").returncode == 2  # needs --what
    r = run(tmp_path, "stop", "--kind", "no", "--signal", "permission", "--what", "light cmd")
    assert r.returncode == 0
    c = L.read(str(tmp_path), L.CLAIMS)[-1]
    assert L.is_claim(c) and c["kind"] == "no" and c["signal"] == "permission"
    assert L.live_claim(str(tmp_path), c["ts"] + 1) is not None


def test_stop_enums_and_lists(tmp_path):
    assert run(tmp_path, "stop", "--kind", "bogus").returncode == 2
    assert run(tmp_path, "stop", "--kind", "no", "--what", "w", "--signal", "zz").returncode == 2
    assert run(tmp_path, "stop", "--kind", "broke", "--tried", "R1:fail").returncode == 2
    assert run(tmp_path, "stop", "--kind", "broke", "--tried", "R99:a:b").returncode == 2
    assert run(tmp_path, "stop", "--kind", "broke", "--skipped", "R5:whatever").returncode == 2
    assert run(tmp_path, "stop", "--kind", "broke", "--skipped", "R0:not_applicable: long enough reason "
               "here for the eight word minimum").returncode == 2
    assert run(tmp_path, "stop", "--kind", "broke", "--skipped",
               "R5:not_applicable: too short").returncode == 2
    run(tmp_path, "gap", "g", "--type", "D", "--plan", "a")
    r = run(tmp_path, "stop", "--kind", "broke", "--tried", "R1:fail:no tool", "--tried",
            "R3:ok:searched", "--skipped", "R5:needs_yes", "--skipped",
            "R9:not_applicable: this machine has no computer use at all here",
            "--unblock", "u", "--ask", "a")
    assert r.returncode == 0, r.stderr
    c = L.read(str(tmp_path), L.CLAIMS)[-1]
    assert c["tried"][0] == {"r": "R1", "out": "fail", "why": "no tool"}
    assert c["skipped"][0] == {"r": "R5", "why": "needs_yes"}
    assert c["type"] == "D" and c["gap"] == "g1"
    assert c["unblock"] == "u" and c["ask"] == "a"


def test_ok_retry_ok(tmp_path):
    assert run(tmp_path, "ok", "--why", "nope").returncode == 2
    assert run(tmp_path, "ok", "--why", "quote").returncode == 0
    d = str(tmp_path)
    w = L.read(d, L.GATE)[-1]
    assert L.is_waiver(w)
    assert L.live_waiver(d, w["ts"] + 1) is not None
    assert run(tmp_path, "retry-ok", "--why", "x").returncode == 2
    assert run(tmp_path, "retry-ok", "--why", "check_unavailable").returncode == 2      # nothing was refused
    import time
    L.append(d, L.GATE, {"ts": time.time(), "hook": "C1", "event": "refused", "dclass": "unavailable"})
    assert run(tmp_path, "retry-ok", "--why", "check_unavailable").returncode == 0
    t = L.read(d, L.GATE)[-1]
    assert t["retry_ok"] is True and L.is_retry_ok(t)
    assert L.retry_ok_live(d, t["ts"] + 1) is not None


def test_recheck_and_mode(tmp_path):
    assert run(tmp_path, "recheck").returncode == 2
    assert run(tmp_path, "recheck", "--at", "+30m").returncode == 0
    assert L.read(str(tmp_path), L.CLAIMS)[-1]["event"] == "recheck"
    assert run(tmp_path, "mode", "on").returncode == 0
    assert L.read_mode(str(tmp_path)) == "on"
    assert run(tmp_path, "mode", "bad").returncode == 2
    assert run(tmp_path, "mode").stdout.strip() == "on"


def test_flush(tmp_path):
    run(tmp_path, "stop", "--kind", "no", "--what", "x")
    L.append(str(tmp_path), L.GATE, {"hook": "H5", "verdict": "allow"})
    r = run(tmp_path, "flush")
    rows = [json.loads(x) for x in r.stdout.splitlines()]
    assert len(rows) == 2 and {x["src"] for x in rows} == {"claims", "gate"}
    assert run(tmp_path, "flush").stdout == ""
    run(tmp_path, "ok", "--why", "recap")
    rows = [json.loads(x) for x in run(tmp_path, "flush").stdout.splitlines()]
    assert len(rows) == 1 and rows[0]["event"] == "ok"


def test_main_inprocess(tmp_path, capsys):
    assert mp.main(["--state", str(tmp_path), "mode", "off"]) == 0
    assert mp.main(["--state", str(tmp_path), "bogus"]) == 2


def test_flush_vps_cmd(tmp_path):
    import shlex
    assert run(tmp_path, "flush", "--store-cmd").stdout == ""
    L.append(str(tmp_path), L.GATE, {"hook": "H5", "verdict": "deny", "note": "it's"})
    out = run(tmp_path, "flush", "--store-cmd").stdout.strip()
    assert out.startswith("printf '%s\\n' ") and out.endswith("| /var/lib/multipass/bin/mp.py ledger add")
    body = out[len("printf '%s\\n' "):-len(" | /var/lib/multipass/bin/mp.py ledger add")]
    rows = [json.loads(x) for x in shlex.split(body)]
    assert rows[0]["verdict"] == "deny" and rows[0]["src"] == "gate" and rows[0]["sess"]
    assert "\n" not in out
    assert run(tmp_path, "flush", "--store-cmd").stdout == ""
