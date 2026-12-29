import re
import time
import urllib.parse
from datetime import datetime
from typing import Iterable, List

from rich.console import Group, RenderableType
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from gcd.ci_display import CI_COLUMN_WIDTH, render_ci_counts
from gcd.core.ci_jobs import CiJobCounts
from gcd.core.config import AppConfig
from gcd.core.models import ApprovalEntry, ChangeIdentifier, TrackedChange


def get_approvals_list(ch: TrackedChange) -> list[ApprovalEntry]:
    submitted = [a for a in ch.approvals if a.label == "SUBM"]
    return submitted if submitted else ch.approvals


def format_value(value_str: str) -> Text:
    try:
        v = int(value_str)
    except (ValueError, TypeError):
        return Text(value_str)
    if v >= 2:
        return Text(f"+{v}", style="bold green")
    if v == 1:
        return Text(f"+{v}", style="green")
    if v == 0:
        return Text(f" {v}", style="dim")
    if v == -1:
        return Text(str(v), style="yellow")
    return Text(str(v), style="bold red")


def approvals_to_text(approvals: Iterable[ApprovalEntry]) -> Text:
    approvals_text = Text()

    for appr in approvals:
        approvals_text.append(f"{appr.label}: ")
        approvals_text.append_text(format_value(appr.value))
        if appr.by:
            approvals_text.append(f" ({appr.by})", style="dim")
        approvals_text.append("\n")

    approvals_text = approvals_text[:-1]

    return approvals_text


def enumerate_comments(comments: List[str]) -> str:
    if len(comments) == 1:
        return comments[0]

    comments_sections = []

    tags = [s for s in comments if s.startswith("#")]

    if tags:
        comments_sections.append(" ".join(tags))

    normal_comments = ""

    for idx, comment in enumerate(comments, 1):
        if not comment.startswith("#"):
            normal_comments += f"{idx}. {comment}\n"

    if normal_comments:
        comments_sections.append(normal_comments)

    return "\n".join(comments_sections)


_URL_RE = re.compile(r"https?://\S+")


def _clean_url(raw_url: str) -> str:
    """Drop trailing punctuation that the greedy `\\S+` match swallows."""
    return raw_url.rstrip(".,);:")


def extract_urls(text: str) -> list[str]:
    """Return cleaned URLs found in text, deduplicated and order-preserving."""
    return list(dict.fromkeys(_clean_url(m.group()) for m in _URL_RE.finditer(text)))


def linkify_text(text: str, style: str = "") -> Text:
    result = Text(style=style)
    last = 0
    for m in _URL_RE.finditer(text):
        url = _clean_url(m.group())
        parsed = urllib.parse.urlparse(url)
        hostname = parsed.hostname or url
        result.append(text[last : m.start()])
        result.append(f"[{hostname}]", style=f"link {url}")
        # Advance by the cleaned length so stripped punctuation stays as text.
        last = m.start() + len(url)
    result.append(text[last:])
    return result


def _plural(count: int, noun: str) -> str:
    return f"{count} {noun}" if count == 1 else f"{count} {noun}s"


def build_footer(
    config: AppConfig,
    status_msg: str = "",
    hints: str = "",
    ssh_requests: int = 0,
    busy: bool = False,
) -> Text:
    dot = "[bold yellow]●[/bold yellow]" if busy else "[dim]○[/dim]"
    instances = _plural(len(config.instances), "instance")
    plugins = _plural(len(config.get_all_enabled_plugins()), "plugin")
    caption = f"{dot} | {instances} · {plugins} | [dim]interval:[/dim] {config.interval}s"

    if config.show_ssh_counter:
        caption += f" | [dim]ssh:[/dim] {ssh_requests}"

    if hints:
        caption += f"\n[dim]{hints}[/dim]"

    if status_msg:
        caption = f"{status_msg}\n{caption}"

    return Text.from_markup(caption, justify="center")


def format_age(updated_at: int | None, *, now: float | None = None) -> str:
    """Format a Unix timestamp as a compact age string."""
    if updated_at is None:
        return ""
    elapsed = max(0, int((time.time() if now is None else now) - updated_at))
    if elapsed < 60:
        return f"{elapsed}s"
    if elapsed < 3600:
        return f"{elapsed // 60}m"
    if elapsed < 86400:
        return f"{elapsed // 3600}h"
    if elapsed < 86400 * 30:
        return f"{elapsed // 86400}d"
    if elapsed < 86400 * 365:
        return f"{elapsed // (86400 * 30)}mo"
    return f"{elapsed // (86400 * 365)}y"


def build_table(
    changes: list[TrackedChange],
    selected_rows: frozenset[int] | None = None,
    header_text: str | None = None,
    index_start_at: int = 1,
    cursor_row: int | None = None,
    *,
    selected_changes: frozenset[ChangeIdentifier] = frozenset(),
    ci_counts: dict[ChangeIdentifier, CiJobCounts] | None = None,
    show_age: bool = True,
    now: float | None = None,
) -> Table:
    table = Table(
        expand=True,
        box=None,
        show_edge=False,
        row_styles=["", "on #1a1a2e"],
        pad_edge=False,
        title=header_text,
        title_style="bold white reverse",
    )

    table.add_column("idx", style="dim", no_wrap=True, width=3)

    table.add_column("Number", style="magenta", no_wrap=True, width=10)
    if show_age:
        table.add_column("Age", style="dim", justify="right", no_wrap=True, width=4)
    table.add_column("Project", no_wrap=True, width=20)
    table.add_column("Subject", max_width=50, no_wrap=True, width=50)
    table.add_column("Comments", no_wrap=False, ratio=40)
    table.add_column("Approvals", no_wrap=False, ratio=35)
    if ci_counts is not None:
        table.add_column("CI", justify="right", no_wrap=True, width=CI_COLUMN_WIDTH)

    selected = selected_rows or frozenset()
    for idx, ch in enumerate(changes, index_start_at):
        styles = {
            "idx": "dim",
            "number": "magenta",
            "age": "dim",
            "subject": "",
            "project": "",
            "approvals": "",
            "row": "",
            "comments": "",
        }

        if ch.url:
            styles["number"] += f" link {ch.url}"

        number_text = str(ch.number) if ch.number is not None else "<unknown>"
        age_text = format_age(ch.updated_at, now=now)
        subject_text = ch.subject or "<unknown>"
        project_text = ch.project or "<unknown>"
        comments_text = None
        approvals_text = Text()

        if len(project_text.split("/")) > 2:
            project_text = "/".join(project_text.split("/")[-2:])

        if ch.error:
            comments_text = f"ERROR: {ch.error}"
            styles["comments"] = "red"

        elif ch.approvals:
            approvals = get_approvals_list(ch)
            approvals_text = approvals_to_text(approvals)
            approvals_text.style = styles["approvals"]

            if any(appr.label == "SUBM" for appr in approvals):
                styles["row"] = "on #019424"
            elif any(appr.value == "-2" for appr in approvals):
                styles["row"] = "on #320000"
            elif any(appr.value == "-1" for appr in approvals):
                styles["row"] = "on #8B4000"
            elif any((appr.value == "2" and appr.label == "Verified") for appr in approvals):
                styles["row"] = "on #177428"
            elif any((appr.value == "1" and appr.label == "Verified") for appr in approvals):
                styles["row"] = "on #1e5944"

        if ch.deleted:
            styles["age"] += " strike"
            styles["subject"] += " strike dim"
            styles["project"] += " strike dim"
            styles["row"] = " on #1c1c1c"

            approvals_text = Text("deleted", style="dim red")

        elif ch.disabled:
            styles["row"] = "italic dim on #1c1c1c"

            approvals_text = Text("disabled", style="dim yellow")

        elif ch.abandoned:
            styles["age"] += " strike"
            styles["subject"] += " strike dim"
            styles["project"] += " strike dim"
            styles["row"] = "on #1c1c1c"

            approvals_text = Text("ABANDONED", style="red dim")

        elif ch.is_wip:
            approvals_text = Text("WIP", style="bright_black")

        elif ch.waiting:
            styles["row"] = "on #2a2a2a"

        if idx in selected or (selected_changes and ch.id in selected_changes):
            styles["idx"] = "bold not dim"
            styles["subject"] += " underline"
            styles["project"] += " underline"
            styles["number"] += " underline"

        comments_text = comments_text or enumerate_comments(ch.comments)

        number_cell = Text(number_text, style=styles["number"])
        if ch.current_patchset_number is not None:
            number_cell.append(f"/{ch.current_patchset_number}", style=f"dim {styles['number']}")

        idx_text = f"*{idx}" if idx == cursor_row else str(idx)
        elements = [Text(idx_text, style=styles["idx"]), number_cell]
        if show_age:
            elements.append(Text(age_text, style=styles["age"]))
        elements.extend(
            [
                Text(project_text, style=styles["project"]),
                Text(subject_text, style=styles["subject"]),
                linkify_text(comments_text, style=styles["comments"]),
            ]
        )

        elements.append(approvals_text)
        if ci_counts is not None:
            counts = ci_counts.get(ch.id)
            elements.append(render_ci_counts(counts.passed, counts.running, counts.failed) if counts else Text())
        table.add_row(*elements, style=styles["row"])

    return table


def build_header() -> Panel:
    header_text = f"Gerrit Approvals  (refreshed {datetime.now():%H:%M:%S})"
    centered_text = Text(header_text, justify="center")
    return Panel(centered_text, expand=True, style="")


def build_layout(
    header: RenderableType, tables: list[Table], footer: RenderableType, prompt: str | None, show_header: bool = False
) -> Group:
    renderables: list = []

    if show_header:
        renderables.append(header)

    if prompt:
        renderables.append(Text.from_markup(prompt, style="bold yellow"))

    for table in tables:
        renderables.append(table)

    renderables.append(footer)
    return Group(*renderables)
