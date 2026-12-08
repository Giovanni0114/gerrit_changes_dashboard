run:
    uv run gcd

install:
    uv tool install --reinstall .

query *args:
    uv run gcd query {{ args }}

board:
    uv run gcd board --reload

board-json *args:
    uv run gcd board --reload --json

debug:
    LOG_LEVEL=DEBUG uv run gcd

fix:
    uv run ruff check . --fix
    uv run ruff format

check:
    uv run ruff check .
    uv run ty check gcd

test:
    uv run pytest

logs:
    tail -f ${XDG_STATE_HOME:-$HOME/.local/state}/gcd/log/{ssh,app,plugin}.log

link-skill:
    mkdir -p ~/.config/opencode/skills/gcd
    ln -sfnT "{{ justfile_directory() }}/skill/gcd/SKILL.md" ~/.config/opencode/skills/gcd/SKILL.md

mod? queries
