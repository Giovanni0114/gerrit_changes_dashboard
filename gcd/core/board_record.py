from gcd.core.models import TrackedChange


def board_record(ch: TrackedChange, error: str | None = None, *, ci_running_jobs: int | None = None) -> dict:
    result = {
        "number": ch.number,
        "instance": ch.instance,
        "project": ch.project,
        "subject": ch.subject,
        "owner": ch.owner,
        "url": ch.url,
        "current_revision": ch.current_revision,
        "current_patchset_number": ch.current_patchset_number,
        "submitted": ch.submitted,
        "abandoned": ch.abandoned,
        "is_wip": ch.is_wip,
        "comments": ch.comments,
        "ci_running_jobs": ci_running_jobs,
        "approvals": [
            {"label": approval.label, "value": approval.value, "by": approval.by} for approval in ch.approvals
        ],
    }
    if error is not None:
        result["error"] = error
    return result
