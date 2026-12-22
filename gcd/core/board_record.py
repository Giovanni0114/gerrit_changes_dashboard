from gcd.core.ci_jobs import CiJobCounts
from gcd.core.models import TrackedChange


def board_record(ch: TrackedChange, error: str | None = None, *, ci_counts: CiJobCounts | None = None) -> dict:
    result = {
        "number": ch.number,
        "instance": ch.instance,
        "project": ch.project,
        "subject": ch.subject,
        "owner": ch.owner,
        "url": ch.url,
        "current_revision": ch.current_revision,
        "current_patchset_number": ch.current_patchset_number,
        "updated_at": ch.updated_at,
        "submitted": ch.submitted,
        "abandoned": ch.abandoned,
        "is_wip": ch.is_wip,
        "waiting": ch.waiting,
        "disabled": ch.disabled,
        "deleted": ch.deleted,
        "comments": ch.comments,
        "ci_passed_jobs": ci_counts.passed if ci_counts is not None else None,
        "ci_running_jobs": ci_counts.running if ci_counts is not None else None,
        "ci_failed_jobs": ci_counts.failed if ci_counts is not None else None,
        "approvals": [
            {"label": approval.label, "value": approval.value, "by": approval.by} for approval in ch.approvals
        ],
    }
    if ci_counts is not None and ci_counts.job_names:
        result["ci_job_names"] = ci_counts.job_names
    if ci_counts is not None and ci_counts.total_jobs is not None:
        result["ci_job_details"] = {"total": ci_counts.total_jobs, "jobs": ci_counts.jobs}
    if error is not None:
        result["error"] = error
    return result
