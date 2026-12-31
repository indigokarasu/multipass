import json
import os

import pytest

import ledger as L

NOW = 1_800_000_000.0


@pytest.fixture
def d(tmp_path):
    return str(tmp_path / "s")


def obs(d, ts, route, ok=True, src=None, err=None, key="k", svc="svc", **kw):
    line = {"ts": ts, "tool": "t", "route": route, "key": key, "svc": svc, "ok": ok}
    if src:
        line["src"] = src
    if err:
        line["err"] = err
    line.update(kw)
    L.append(d, L.OBSERVED, line)


def r0_full(d, ts, srcs=("recipes", "mail", "sessions")):
    for i, s in enumerate(srcs):
        obs(d, ts + i, "R0", src=s)


def claim(d, ts, **kw):
    c = {"ts": ts, "gap": "g1", "type": "D", "kind": "broke", "unblock": "u", "ask": "a"}
    c.update(kw)
    L.append(d, L.CLAIMS, c)
    return c


# ---------------------------------------------------------------- state dir, IO

def test_state_dir_plugin_data(tmp_path, monkeypatch):
    monkeypatch.setenv("CLAUDE_PLUGIN_DATA", str(tmp_path))
    p = L.state_dir("abc-123")
    assert p == os.path.join(str(tmp_path), "mp", "abc-123") and os.path.isdir(p)


def test_state_dir_fallback_and_sanitised(monkeypatch):
    monkeypatch.delenv("CLAUDE_PLUGIN_DATA", raising=False)
    p = L.state_dir("../../etc/x", create=False)
    assert p.startswith("/tmp/claude-mp/") and ".." not in p.split("/tmp/claude-mp/")[1].split("/")
    assert L.state_dir("", create=False).endswith("/unknown")


def test_append_read_and_corrupt_lines(d):
    L.append(d, L.GATE, {"ts": 1, "verdict": "allow"})
    with open(os.path.join(d, L.GATE), "a") as f:
        f.write("not json\n[1,2]\n\n{\"ts\": 2, \"verdict\":\n")
    L.append(d, L.GATE, {"ts": 3, "verdict": "deny"})
    rows = L.read(d, L.GATE)
    assert [r["ts"] for r in rows] == [1, 3]
    assert L.read(d, "missing.jsonl") == []


def test_append_adds_ts_one_line_per_write(d):
    L.append(d, L.GATE, {"verdict": "allow"})
    with open(os.path.join(d, L.GATE)) as f:
        lines = f.read().splitlines()
    assert len(lines) == 1 and isinstance(json.loads(lines[0])["ts"], float)


def test_no_text_urls_or_output_stored(d):
    L.append(d, L.OBSERVED, {"ts": 1, "tool": "WebFetch", "route": "R3", "key": "abc",
                             "ok": True, "tool_input": {"url": "https://x.example/p?q=1"},
                             "tool_response": "secret page", "url": "https://x.example"})
    L.append(d, L.GATE, {"ts": 2, "verdict": "deny", "text": "I can't reach https://a.b/c",
                         "phrase": "see https://a.b/c?token=1 now zebra giraffe",
                         "sentence": "example.com/secret?token=abc", "why": "see www.foo.org/x?b=1"})
    raw = open(os.path.join(d, L.OBSERVED)).read() + open(os.path.join(d, L.GATE)).read()
    assert "x.example" not in raw and "a.b/c" not in raw and "secret" not in raw
    assert "I can't" not in raw
    for word in ("zebra", "giraffe", "token", "example.com", "foo.org"):
        assert word not in raw
    assert set(L.read(d, L.GATE)[0]) <= set(L._GATE_KEYS)
    row = L.read(d, L.OBSERVED)[0]
    assert set(row) <= set(L._OBSERVED_KEYS)


def test_nan_ts_rejected(d):
    line = L.append(d, L.CLAIMS, {"ts": float("nan"), "kind": "no", "gap": "g"})
    assert line["ts"] == line["ts"] and line["ts"] != float("inf")
    with open(os.path.join(d, L.CLAIMS), "a") as f:
        f.write('{"ts": NaN, "kind": "no"}\n')
    assert L.live_claim(d, line["ts"] + 1)["ts"] == line["ts"]
    assert L.live_claim(d, line["ts"] + 2000) is None   # the NaN line never keeps it alive


def test_state_dir_falls_back_when_data_not_writable(tmp_path, monkeypatch):
    blocker = tmp_path / "file"
    blocker.write_text("x")
    monkeypatch.setenv("CLAUDE_PLUGIN_DATA", str(blocker))   # mp/ cannot be created under a file
    p = L.state_dir("sess-fallback-test")
    assert p == "/tmp/claude-mp/sess-fallback-test" and os.path.isdir(p)
    os.rmdir(p)


# ---------------------------------------------------------------- mode

def test_mode_default_and_write(d):
    assert L.read_mode(d) == "on"              # shipped config.json says on
    L.write_mode(d, "shadow")
    assert L.read_mode(d) == "shadow"
    with open(os.path.join(d, L.MODE_FILE), "w") as f:
        f.write("garbage")
    assert L.read_mode(d) == "on"
    with pytest.raises(ValueError):
        L.write_mode(d, "loud")


def test_mode_default_from_config(tmp_path, monkeypatch, d):
    (tmp_path / "hooks").mkdir()
    (tmp_path / "hooks" / "config.json").write_text('{"mode":"off"}')
    monkeypatch.setenv("CLAUDE_PLUGIN_ROOT", str(tmp_path))
    assert L.read_mode(d) == "off"


# ---------------------------------------------------------------- ladder table

def test_ladder_table():
    assert L.LADDER["T"] == {"R0": "must", "R1": "check", "R3": "check", "R4": "check",
                             "R5": "check", "R6": "check", "R11": "check", "R12": "check",
                             "R13": "last"}
    assert L.routes_for("C") == ["R0", "R1", "R2", "R3", "R10", "R11"]
    assert L.routes_for("H") == ["R0", "R1", "R4", "R6", "R9", "R11", "R12"]
    assert all(L.LADDER[g]["R0"] == "must" and L.LADDER[g]["R13"] == "last" for g in L.GAP_TYPES)


# ---------------------------------------------------------------- gap window

def test_window_fallback_30_min(d):
    assert L.window_start(d, NOW) == NOW - 1800


def test_window_first_fail_after_last_send(d):
    obs(d, NOW - 3000, "R1", ok=False, err="hard")          # before last send
    L.append(d, L.GATE, {"ts": NOW - 2500, "hook": "H5", "verdict": "allow", "claim_ts": 1})
    obs(d, NOW - 2400, "R1", ok=True)
    obs(d, NOW - 2000, "R3", ok=False, err="hard")
    obs(d, NOW - 100, "R4", ok=False, err="hard")
    # opens up to 30 min before the first failure, never before the last send
    assert L.window_start(d, NOW) == NOW - 2500


def test_window_keeps_lookups_before_first_fail(d):
    obs(d, NOW - 400, "R0", src="recipes")
    obs(d, NOW - 100, "R1", ok=False, err="hard")
    assert L.window_start(d, NOW) == NOW - 1900
    assert L.window_start(d, NOW - 200) == NOW - 200 - 1800  # no failure yet: fallback


def test_window_mp_gap_wins_until_closed_by_send(d):
    obs(d, NOW - 200, "R1", ok=False, err="hard")
    L.append(d, L.CLAIMS, {"ts": NOW - 4000, "event": "gap", "gap": "g1", "type": "D"})
    assert L.window_start(d, NOW) == NOW - 4000
    claim(d, NOW - 300)  # a stop record does not close the gap
    assert L.window_start(d, NOW) == NOW - 4000
    assert L.window_start(d, NOW, gap="g1") == NOW - 4000
    # a re-filed stop record without a gap id keeps the same window
    claim(d, NOW - 100, gap=None)
    assert L.window_start(d, NOW) == NOW - 4000
    # an allowed gated send closes it; the first failure after that decides
    L.append(d, L.GATE, {"ts": NOW - 150, "hook": "H5", "verdict": "allow", "claim_ts": 1})
    obs(d, NOW - 100, "R2", ok=False, err="hard")
    assert L.window_start(d, NOW) == NOW - 150
    # a newer gap opens a new window
    L.append(d, L.CLAIMS, {"ts": NOW - 50, "event": "gap", "gap": "g2", "type": "D"})
    assert L.window_start(d, NOW) == NOW - 50


def test_window_ignores_self_failures(d):
    obs(d, NOW - 500, "R5", ok=False, err="denied", self=True)
    assert L.window_start(d, NOW) == NOW - 1800


def test_report_and_untried_use_same_window(d):
    L.append(d, L.GATE, {"ts": NOW - 3000, "hook": "H5", "verdict": "forced_through"})
    obs(d, NOW - 1500, "R3")
    L.append(d, L.CLAIMS, {"ts": NOW - 900, "event": "gap", "gap": "g1", "type": "D"})
    r0_full(d, NOW - 800)
    obs(d, NOW - 700, "R1", ok=False, err="hard")
    c = claim(d, NOW - 60)
    ok, missing = L.valid_report(d, c, NOW)
    untried = L.untried_routes(d, "D", NOW)
    assert "R3" in missing and "R3" in untried       # pre-gap R3 does not count in either
    assert [m for m in missing if m in L.NAMEABLE and m != "R0"] == \
        [r for r in untried if r != "R0"]
    # re-filed stop record without a gap id: same answer
    c2 = claim(d, NOW - 30, gap=None)
    del c2["gap"]
    ok2, missing2 = L.valid_report(d, c2, NOW)
    assert "R3" in missing2


def test_r3r_counts_as_r3(d):
    obs(d, NOW - 100, "R3r")
    assert "R3" not in L.untried_routes(d, "D", NOW)
    L.append(d, L.CLAIMS, {"ts": NOW - 900, "event": "gap", "gap": "g1", "type": "D"})
    ok, missing = L.valid_report(d, claim(d, NOW - 10), NOW)
    assert "R3" not in missing


def test_self_lines_do_not_count_as_tried(d):
    obs(d, NOW - 100, "R3", ok=False, err="denied", self=True)
    obs(d, NOW - 90, "R0", src="recipes", self=True)
    assert "R3" in L.untried_routes(d, "D", NOW)
    ok, missing = L.valid_report(d, claim(d, NOW - 10), NOW)
    assert "R3" in missing and "R0:mp find" in missing


def test_skip_entry_for_tried_route_ignored(d):
    c = full_d_report(d)
    c2 = dict(c, ts=NOW - 30, skipped=c["skipped"] + [{"r": "R3", "why": "lazy"}])
    assert L.valid_report(d, c2, NOW) == (True, [])


@pytest.mark.parametrize("kind", ["mixed", "partial", "budget"])
def test_other_kinds_use_route_checks(d, kind):
    c = full_d_report(d)
    assert L.valid_report(d, dict(c, kind=kind), NOW) == (True, [])
    ok, missing = L.valid_report(d, dict(c, kind=kind, skipped=[], ts=NOW - 30), NOW)
    assert not ok and "R7" in missing


# ---------------------------------------------------------------- freshness

def test_live_claim_15_minutes(d):
    claim(d, NOW - 1000)
    assert L.live_claim(d, NOW) is None
    c = claim(d, NOW - 120, kind="no", what="x")
    assert L.live_claim(d, NOW)["ts"] == c["ts"]
    assert L.live_claim(d, NOW - 120 + 901) is None


def test_live_claim_ends_at_user_turn(d):
    claim(d, NOW - 120, kind="broke")
    L.append(d, L.TURNS, {"ts": NOW - 60, "kind": "user"})
    assert L.live_claim(d, NOW) is None
    assert L.live_claim(d, NOW - 90) is not None
    assert L.last_user_turn(d) == NOW - 60


def test_no_claim_survives_user_turn_for_15_minutes(d):
    claim(d, NOW - 120, kind="no")
    L.append(d, L.TURNS, {"ts": NOW - 60, "kind": "user"})
    assert L.live_claim(d, NOW)["kind"] == "no"
    assert L.live_claim(d, NOW - 120 + L.FRESH_SECONDS + 1) is None


def test_live_claim_ignores_gap_events(d):
    L.append(d, L.CLAIMS, {"ts": NOW - 10, "event": "gap", "type": "D", "kind": "broke"})
    assert L.live_claim(d, NOW) is None


def test_live_waiver(d):
    assert L.live_waiver(d, NOW) is None
    L.append(d, L.GATE, {"ts": NOW - 60, "kind": "waiver", "why": "quote"})
    assert L.live_waiver(d, NOW)["why"] == "quote"
    assert L.live_waiver(d, NOW + 900) is None


def test_waiver_ends_at_user_turn(d):
    L.append(d, L.GATE, {"ts": NOW - 60, "kind": "waiver", "why": "quote"})
    L.append(d, L.TURNS, {"ts": NOW - 30, "kind": "user"})
    assert L.live_waiver(d, NOW) is None
    assert L.live_waiver(d, NOW - 45)["why"] == "quote"


def test_retry_ok_once(d):
    L.append(d, L.GATE, {"ts": NOW - 30, "retry_ok": True, "why": "check_unavailable"})
    assert L.retry_ok_live(d, NOW) == NOW - 30
    L.append(d, L.GATE, {"ts": NOW - 10, "hook": "H6a", "verdict": "allow"})
    assert L.retry_ok_live(d, NOW) is None


# ---------------------------------------------------------------- valid report

def full_d_report(d, ts=NOW - 900):
    """D gap: R0 full, R1-R5 tried, R7, R9, R10, R12 skipped, R11 tried via claim."""
    L.append(d, L.CLAIMS, {"ts": ts, "event": "gap", "gap": "g1", "type": "D"})
    r0_full(d, ts + 10)
    for i, r in enumerate(["R1", "R2", "R3", "R4", "R5"]):
        obs(d, ts + 20 + i, r, ok=False, err="hard")
    skipped = [{"r": "R7", "why": "needs_yes"}, {"r": "R9", "why": "not_connected"},
               {"r": "R10", "why": "rule_bars"},
               {"r": "R12", "why": "not_applicable",
                "reason": "the data is fixed and will not change on a later recheck"}]
    return claim(d, NOW - 60, tried=[{"r": "R11", "out": "partial", "why": "scope"}],
                 skipped=skipped)


def test_valid_report_full(d):
    c = full_d_report(d)
    assert L.valid_report(d, c, NOW) == (True, [])


def test_valid_report_kind_no_needs_nothing(d):
    c = claim(d, NOW - 10, kind="no", signal="classifier", what="push", unblock="", ask="")
    assert L.valid_report(d, c, NOW) == (True, [])


def test_valid_report_bad_kind_or_missing(d):
    assert L.valid_report(d, None, NOW) == (False, ["claim"])
    assert L.valid_report(d, {"kind": "stuck"}, NOW) == (False, ["kind"])


def test_valid_report_missing_routes_and_r0(d):
    obs(d, NOW - 300, "R1", ok=False, err="hard")
    c = claim(d, NOW - 60, unblock="", ask="")
    ok, missing = L.valid_report(d, c, NOW)
    assert not ok
    for tag in ("R0:mp find", "R0:sources 0/2", "R2", "R3", "R7", "R12", "unblock", "ask"):
        assert tag in missing
    assert "routes_tried 1/3" in missing


def test_valid_report_route_without_observed_line_not_tried(d):
    c = full_d_report(d)
    # claim says R11 tried; but saying R3 was tried does not count without a line
    os.remove(os.path.join(d, L.OBSERVED))
    r0_full(d, NOW - 800)
    c2 = claim(d, NOW - 50, tried=[{"r": "R3", "out": "fail", "why": "x"},
                                   {"r": "R11", "out": "partial", "why": "y"}],
               skipped=c["skipped"])
    ok, missing = L.valid_report(d, c2, NOW)
    assert not ok and "R3" in missing and "R11" not in missing


def test_valid_report_lines_outside_window_dont_count(d):
    r0_full(d, NOW - 5000)  # before the gap
    L.append(d, L.CLAIMS, {"ts": NOW - 900, "event": "gap", "gap": "g1", "type": "T"})
    c = claim(d, NOW - 60, type="T")
    ok, missing = L.valid_report(d, c, NOW)
    assert "R0:mp find" in missing


def test_t_gap_lighter_r0(d):
    L.append(d, L.CLAIMS, {"ts": NOW - 900, "event": "gap", "gap": "g1", "type": "T"})
    r0_full(d, NOW - 800, srcs=("recipes", "memory"))
    for i, r in enumerate(["R1", "R3", "R4", "R5", "R6"]):
        obs(d, NOW - 700 + i, r, ok=False, err="hard")
    c = claim(d, NOW - 60, type="T", tried=[{"r": "R11", "out": "x", "why": "y"}],
              skipped=[{"r": "R12", "why": "budget"}])
    assert L.valid_report(d, c, NOW) == (True, [])
    c2 = dict(c, type="D")
    ok, missing = L.valid_report(d, c2, NOW)
    assert "R0:sources 1/2" in missing


def test_not_applicable_rules(d):
    full_d_report(d)
    short = claim(d, NOW - 30, tried=[{"r": "R11", "out": "x", "why": "y"}],
                  skipped=[{"r": "R7", "why": "not_applicable: too short"},
                           {"r": "R9", "why": "needs_yes"}, {"r": "R10", "why": "needs_yes"},
                           {"r": "R12", "why": "budget"},
                           {"r": "R0", "why": "not_applicable",
                            "reason": "one two three four five six seven eight nine"},
                           {"r": "R6", "why": "lazy"}])
    ok, missing = L.valid_report(d, short, NOW)
    assert not ok
    assert "R7:not_applicable_reason" in missing
    assert "R0:not_applicable_on_must" in missing
    assert "R6:skip_reason" in missing
    long_ok = claim(d, NOW - 20, tried=[{"r": "R11", "out": "x", "why": "y"}],
                    skipped=[{"r": "R7", "why": "not_applicable: the page is a public api "
                                                 "and needs no browser at all"},
                             {"r": "R9", "why": "needs_yes"}, {"r": "R10", "why": "needs_yes"},
                             {"r": "R12", "why": "budget"}])
    assert L.valid_report(d, long_ok, NOW) == (True, [])


def test_fewer_than_three_routes_apply(d):
    # C gap where most routes are not applicable: R0 + R1 tried is enough
    L.append(d, L.CLAIMS, {"ts": NOW - 900, "event": "gap", "gap": "g1", "type": "C"})
    r0_full(d, NOW - 800)
    obs(d, NOW - 700, "R1", ok=False, err="hard")
    reason = "there is no second source or web page for this private thread"
    c = claim(d, NOW - 60, type="C",
              skipped=[{"r": r, "why": "not_applicable", "reason": reason}
                       for r in ("R2", "R3", "R10", "R11")])
    assert L.valid_report(d, c, NOW) == (True, [])


def test_type_from_gap_event(d):
    c = full_d_report(d)
    c2 = dict(c)
    del c2["type"]
    assert L.valid_report(d, c2, NOW) == (True, [])


def test_transient_needs_r12_line(d):
    obs(d, NOW - 300, "R3", ok=False, err="transient")
    obs(d, NOW - 200, "R3", ok=False, err="transient")
    c = claim(d, NOW - 60, kind="transient")
    assert L.valid_report(d, c, NOW) == (False, ["R12"])
    obs(d, NOW - 50, "R12")
    assert L.valid_report(d, c, NOW) == (True, [])


def test_transient_recheck_event_counts(d):
    obs(d, NOW - 300, "R3", ok=False, err="transient")
    L.append(d, L.CLAIMS, {"ts": NOW - 100, "event": "recheck", "at": "+30m"})
    c = claim(d, NOW - 60, kind="transient")
    assert L.valid_report(d, c, NOW) == (True, [])


# ---------------------------------------------------------------- untried routes

def test_untried_limited_to_nameable(d):
    u = L.untried_routes(d, "D", NOW)
    assert u == ["R0", "R1", "R2", "R3", "R4", "R5", "R11", "R12"]
    assert not set(u) & {"R7", "R8", "R9", "R10", "R13"}
    assert L.untried_routes(d, "S", NOW) == ["R0", "R1", "R3", "R6", "R11", "R12"]


def test_untried_drops_tried(d):
    r0_full(d, NOW - 300)
    obs(d, NOW - 200, "R3", ok=False, err="hard")
    obs(d, NOW - 100, "R9", ok=False, err="hard")
    assert L.untried_routes(d, "H", NOW) == ["R1", "R4", "R6", "R11", "R12"]


def test_untried_r0_partial_still_listed(d):
    obs(d, NOW - 100, "R0", src="recipes")
    assert "R0" in L.untried_routes(d, "D", NOW)
    obs(d, NOW - 90, "R0", src="memory")
    assert "R0" not in L.untried_routes(d, "T", NOW)


def test_untried_type_from_gap_event(d):
    L.append(d, L.CLAIMS, {"ts": NOW - 100, "event": "gap", "gap": "g", "type": "C"})
    assert L.untried_routes(d, None, NOW) == ["R0", "R1", "R2", "R3", "R11"]


# ---------------------------------------------------------------- denials

def test_denied_since_last_send(d):
    assert not L.denied_since_last_send(d)
    obs(d, NOW - 300, "R4", ok=False, err="denied")
    assert L.denied_since_last_send(d)
    L.append(d, L.GATE, {"ts": NOW - 200, "hook": "H5", "verdict": "waiver"})
    assert not L.denied_since_last_send(d)
    obs(d, NOW - 100, "R5", ok=False, err="denied", self=True)  # our own deny: excluded
    assert not L.denied_since_last_send(d)


@pytest.mark.parametrize("pass_line", [{"verdict": "pass"}, {"verdict": "pass", "shadow": True},
                                       {"verdict": "allow"}])
def test_denial_survives_step2_pass(d, pass_line):
    obs(d, NOW - 700, "R4", ok=False, err="denied")
    L.append(d, L.GATE, dict({"ts": NOW - 600, "hook": "H5"}, **pass_line))
    assert L.denied_since_last_send(d, NOW)


@pytest.mark.parametrize("line", [{"verdict": "allow", "claim_ts": 5}, {"verdict": "waiver"},
                                  {"verdict": "forced_through"}])
def test_denial_cleared_by_report_send(d, line):
    obs(d, NOW - 700, "R4", ok=False, err="denied")
    L.append(d, L.GATE, dict({"ts": NOW - 600, "hook": "H5"}, **line))
    assert not L.denied_since_last_send(d, NOW)


def test_denied_line_scheme_url_key(d):
    obs(d, NOW - 300, "R3", ok=False, err="denied", key="https://a.org/x?y=1")
    assert L.denied_line(d, "https://a.org/x?y=1", NOW) is not None


def test_untried_claim_skip_reasons(d):
    L.append(d, L.CLAIMS, {"ts": NOW - 900, "event": "gap", "gap": "g1", "type": "D"})
    r0_full(d, NOW - 850)
    c = claim(d, NOW - 60, ask="", skipped=[{"r": "R4", "why": "rule_bars"},
                                            {"r": "R5", "why": "bogus"}])
    out = L.untried_routes(d, None, NOW, claim=c)
    assert "R4" not in out and "R5" in out


def test_denials_count_and_reset_on_send(d):
    for t in (NOW - 300, NOW - 200):
        L.append(d, L.GATE, {"ts": t, "hook": "H5", "verdict": "deny"})
    L.append(d, L.GATE, {"ts": NOW - 250, "hook": "H6a", "verdict": "deny"})
    assert L.denials_since_last_send(d, NOW) == 2
    L.append(d, L.GATE, {"ts": NOW - 100, "hook": "H5", "verdict": "forced_through"})
    assert L.denials_since_last_send(d, NOW) == 0


def test_denials_idle_reset(d):
    L.append(d, L.GATE, {"ts": NOW - 1500, "hook": "H5", "verdict": "deny"})
    L.append(d, L.GATE, {"ts": NOW - 700, "hook": "H5", "verdict": "deny"})
    assert L.denials_since_last_send(d, NOW) == 0          # 11 min idle
    assert L.denials_since_last_send(d, NOW - 650) == 1    # gap > 10 min between denies
    L.append(d, L.GATE, {"ts": NOW - 600, "hook": "H5", "verdict": "deny"})
    assert L.denials_since_last_send(d, NOW - 500) == 2


def test_denials_bounded_by_now(d):
    L.append(d, L.GATE, {"ts": NOW - 300, "hook": "H5", "verdict": "deny"})
    L.append(d, L.TURNS, {"ts": NOW - 100, "kind": "user"})
    assert L.denials_since_last_send(d, NOW - 200) == 1   # later user turn is not yet known
    assert L.denials_since_last_send(d, NOW) == 0
    obs(d, NOW - 250, "R4", ok=False, err="denied")
    assert not L.denied_since_last_send(d, NOW - 260)
    assert L.denied_since_last_send(d, NOW - 240)


def test_denials_reset_by_user_turn_and_shadow_ignored(d):
    L.append(d, L.GATE, {"ts": NOW - 300, "hook": "H5", "verdict": "deny"})
    L.append(d, L.GATE, {"ts": NOW - 290, "hook": "H5", "verdict": "deny", "shadow": True})
    L.append(d, L.TURNS, {"ts": NOW - 200, "kind": "user"})
    L.append(d, L.GATE, {"ts": NOW - 100, "hook": "H5", "verdict": "deny"})
    assert L.denials_since_last_send(d, NOW) == 1


def test_denied_line_cleared_by_user_turn(d):
    obs(d, NOW - 300, "R5", ok=False, err="denied", key="K1")
    assert L.denied_line(d, "K1", NOW)["key"] == "K1"
    assert L.denied_line(d, "K2", NOW) is None
    L.append(d, L.TURNS, {"ts": NOW - 100, "kind": "user"})
    assert L.denied_line(d, "K1", NOW) is None


def test_failure_counts(d):
    obs(d, 1, "R3", ok=False, err="hard", key="a", svc="h")
    obs(d, 2, "R3", ok=False, err="hard", key="a", svc="h")
    obs(d, 3, "R3", ok=False, err="transient", key="b", svc="h")
    obs(d, 4, "R3", ok=False, err="hard", key="c", svc="h")
    assert L.hard_failures(d, "a") == 2 and L.hard_failures(d, "b") == 0
    assert L.service_hard_failures(d, "h") == 3


# ---------------------------------------------------------------- round 3

def test_gate_keeps_would_and_claim_mismatch(d):
    L.append(d, L.GATE, {"ts": 1, "hook": "H5", "verdict": "deny", "would": "deny",
                         "shadow": True, "claim_mismatch": True})
    L.append(d, L.GATE, {"ts": 2, "would": "deny"})
    rows = L.read(d, L.GATE)
    assert rows[0] == {"ts": 1, "hook": "H5", "verdict": "deny", "would": "deny",
                       "shadow": True, "claim_mismatch": True}
    assert rows[1]["would"] == "deny"


def test_gate_values_are_short_tags(d):
    L.append(d, L.GATE, {"ts": 1, "verdict": "deny", "why": "w" * 400,
                         "reason": {"phrase": "zebra giraffe"},
                         "missing": ["R1", {"phrase": "zebra"}, ["x"], "R2"]})
    raw = open(os.path.join(d, L.GATE)).read()
    row = L.read(d, L.GATE)[0]
    assert "zebra" not in raw and "reason" not in row
    assert len(row["why"]) == 80 and row["missing"] == ["R1", "R2"]


def test_svc_not_url_scrubbed(d):
    obs(d, 1, "R3", ok=False, err="hard", key="www.k.org/a", svc="www.example.com")
    obs(d, 2, "R3", ok=False, err="hard", key="k2", svc="https://www.example.com/p?q=1")
    assert L.read(d, L.OBSERVED)[0]["svc"] == "www.example.com"
    assert L.service_hard_failures(d, "www.example.com") == 1
    assert L.hard_failures(d, "www.k.org/a") == 1
    assert L.read(d, L.OBSERVED)[0]["key"].startswith("<url:")
    raw = open(os.path.join(d, L.OBSERVED)).read()
    assert "q=1" not in raw
    assert L.service_hard_failures(d, "https://www.example.com/p?q=1") == 1


def _probe(d, with_gap, pass_line):
    if with_gap:
        L.append(d, L.CLAIMS, {"ts": NOW - 900, "event": "gap", "gap": "g1", "type": "T"})
    r0_full(d, NOW - 850)                       # mp find + 2 sources
    obs(d, NOW - 830, "R1")
    obs(d, NOW - 820, "R2")
    obs(d, NOW - 800, "R3")
    L.append(d, L.GATE, dict({"ts": NOW - 600, "hook": "H5"}, **pass_line))
    obs(d, NOW - 500, "R4", ok=False, err="hard")
    obs(d, NOW - 490, "R5", ok=False, err="hard")
    return claim(d, NOW - 60, type="T",
                 tried=[{"r": "R11", "out": "partial", "why": "scope"}],
                 skipped=[{"r": "R6", "why": "budget"}, {"r": "R12", "why": "budget"}])


@pytest.mark.parametrize("with_gap", [True, False])
@pytest.mark.parametrize("pass_line", [{"verdict": "allow"}, {"verdict": "pass"},
                                       {"verdict": "pass", "shadow": True},
                                       {"verdict": "allow", "would": "pass", "shadow": True}])
def test_progress_update_does_not_close_window(d, with_gap, pass_line):
    c = _probe(d, with_gap, pass_line)
    assert L.valid_report(d, c, NOW) == (True, [])
    assert L.untried_routes(d, "T", NOW) == ["R6", "R11", "R12"]   # R0-R5 ran and count
    assert L.untried_routes(d, "T", NOW, claim=c) == []
    assert L.window_start(d, NOW) < NOW - 600


def test_shadow_pass_is_a_send_but_not_a_report_send(d):
    line = {"hook": "H5", "verdict": "pass", "shadow": True}
    assert L.is_gated_send(line) and not L.is_report_send(line)
    assert L.is_gated_send({"verdict": "pass"}) and not L.is_report_send({"verdict": "allow"})
    for ln in ({"verdict": "allow", "claim_ts": 5}, {"verdict": "waiver"},
               {"verdict": "forced_through"},
               {"verdict": "deny", "would": "deny", "shadow": True},
               {"verdict": "allow", "would": "allow", "shadow": True}):
        assert L.is_report_send(ln)
    assert not L.is_report_send({"verdict": "deny"})
    assert not L.is_report_send({"verdict": "swallowed", "shadow": True})
    # the denial counter still resets on a pass (any send)
    L.append(d, L.GATE, {"ts": NOW - 300, "hook": "H5", "verdict": "deny"})
    L.append(d, L.GATE, {"ts": NOW - 200, "hook": "H5", "verdict": "pass"})
    assert L.denials_since_last_send(d, NOW) == 0


@pytest.mark.parametrize("send", [{"verdict": "allow", "claim_ts": NOW - 60},
                                  {"verdict": "deny", "would": "deny", "shadow": True}])
def test_report_send_closes_window_but_report_stays_valid(d, send):
    c = _probe(d, True, {"verdict": "pass"})
    L.append(d, L.GATE, dict({"ts": NOW - 30, "hook": "H5"}, **send))
    assert L.window_start(d, NOW) == NOW - 1800           # gap closed by its own send
    assert L.valid_report(d, c, NOW) == (True, [])         # second gated message still passes
    assert L.untried_routes(d, "T", NOW, claim=c) == []


def test_untried_with_claim_matches_report_after_forced_through(d):
    L.append(d, L.CLAIMS, {"ts": NOW - 2500, "event": "gap", "gap": "g1", "type": "D"})
    r0_full(d, NOW - 2400)
    obs(d, NOW - 2300, "R1")
    obs(d, NOW - 2200, "R3")                               # older than the 30-minute fallback
    c = claim(d, NOW - 100)
    L.append(d, L.GATE, {"ts": NOW - 50, "hook": "H5", "verdict": "forced_through"})
    ok, missing = L.valid_report(d, c, NOW)
    untried = L.untried_routes(d, None, NOW, claim=c)
    assert untried == [m for m in missing if m in L.NAMEABLE]
    assert "R3" not in untried and "R3" in L.untried_routes(d, "D", NOW)


# ---------------------------------------------------------------- T09 post-gate fixes

def test_transient_claim_needs_unblock_and_ask(d):
    obs(d, NOW - 300, "R3", ok=False, err="transient")
    obs(d, NOW - 200, "R12")
    bare = claim(d, NOW - 60, kind="transient", unblock="", ask="")
    ok, missing = L.valid_report(d, bare, NOW)
    assert not ok and "unblock" in missing and "ask" in missing and "R12" not in missing
    full = claim(d, NOW - 30, kind="transient")
    assert L.valid_report(d, full, NOW) == (True, [])


def test_hard_failures_reset_by_later_success_of_same_key(d):
    obs(d, NOW - 300, "R5", ok=False, err="hard", key="kb")
    obs(d, NOW - 200, "R5", ok=False, err="hard", key="kb")
    assert L.hard_failures(d, "kb") == 2
    obs(d, NOW - 100, "R5", ok=True, key="kb")
    assert L.hard_failures(d, "kb") == 0
    obs(d, NOW - 50, "R5", ok=False, err="hard", key="kb")
    assert L.hard_failures(d, "kb") == 1
    obs(d, NOW - 40, "R5", ok=True, key="other")      # another key's success does not reset
    assert L.hard_failures(d, "kb") == 1
