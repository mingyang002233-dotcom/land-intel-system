#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

echo "LAND nightly PR gate"
echo "root: $ROOT"
echo

if ! command -v gh >/dev/null 2>&1; then
  echo "[FAIL] gh is not installed or not in PATH" >&2
  exit 1
fi

echo "[INFO] gh version"
gh --version | sed -n '1p'

echo
echo "[INFO] gh auth status"
gh auth status

echo
echo "[INFO] repository"
gh repo view --json nameWithOwner,defaultBranchRef,isPrivate

echo
echo "[INFO] open PRs"
gh pr list --state open --json number,title,headRefName,isDraft

echo
echo "[INFO] git status"
git status --short

echo
echo "[INFO] Python compile"
python3 -m py_compile $(git ls-files '*.py')

echo
echo "[INFO] smoke test"
python3 scripts/smoke_test.py

echo
echo "[INFO] secret pattern scan"
legacy_marker="LandIntel""2026"
secret_pattern="(ghp_|github_pat_|xox[baprs]-|BEGIN (RSA|OPENSSH|PRIVATE) KEY|${legacy_marker})"
if rg -n "$secret_pattern" . \
  --glob '!docs/**' \
  --glob '!README.md' \
  --glob '!scripts/nightly_pr_gate.sh'; then
  echo "[FAIL] possible secret-like pattern found" >&2
  exit 1
fi

echo
echo "[PASS] nightly PR gate"
