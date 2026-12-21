---
name: issue-to-pr
description: >-
  Use when triaging, claiming, implementing, or opening a pull request for a
  GitHub issue in Evipoo/Adaptrun.
---

# GitHub Issue to PR Workflow

## 1. Read tracker conventions

Follow `docs/agents/issue-tracker.md` (`gh` CLI commands and wayfinder conventions) and `docs/agents/triage-labels.md` (canonical labels: `needs-triage`, `needs-info`, `ready-for-agent`, `ready-for-human`, `wontfix`).

## 2. Inspect & branch

- Fetch the issue with full comments: `gh issue view <number> --comments`.
- Create a focused branch from `main` (e.g., `feat/<slug>`, `fix/<slug>`, `chore/<slug>`).
- Use conventional commit messages (`feat(scope): ...`, `fix(scope): ...`, `docs(scope): ...`, `chore: ...`).

## 3. Pre-PR verification gate

Before opening or updating a PR:

1. Run `pytest -q -m "not browser" --tb=short`.
2. If `frontend/` was touched, also run `pytest -q -m browser --tb=short`.
3. Check `git status` and `git diff --stat` to ensure no stray DB files (`adaptrun.db*`) or temporary artifacts are staged.

## 4. Open PR

- Use `gh pr create` with a concise summary, linked issue (`Closes #<number>` when appropriate), and exact test commands run.
