from dataclasses import dataclass

import pymongo
from pymongo.errors import PyMongoError

from gcd.core.logs import app_logger
from gcd.core.models import GerritInstance

_log = app_logger()


@dataclass(frozen=True)
class CiJobCounts:
    passed: int
    running: int
    failed: int


def ci_job_counts(instance: GerritInstance, patchsets: dict[int, int]) -> dict[int, CiJobCounts]:
    """Count running and failed jobs using only the newest build of each job."""
    if not instance.ci_mongodb_uri or not patchsets:
        return {}

    current_patchsets = [
        {"changenumber": number, "patchsetnr": {"$in": [patchset, str(patchset)]}}
        for number, patchset in patchsets.items()
    ]
    pipeline = [
        {"$match": {"$or": current_patchsets}},
        # Build numbers identify retries. An older build can still receive log updates.
        {"$sort": {"job_nr": -1, "updated_on": -1, "_id": -1}},
        {
            "$group": {
                "_id": {"change": "$changenumber", "job": {"$ifNull": ["$job_name", "$_id"]}},
                "job_status": {"$first": "$job_status"},
                "log_categories": {"$first": {"$ifNull": ["$logs.category", []]}},
            }
        },
        {
            "$set": {
                "outcome": {
                    "$switch": {
                        "branches": [
                            {"case": {"$eq": ["$job_status", "RUNNING"]}, "then": "running"},
                            {"case": {"$ne": ["$job_status", "COMPLETED"]}, "then": None},
                            {"case": {"$in": ["error", "$log_categories"]}, "then": "failed"},
                            {"case": {"$in": ["success", "$log_categories"]}, "then": "passed"},
                        ],
                        "default": None,
                    }
                }
            }
        },
        {
            "$group": {
                "_id": "$_id.change",
                **{
                    outcome: {"$sum": {"$cond": [{"$eq": ["$outcome", outcome]}, 1, 0]}}
                    for outcome in ("passed", "running", "failed")
                },
            }
        },
    ]
    counts = dict.fromkeys(patchsets, CiJobCounts(0, 0, 0))
    try:
        with (
            pymongo.timeout(5),
            pymongo.MongoClient(instance.ci_mongodb_uri, serverSelectionTimeoutMS=5000) as client,
            client["test_results"]["gerrit_checks_job_report"].aggregate(pipeline) as reports,
        ):
            for report in reports:
                counts[report["_id"]] = CiJobCounts(report["passed"], report["running"], report["failed"])
    except (PyMongoError, ValueError) as exc:
        _log.warning("CI query failed for instance %r (%s)", instance.name, type(exc).__name__)
        return {}
    return counts
