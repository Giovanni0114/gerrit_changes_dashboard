# Generate shell completion for `gcd`: test cases

| Case | Expected result |
| --- | --- |
| Generate a script for Bash or Zsh with no `gcd` config | Exit 0 and emit only a script loadable by the selected shell. |
| Complete `gcd bo`, `gcd board com`, or `gcd board comments --j` | Offer `board`, `comments`, or `--json`, respectively. |
| Complete `gcd completion z` | Offer `zsh`. |
| Generate for an unsupported shell or omit the shell | Exit 2 with an argument error. |
