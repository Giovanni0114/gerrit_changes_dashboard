from dataclasses import dataclass, field
from typing import TypedDict

import pymongo
from pymongo.errors import PyMongoError

from gcd.core.logs import app_logger
from gcd.core.models import GerritInstance

_log = app_logger()
_OUTCOMES = ("passed", "running", "failed")


class CiJob(TypedDict):
    name: str | None
    status: str | None
    outcome: str | None


@dataclass(frozen=True)
class CiJobCounts:
    passed: int
    running: int
    failed: int
    job_names: dict[str, tuple[str, ...]] = field(default_factory=dict)
    total_jobs: int | None = None
    jobs: tuple[CiJob, ...] = ()


def _job_outcome(status: str | None, categories: list[str]) -> str | None:
    if status == "RUNNING":
        return "running"
    if status == "COMPLETED":
        if "error" in categories:
            return "failed"
        if "success" in categories:
            return "passed"
    return None


def _summarize_jobs(total: int, reports: list[dict]) -> CiJobCounts:
    jobs: list[CiJob] = []
    seen: set[str] = set()
    counts = dict.fromkeys(_OUTCOMES, 0)
    names: dict[str, list[str]] = {outcome: [] for outcome in _OUTCOMES}
    for report in reports:
        name = report.get("name")
        name = name if isinstance(name, str) else None

        # The reports are in newest-build order. Keep the first build for each job name.
        if name is not None:
            if name in seen:
                continue
            seen.add(name)

        status = report.get("status")
        status = status if isinstance(status, str) else None
        outcome = _job_outcome(status, report["log_categories"])
        jobs.append(CiJob(name=name, status=status, outcome=outcome))
        if outcome is not None:
            counts[outcome] += 1
            if name:
                names[outcome].append(name)

    return CiJobCounts(
        counts["passed"],
        counts["running"],
        counts["failed"],
        {outcome: tuple(sorted(jobs)) for outcome, jobs in names.items() if jobs},
        total_jobs=total,
        jobs=tuple(reversed(jobs)),
    )


def ci_job_counts(instance: GerritInstance, patchsets: dict[int, int]) -> dict[int, CiJobCounts]:
    """Get current patchset builds and counts, plus the total across patchsets."""
    if not instance.ci_mongodb_uri or not patchsets:
        return {}

    current_patchsets = [
        {"$and": [{"$eq": ["$changenumber", number]}, {"$in": ["$patchsetnr", [patchset, str(patchset)]]}]}
        for number, patchset in patchsets.items()
    ]
    pipeline = [
        {"$match": {"changenumber": {"$in": list(patchsets)}}},
        {
            "$project": {
                "changenumber": 1,
                "job_nr": 1,
                "updated_on": 1,
                "job": {
                    "$cond": [
                        {"$or": current_patchsets},
                        {
                            "name": "$job_name",
                            "status": "$job_status",
                            "log_categories": {
                                "$setIntersection": [{"$ifNull": ["$logs.category", []]}, ["error", "success"]]
                            },
                        },
                        "$$REMOVE",
                    ]
                },
            }
        },
        # Build numbers identify retries. An older build can still receive log updates.
        {"$sort": {"job_nr": -1, "updated_on": -1, "_id": -1}},
        {"$group": {"_id": "$changenumber", "total": {"$sum": 1}, "jobs": {"$push": "$job"}}},
    ]
    counts = dict.fromkeys(patchsets, CiJobCounts(0, 0, 0, total_jobs=0))
    try:
        with (
            pymongo.timeout(5),
            pymongo.MongoClient(instance.ci_mongodb_uri, serverSelectionTimeoutMS=5000) as client,
            client["test_results"]["gerrit_checks_job_report"].aggregate(pipeline) as reports,
        ):
            for report in reports:
                counts[report["_id"]] = _summarize_jobs(report["total"], report["jobs"])
    except (PyMongoError, ValueError) as exc:
        _log.warning("CI query failed for instance %r (%s)", instance.name, type(exc).__name__)
        return {}
    return counts
