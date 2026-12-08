import errno
import json
import os
import socket
import stat
from contextlib import ExitStack
from fcntl import LOCK_EX, LOCK_NB, flock
from hashlib import sha256
from pathlib import Path
from threading import Event, Lock, Thread
from time import monotonic

from gcd.core.models import ChangeIdentifier

_IO_TIMEOUT = 1.0
_REQUEST_TIMEOUT = 0.25
_MAX_REQUEST = 8192


class LiveBoardError(RuntimeError):
    pass


def _system_runtime_dir() -> Path:
    return Path(f"/run/user/{os.getuid()}")


def _is_private_directory(directory: Path) -> bool:
    info = directory.lstat()
    return stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid() and stat.S_IMODE(info.st_mode) == 0o700


def _runtime_dir() -> Path:
    # Use a host-local path shared by all shells for this UID, regardless of XDG settings.
    system_runtime = _system_runtime_dir()
    try:
        if _is_private_directory(system_runtime):
            directory = system_runtime / "gcd"
            directory.mkdir(mode=0o700, exist_ok=True)
            if _is_private_directory(directory):
                return directory
    except FileNotFoundError:
        pass

    directory = Path(f"/tmp/gcd-{os.getuid()}")
    try:
        directory.mkdir(mode=0o700, exist_ok=True)
        if _is_private_directory(directory):
            return directory
    except FileExistsError:
        pass

    # Avoid a name collision in shared /tmp even when /run/user is unavailable.
    directory = Path.home() / ".cache" / "gcd" / "run"
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    if _is_private_directory(directory):
        return directory
    raise LiveBoardError(f"Live TUI runtime directory is not private: {directory}")


def _endpoint_paths(changes_path: Path) -> tuple[Path, Path]:
    key = sha256(os.fsencode(socket.gethostname()) + b"\0" + os.fsencode(changes_path)).hexdigest()[:40]
    directory = _runtime_dir()
    return directory / f"{key}.sock", directory / f"{key}.lock"


def _set_deadline(connection: socket.socket, deadline: float) -> None:
    remaining = deadline - monotonic()
    if remaining <= 0:
        raise TimeoutError
    connection.settimeout(remaining)


def _read_request(connection: socket.socket) -> int | None:
    deadline = monotonic() + _REQUEST_TIMEOUT
    request = bytearray()
    while len(request) < _MAX_REQUEST:
        _set_deadline(connection, deadline)
        chunk = connection.recv(_MAX_REQUEST - len(request))
        if not chunk:
            break
        request.extend(chunk)
        if request.endswith(b"\n"):
            if request == b"rows\n":
                return None
            if request[:-1].isdigit():
                return int(request[:-1])
            break
    raise ValueError("invalid row request")


class LiveBoard:
    def __init__(self, changes_path: Path) -> None:
        try:
            self.changes_path = changes_path.resolve()
        except (OSError, RuntimeError) as exc:
            raise LiveBoardError(f"Could not resolve board path {changes_path}: {exc}") from exc
        self._resources = ExitStack()
        self._stop = Event()
        self._snapshot_lock = Lock()
        self._rows: tuple[bytes, ...] | None = None

    def __enter__(self) -> "LiveBoard":
        try:
            with ExitStack() as startup:
                endpoint, lock_path = _endpoint_paths(self.changes_path)
                lock = startup.enter_context(lock_path.open("a"))
                try:
                    flock(lock, LOCK_EX | LOCK_NB)
                except BlockingIOError as exc:
                    raise LiveBoardError(f"A TUI is already running for {self.changes_path}") from exc

                endpoint.unlink(missing_ok=True)
                listener = startup.enter_context(socket.socket(socket.AF_UNIX))
                listener.bind(str(endpoint))
                startup.callback(endpoint.unlink, missing_ok=True)
                listener.listen()
                listener.settimeout(0.1)
                worker = Thread(target=self._serve, args=(listener,), daemon=True, name="gcd-live-board")
                worker.start()
                startup.callback(worker.join)
                startup.callback(self._stop.set)
                self._resources = startup.pop_all()
        except OSError as exc:
            raise LiveBoardError(f"Could not start live TUI lookup for {self.changes_path}: {exc}") from exc
        return self

    def __exit__(self, *_exc: object) -> None:
        self.publish(None)
        self._resources.close()

    def publish(self, rows: tuple[bytes, ...] | None) -> None:
        with self._snapshot_lock:
            self._rows = rows

    def _reply(self, index: int | None) -> bytes:
        with self._snapshot_lock:
            rows = self._rows
        if rows is None:
            return b'{"error":"The TUI dashboard is not displayed"}'
        if index is None:
            return b'{"rows":[' + b",".join(rows) + b"]}"
        if not 1 <= index <= len(rows):
            return json.dumps({"error": f"Row #{index} is not assigned in the TUI"}).encode()
        return b'{"record":' + rows[index - 1] + b"}"

    def _serve(self, listener: socket.socket) -> None:
        while not self._stop.is_set():
            try:
                connection, _ = listener.accept()
            except TimeoutError:
                continue
            with connection:
                try:
                    index = _read_request(connection)
                    connection.settimeout(_REQUEST_TIMEOUT)
                    connection.sendall(self._reply(index))
                except (OSError, ValueError):
                    # An interrupted or malformed caller should not stop the listener.
                    continue


def _request(changes_path: Path, request: bytes) -> dict:
    try:
        endpoint, _ = _endpoint_paths(changes_path.resolve())
    except (OSError, RuntimeError) as exc:
        raise LiveBoardError(f"Could not locate the live TUI for {changes_path}: {exc}") from exc

    deadline = monotonic() + _IO_TIMEOUT
    try:
        with socket.socket(socket.AF_UNIX) as connection:
            _set_deadline(connection, deadline)
            connection.connect(str(endpoint))
            _set_deadline(connection, deadline)
            connection.sendall(request)
            connection.shutdown(socket.SHUT_WR)
            reply = bytearray()
            while True:
                _set_deadline(connection, deadline)
                chunk = connection.recv(65536)
                if not chunk:
                    break
                reply.extend(chunk)
    except OSError as exc:
        if exc.errno in (errno.ENOENT, errno.ECONNREFUSED):
            raise LiveBoardError(f"No running TUI for {changes_path}") from exc
        if isinstance(exc, TimeoutError):
            raise LiveBoardError("Live TUI row lookup timed out") from exc
        raise LiveBoardError(f"Could not contact the live TUI: {exc}") from exc

    try:
        response = json.loads(reply)
    except (ValueError, UnicodeError) as exc:
        raise LiveBoardError("Invalid reply from the live TUI") from exc
    if isinstance(response, dict):
        if isinstance(error := response.get("error"), str):
            raise LiveBoardError(error)
        return response
    raise LiveBoardError("Invalid reply from the live TUI")


def lookup_row(changes_path: Path, index: int) -> dict:
    response = _request(changes_path, f"{index}\n".encode())
    if isinstance(record := response.get("record"), dict):
        return record
    raise LiveBoardError("Invalid row reply from the live TUI")


def lookup_row_assignments(changes_path: Path) -> dict[ChangeIdentifier, list[int]]:
    rows = _request(changes_path, b"rows\n").get("rows")
    if not isinstance(rows, list):
        raise LiveBoardError("Invalid row assignments from the live TUI")

    assignments: dict[ChangeIdentifier, list[int]] = {}
    for index, record in enumerate(rows, 1):
        if not isinstance(record, dict):
            raise LiveBoardError("Invalid row in the live TUI snapshot")
        number, instance = record.get("number"), record.get("instance")
        if type(number) is not int or not isinstance(instance, str):
            raise LiveBoardError("Invalid change identity in the live TUI snapshot")
        assignments.setdefault(ChangeIdentifier(number, instance), []).append(index)
    return assignments
