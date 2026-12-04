# List configured Gerrit instances

`gcd board instances` lists the configured Gerrit instances in config order. For
each instance, display its name, SSH host, and effective SSH port. Mark the
default instance, which is the one selected by `:number` in a board command.
Read the selected configuration locally, without querying Gerrit or accessing
the board's tracked changes or cache.

`gcd board --help` lists all board subcommands with descriptions. Top-level
`gcd --help` names those subcommands in the description of `board`. Neither help
screen requires a config file. Board listing options apply only to the listing.
