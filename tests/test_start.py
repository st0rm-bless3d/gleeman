"""The program as the container starts it."""

import os
import socket
import subprocess
import sys
import time
import tomllib
import urllib.request
from pathlib import Path

import pytest

from gleeman import VERSION

ROOT = Path(__file__).parents[1]


def start(folder, *arguments, **more):
    environment = os.environ | {"PYTHONPATH": str(ROOT), "GLEEMAN_DATA": str(folder), **more}
    return subprocess.Popen([sys.executable, "-m", "gleeman", *arguments], env=environment, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)


def test_the_server_starts_and_stops(tmp_path):
    with socket.socket() as free:
        free.bind(("127.0.0.1", 0))
        port = str(free.getsockname()[1])
    server = start(tmp_path / "data", GLEEMAN_PORT=port)
    try:
        for _ in range(100):
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=2) as answer:
                    assert answer.read() == b'{"status":"ok","trouble":0}' and "server" not in answer.headers
                    break
            except OSError:
                time.sleep(0.1)
        else:
            raise AssertionError(server.communicate(timeout=5)[0])
    finally:
        server.terminate()
    said, _ = server.communicate(timeout=10)
    assert server.returncode == 0 or server.returncode == -15, said
    assert "Traceback" not in said and "keeps its data in" in said


def test_a_forgotten_password(tmp_path):
    from gleeman.accounts import fits
    from gleeman.store import Store
    Store(tmp_path / "gleeman.db").add("users", name="ada", created=1)
    Store(tmp_path / "gleeman.db").add("sessions", token="x", user=1, created=1, seen=time.time())
    assert start(tmp_path, "password", "ada").communicate("too\n", timeout=20)[0] == "Use at least 8 characters.\n"
    assert start(tmp_path, "password", "eve").communicate("correct horse\n", timeout=20)[0] == "There is no such account.\n"
    assert start(tmp_path, "password", "ada").communicate("correct horse\n", timeout=20)[0] == "Changed.\n"
    assert fits("correct horse", Store(tmp_path / "gleeman.db").value("SELECT password FROM users"))
    assert not Store(tmp_path / "gleeman.db").value("SELECT count(*) FROM sessions")


def test_the_database_needs_no_temporary_folder(tmp_path):
    """A container with a read-only file system has none, and a long sort would fail there."""
    from gleeman.store import Store
    assert Store(tmp_path / "gleeman.db").value("PRAGMA temp_store") == 2


@pytest.mark.skipif(os.geteuid() == 0, reason="root may write everywhere")
def test_a_folder_that_belongs_to_somebody_else(tmp_path):
    tmp_path.chmod(0o500)
    server = start(tmp_path)
    said, _ = server.communicate(timeout=20)
    assert server.returncode == 1 and "belong to the user" in said and "Traceback" not in said


def test_help(tmp_path):
    assert "python -m gleeman" in start(tmp_path, "--help").communicate(timeout=20)[0]


def test_the_version_is_the_same_everywhere():
    assert tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["version"] == VERSION
