import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))

import pytest  # noqa: E402

HOME = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "home")
os.environ["MULTIPASS_HOME"] = HOME      # never the settings folder of whoever runs the tests


@pytest.fixture(autouse=True)
def _wording_gate(request, monkeypatch):
    """Most message tests judge the wording alone. The shipped setting (stuck_needs_failure) also wants
    a failed call behind a stuck message; tests of that path carry the marker."""
    if request.node.get_closest_marker("shipped_gate"):
        return
    import gate
    monkeypatch.setattr(gate, "_needs_failure", lambda: False)


@pytest.fixture
def with_store(tmp_path, monkeypatch):
    """A user who installed the shared store on a server of their own."""
    home = tmp_path / "mp-home"
    home.mkdir()
    (home / "config.json").write_text('{"store": "/var/lib/multipass/bin/mp.py"}')
    monkeypatch.setenv("MULTIPASS_HOME", str(home) + os.pathsep + os.environ.get("MULTIPASS_HOME", ""))
