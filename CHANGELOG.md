# Changelog

## 1.1.0

- Added `--summary-md NEW_FILE.md` to `demo`, `check` and `collect`: writes an escaped GitHub Step Summary Markdown table outside `--out` without overwriting any existing file or symlink. Exit codes stay 0 for pass, 1 for drift/unknown and 2 for input/output errors; invalid summary paths abort before `--out` is published.
- Added `check --strict-fields` to reject unknown top-level and nested manifest keys (such as a misspelled `expected_asset`) as input errors (exit 2) instead of silently treating them as missing observations. Default behavior remains backward compatible.

## 1.0.0 · 2026-12-03

- Reconcile local Git status, remote main, a peeled tag, the selected workflow at one commit, and named release assets.
- Read saved evidence offline or collect from GitHub.com with an existing GitHub CLI session.
- Compare independently measured byte counts and SHA-256 digests with release metadata.
- Save deterministic JSON and standalone HTML with the observed facts and the next step for each incomplete check.
- Ship a synthetic example, a Chinese offline quickstart, a reproducible Python zipapp builder and cross-platform tests.
