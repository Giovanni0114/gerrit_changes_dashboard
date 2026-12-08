# Select dashboard changes by tag

Typing `#` in an empty TUI change index prompt starts a tag selector. The input
is a single literal dashboard tag, with no numeric index lists, ranges, or
wildcards mixed in. Tab completes the first case-sensitive prefix match in the
same sorted order as comment completion; repeated Tab presses cycle through
the individual matching tags. Backspace can return the prompt to numeric input.

Enter selects every tracked change with the exact tag, including changes with
other tags. If nothing matches, the index prompt stays open for correction.
Highlight the visible selected rows and show the total and any hidden count.
Keep the selection by Gerrit instance and change number through redraws and
follow-up prompts. Hidden changes are included in the operation.

If the action has another prompt, proceed to it with the selection highlighted.
Otherwise, show the selection and wait for a second Enter to apply. Escape
cancels in either case. Existing action-specific constraints still apply.
