import os
import socket
import subprocess
import sys
from pathlib import Path
from select import select
from tempfile import TemporaryDirectory
from time import monotonic

import pytest

from gcd.core import live_board


@pytest.fixture
def runtime(monkeypatch):
    # AF_UNIX paths are short. Use a unique directory immediately below /tmp.
    with TemporaryDirectory(prefix="gcd-test-") as directory:
        path = Path(directory)
        monkeypatch.setattr(live_board, "_runtime_dir", lambda: path)
        yield path


def test_ownership_is_per_canonical_board(runtime, tmp_path):
    board = tmp_path / "changes.json"
    alias = tmp_path / "alias.json"
    alias.symlink_to(board)
    other = tmp_path / "other.json"

    with live_board.LiveBoard(board) as first, live_board.LiveBoard(other) as second:
        first.publish((b'{"number": 42}',))
        second.publish((b'{"number": 43}',))
        with pytest.raises(live_board.LiveBoardError, match="already running"):
            with live_board.LiveBoard(alias):
                pytest.fail("duplicate dashboard acquired ownership")
        assert live_board.lookup_row(alias, 1)["number"] == 42
        assert live_board.lookup_row(other, 1)["number"] == 43


def test_lookup_errors(runtime, tmp_path):
    board = tmp_path / "changes.json"
    with pytest.raises(live_board.LiveBoardError, match="No running TUI"):
        live_board.lookup_row(board, 1)
    with live_board.LiveBoard(board) as owner:
        with pytest.raises(live_board.LiveBoardError, match="not displayed"):
            live_board.lookup_row(board, 1)
        owner.publish(())
        with pytest.raises(live_board.LiveBoardError, match="not assigned"):
            live_board.lookup_row(board, 1)


def test_runtime_prefers_private_system_directory(monkeypatch, tmp_path):
    system_runtime = tmp_path / "system-runtime"
    system_runtime.mkdir(mode=0o700)
    monkeypatch.setattr(live_board, "_system_runtime_dir", lambda: system_runtime, raising=False)

    assert live_board._runtime_dir() == system_runtime / "gcd"
    assert (system_runtime / "gcd").stat().st_mode & 0o777 == 0o700


def test_lookup_deadline(runtime, tmp_path, monkeypatch):
    board = tmp_path / "changes.json"
    monkeypatch.setattr(live_board, "_IO_TIMEOUT", 0.15)
    with socket.socket(socket.AF_UNIX) as listener:
        listener.bind(str(live_board._endpoint_paths(board)[0]))
        listener.listen()
        started = monotonic()
        with pytest.raises(live_board.LiveBoardError, match="timed out"):
            live_board.lookup_row(board, 1)
        assert monotonic() - started < 2


def test_incomplete_request_does_not_block_later_callers(runtime, tmp_path):
    board = tmp_path / "changes.json"
    with live_board.LiveBoard(board) as owner, socket.socket(socket.AF_UNIX) as client:
        owner.publish((b'{"number": 42}',))
        client.connect(str(live_board._endpoint_paths(board)[0]))
        client.sendall(b"1")
        client.settimeout(2)
        assert client.recv(1) == b""
        assert live_board.lookup_row(board, 1)["number"] == 42


def test_recover_after_owner_death(runtime, tmp_path):
    board = tmp_path / "changes.json"
    read_fd, write_fd = os.pipe()
    with os.fdopen(read_fd, "rb") as ready, os.fdopen(write_fd, "wb") as signal:
        child = subprocess.Popen(
            [
                sys.executable,
                "-c",
                """
import os, sys, threading
from pathlib import Path
from gcd.core import live_board
live_board._runtime_dir = lambda: Path(sys.argv[1])
with live_board.LiveBoard(Path(sys.argv[2])) as owner:
    owner.publish((b'{"number": 42}',))
    os.write(int(sys.argv[3]), b'!')
    threading.Event().wait()
""",
                str(runtime),
                str(board),
                str(signal.fileno()),
            ],
            pass_fds=(signal.fileno(),),
        )
        signal.close()
        try:
            assert select([ready], [], [], 5)[0]
            assert ready.read(1) == b"!"
            assert live_board.lookup_row(board, 1)["number"] == 42
        finally:
            child.kill()
            child.wait(timeout=5)

    with pytest.raises(live_board.LiveBoardError, match="No running TUI"):
        live_board.lookup_row(board, 1)
    with live_board.LiveBoard(board) as owner:
        owner.publish((b'{"number": 43}',))
        assert live_board.lookup_row(board, 1)["number"] == 43
