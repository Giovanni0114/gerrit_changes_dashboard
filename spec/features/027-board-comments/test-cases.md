# Board change comments: test cases

| Case | Expected result |
| --- | --- |
| Named selector for an untracked change | Contact only the named instance and print the comments. |
| Default selector with the same number on another instance | Contact only the configured default. |
| Bare number found exactly once | Check all configured instances and fetch the unique match, regardless of tracking. |
| Bare number on two instances | Fail and report both qualified selectors, even if only one is tracked. |
| Bare number with a failed lookup and fewer than two confirmed matches | Fail and distinguish unverifiable uniqueness from no match. |
| Bare number absent from all instances | Fail with a not-found diagnostic. |
| Invalid selector, unknown instance, or missing default | Fail before issuing SSH requests. |
| Message plus inline comments on multiple patch sets and by different authors | Include every entry once, including file-level comments and multiline text. |
| Comments in both `patchSets` and `currentPatchSet` | Do not print the same current patch-set entry twice. |
| JSON success and empty discussion | Emit parseable JSON only, in text-view order, with an empty array when there are no entries. |
| SSH failure or a Gerrit JSON error record | Fail with a diagnostic on stderr and no result on stdout. |
| Existing board listing flags and change-message consumers | Preserve existing behavior; comments leave tracked changes and cache files untouched. |
