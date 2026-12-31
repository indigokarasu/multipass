"""Settings, and the optional files a user keeps outside the plugin.

The shipped defaults are in hooks/config.json. A user's own settings never go into the plugin: an
update would replace them. They live in a folder of their own, looked for in this order:

  $MULTIPASS_HOME            one folder, or several separated by ":"; when set, nothing else is read
  ~/.multipass               a laptop or a server
  /mnt/project-files/.multipass   a Claude project that shares files between its sessions

  config.json                any key of hooks/config.json; it replaces the shipped value
  recipes.jsonl              fixes of your own, one JSON object per line (same fields as
                             recipes/index.jsonl); shown next to a failed call like the shipped ones
  people.txt                 first names the message check should know as other people, one per line

Nothing in these files can widen what Claude may do: they switch checks on or off and add notes.
"""
import functools
import json
import os

DEFAULT_STORE = "/var/lib/multipass/bin/mp.py"      # where store/README.md installs the shared store


def plugin_root():
    return os.environ.get("CLAUDE_PLUGIN_ROOT") or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def homes():
    v = os.environ.get("MULTIPASS_HOME")
    if v is not None:
        return [p for p in v.split(os.pathsep) if p]
    return [os.path.join(os.path.expanduser("~"), ".multipass"), "/mnt/project-files/.multipass"]


def _read(path):
    try:
        with open(path, "r", encoding="utf-8") as f:
            v = json.load(f)
        return v if isinstance(v, dict) else {}
    except Exception:                                # a broken file never stops a hook
        return {}


def config():
    """The shipped settings with the user's own on top."""
    out = _read(os.path.join(plugin_root(), "hooks", "config.json"))
    for home in homes():
        out.update(_read(os.path.join(home, "config.json")))
    return out


def store():
    """Path of the shared store's CLI on the user's own server when they named one, else ""."""
    v = config().get("store")
    return v if isinstance(v, str) and v.startswith("/") and not set(v) & set(" ;&|<>`$'\"\n") else ""


def recipe_files():
    return [os.path.join(home, "recipes.jsonl") for home in homes()]


@functools.lru_cache(maxsize=1)
def people():
    out = set()
    for home in homes():
        try:
            with open(os.path.join(home, "people.txt"), "r", encoding="utf-8") as f:
                out.update(f.read(20000).lower().split())
        except (OSError, ValueError):
            pass
    return out
