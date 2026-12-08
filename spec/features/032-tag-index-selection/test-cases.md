# Select dashboard changes by tag: test cases

| Case | Expected result |
| --- | --- |
| Type `#` after a row number | Keep numeric selection active. |
| Tab on a matching prefix | Complete to an individual tag, cycling and wrapping on repeated Tab presses. |
| Unknown tag, bare `#`, or a mixed selector | Keep the index prompt open and take no action. |
| Exact tag appears on several changes | Highlight visible matches, including changes with other tags; exclude prefix-only matches. |
| A matching change is hidden by the layout | Count it as hidden and include it when applying the action. |
| A redraw changes row indices | Keep the original changes selected. |
| Action requires another input | Keep the selection highlighted while taking the input. Escape cancels. |
| Index is the final input | Render the preview before consuming a queued second Enter. Enter applies; Escape cancels. |
