import json
import subprocess
import sys
from pathlib import Path

import pytest


@pytest.mark.parametrize(("shell", "registration"), [("bash", "complete -o"), ("zsh", "#compdef gcd")])
def test_completion_script_can_be_generated_without_config(shell: str, registration: str, tmp_path: Path) -> None:
    script = subprocess.run(
        [
            sys.executable,
            "-c",
            "from gcd.tui.app import main; main()",
            "--config",
            str(tmp_path / "missing.toml"),
            "completion",
            shell,
        ],
        capture_output=True,
        text=True,
        check=False,
    )

    assert script.returncode == 0, script.stderr
    assert not script.stderr
    assert registration in script.stdout
    assert "--json" in script.stdout
    assert "--comments" in script.stdout
    assert "--config" in script.stdout
    assert "completion" in script.stdout


def test_completion_json_contains_the_raw_script() -> None:
    command = [sys.executable, "-c", "from gcd.tui.app import main; main()", "completion", "bash"]
    raw = subprocess.check_output(command, text=True)
    result = json.loads(subprocess.check_output([*command, "--json"], text=True))
    assert result == {"shell": "bash", "script": raw}
