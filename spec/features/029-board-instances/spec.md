# Show effective board configuration

`gcd board --config` shows the settings the TUI would load from the selected
TOML file. Include the selected config path, resolved state paths, defaults,
effective instance settings in config order, and settings for enabled plugins.
Show the default instance. Redact credentials and plugin values without a
public setting definition in Rich and JSON output.
Read config locally without querying Gerrit, connecting to a TUI, or reading the
tracked changes or cache files.

Use `gcd -c FILE board --config` to inspect a different config file. The view
accepts `--json`. It does not accept a row index, `--reload`, `-s`, or `--comments`.
