import json
import shlex
from collections.abc import Callable, Iterable
from typing import Literal

from gcd.core.logs import ssh_logger
from gcd.core.models import ApprovalEntry, CommentQueryResult, CommentRecord, GerritInstance, TrackedChange

from .ssh import SSHCommunication

_log = ssh_logger()

GerritReviewSubcommand = Literal["abandon", "code-review", "label", "message", "rebase", "restore", "submit"]
JsonRecord = dict[str, object]


class GerritQueryError(RuntimeError):
    """The server did not return a usable result for the query."""


def _parse_int(value: object) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return None


def _approval_voter_id(voter: dict) -> str | None:
    for key in ("_account_id", "username", "email"):
        if value := voter.get(key):
            return f"{key}:{value}"
    return None


def apply_gerrit_change(ch: TrackedChange, data: dict) -> None:
    """Update the Gerrit fields of a tracked change from a successful query."""
    ch.subject = data.get("subject")
    ch.project = data.get("project")
    owner = data.get("owner")
    ch.owner = owner.copy() if isinstance(owner, dict) else None
    ch.url = data.get("url")
    ch.updated_at = _parse_int(data.get("lastUpdated"))

    patch_set = data.get("currentPatchSet") or {}
    ch.current_revision = patch_set.get("revision")
    patchset_number = patch_set.get("number")
    try:
        ch.current_patchset_number = int(patchset_number) if patchset_number is not None else None
    except (TypeError, ValueError, OverflowError):
        ch.current_patchset_number = None
    ch.approvals = []
    for approval in patch_set.get("approvals") or []:
        voter = approval.get("by") or {}
        ch.approvals.append(
            ApprovalEntry(
                label=approval.get("type", "?"),
                value=approval.get("value", ""),
                by=voter.get("name", ""),
                voter_id=_approval_voter_id(voter),
            )
        )
    ch.submitted = data.get("status") == "MERGED" or any(approval.is_submitted() for approval in ch.approvals)
    ch.abandoned = data.get("status") == "ABANDONED"
    ch.is_wip = bool(data.get("wip", False))


def _base_ssh_cmd(instance: GerritInstance) -> list[str]:
    return ["ssh", "-x", "-p", str(instance.port), instance.host, "gerrit"]


def _base_ssh_review_cmd(
    instance: GerritInstance,
    revision: str,
    review_subcommand: GerritReviewSubcommand,
) -> list[str]:
    return [*_base_ssh_cmd(instance), "review", revision, f"--{review_subcommand}"]


def _base_ssh_query_cmd(instance: GerritInstance) -> list[str]:
    return [*_base_ssh_cmd(instance), "query", "--format=json", "--current-patch-set"]


def _quote_gerrit_argument(value: str) -> str:
    return shlex.quote(value)


class GerritCommunication:
    def __init__(self, on_request_start: Callable[[], None] | None = None) -> None:
        self.ssh_communication = SSHCommunication(on_request_start)

    @property
    def ssh_request_count(self) -> int:
        return self.ssh_communication.request_count.value()

    @property
    def ssh_busy(self) -> bool:
        return self.ssh_communication.in_flight.value() > 0

    def _query(self, instance: GerritInstance, *query_args: str, include_stats: bool = False) -> list[JsonRecord]:
        base_cmd = _base_ssh_query_cmd(instance)
        cmd = [*base_cmd, *query_args]

        result = self.ssh_communication.execute_ssh_request(cmd)

        if not result.ok() or result.data is None:
            return [{"error": result.msg}]

        # Gerrit delimits JSON records with LF; other Unicode line separators can occur inside strings.
        lines = result.data.split("\n")
        changes: list[JsonRecord] = []

        for line in lines:
            if not line.strip():
                continue
            try:
                decoded = json.loads(line)
            except json.JSONDecodeError as ex:
                changes.append({"error": str(ex)})
                continue

            if not isinstance(decoded, dict):
                changes.append({"error": "Expected JSON object"})
                continue

            obj: JsonRecord = {}
            for key, value in decoded.items():
                if not isinstance(key, str):
                    changes.append({"error": "Expected string JSON object keys"})
                    break
                obj[key] = value
            else:
                if obj.get("type") == "stats":
                    _log.info(f"ssh gerrit query stats: {obj}")
                    if not include_stats:
                        continue
                changes.append(obj)

        return changes

    def _review(self, instance: GerritInstance, subcommand: GerritReviewSubcommand, revision: str, *args: str) -> dict:
        base_cmd = _base_ssh_review_cmd(instance, revision, subcommand)
        cmd = [*base_cmd, *args]

        result = self.ssh_communication.execute_ssh_request(cmd)

        if result.ok():
            return {"success": True}

        if result.msg:
            err_lines = result.msg.splitlines()
            err_lines = [line for line in err_lines if line.startswith("error: ")]
            for line in err_lines:
                return {"error": line.removeprefix("error: ")}

        return {"error": "Fatal: error occurred but no error message was collected"}

    def review_set_label(self, instance: GerritInstance, revision: str, label: str, value: str) -> dict:
        return self._review(instance, "label", revision, f"{label}={value}")

    def review_set_automerge(self, instance: GerritInstance, revision: str) -> dict:
        return self.review_set_label(instance, revision, "Automerge", "+1")

    def review_abandon(self, instance: GerritInstance, revision: str) -> dict:
        return self._review(instance, "abandon", revision)

    def review_restore(self, instance: GerritInstance, revision: str) -> dict:
        return self._review(instance, "restore", revision)

    def review_submit(self, instance: GerritInstance, revision: str) -> dict:
        return self._review(instance, "submit", revision)

    def review_rebase(self, instance: GerritInstance, revision: str) -> dict:
        return self._review(instance, "rebase", revision)

    def review_message(self, instance: GerritInstance, revision: str, message: str) -> dict:
        return self._review(instance, "message", revision, _quote_gerrit_argument(message))

    def review_code_review(self, instance: GerritInstance, revision: str, score: int) -> dict:
        return self._review(instance, "code-review", revision, str(score))

    def query_change(self, instance: GerritInstance, change_id: str) -> dict:
        if changes := self._query(instance, f"change:{change_id}"):
            return next(iter(changes))

        return {"error": "Change not found"}

    def query_changes(
        self, instance: GerritInstance, change_ids: Iterable[str], *, chunk_size: int = 40
    ) -> dict[str, JsonRecord]:
        """Query multiple changes on one instance in chunked OR expressions."""
        if chunk_size < 1:
            raise ValueError("chunk_size must be at least 1")

        unique_ids = list(dict.fromkeys(str(cid) for cid in change_ids))
        if not unique_ids:
            return {}

        results: dict[str, JsonRecord] = {}
        for start in range(0, len(unique_ids), chunk_size):
            chunk = unique_ids[start : start + chunk_size]
            query = " OR ".join(f"change:{cid}" for cid in chunk)
            records = self._query(instance, "--", _quote_gerrit_argument(query), include_stats=True)

            error_msg: str | None = None
            for record in records:
                if "error" in record:
                    error_msg = str(record["error"] or "SSH query failed")
                    break
                if record.get("type") == "error":
                    error_msg = str(record.get("message") or "Gerrit query failed")
                    break

            if error_msg is None and any(
                record.get("type") == "stats" and record.get("moreChanges") for record in records
            ):
                error_msg = "Gerrit returned an incomplete query response"

            if error_msg is not None:
                for cid in chunk:
                    results[cid] = {"error": error_msg}
                continue

            chunk_set = set(chunk)
            for record in records:
                number = record.get("number")
                key = str(number) if number is not None else None
                if key is not None and key in chunk_set:
                    results[key] = record

            for cid in chunk:
                if cid not in results:
                    results[cid] = {"error": "Change not found"}

        return results

    def lookup_change_by_number(
        self, instance: GerritInstance, number: int, *, include_comments: bool = False
    ) -> JsonRecord | None:
        flags = ("--comments", "--patch-sets") if include_comments else ()
        return self._lookup_change_by_number(instance, number, *flags, f"change:{number}")

    def lookup_submittable_revision(self, instance: GerritInstance, number: int) -> str | None:
        query = _quote_gerrit_argument(f"change:{number} is:submittable")
        record = self._lookup_change_by_number(instance, number, "--", query)
        if record is None:
            return None

        patchset = record.get("currentPatchSet")
        revision = patchset.get("revision") if isinstance(patchset, dict) else None
        if not isinstance(revision, str) or not revision.strip():
            raise GerritQueryError(f"Gerrit did not return the current revision for change {number}")
        return revision

    def _lookup_change_by_number(self, instance: GerritInstance, number: int, *query_args: str) -> JsonRecord | None:
        try:
            records = self._query(instance, *query_args, include_stats=True)
        except (OSError, UnicodeDecodeError) as ex:
            raise GerritQueryError(str(ex)) from ex

        for record in records:
            if "error" in record:
                raise GerritQueryError(str(record["error"] or "SSH query failed"))
            if record.get("type") == "error":
                raise GerritQueryError(str(record.get("message") or "Gerrit query failed"))

        stats = records.pop() if records and records[-1].get("type") == "stats" else {}
        row_count = stats.get("rowCount")
        if type(row_count) is not int or row_count != len(records) or stats.get("moreChanges"):
            raise GerritQueryError(f"Gerrit returned an incomplete query response for change {number}")

        if not records:
            return None
        if len(records) != 1:
            raise GerritQueryError(f"Gerrit returned multiple results for change {number}")

        record = records[0]
        returned_number = record.get("number")
        if str(returned_number) != str(number):
            raise GerritQueryError(f"Gerrit returned change number {returned_number!r} for change {number}")
        return record

    def query_change_comments(self, instance: GerritInstance, change_id: str) -> CommentQueryResult:
        changes = self._query(instance, change_id, "--comments")

        if not changes:
            return {"error": "Change not found"}

        change = next(iter(changes))

        comments = change.get("comments")
        if not isinstance(comments, list):
            return {"error": "Could not get comments"}

        comment_records: list[CommentRecord] = []
        for comment in comments:
            if not isinstance(comment, dict):
                return {"error": "Could not get comments"}

            record: CommentRecord = {}
            for key, value in comment.items():
                if not isinstance(key, str):
                    return {"error": "Could not get comments"}
                record[key] = value
            comment_records.append(record)

        return comment_records

    def query_open_changes(self, instance: GerritInstance) -> list[JsonRecord]:
        return self._query(instance, f"owner:{instance.email}", "is:open")

    def query_operators(self, instance: GerritInstance, operators: list[str]) -> list[JsonRecord]:
        if not operators:
            return self._query(instance)
        return self._query(instance, "--", _quote_gerrit_argument(" ".join(operators)))
