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
snapshot has CI data, the `CI jobs` panel below Approvals shows the total
number of builds across all patchsets and the number on the current patchset.
List the current patchset builds in build number order in the `Job name`
and `Status` columns. Include retries as separate rows. Show
`● Running`, `✗ Complete · Failed`, or `✓ Complete · Success` for known
outcomes. Show `Complete` when the build completed with no known outcome.
An older snapshot with job names can still show them with their status. Omit
the totals in that case. Hide the panel when neither build details nor job
names are available.
Both JSON forms expose `ci_passed_jobs`, `ci_running_jobs`, and `ci_failed_jobs` as
integers or `null` when unavailable, and `ci_job_names` when available. The
counts and names still use the newest build of each job on the current
patchset. A live snapshot from an older dashboard can still supply its known
counts. Show `—` for any missing count in that case.

`gcd board --reload` uses the refreshed Gerrit patchsets to query configured
CI sources directly, even without a TUI. Other board invocations do not query
MongoDB. Unavailable CI data does not change the board command's exit status.
