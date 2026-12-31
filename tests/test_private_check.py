"""scripts/private_check.py finds personal details by shape and by the owner's own list, which stays outside."""
import subprocess

import pytest

import private_check as P


def test_this_repository_is_clean():
    path = P.list_path()
    assert P.scan_files(P.ROOT, P.load_terms(path) if path else []) == []


@pytest.mark.parametrize("text,what", [
    ("write to pat" + "@somewhere.org", "email address"),
    ("call 212-" + "456-7890 today", "phone number"),
    ("ssh root@100." + "64.1.9", "network address"),
    ("open /Users/" + "pat/notes", "home folder"),
    ("token gh" + "p_Zk39vQ81mmPq77LrT0sW", "key"),
    ("thread cmsg_01" + "7qW3eR5tY7uI9oP1aS3dF", "session or account id"),
    ("http://box.tail0a0a0" + ".ts.net/", "private host name"),
])
def test_personal_shapes_are_found(text, what):
    assert [f for f in P.scan("x.md", text, []) if what in f]


@pytest.mark.parametrize("text", [
    "pat@example.com", "call 415-555-0134", "127.0.0.1 and 192.0.2.7", "/home/user/work", "version 5.0.0", "2026-12-31 10:20:30",
    "ghp_abcdefghijklmnopqrstuvwx", "noreply@github.com", "tests/fixtures/home/recipes.jsonl", "row 4155550134",
])
def test_samples_pass(text):
    assert P.scan("x.md", text, []) == []


@pytest.fixture
def terms(tmp_path):
    p = tmp_path / "private-terms.txt"
    p.write_text("# people\nPat Example\nmarmot\nre: \\bAcre St\\b\n")
    return P.load_terms(str(p))


def test_own_words_are_found_and_never_printed(terms):
    out = P.scan("x.md", "one\nthe Marmot box\npat-example wrote\nat Acre St", terms)
    assert [f.split(": ")[1] for f in out] == ["line 3 of the private list", "line 2 of the private list", "line 4 of the private list"]
    assert "marmot" not in " ".join(out).lower()
    assert P.scan("x.md", "marmots and patexample", terms) == []


def test_binary_files_and_file_names_are_read(terms, tmp_path):
    (tmp_path / "marmot.png").write_bytes(b"\x89PNG\0\0 Author Pat Example")
    assert len(P.scan_files(str(tmp_path), terms, ["marmot.png"])) == 2


def test_commits_are_read_too(terms, tmp_path):
    def git(*a):
        subprocess.run(["git", "-C", str(tmp_path), "-c", "user.name=Pat Example", "-c", "user.email=p@example.com"] + list(a), check=True,
                       capture_output=True)
    git("init", "-q")
    (tmp_path / "a.txt").write_text("marmot")
    git("add", "a.txt")
    git("commit", "-qm", "first")
    (tmp_path / "a.txt").write_text("clean")
    git("commit", "-qam", "at Acre St")
    out = "\n".join(P.scan_commits(str(tmp_path), "HEAD", terms))
    assert "a.txt:1: line 3" in out and "line 4" in out and "line 2" in out


def test_a_missing_list_can_fail_the_run(monkeypatch, capsys):
    monkeypatch.setenv("MULTIPASS_HOME", "")
    monkeypatch.delenv("MULTIPASS_PRIVATE_TERMS", raising=False)
    assert P.main(["--require-list"]) == 2
