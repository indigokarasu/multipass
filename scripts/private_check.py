#!/usr/bin/env python3
"""Look for personal details before anything is published. Python 3 stdlib only.

  private_check.py                       the files git would publish from this folder
  private_check.py --commits A..B        every commit in the range: names, messages and file contents
  private_check.py --text FILE ...       other text that will be public, such as release notes
  private_check.py --require-list        fail when no private list is found

Two kinds of check:

1. Shapes that are personal whoever you are: email addresses, phone numbers, network addresses, home
   folders, keys, session and account ids. Made-up samples pass (example.com, 555-01xx numbers,
   192.0.2.x, keys that spell abcdef or EXAMPLE).
2. Your own words: names, hosts, places. They must not be in the repository, not even here, so they
   are read from a file you keep somewhere else: $MULTIPASS_PRIVATE_TERMS, or private-terms.txt in
   $MULTIPASS_HOME, ~/.multipass or /mnt/project-files/.multipass. One word or phrase per line, "#" for
   a note, "re:" in front of a regular expression. A hit names the line of that file, never the word.

Exit 0 clean, 1 something found, 2 no private list although --require-list was given, or bad usage.
"""
import argparse
import ipaddress
import os
import re
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
AUTHORS = {"mx.indigo.karasu@gmail.com"}                    # the public address this project commits with
_SAMPLE = re.compile(r"abcd|1234|example|hunter2|s3cret|xxxx|aB3aB3", re.I)
_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@([A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,})")
_EMAIL_OK = re.compile(r"(?:^|\.)(?:example\.(?:com|org|net)|example|noreply\.github\.com|test|invalid)$|^(?:github|anthropic)\.com$", re.I)
_PHONE = re.compile(r"(?<![\w./-])(?:\+?1[ .-]?)?\(?([2-9]\d\d)\)?[ .-]?([2-9]\d\d)[ .-]?(\d{4})(?![\w.-]?\d)")
_IP = re.compile(r"(?<![\w.])(\d{1,3}(?:\.\d{1,3}){3})(?![\w.]*\d)")
_IP_OK = [ipaddress.ip_network(n) for n in ("0.0.0.0/32", "127.0.0.0/8", "192.0.2.0/24", "198.51.100.0/24", "203.0.113.0/24")]
_HOME = re.compile(r"(?<![\w.])(?:/Users/|/home/|C:\\Users\\)([A-Za-z0-9._-]+)")
_HOME_OK = {"user", "you", "me", "name", "yourname", "runner", "..."}
_KEYS = [re.compile(p) for p in (
    r"(?<![A-Za-z0-9])(?:sk-|gh[pousr]_|github_pat_|xox[a-z]-|tskey-|glpat-|hf_)[A-Za-z0-9_-]{16,}",
    r"(?<![A-Za-z0-9])(?:AKIA|ASIA)[0-9A-Z]{16}\b", r"(?<![A-Za-z0-9])AIza[0-9A-Za-z_-]{30,}",
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----\s*\n?[A-Za-z0-9+/=]{40,}")]
_IDS = re.compile(r"\b(?:cmsg|chan|sess(?:ion)?|cse|user|org|plugin|trig|conv)_0[0-9][A-Za-z0-9]{18,}\b")
_HOST = re.compile(r"\b[a-z0-9-]+\.(?:[a-z0-9-]+\.ts\.net|tailnet|hstgr\.cloud|local(?!host)\b(?=[/:\s\"']))", re.I)


def shapes(text):
    """(offset, what) for every personal shape in the text."""
    for m in _EMAIL.finditer(text):
        if not _EMAIL_OK.search(m.group(1)) and m.group(0).lower() not in AUTHORS:
            yield m.start(), "email address"
    for m in _PHONE.finditer(text):
        if not (m.group(2) == "555" and m.group(3).startswith("01")) and re.search(r"[ .()-]", m.group(0)):
            yield m.start(), "phone number"
    for m in _IP.finditer(text):
        try:
            ip = ipaddress.ip_address(m.group(1))
        except ValueError:
            continue
        if not any(ip in n for n in _IP_OK):
            yield m.start(), "network address"
    for m in _HOME.finditer(text):
        if m.group(1).lower() not in _HOME_OK:
            yield m.start(), "home folder"
    for rx in _KEYS:
        for m in rx.finditer(text):
            if not _SAMPLE.search(m.group(0)):
                yield m.start(), "key"
    for m in _IDS.finditer(text):
        yield m.start(), "session or account id"
    for m in _HOST.finditer(text):
        yield m.start(), "private host name"


def list_path():
    p = os.environ.get("MULTIPASS_PRIVATE_TERMS")
    if p:
        return p if os.path.isfile(p) else None
    import settings
    for home in settings.homes():
        p = os.path.join(home, "private-terms.txt")
        if os.path.isfile(p):
            return p
    return None


def load_terms(path):
    out = []
    with open(path, encoding="utf-8") as f:
        for n, line in enumerate(f, 1):
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            pat = line[3:].strip() if line.startswith("re:") else r"(?<![A-Za-z0-9])" + re.escape(line).replace(r"\ ", r"[\s_-]+") + r"(?![A-Za-z0-9])"
            out.append((n, re.compile(pat, re.I)))
    return out


def scan(name, data, terms):
    """Printable findings for one piece of text (bytes or str)."""
    binary = isinstance(data, bytes) and b"\0" in data[:8000]
    text = data.decode("latin-1" if binary else "utf-8", "replace") if isinstance(data, bytes) else data
    found = [] if binary else list(shapes(text))
    found += [(m.start(), "line %d of the private list" % n) for n, rx in terms for m in rx.finditer(text)]
    return ["%s:%d: %s" % (name, text.count("\n", 0, at) + 1, what) for at, what in sorted(found)]


def _git(root, *args):
    return subprocess.run(["git", "-C", root] + list(args), capture_output=True, check=True).stdout


def published_files(root):
    try:
        names = _git(root, "ls-files", "-z", "--cached", "--others", "--exclude-standard").decode().split("\0")
        return sorted({n for n in names if n and os.path.isfile(os.path.join(root, n))})
    except (OSError, subprocess.CalledProcessError):       # an unpacked release, not a checkout
        out = []
        for base, dirs, files in os.walk(root):
            dirs[:] = [d for d in dirs if d not in (".git", "__pycache__", ".pytest_cache")]
            out += [os.path.relpath(os.path.join(base, f), root) for f in files if not f.endswith(".pyc")]
        return sorted(out)


def scan_files(root, terms, names=None):
    out = []
    for name in names if names is not None else published_files(root):
        out += scan("file name " + name, name, terms)
        with open(os.path.join(root, name), "rb") as f:
            out += scan(name, f.read(), terms)
    return out


def scan_commits(root, span, terms):
    out = []
    for sha in _git(root, "rev-list", span).decode().split():
        out += scan("commit %s" % sha[:7], _git(root, "show", "-s", "--format=%an%n%ae%n%cn%n%ce%n%B%n%N", sha), terms)
        for name in _git(root, "diff-tree", "--root", "-r", "-m", "--no-commit-id", "--name-only", "--diff-filter=d", "-z", sha).decode().split("\0"):
            if name:
                out += scan("commit %s, file name" % sha[:7], name, terms)
                out += scan("commit %s, %s" % (sha[:7], name), _git(root, "show", "%s:%s" % (sha, name)), terms)
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description="Look for personal details before anything is published.")
    ap.add_argument("--root", default=ROOT)
    ap.add_argument("--commits", metavar="A..B")
    ap.add_argument("--text", nargs="+", default=[], metavar="FILE")
    ap.add_argument("--require-list", action="store_true")
    a = ap.parse_args(argv)
    path = list_path()
    if a.require_list and not path:
        print("private check: no private list found; see the top of scripts/private_check.py", file=sys.stderr)
        return 2
    terms = load_terms(path) if path else []
    found = []
    for name in a.text:
        with open(name, "rb") as f:
            found += scan(os.path.basename(name), f.read(), terms)
    if a.commits:
        found += scan_commits(a.root, a.commits, terms)
    if not a.text and not a.commits:
        found += scan_files(a.root, terms)
    for line in found:
        print(line)
    print("private check: %s (%s)" % ("%d found" % len(found) if found else "clean",
                                      "%d private terms" % len(terms) if terms else "no private list, shapes only"))
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
