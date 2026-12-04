# List configured Gerrit instances: test cases

| Case | Expected result |
| --- | --- |
| Multiple configured instances | Show all names and effective SSH endpoints in config order, marking only the default. |
| Unavailable network or unusable tracked changes file | List instances using only local config. |
| `gcd --help` and `gcd board --help` without a config | Succeed and list `add`, `comments`, and `instances` on both screens. |
