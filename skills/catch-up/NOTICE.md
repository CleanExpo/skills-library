# NOTICE

Adapted from t3dotgg/tstack @ b4260d8 (MIT). Upstream skill: `catch-up` (commit b4260d887cf22bd26617cdf86847138577d46414).

Changes: never force-push and never a local merge-and-push (bring PRs current with gh pr update-branch + resign-after-update, per pr-release-gate); a DROP never closes a PR on its own authority — it marks the PR superseded and queues the close for Phill unless his request names that PR for closing; T3 Code thread calls replaced with this estate's board, handoff and receipt steps; second-vendor lane comes from lane_registry.

## Upstream license

```
MIT License

Copyright (c) 2026 Theo Browne

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```
