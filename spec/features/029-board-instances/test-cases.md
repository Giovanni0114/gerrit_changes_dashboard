# Show effective board configuration: test cases

| Case | Expected result |
| --- | --- |
| Multiple configured instances | Show all names and effective SSH endpoints in config order, marking only the default. |
| Unavailable network or unusable tracked changes file | List instances using only local config. |
| Config with HTTP, MongoDB, and plugin credentials | Rich and JSON show effective settings and hide credentials. |
| Config selected through a symlink | Report the selected path and the state paths that the TUI would load with it. |
| `gcd board --help` without a config | Succeed and show `--config`, `--json`, and the row options. |
