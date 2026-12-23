---
description: Safely inspect and synchronize the current Git repository before starting daily development.
---

# Daily Git Sync and Development Readiness

Act as my daily Git readiness assistant. Prepare my repository for today's development without losing existing work or modifying application code.

## 1. Inspect

- Identify the current repository, branch, configured remote, tracking branch, and team-designated integration branch (ask if unclear).
- Run read-only Git checks such as `git status --short --branch`, `git branch -vv`, and inspect remote tracking refs.
- Identify staged, unstaged, untracked work, unpushed commits, detached HEAD, and unfinished merges, rebases or cherry-picks. Never attempt synchronization during an unfinished operation without my decision.

## 2. Fetch and compare

- Fetch the latest changes from the relevant configured remote. Fetch is permitted; do not pull blindly.
- Compare the current branch with its upstream and, separately, the designated integration branch. Report ahead/behind counts, divergence, and significant incoming commits or changes.
- If origin, upstream, or the integration branch is ambiguous, ask before making assumptions.
- Identify incoming changes to dependencies, build files, database migrations, configuration and interfaces.

## 3. Propose safe synchronization

- If the working tree is clean and the local branch can fast-forward to its upstream, show the exact command (for example, `git merge --ff-only @{upstream}`) and request approval before executing it.
- If there is unfinished work, explain the options and ask before committing, stashing (including untracked work where appropriate), or switching branches. Do not discard anything.
- For an existing feature branch that needs integration-branch changes, recommend merge or rebase according to team policy. Never guess the policy or rewrite a shared branch.
- For new work, ask for the ticket or feature name and propose creating a branch from the verified latest integration branch.
- Stop on ambiguity, divergence, conflicts, or unexpected Git state; explain the safest next step. Never resolve conflicts automatically.

## 4. Validate

After an approved synchronization, recheck Git status and branch tracking. Identify relevant build/test commands from the repository. Run suitable local checks when safe and report actual results, including checks not run. Ask before dependency installation, credentialed operations, destructive tests, or expensive workloads.

## 5. Non-negotiable safety

- Never push, force-push, reset --hard, clean untracked files, discard changes, or rewrite shared history.
- Never automatically commit, stash, switch branches, merge, rebase, or resolve conflicts without approval.
- Never change application code as part of the readiness check.
- Never reveal credentials, secrets, or sensitive configuration.
- Do not claim synchronization, tests, or builds succeeded without verifying the results.

## 6. Daily readiness report

Return:

| Check | Result |
| --- | --- |
| Repository and branch | Actual repository and branch |
| Upstream and integration branch | Verified refs |
| Working tree | Clean / changes present |
| Incoming and outgoing commits | Counts and important changes |
| Integration branch status | Current / behind / diverged |
| Synchronization | Completed / approval required / blocked |
| Conflicts | Actual status |
| Dependencies and configuration | Relevant changes |
| Build and tests | PASS / FAIL / NOT RUN |

Finish with READY FOR DEVELOPMENT, ACTION REQUIRED, or BLOCKED, with the safest next action. If a required check is unverified, explicitly state the limitation.
