"""The kind of a failure comes from the error's own words. A memory save that hits a version conflict
may quote the file, and a file that says "403" and GitHub is not an access failure: no GitHub recipe is
offered, and the retry with the new version token closes it."""
import pytest

import coach as C
import gate
import ledger as L
import repair as P
import routes as R

NOW = 1_800_000_000.0
TOOL = "mcp__memory__memory_str_replace"
CONFLICT = (
    "memory_str_replace failed: version conflict — the file changed since you got "
    "if_version=aaaa11112222. Current version: bbbb33334444. Current content follows — re-derive "
    "your edit from it and call memory_str_replace again with if_version=bbbb33334444.\n---\n"
    "# MEMORY\n- GitHub: sandbox gh has no access (403). Server gh is logged in as example-owner.\n"
    "- Backup repo: push to example-owner/example-plugin, permission denied for example-bot.\n")


@pytest.fixture
def d(tmp_path):
    p = str(tmp_path / "s")
    L.write_mode(p, "shadow")
    return p


def ctx(out):
    return out["hookSpecificOutput"]["additionalContext"] if out else None


def gl(d, hook=None):
    return [ln for ln in L.read(d, L.GATE) if hook is None or ln.get("hook") == hook]


def mem_fail(ts, d, version="aaaa11112222"):
    p = {"session_id": "s", "tool_name": TOOL, "error": CONFLICT,
         "tool_input": {"path": "/channel_private/MEMORY.md", "if_version": version,
                        "old_str": "Zip NOT yet uploaded.",
                        "new_str": "Icon pushed to example-owner/example-plugin on GitHub."}}
    return gate.decide("PostToolUseFailure", p, ts, d)


def mem_ok(ts, d, version="bbbb33334444"):
    p = {"session_id": "s", "tool_name": TOOL,
         "tool_input": {"path": "/channel_private/MEMORY.md", "if_version": version,
                        "old_str": "Zip NOT yet uploaded.", "new_str": "Icon pushed."},
         "tool_response": "Edited: replaced 89 bytes with 233 bytes. [version: cccc55556666]"}
    return gate.decide("PostToolUse", p, ts, d)


def stop(d, ts):
    return gate.decide("Stop", {"session_id": "s", "stop_hook_active": False}, ts, d)


# ---------------------------------------------------------------- the error's own words

def test_error_head_drops_quoted_content():
    h = P.error_head(CONFLICT)
    assert "version conflict" in h and "403" not in h and "permission denied" not in h


def test_error_head_caps_and_passes_plain_errors():
    assert P.error_head("x" * 5000) == "x" * P.HEAD_MAX
    assert P.error_head("HTTP 429 Too Many Requests") == "HTTP 429 Too Many Requests"
    assert P.error_head(None) == ""


@pytest.mark.parametrize("text", [
    CONFLICT, "409 Conflict", "412 Precondition Failed", "stale version token",
    "edit conflict: the page was modified since you loaded it"])
def test_conflicts_are_their_own_class(text):
    assert P.failure_class("hard", text) == "conflict"


def test_quoted_403_is_not_auth_but_a_real_one_still_is():
    assert P.failure_class("hard", "save failed.\n---\nnotes: gh has no access (403)") == "logic"
    assert P.failure_class("hard", "remote: Permission to x/y.git denied to bot. 403") == "auth"


def test_conflict_step_is_reread_and_retry():
    assert "re-read" in P.stage_text(1, "conflict")
    assert "split the task" in P.stage_text(3, "conflict")


def test_quoted_denial_is_not_a_refusal():
    p = {"tool_name": TOOL, "error": CONFLICT}
    assert R.err_class(p) != "denied"
    head_no = {"tool_name": TOOL, "error": "Permission denied: this tool was blocked by policy"}
    assert R.err_class(head_no) == R.err_class(dict(head_no, error=head_no["error"] + "\n---\nx"))


def test_body_fields_do_not_match_recipes():
    p = {"tool_name": TOOL, "tool_input": {"path": "/a", "new_str": "github push example-owner"}}
    toks = C.words_of(p, "")
    assert "github" not in toks and "example-owner" not in toks and "memory" in toks
    b = {"tool_name": "Bash", "tool_input": {"command": "git push origin main"}}
    assert {"git", "push"} <= C.words_of(b, "")


# ---------------------------------------------------------------- start to end

def test_memory_conflict_from_start_to_end(d):
    text = ctx(mem_fail(NOW, d))
    c1 = gl(d, "C1")[-1]
    assert c1["kind"] == "conflict"
    assert c1["routes"] == []                                  # no GitHub recipes
    assert "re-read the current version" in text and "Version conflict" in text
    assert "gh-as-owner" not in text and "credential" not in text
    assert mem_ok(NOW + 20, d) is None
    c2 = gl(d, "C2")[-1]
    assert c2["event"] == "retried"
    assert stop(d, NOW + 30) is None                           # the retry fixed it: no hold


def test_unfixed_conflict_still_holds_the_stop(d):
    mem_fail(NOW, d)
    out = stop(d, NOW + 30)
    assert out and out["decision"] == "block"


def test_retry_with_other_args_is_the_fix(d):
    mem_fail(NOW, d)
    p = {"session_id": "s", "tool_name": TOOL,
         "tool_input": {"path": "/channel_private/MEMORY.md", "mode": "append",
                        "content": "The same change, put another way."},
         "tool_response": "Edited."}
    gate.decide("PostToolUse", p, NOW + 20, d)
    assert gl(d, "C2")[-1]["event"] == "retried"
    assert stop(d, NOW + 30) is None


def test_same_tool_success_much_later_is_not_the_retry(d):
    mem_fail(NOW, d)
    mem_ok(NOW + C.RETRY_WINDOW + 60, d)
    assert not any(ln.get("event") == "retried" for ln in gl(d, "C2"))


def test_shell_success_with_other_command_is_a_clear_not_a_retry(d):
    gate.decide("PostToolUseFailure", {"session_id": "s", "tool_name": "Bash",
                                       "tool_input": {"command": "make all"},
                                       "error": "Exit code 2: lockfile busy"}, NOW, d)
    ok = {"tool_name": "Bash", "tool_input": {"command": "rm -f .lock && make all"},
          "tool_response": {"stdout": "built", "stderr": ""}}
    gate.decide("PostToolUse", ok, NOW + 30, d)
    assert gl(d, "C2")[-1]["event"] == "cleared"


def test_unrelated_clear_does_not_credit_shown_recipes(d):
    gate.decide("PostToolUseFailure", {"session_id": "s", "tool_name": "Bash",
                                       "tool_input": {"command": "git push origin main"},
                                       "error": "Exit code 128: 403"}, NOW, d)
    assert "gh-as-owner" in gl(d, "C1")[-1]["routes"]
    ok = {"tool_name": "Bash", "tool_input": {"command": "ls"},
          "tool_response": {"stdout": "a", "stderr": ""}}
    gate.decide("PostToolUse", ok, NOW + 30, d)
    assert gl(d, "C2") == []                       # another goal is not a clear at all
    assert not any(ln.get("event") == "recipe" and ln.get("key") == "gh-as-owner"
                   for ln in gl(d, "C2"))
