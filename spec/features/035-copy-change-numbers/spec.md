# Copy Gerrit change numbers from the dashboard

Press `Space` then `s` to open the standard TUI index prompt. Select changes by
row number, arrow keys, or tag. Press `a` to select all tracked changes.

Copy each selected change's Gerrit number in ascending numeric order. Use one
space between numbers and no trailing newline. If the same change appears on
more than one selected row, copy its number once. If selected changes from
different instances share a number, include it once for each change.

Use the same clipboard support as `gcd board INDEX -s`. Show a status message if
the clipboard copy fails. An empty selection does not change the clipboard.
