"""scripts/package.sh: the zip holds the plugin and nothing else, and the private check runs first."""
import json
import os
import subprocess
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def build(out, *args, terms=None):
    env = dict(os.environ, MULTIPASS_HOME="", MULTIPASS_PRIVATE_TERMS=str(terms or ""))
    return subprocess.run(["bash", os.path.join(ROOT, "scripts", "package.sh"), str(out)] + list(args),
                          capture_output=True, text=True, timeout=60, env=env)


def test_package_holds_plugin_files_only(tmp_path):
    out = tmp_path / "multipass.plugin"
    r = build(out, "--no-private-list")
    assert r.returncode == 0, r.stdout + r.stderr
    names = zipfile.ZipFile(out).namelist()
    for need in (".claude-plugin/plugin.json", "hooks/hooks.json", "hooks/config.json", "scripts/gate.py", "scripts/mp.py",
                 "SKILL.md", "references/surfaces.md", "skills/stuck/SKILL.md", "store/bin/mp.py", "LICENSE", "logo.png"):
        assert need in names
    for n in names:
        assert not n.startswith(("tests/", "evals/", ".git/", "bin/")) and "__pycache__" not in n and not n.endswith(".pyc")
        assert n not in ("scripts/package.sh", "scripts/private_check.py")


def test_package_refuses_without_a_private_list_or_when_a_term_shows(tmp_path):
    out = tmp_path / "p.plugin"
    r = build(out)
    assert r.returncode == 2 and "no private list" in r.stderr and not out.exists()
    terms = tmp_path / "terms.txt"
    terms.write_text("Indigo Karasu\n")                   # stands in for a name that must not be public
    r = build(out, terms=terms)
    assert r.returncode == 1 and "line 1 of the private list" in r.stdout and not out.exists()


def test_manifests_agree():
    def read(*p):
        with open(os.path.join(ROOT, *p), encoding="utf-8") as f:
            return f.read()
    plugin, market = json.loads(read(".claude-plugin", "plugin.json")), json.loads(read(".claude-plugin", "marketplace.json"))
    v = plugin["version"]
    assert json.loads(read("hooks", "config.json"))["version"] == v
    assert 'version: "%s"' % v in read("SKILL.md") and "[%s]" % v in read("CHANGELOG.md")
    assert market["plugins"][0]["name"] == plugin["name"] == "multipass" and market["plugins"][0]["source"] == "./"
    with open(os.path.join(ROOT, plugin["icon"][2:]), "rb") as f:
        assert f.read(8) == b"\x89PNG\r\n\x1a\n"


def test_no_bin_folder_and_every_named_reference_exists():
    import re
    assert not os.path.isdir(os.path.join(ROOT, "bin"))        # some hosts refuse a plugin that has one
    for page in ("SKILL.md", "skills/stuck/SKILL.md"):
        base = os.path.dirname(os.path.join(ROOT, page))
        with open(os.path.join(ROOT, page), encoding="utf-8") as f:
            for name in set(re.findall(r"`(references/[a-z-]+\.md|scripts/[a-z_]+\.(?:py|sh))`", f.read())):
                assert os.path.isfile(os.path.join(base, name)), (page, name)
