# Add tracked changes from the CLI: test cases

| Case | Expected result |
| --- | --- |
| Named, default, and uniquely matching bare selectors | Resolve on the expected instances and save new entries in argument order to the TUI's tracked changes file. |
| Same number on two named instances | Store both qualified changes as separate entries. |
| Existing tracked entry or repeated selector | Preserve the entry and its state, without creating duplicates. |
| Invalid selector or absent argument | Exit with a usage error, without a write. |
| Unknown instance, missing change, ambiguity, or SSH error | Report the failing selector on stderr without saving any of the batch. |
| Failure replacing the tracked changes file | Keep the prior file intact and exit nonzero without success output. |
| JSON and default output | Both show the instance, change number, and tracking result. JSON also includes the change URL. |
