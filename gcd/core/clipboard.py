import os
import shutil
import subprocess
import sys


def copy_text(text: str) -> None:
    commands = []
    if sys.platform == "darwin":
        commands.append(("pbcopy",))
    if os.environ.get("WAYLAND_DISPLAY"):
        commands.append(("wl-copy",))
    if os.environ.get("DISPLAY"):
        commands.extend((("xclip", "-selection", "clipboard"), ("xsel", "--clipboard", "--input")))

    failure = None
    for command, *args in commands:
        if executable := shutil.which(command):
            try:
                subprocess.run(
                    [executable, *args],
                    input=text,
                    text=True,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    check=True,
                    timeout=2,
                )
            except (OSError, subprocess.SubprocessError) as exc:
                failure = exc
            else:
                return

    if failure is not None:
        raise RuntimeError(str(failure)) from failure
    raise RuntimeError("no clipboard helper available (pbcopy, wl-copy, xclip, or xsel)")
