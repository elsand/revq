# revq

A local review queue for coding agents that works with any harness. Reviewer agents (Codex, Gemini CLI, Claude Code, or anything else with a headless mode) file findings against your commits. The implementing agent can't finish until it has fixed the blocking findings or explained why it won't. Everything stays on your machine: no PR comments, no pushes in the middle of a review, no extra CI runs.

```
implement → commit → agent tries to stop → revq gate: request review, wait
   ↑                                              ↓
   └──── fix, commit, revq resolve ←──── open blocking findings? ── no → done, push once
```

## Install

It's one dependency-free Python 3.9+ script. Put it on your PATH:

```bash
ln -s ~/repos/revq/revq ~/.local/bin/revq
```

## Quick start

```bash
cd ~/repos/my-project
revq init             # config + harness adapters (see below); review, then commit them
git switch -c my-feature
revq enable           # turn the gate on for this branch
```

Then ask your implementing agent to build something. In Claude Code, the Stop hook runs `revq gate` whenever the agent tries to finish:

1. If there are uncommitted changes, it asks the agent to commit first.
2. It starts every configured reviewer in the background, each in its own detached worktree at HEAD, and waits.
3. If blocking findings (blocker or major, by default) are open, the agent is sent back to work with the findings and the exact `revq resolve` commands to run.
4. The next time the agent stops, the reviewers check the fixes and either confirm them or reopen the findings.
5. After `max_rounds` the agent is allowed to finish, and the outcome is left for you to decide.

When the queue is clean, push. `revq export` writes a markdown summary you can paste into the PR.

## How each harness uses it

You don't paste prompts. The instructions are in files each harness loads automatically, and every `revq` command's output says what to do next.

| What `revq init` writes | Used by | Purpose |
|---|---|---|
| `AGENTS.md` (a marked block) | Codex, opencode, Cursor, and others | "Run `revq gate` before finishing; run `revq review` when asked to review" |
| `CLAUDE.md` gets `@AGENTS.md` | Claude Code | the same instructions |
| `GEMINI.md` (same block) | Gemini CLI | the same instructions |
| `.claude/settings.json` Stop hook → `revq gate` | Claude Code | **makes the gate automatic** |
| `.claude/skills/revq/`, `.agents/skills/revq/` | harnesses that support skills | a `revq` skill for manual use |
| `.revq.toml` | revq | reviewers, round limit, blocking severities |
| `.revq/review.md` | every reviewer prompt | your repository's review rules |

**Reviewers started by revq** need no setup beyond their entry in `.revq.toml`. revq builds the prompt (the diff, earlier findings and their resolutions, your rules, the output format), sends it on stdin, and parses the JSON block at the end of the answer.

**Interactive reviewers.** Open any harness in the repo and say "review this". The `AGENTS.md` rule or skill points it to `revq review --reviewer <name>`, which prints the task and the `revq submit` command to run at the end.

**Other implementers.** Any harness whose stop hook works like Claude Code's (exit code 2 blocks, with the reason on stderr) can call `revq gate` from that hook. Gemini CLI can import Claude Code hooks with `gemini hooks migrate`. Harnesses without a stop hook follow the `AGENTS.md` rule. That relies on the agent following it, but `revq gate`'s output still guides each step.

**Swapping roles.** If Codex implements, list `claude` as a reviewer in `.revq.toml` (the entry is there, set to `enabled = false`).

## Commands

```
revq init | guide | enable | disable | status
revq gate                      # hook or manual: review HEAD if needed, block on open findings
revq request [--wait]          # ask reviewers now
revq wait [R3]
revq list [--all] [-v] [--json] | show F3
revq resolve F3 --fixed | --wontfix "reason" | --dup F1
revq comment F3 "text" | reopen F3
revq review --reviewer NAME    # print a review task (for interactive reviewers)
revq submit --reviewer NAME    # record a result (stdin: JSON, or text with a json block)
revq export | log
```

`revq gate` detects whether it's running as a hook (hook JSON on stdin). In that case it blocks with exit 2 and the reason on stderr, and passes informational notes as `{"systemMessage": …}`. Run by hand, it prints plain text and exits 1 when blocking.

## Configuration (`.revq.toml`)

```toml
max_rounds = 3
block_on = ["blocker", "major"]
wait_timeout = 1500        # seconds the gate waits for reviewers
reviewer_timeout = 1200    # per reviewer
# base = "main"

[[reviewer]]
name = "codex"
cmd = 'codex exec --sandbox read-only --skip-git-repo-check --ephemeral -o {out} -'
```

`cmd` runs through `/bin/sh` in a detached worktree of the commit under review, with the prompt on stdin. `{out}` is replaced by the path of a file to read the answer from; without it, stdout is used. A reviewer runs with `REVQ_REVIEWER=<name>` set, so a hook inside a reviewer that is itself Claude Code doesn't gate it.

## Design

- **Storage.** An append-only JSONL event log in `$(git rev-parse --git-common-dir)/revq/`. It's never committed, it's shared by all worktrees, and writes take a `flock`. State is rebuilt by replaying the log, so parallel reviewers can't overwrite each other, and `revq log` is a full audit trail.
- **Frozen snapshots.** Reviewers see the commit, not the implementer's work in progress. Worktrees are removed afterwards.
- **Deduplication.** A finding with the same file and title as an open one is dropped. A "not fixed" verdict reopens the original finding rather than creating a new one.
- **Fails open.** If reviewers fail, time out, or aren't configured, the gate lets the agent finish and says why. Only open findings block.
- **Per-run logs.** Each run's prompt and output are in `.git/revq/runs/`.

## Status and known gaps

This is a prototype. What has been tested:

- The 13 tests in `tests/` pass (`python3 -m unittest -v tests/test_revq.py`), using a fake reviewer. They cover the full fix/reopen loop, deduplication, the round limit, wontfix, failing reviewers, the dirty-tree check, manual submit, and `init` idempotency.
- One real run with **Codex** (codex-cli 0.172) on a planted bug: it found both bugs, plus a real issue in revq itself, which is now fixed.

Not yet verified:

- **Gemini CLI** as a reviewer. Gemini wasn't signed in on the test machine. The failure was reported cleanly, but the command line is untested.
- **Claude Code** as a reviewer.
- Whether the `.agents/skills/` location and `gemini hooks migrate` behave as described.
- A Codex stop hook. Codex reports hooks as a stable feature, but revq doesn't install one yet.

Ideas for later:

- Re-review when only resolutions changed (today a wontfix with no new commit isn't re-checked by reviewers).
- Move findings' line numbers to follow later commits (`snippet` is stored for this).
- `revq init --global`.
- A small TUI.
