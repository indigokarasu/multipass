#!/usr/bin/env bash
# Build multipass.plugin, a zip of the plugin for apps that take an upload, and print what went in.
# Usage: scripts/package.sh [OUT] [--no-private-list]
# The private check runs first and must pass. It wants a private list (see scripts/private_check.py);
# --no-private-list builds with the general checks only. Python 3 stdlib only.
set -euo pipefail
root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
out="" need="--require-list"
for arg in "$@"; do
  case "$arg" in
    --no-private-list) need="" ;;
    *) out="$arg" ;;
  esac
done
out="${out:-$root/multipass.plugin}"
python3 "$root/scripts/private_check.py" --root "$root" $need
python3 - "$root" "$out" <<'PY'
import os
import sys
import zipfile

root, out = sys.argv[1], sys.argv[2]
INCLUDE = [".claude-plugin", "SKILL.md", "references", "hooks", "scripts", "skills", "recipes", "store",
           "assets", "README.md", "CHANGELOG.md", "LICENSE", "logo.png"]
# The zip is for Claude. The other agents install from the repo and do not need it.
SKIP_FILES = {"package.sh", "private_check.py", "marketplace.json", "host.py", "codex.json"}


def files():
    for item in INCLUDE:
        path = os.path.join(root, item)
        if os.path.isfile(path):
            yield item
            continue
        for dirpath, dirnames, filenames in os.walk(path):
            dirnames[:] = sorted(d for d in dirnames if d != "__pycache__")
            for name in sorted(filenames):
                if name in SKIP_FILES or name.endswith((".pyc", ".pyo")) or name.startswith("."):
                    continue
                yield os.path.relpath(os.path.join(dirpath, name), root)


listed = list(files())
missing = [f for f in (".claude-plugin/plugin.json", "hooks/hooks.json", "hooks/config.json", "scripts/gate.py", "SKILL.md",
                       "skills/stuck/SKILL.md", "README.md", "LICENSE") if f not in listed]
if missing:
    sys.exit("package: missing plugin files: %s" % ", ".join(missing))
tmp = out + ".tmp"
with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as z:
    for rel in listed:
        z.write(os.path.join(root, rel), rel)
os.replace(tmp, out)
for rel in listed:
    print(rel)
print("package: %d files -> %s" % (len(listed), out))
PY
