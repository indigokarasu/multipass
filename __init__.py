"""Multipass as a Hermes plugin.

Hermes loads this folder from ~/.hermes/plugins/multipass. Each hook below asks scripts/host.py, in a
process of its own, what to do. Any error means "do nothing", so a broken hook never stops a call.

The note about a failed call goes inside the JSON of the tool's result, under "multipass". Hermes reads
that JSON again after the hook (to see which files a call changed), so text after it would break that.
"""
import json
import os
import subprocess
import sys

_HOST = os.path.join(os.path.dirname(os.path.abspath(__file__)), "scripts", "host.py")
_TIMEOUT = 8
_held = set()                                         # sessions whose current turn was held once


def _home():
    try:
        from hermes_constants import get_hermes_home  # the active profile's folder
        return str(get_hermes_home())
    except Exception:
        return os.environ.get("HERMES_HOME") or os.path.join(os.path.expanduser("~"), ".hermes")


def _ask(event, session_id, **fields):
    try:
        env = dict(os.environ, CLAUDE_PLUGIN_DATA=os.path.join(_home(), "multipass"))
        env.pop("CLAUDE_PLUGIN_ROOT", None)
        raw = json.dumps(dict(fields, session_id=session_id or "unknown"), default=str)
        p = subprocess.run([sys.executable or "python3", _HOST, "hermes", event], input=raw.encode("utf-8"),
                           stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=_TIMEOUT, env=env)
        out = json.loads(p.stdout.decode("utf-8") or "{}")
        return out if isinstance(out, dict) else {}
    except Exception:
        return {}


def _with_note(result, note):
    try:
        obj = json.loads(result)
    except ValueError:
        obj = None
    if isinstance(obj, dict):
        return json.dumps(dict(obj, multipass=note), ensure_ascii=False)
    return result + "\n\n" + note


def before_turn(session_id="", user_message="", parent_session_id="", platform="", **_):
    _held.discard(session_id)
    text = user_message if isinstance(user_message, str) else ""
    note = _ask("prompt", session_id, text=text, user=not parent_session_id and platform != "cron").get("note")
    return {"context": note} if note else None


def before_call(tool_name="", args=None, session_id="", **_):
    reason = _ask("before", session_id, tool_name=tool_name, args=args).get("block")
    return {"action": "block", "message": reason} if reason else None


def after_call(tool_name="", args=None, result=None, session_id="", status=None, error_message=None, error_type=None, **_):
    if not isinstance(result, str):
        return None
    note = _ask("after", session_id, tool_name=tool_name, args=args, result=result, status=status,
                error_message=error_message, error_type=error_type).get("note")
    return _with_note(result, note) if note else None


def before_end(session_id="", final_response="", **_):
    """Hermes asks this only when the turn changed a file."""
    if session_id in _held:
        return None
    hold = _ask("stop", session_id, text=final_response).get("hold")
    if not hold:
        return None
    _held.add(session_id)
    return {"action": "continue", "message": hold}


def after_turn(session_id="", assistant_response="", **_):
    _ask("ended", session_id, text=assistant_response, held=session_id in _held)
    _held.discard(session_id)


def after_compaction(session_id="", **_):
    _ask("compacted", session_id)


def register(ctx):
    ctx.register_hook("pre_llm_call", before_turn)
    ctx.register_hook("pre_tool_call", before_call)
    ctx.register_hook("transform_tool_result", after_call)
    ctx.register_hook("pre_verify", before_end)
    ctx.register_hook("post_llm_call", after_turn)
    ctx.register_hook("post_compaction", after_compaction)
