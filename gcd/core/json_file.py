import json
import os
from collections.abc import Iterator
from contextlib import contextmanager
from fcntl import LOCK_EX, flock
from pathlib import Path
from stat import S_IMODE
from tempfile import NamedTemporaryFile


@contextmanager
def lock_file(path: Path) -> Iterator[Path]:
    target = path.resolve()
    # Use a stable lock file because replacing the JSON changes its inode.
    with target.with_name(target.name + ".lock").open("a") as lock:
        flock(lock, LOCK_EX)
        yield target


def write_json(path: Path, data: list[dict] | dict) -> None:
    temporary = None
    try:
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as file:
            temporary = Path(file.name)
            if path.exists():
                os.fchmod(file.fileno(), S_IMODE(path.stat().st_mode))
            file.write(json.dumps(data, indent=2) + "\n")
            file.flush()
            os.fsync(file.fileno())
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
