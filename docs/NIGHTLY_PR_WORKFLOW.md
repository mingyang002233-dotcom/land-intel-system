# Nightly PR Workflow

This repository uses GitHub pull requests as the gate for nightly or automated
code cleanup. Nightly work must not write formal master data, send LINE, or
commit local private databases.

## Clean Local Entry

Use this clean read-only main worktree for orientation:

```bash
cd /Users/xiaomingyang/projects/land-intel-system-main-clean
git fetch origin main
```

The older working tree at `/Users/xiaomingyang/projects/land-intel-system` may
contain preserved local changes. Do not reset it unless the user explicitly asks.

## Required Flow

1. Start from current `origin/main`.
2. Create a branch with the `codex/` prefix.
3. Keep the change scoped to one purpose.
4. Run `scripts/nightly_pr_gate.sh`.
5. Push the branch and open a draft PR.
6. Wait for GitHub Actions `smoke` to pass.
7. Merge only after checks pass.

## Data Boundary

Do not include these in PRs:

- `.env`, tokens, local settings, or credentials
- `data/database/`, `database/*.db`, `db/*.db`
- `mobile_web/*.db`, `mobile_web/open_data/`, `mobile_web/certs/`
- formal master Excel or DB files
- generated reports unless the report is a repo-facing fixture or doc

Private DB-dependent smoke checks should skip when the private DB is absent in
GitHub Actions. They should not fail only because the CI environment does not
have local production data.

## Common Commands

```bash
git fetch origin main
git switch -c codex/example-nightly-fix origin/main
scripts/nightly_pr_gate.sh
git add <intended-files>
git commit -m "chore: describe scoped change"
git push -u origin codex/example-nightly-fix
gh pr create --draft --title "Describe scoped change" --body-file /tmp/pr-body.md
gh pr checks <PR_NUMBER> --watch --interval 10
```

If checks fail, fix the branch and rerun `scripts/nightly_pr_gate.sh` before
pushing again.
