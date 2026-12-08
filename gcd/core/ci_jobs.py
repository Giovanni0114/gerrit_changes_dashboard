import pymongo
from pymongo.errors import PyMongoError

from gcd.core.logs import app_logger
from gcd.core.models import GerritInstance

_log = app_logger()


def running_job_counts(instance: GerritInstance, patchsets: dict[int, int]) -> dict[int, int]:
    """Count running job reports for the supplied current patchset of each change."""
    if not instance.ci_mongodb_uri or not patchsets:
        return {}

    pipeline = [
        {
            "$match": {
                "job_status": "RUNNING",
                "$or": [
                    {"changenumber": number, "patchsetnr": {"$in": [patchset, str(patchset)]}}
                    for number, patchset in patchsets.items()
                ],
            }
        },
        {"$group": {"_id": "$changenumber", "count": {"$sum": 1}}},
    ]
    counts = dict.fromkeys(patchsets, 0)
    try:
        with (
            pymongo.timeout(5),
            pymongo.MongoClient(instance.ci_mongodb_uri, serverSelectionTimeoutMS=5000) as client,
            client["test_results"]["gerrit_checks_job_report"].aggregate(pipeline) as reports,
        ):
            for report in reports:
                counts[report["_id"]] = report["count"]
    except (PyMongoError, ValueError) as exc:
        _log.warning("CI query failed for instance %r (%s)", instance.name, type(exc).__name__)
        return {}
    return counts
