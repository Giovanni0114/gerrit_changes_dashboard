# Generate shell completion for `gcd`

`gcd completion zsh` and `gcd completion bash` write shell-specific Tab
completion scripts to stdout. The scripts use the existing CLI argument
definitions to suggest commands, nested subcommands, flags, and fixed choices
such as the shell name. Completion does not look up Gerrit data or live TUI rows.

Generation works without a `gcd` config, network access, or a running TUI.
It does not edit shell startup files. Unsupported or missing shell names
produce the standard CLI argument error. `gcd completion --help` lists the
supported shells.

Add `--json` to return an object with `shell` and `script`. The default output
is the shell script so the shell can load it directly.

Enable completion with `eval "$(gcd completion zsh)"` in Zsh after `compinit`,
or `source <(gcd completion bash)` in Bash. These lines can also go in the
shell's startup file.
