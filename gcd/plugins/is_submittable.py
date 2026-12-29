from gcd.core.changes import SUBMIT_READY_NOTE
from gcd.core.gerrit import GerritQueryError
from gcd.core.models import (
    ApprovalSnapshot,
    BasePlugin,
    ChangeIdentifier,
    GerritInstance,
    TrackedChange,
    approval_snapshot,
)


def _has_negative_verification(approvals: ApprovalSnapshot) -> bool:
    for label, _, value in approvals:
        if "verified" not in label.casefold():
            continue
        try:
            if int(value) < 0:
                return True
        except ValueError:
            continue
    return False


class IsSubmittablePlugin(BasePlugin):
    name = "is_submittable"
    version = "0.0.1"

    def on_init(self) -> None:
        pass

    def on_exit(self) -> None:
        pass

    def on_activate(self, change_id: ChangeIdentifier, change: TrackedChange) -> None:
        pass

    def _matches_snapshot(
        self, change: TrackedChange, source: GerritInstance, revision: str, approvals: ApprovalSnapshot
    ) -> bool:
        instance = self.ctx.config.get_instance_by_name(source.name)
        return (
            instance is not None
            and self.name in instance.enabled_plugins
            and (instance.host, str(instance.port)) == (source.host, str(source.port))
            and self.ctx.changes.by_id(change.id) is change
            and change.is_running()
            and change.current_revision == revision
            and approval_snapshot(change.approvals) == approvals
        )

    def on_approvals_changed(
        self, change: TrackedChange, source: GerritInstance, revision: str, approvals: ApprovalSnapshot
    ) -> None:
        if _has_negative_verification(approvals):
            return

        changes = self.ctx.changes
        with changes.state_lock:
            if not self._matches_snapshot(change, source, revision, approvals):
                return

        try:
            if self.ctx.gerrit_comm.lookup_submittable_revision(source, change.number) != revision:
                return
        except GerritQueryError as error:
            self.log.warning("Submit readiness check failed for change %s: %s", change.number, error)
            return

        with changes.background_update(change) as accepted:
            if not accepted or SUBMIT_READY_NOTE in change.comments:
                return
            if self._matches_snapshot(change, source, revision, approvals):
                change.comments.append(SUBMIT_READY_NOTE)
                change.modified = True


plugin_class = IsSubmittablePlugin
