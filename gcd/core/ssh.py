import subprocess
import time
from collections.abc import Callable
from dataclasses import dataclass

from gcd.core.logs import ssh_logger
from gcd.core.utils import AtomicCounter

_log = ssh_logger()


@dataclass(frozen=True)
class SshResult:
    success: bool
    duration: float
    msg: str | None = None
    data: str | None = None

    def ok(self) -> bool:
        return self.success


def _make_success_ssh_result(duration: float, data: str) -> SshResult:
    return SshResult(True, duration=duration, data=data)


def _make_failure_ssh_result(duration: float, msg: str) -> SshResult:
    return SshResult(False, duration=duration, msg=msg)


class SSHCommunication:
    request_count = AtomicCounter()

    def __init__(self, on_request_start: Callable[[], None] | None = None) -> None:
        self.in_flight = AtomicCounter()
        self.on_request_start = on_request_start

    def execute_ssh_request(self, cmd: list[str]) -> SshResult:
        self.request_count.increment()
        self.in_flight.increment()
        try:
            if self.on_request_start is not None:
                self.on_request_start()
            return self._run(cmd)
        finally:
            self.in_flight.decrement()

    def _run(self, cmd: list[str]) -> SshResult:
        start = time.monotonic()
        _log.info(f"executing {cmd}")

        try:
            result = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
            duration = time.monotonic() - start
            if result.returncode != 0:
                return _make_failure_ssh_result(duration, result.stderr.strip())

            return _make_success_ssh_result(duration, result.stdout.strip())
        except subprocess.TimeoutExpired as ex:
            duration = time.monotonic() - start
            return _make_failure_ssh_result(duration, str(ex))
