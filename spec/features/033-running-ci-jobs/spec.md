# Show running CI jobs on the dashboard

An optional `ci_mongodb_uri` in `[instance.<name>]` enables an eight-character
`CI` column to the right of Approvals in all TUI layouts. Hide it if no
instance has a URI. Query `test_results.gerrit_checks_job_report` for each
configured instance during the background refresh. Count only reports whose
`changenumber` and `patchsetnr` match the change and its current Gerrit
patchset. A job is running if `job_status` is `RUNNING`; a job is failed if
`job_status` is `COMPLETED` and at least one log entry has category `error`.
A completed job passes if it has a `success` entry and no `error` entry.
Other statuses and completed jobs without either outcome do not count.
For each job name on that patchset, use only the highest build number
(`job_nr`), even if an older build was updated later. Select the newest build
before checking status, so a newer running or successful build replaces an
older failure. Count that report only once regardless of its log entries.

Display `passed/running/failed`, with the passed count in green and the failed
count in red. Show `0/0/0` for a successful query with no matches, and `…` for
any count above `99`.
Leave the cell blank when CI data is unavailable,
including for unconfigured instances, disabled or deleted rows, and failed
queries. The dashboard uses the patchset from its normal Gerrit refresh and
cache. Do not persist counts or log MongoDB credentials. Gerrit refresh and
rendering continue if MongoDB is unavailable.

`gcd board` displays a compact `CI` column with the same counts and formatting.
It reads the latest live TUI snapshot and uses counts only when the instance,
change number, and current patchset match. `gcd board INDEX` displays the full
counts in Change details, using the selected TUI row's snapshot. When that
snapshot has job names, a separate `CI jobs` panel below Approvals lists them
alphabetically in three columns: `Good jobs` (green), `Running jobs` (default
color), and `Failed jobs` (red). The names use the same patchset, retry, and
outcome selection as the counts. Hide the panel if there are no names to show.
Both JSON forms expose `ci_passed_jobs`, `ci_running_jobs`, and `ci_failed_jobs` as
integers or `null` when unavailable, and `ci_job_names` when available. A live snapshot from an older dashboard
can still supply its known counts; show `—` for any missing count in that case.

`gcd board --reload` uses the refreshed Gerrit patchsets to query configured
CI sources directly, even without a TUI. Other board invocations do not query
MongoDB. Unavailable CI data does not change the board command's exit status.
