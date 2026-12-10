from dataclasses import dataclass
from typing import Callable, Iterable

from rich.markup import escape

from gcd.core.models import AppContext, ChangeIdentifier, Context, Index
from gcd.core.utils import Arrow

from .context_actions import (
    activate,
    add_change,
    comment_add,
    comment_delete,
    comment_edit_last,
    comment_replace_all,
    copy_change_numbers,
    fetch_my_changes,
    handle_deletion,
    open_change,
    open_change_new_window,
    open_changes_in_editor,
    open_comment_link,
    open_comment_link_new_window,
    open_config_in_editor,
    quit_app,
    refresh,
    review_abandon_action,
    review_code_review_action,
    review_message_action,
    review_rebase_action,
    review_restore_action,
    review_submit_action,
    set_automerge,
    toggle_disable,
    toggle_layout,
    toggle_waiting,
)
from .utils import (
    InputField,
    action_index,
    code_review_hint,
    format_idx_notation,
    generate_hints,
    instances_hint,
    parse_idx_notation,
)

PROMPT_PER_LAST_KEY = {
    "a": "Add change",
    "w": "Toggle waiting",
    "d": "Toggle disabled",
    "x": "Toggle deletion",
    "o": "Open change in web UI",
    "e": "Editor",
    "c": "Comment",
    "r": "Review",
}


@dataclass(frozen=True)
class LeafAction:
    action: Callable[[AppContext, Context], None] | None
    required_inputs: list[InputField]
    label: str | None = None


# extra chars for rich index notation chars (, - space).
_IDX_EXTRA = frozenset({",", "-", " "})


def input_idx_factory(add_special_chars: set[str] | None = None) -> InputField:
    spec_chars = {"a"}
    if add_special_chars:
        spec_chars.update(add_special_chars)

    return InputField("idx", frozenset(spec_chars), True, _IDX_EXTRA)


TEXT_FIELD = InputField("text")
MESSAGE_FIELD = InputField("message")
COMMENT_IDX_FIELD = InputField("comment_idx", frozenset({"a", "t"}))
CONFIRM_FIELD = InputField("confirm", frozenset({"y", "n"}))
TAG_PREVIEW_FIELD = InputField("preview")
SCORE_FIELD = InputField(
    "score", digits_only=True, extra_chars=frozenset({"+", "-"}), special_hint_func=code_review_hint
)

NUMBER_FIELD = InputField("number", digits_only=True)
INSTANCE_FIELD = InputField("instance", special_hint_func=instances_hint)

TOP_LEVEL_ACTIONS = {
    " ": LeafAction(None, [], "Changes actions"),
    "r": LeafAction(refresh, [], "Refresh"),
    "q": LeafAction(quit_app, [], "Quit"),
    "f": LeafAction(fetch_my_changes, [], "Fetch"),
    "a": LeafAction(add_change, [NUMBER_FIELD, INSTANCE_FIELD], "Add change"),
    "e": LeafAction(None, [], "Editor"),
    "<tab>": LeafAction(toggle_layout, [], "Toggle layout"),
}

# --- Comment sub-actions ---
COMMENT_ACTIONS: dict[str, LeafAction] = {
    "a": LeafAction(comment_add, [input_idx_factory(), TEXT_FIELD], "add"),
    "A": LeafAction(comment_replace_all, [input_idx_factory(), TEXT_FIELD], "replace all"),
    "e": LeafAction(comment_edit_last, [input_idx_factory(), TEXT_FIELD], "edit last"),
    "d": LeafAction(comment_delete, [input_idx_factory(), COMMENT_IDX_FIELD], "delete"),
    "o": LeafAction(open_comment_link, [input_idx_factory(), COMMENT_IDX_FIELD], "open link"),
    "O": LeafAction(
        open_comment_link_new_window,
        [input_idx_factory(), COMMENT_IDX_FIELD],
        "open link (new window)",
    ),
}

# --- Review sub-actions ---
REVIEW_ACTIONS: dict[str, LeafAction] = {
    "a": LeafAction(review_abandon_action, [input_idx_factory(), CONFIRM_FIELD], "abandon"),
    "b": LeafAction(review_rebase_action, [input_idx_factory()], "rebase"),
    "R": LeafAction(review_restore_action, [input_idx_factory()], "restore"),
    "c": LeafAction(review_code_review_action, [input_idx_factory(), SCORE_FIELD], "code-review"),
    "p": LeafAction(review_message_action, [input_idx_factory(), MESSAGE_FIELD], "publish message"),
    "s": LeafAction(review_submit_action, [input_idx_factory(), CONFIRM_FIELD], "submit"),
    "m": LeafAction(set_automerge, [input_idx_factory()], "automerge"),
}


LEADER_ACTIONS: dict[str, LeafAction] = {
    "w": LeafAction(toggle_waiting, [input_idx_factory()], "Toggle waiting"),
    "d": LeafAction(toggle_disable, [input_idx_factory()], "Toggle disabled"),
    "x": LeafAction(handle_deletion, [input_idx_factory({"x", "a", "s"})], "Toggle deletion"),
    "o": LeafAction(open_change, [input_idx_factory()], "Open change"),
    "O": LeafAction(open_change_new_window, [input_idx_factory()], "Open change (new window)"),
    "s": LeafAction(copy_change_numbers, [input_idx_factory()], "Copy change numbers"),
    "a": LeafAction(activate, [input_idx_factory()], "Activate"),
    "c": LeafAction(None, [], "Comment"),  # submenu
    "r": LeafAction(None, [], "Review"),  # submenu
}

EDITOR_ACTIONS: dict[str, LeafAction] = {
    "c": LeafAction(open_config_in_editor, [], "config"),
    "a": LeafAction(open_changes_in_editor, [], "changes"),
}


def key_allowed_in_sequence(key: str, sequence: Iterable[str]) -> bool:
    if key == "<enter>":
        return True

    match sequence:
        case []:
            return key in TOP_LEVEL_ACTIONS
        case [" "]:
            return key in LEADER_ACTIONS
        case ["e"]:
            return key in EDITOR_ACTIONS
        case [" ", "r"]:
            return key in REVIEW_ACTIONS
        case [" ", "c"]:
            return key in COMMENT_ACTIONS

    return False


def match_action(sequence: list[str]) -> LeafAction | None:
    if not sequence:
        return None

    match sequence:
        case [key]:
            return TOP_LEVEL_ACTIONS.get(key, None)
        case ["e", key]:
            return EDITOR_ACTIONS.get(key, None)
        case [" ", key]:
            return LEADER_ACTIONS.get(key, None)
        case [" ", "c", key]:
            return COMMENT_ACTIONS.get(key, None)
        case [" ", "r", key]:
            return REVIEW_ACTIONS.get(key, None)
    return None


class InputHandler:
    def __init__(self, app_ctx: AppContext):
        self.app_context = app_ctx

        self.sequence: list[str] = []
        self.input: str | None = None
        self.current_field: InputField | None = None
        self.context = Context()
        self.current_action: LeafAction | None = None
        self.current_index: Index | None = None
        self.cursor: int | None = None
        self.tags_rotation: list[str] = []

    def hints(self) -> str:
        """Return keyboard shortcut hints for the current input state."""
        match self.sequence:
            case []:
                return generate_hints(TOP_LEVEL_ACTIONS)
            case ["e"]:
                return generate_hints(EDITOR_ACTIONS)
            case [" "]:
                return generate_hints(LEADER_ACTIONS)
            case [" ", "c"]:
                return generate_hints(COMMENT_ACTIONS)
            case [" ", "r"]:
                return generate_hints(REVIEW_ACTIONS)
        return ""

    def prompt(self) -> str:
        if len(self.sequence) == 0:
            return ""

        if self.input is not None and self.current_field is not None:
            if self.current_action and self.current_action.label:
                hint = self.current_action.label
            else:
                hint = PROMPT_PER_LAST_KEY.get(self.sequence[-1], "")

            if selected := self.selected_change_ids():
                hidden = len(selected - self.app_context.changes.visible_ids())
                count = f"{len(selected)} selected" + (f", {hidden} hidden" if hidden else "")
                hint += f": {escape(self.context['idx'])} ({count})"
                if self.current_field is TAG_PREVIEW_FIELD:
                    return hint + " (Enter=apply, Esc=cancel)"

            special_hint = ""
            if special := self.current_field.special_chars:
                special_hint = f" [{' / '.join(sorted(special))}]"
            elif self.current_field.special_hint_func is not None:
                func_hint = self.current_field.special_hint_func(self.app_context)
                special_hint += f"({func_hint})"

            if self._is_tag_input():
                special_hint += " (Tab=complete tag)"
            elif self._is_idx_input() and not self.input:
                special_hint += " (type #tag)"

            hint += f": {self.current_field.name}: {escape(self.input)}_{special_hint} [ESC=cancel]"
            if self.cursor is not None:
                hint += " [↑↓ move, space select]"
            return hint

        return PROMPT_PER_LAST_KEY.get(self.sequence[-1], "")

    def handle_key(self, key: str | Arrow) -> None:
        if isinstance(key, Arrow):
            self._move_cursor(key)
            return

        if key == "<esc>":
            self.reset()
            return

        if self.input is not None:
            if self._handle_cursor_key(key):
                return
            tag_submitted = self._is_tag_input() and key == "<enter>"
            completed = self._handle_input(key)
            if completed:
                self.cursor = None
                self._try_execute(preview_tag=tag_submitted)
            elif self.current_field and self.current_field.name == "idx":
                self.current_index = parse_idx_notation(self.input or "")
            return

        if not key_allowed_in_sequence(key, self.sequence):
            self.app_context.status_msg = f"key not allowed in sequence : {key} {self.sequence}"
            return

        if key == "<enter>":
            if not self.sequence:
                return
        else:
            self.sequence.append(key)

        self._try_execute()

    def _is_idx_input(self) -> bool:
        return self.input is not None and self.current_field is not None and self.current_field.name == "idx"

    def _is_tag_input(self) -> bool:
        return self._is_idx_input() and (self.input or "").startswith("#")

    def _move_cursor(self, key: Arrow) -> None:
        if key not in (Arrow.UP, Arrow.DOWN) or not self._is_idx_input() or self._is_tag_input():
            return

        rows = self.app_context.changes.visible_count()
        if rows == 0:
            return

        if self.cursor is None:
            self.cursor = 1
            return

        step = 1 if key is Arrow.DOWN else -1
        self.cursor = (min(self.cursor, rows) - 1 + step) % rows + 1

    def _handle_cursor_key(self, key: str) -> bool:
        """Handle keys with cursor-specific meaning. Returns True if the key was consumed."""
        if self.cursor is None or not self._is_idx_input():
            return False

        raw = self.input or ""

        if key == "<enter>" and not raw.strip():
            self.input = str(self.cursor)
            self.current_index = parse_idx_notation(self.input)
            return False

        if key != " ":
            return False

        selected: set[int] = set()
        if raw.strip():
            parsed = parse_idx_notation(raw)
            if parsed is None:
                self.app_context.status_msg = f"[red]Invalid idx: {raw}[/red]"
                return True
            selected = set(parsed.values)

        self.input = format_idx_notation(selected ^ {self.cursor})
        self.current_index = parse_idx_notation(self.input)
        return True

    def _try_execute(self, preview_tag: bool = False) -> None:
        """Execute action if all fields collected, otherwise prompt for the next field."""
        if not self.sequence:
            return

        action = self.current_action or match_action(self.sequence)

        # No match yet or submenu marker — wait for more input.
        if action is None or action.action is None:
            return

        self.current_action = action

        for required_field in action.required_inputs:
            if required_field.name in self.context:
                continue

            prefill = self._prefill_for_field(action, required_field)
            if prefill is None:
                return
            self.input = prefill
            self.current_field = required_field
            return

        if preview_tag:
            self.input = ""
            self.current_field = TAG_PREVIEW_FIELD
            return

        action.action(self.app_context, self.context)
        self.reset()

    def _prefill_for_field(self, action: LeafAction, field: InputField) -> str | None:
        if action.action is comment_edit_last and field.name == "text":
            idx = action_index(self.context)

            if idx is None or not idx.single():
                self.app_context.status_msg = f"[red]Invalid idx: {idx}[/red]"
                self.reset()
                return None

            last = self.app_context.last_comment(idx)

            if last is None:
                self.app_context.status_msg = "[red]No comments to edit[/red]"
                self.reset()
                return None

            return last
        return ""

    def reset(self) -> None:
        self.input = None
        self.current_field = None
        self.sequence = []
        self.tags_rotation = []
        self.context = Context()
        self.current_action = None
        self.current_index = None
        self.cursor = None

    def _handle_input(self, key: str) -> bool:
        """Process a key while in input mode. Returns True if the field is now complete."""
        assert self.current_field is not None
        assert self.input is not None

        if key == "<enter>":
            if self._is_tag_input():
                selected = frozenset(
                    ch.id for ch in self.app_context.changes.get_all() if self.input in ch.tag_comments
                )
                if self.input == "#" or not selected:
                    self.app_context.status_msg = f"[red]No changes with tag: {escape(self.input)}[/red]"
                    return False
                self.context.selected_index = Index(frozenset(), change_ids=selected)
                self.app_context.status_msg = ""
            self.context[self.current_field.name] = self.input
            self.input = None
            self.current_field = None
            self.tags_rotation = []
            return True

        if self.current_field is TAG_PREVIEW_FIELD:
            return False

        if key == "<bs>":
            self.tags_rotation = []
            self.input = self.input[:-1]
            return False

        if key == "<tab>" and self.input.startswith("#") and (self._is_idx_input() or self.current_field is TEXT_FIELD):
            if not self.tags_rotation:
                changes = self.app_context.changes
                candidates = changes.get_all_tag_comments() - {"#"} if self._is_idx_input() else changes.get_all_tags()
                self.tags_rotation = sorted(tag for tag in candidates if tag.startswith(self.input))
            else:
                self.tags_rotation = [*self.tags_rotation[1:], self.tags_rotation[0]]

            if self.tags_rotation:
                self.input = self.tags_rotation[0]

            return False

        if key == "<tab>" and self.current_field.name == MESSAGE_FIELD.name:
            return False

        if self._is_idx_input() and key == "#" and not self.input:
            self.input = key
            self.cursor = None
            return False

        if self._is_tag_input():
            if len(key) == 1:
                self.tags_rotation = []
                self.input += key
            return False

        if key in self.current_field.special_chars:
            self.context[self.current_field.name] = key
            self.input = None
            self.current_field = None
            return True

        if self.current_field.digits_only and not key.isdigit() and key not in self.current_field.extra_chars:
            return False

        self.tags_rotation = []
        self.input += key
        return False

    def selected_change_ids(self) -> frozenset[ChangeIdentifier]:
        if self.context.selected_index is None:
            return frozenset()
        return self.context.selected_index.change_ids

    def selected_rows(self) -> frozenset[int]:
        if not self.current_index:
            return frozenset()

        return self.current_index.values
