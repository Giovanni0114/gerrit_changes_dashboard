# Show running CI jobs on the dashboard: test cases

| Case | Expected result |
| --- | --- |
| No MongoDB URI | No CI column. |
| URI on one instance | CI is the rightmost column; other instances' cells are blank. |
| Reports for several patchsets and statuses | Count only `RUNNING` reports for the Gerrit current patchset. |
| Current patchset has no reports | Show `0`, even if an older patchset has running jobs. |
| 99 or 100 running jobs | Show `99` or `…`, respectively. |
| MongoDB query fails | Leave CI blank; Gerrit data is still refreshed. |
| CLI reads live CI counts | Show matching counts in the table, single-change detail, and JSON; preserve zero and use `null` in JSON for unavailable or mismatched patchsets. |
| CLI reloads without a TUI | Query configured CI sources using refreshed Gerrit patchsets; leave the count unavailable on CI failure without failing the Gerrit listing. |
