# Copy Gerrit change numbers: test cases

| Case | Expected result |
| --- | --- |
| Select one row and press Enter | Copy the Gerrit change number with no trailing newline. |
| Select multiple rows by number or with arrow keys | Copy only the selected Gerrit change numbers with a single space between them. |
| Select by tag and confirm | Copy the Gerrit change numbers from the tag selection. |
| Press `a` | Copy the Gerrit change numbers for all tracked changes. |
| Select two rows for the same change plus a change on a different instance with the same number | Copy the number twice, once for each change. |
| Select a row when no clipboard helper is available | Show a clipboard error in the status area. |
