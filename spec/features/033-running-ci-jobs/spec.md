# Show running CI jobs on the dashboard

An optional `ci_mongodb_uri` in `[instance.<name>]` enables a two-character
`CI` column to the right of Approvals in all TUI layouts. Hide it if no
instance has a URI. Query `test_results.gerrit_checks_job_report` for each
configured instance during the background refresh. Count only reports whose
`changenumber` and `patchsetnr` match the change and its current Gerrit
patchset, and whose `job_status` is exactly `RUNNING`.

Display `0` for a successful query with no matches, the count up to `99`, and
`…` for larger counts. Leave the cell blank when a count is unavailable,
including for unconfigured instances, disabled or deleted rows, and failed
queries. The dashboard uses the patchset from its normal Gerrit refresh and
cache. Do not persist counts or log MongoDB credentials. Gerrit refresh and
rendering continue if MongoDB is unavailable.

`gcd board` displays a compact `CI` column with the same count and formatting.
It reads the latest live TUI snapshot and uses a count only when the instance,
change number, and current patchset match. `gcd board '#N'` displays the full
count in Change details, using the selected TUI row's snapshot. Both JSON
forms expose `ci_running_jobs` as an integer or `null` when unavailable.

`gcd board --reload` uses the refreshed Gerrit patchsets to query configured
CI sources directly, even without a TUI. Other board invocations do not query
MongoDB. Unavailable CI data does not change the board command's exit status.
