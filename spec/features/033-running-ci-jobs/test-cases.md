# Show running CI jobs on the dashboard: test cases

| Case | Expected result |
| --- | --- |
| No MongoDB URI | No CI column. |
| URI on one instance | CI is the rightmost column; other instances' cells are blank. |
| Reports for several patchsets and statuses | Count `RUNNING` jobs and `COMPLETED` jobs with error logs on the Gerrit current patchset. Multiple errors in a report count once. |
| Current patchset has no reports | Show `0/0/0`, even if an older patchset has job results. |
| Failed job is retriggered on the same patchset | Show `0/0/1`, then `0/1/0` while the newer build runs, then `1/0/0` if it succeeds. An update to the old build does not change the result. |
| Completed report contains both success and error entries | Count one failure and no passes. A report with neither entry is omitted. |
| 1 passed, 99 running, and 100 failed jobs | Show `1/99/…`; the first count is green and the last is red. |
| MongoDB query fails | Leave CI blank; Gerrit data is still refreshed. |
| CLI reads live CI counts | Show matching counts in the table, single-change detail, and JSON; preserve zero and use `null` in JSON for unavailable or mismatched patchsets. |
| Single-change detail has job names in its live snapshot | List latest-build names in the three `CI jobs` columns, grouped by outcome and sorted within each column. Hide the panel if the snapshot has no names, including older snapshots that only supply counts. |
| CLI reloads without a TUI | Query configured CI sources using refreshed Gerrit patchsets; leave the count unavailable on CI failure without failing the Gerrit listing. |
