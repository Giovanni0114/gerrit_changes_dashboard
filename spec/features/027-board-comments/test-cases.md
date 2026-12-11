# Board change comments: test cases

| Case | Expected result |
| --- | --- |
| Two instances have the same Gerrit change number | Contact only the instance from the requested TUI row. |
| The CLI selects a config with a different SSH endpoint for the same row instance | Return details with an error and do not contact either server. |
| A bare Gerrit number does not have a matching TUI index | Report an unassigned row and make no SSH request. |
| Message and inline comments from several patch sets and authors | `--comments` shows current patch-set inline comments and messages with the matching prefix. `--comments-all` shows each comment once. Keep file, line, and multiline text. |
| A message has no patch-set prefix | Exclude it from `--comments` and include it with `--comments-all`. |
| Current patch set is missing but comments exist | `--comments` reports an error. |
| Both comment flags, or either flag without an index | Report a usage error. |
| JSON success and empty discussion | Include `gerrit_comments` in display order. Use an empty array if there are no comments. |
| SSH, Gerrit, or response error | Return details with `gerrit_comments_error` in JSON. Write a diagnostic on stderr and exit nonzero. |
| Combine `-s` and `--comments` | Copy the Gerrit number and read the comments for the same row. |
