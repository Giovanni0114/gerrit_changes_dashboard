from rich.text import Text

CI_COLUMN_WIDTH = 8


def _compact_count(count: int | None, color: str | None = None) -> str:
    if count is None:
        return "—"
    text = str(count) if count < 100 else "…"
    return f"[{color}]{text}[/]" if color else text


def render_ci_counts(passed: int | None, running: int | None, failed: int | None) -> Text:
    if passed is None and running is None and failed is None:
        return Text()

    return Text.from_markup(
        f"{_compact_count(passed, 'green')}/{_compact_count(running)}/{_compact_count(failed, 'red')}"
    )
