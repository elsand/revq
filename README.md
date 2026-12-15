# revq

A local review queue for coding agents that works with any harness. Reviewer agents (Codex, Antigravity CLI (`agy`), Claude Code, or anything else with a headless mode) file findings against your commits. The implementing agent can't finish until it has fixed the blocking findings or explained why it won't. Everything stays on your machine: no PR comments, no pushes in the middle of a review, no extra CI runs, and nothing committed to your repositories.

```
implement → commit → agent tries to stop → revq gate: request review, wait
   ↑                                              ↓
   └──── fix, commit, revq resolve ←──── open blocking findings? ── no → done, push once
```

## Install (once per machine)

It's one dependency-free Python 3.9+ script.

```bash
ln -s ~/repos/revq/revq ~/.local/bin/revq
revq setup --dry-run      # see what it would write
revq setup
```

`revq setup` writes only to your home folder, never to a repository:

| File | Purpose |
|---|---|
| `~/.config/revq/config.toml` | your reviewers (detected on this machine), round limit, blocking severities |
| `~/.config/revq/review.md` | your review standards; added to every reviewer prompt |
| `~/.claude/settings.json` | a Stop hook running `revq gate` (the file is backed up to `settings.json.revq-bak` first) |
| `~/.claude/CLAUDE.md`, `~/.codex/AGENTS.md`, `~/.gemini/GEMINI.md` | a short marked block: how to act on `revq gate` and how to review with `revq review` (`GEMINI.md` is read by both agy and Gemini CLI) |
| `~/.claude/skills/revq/`, `~/.codex/skills/revq/`, `~/.gemini/config/skills/revq/` (agy) | a `revq` skill |

`revq setup --uninstall` removes all of these except your config and rules. It removes only the Stop hook that setup itself added, which is recorded in `~/.config/revq/installed.json`. A revq hook you added yourself is left alone.

The Stop hook applies to every Claude Code session, but it does nothing unless review is enabled for that branch. In other repositories it takes about 0.2 s, writes nothing, and never blocks on its own errors.

## Use (per repository)

```bash
cd ~/repos/my-project
revq enable --repo            # every branch and worktree except main/master
# or: revq enable --auto 'claude/*'   # only branches matching a pattern
# or: revq enable                     # only the current branch or worktree
```

These choices are stored in the repository's `.git/revq/`, so they apply to all of its worktrees and are never committed. Then work as usual. When Claude Code tries to finish:

1. If there are uncommitted changes, it asks the agent to commit first.
2. It starts every configured reviewer in the background, each in its own detached worktree at HEAD, and waits.
3. If blocking findings (blocker or major, by default) are open, the agent is sent back to work with the findings and the exact `revq resolve` commands to run.
4. The next time the agent stops, the reviewers check the fixes and either confirm them or reopen the findings.
5. After `max_rounds` automatic rounds (5 by default) the agent is allowed to finish, and the rest is left for you to decide. Only rounds the gate starts count toward the limit. Reviews you request with `revq request` don't, and `revq enable` resets the count.

When the queue is clean, push. `revq export` writes a markdown summary you can paste into the PR.

## Reviewing GitHub PRs

For pull requests by others. Needs the [GitHub CLI](https://cli.github.com), signed in.

```bash
revq pr review 123        # run the reviewers, check their findings, write them to a file
revq pr post 123          # preview, confirm, and create a draft review with inline comments
revq pr submit 123        # publish the draft
```

The PR can be a number (inside a clone), `owner/repo#123` or a URL. Outside a clone of that repository, revq makes its own in `~/.cache/revq/repos/`. Your branches and working tree are never touched.

**1. Review.** Each reviewer in `pr.reviewers` reviews the whole PR independently. Then one more run, `pr.checker`, reads the code for every finding, merges duplicates, and marks each as confirmed, uncertain or rejected, with a reason. It also sees the PR's existing review threads and marks points that were already raised. Nothing is sent to GitHub.

If a reviewer fails, the others continue and the file says which review is missing. Run the same command again to run only what is missing, then check again. `--fresh` redoes everything, `--reviewer NAME` picks reviewers, and `--no-check` skips the checker.

**2. Edit.** The findings are in `~/.local/share/revq/pr/<owner>/<repo>/<n>.md`:

```markdown
event: draft

## Summary

Text that opens the review.

## [x] C1 major src/app.py:42-45
<!-- agy, codex | confirmed: the caller never checks for None (src/main.py:17) -->

The text that gets posted as the inline comment.

## [ ] C2 minor src/util.py:10
<!-- claude | rejected: handled in src/util.py:31 -->

...
```

Only confirmed findings that nobody has raised before start ticked. Change any text, tick or untick comments, change the severity, path or lines in a heading, or add sections of your own. Each posted comment opens with its severity, such as "**Major:**"; remove the word from the heading to leave that out. It ends with a small footer naming the harnesses and models that found it, such as "Found by gpt-6.3-astra, medium effort (Codex 0.177.4) · claude-sonnet-5-5, xhigh effort (Claude Code 2.1.311)". Comments you add yourself have none, and `found_by = false` under `[pr]` turns it off. HTML comments aren't posted. `revq pr show 123` lists the result. A new review never overwrites a file you edited or posted; it keeps the old one under a name with the time in it.

**3. Post.** By default this creates a *draft* (pending) review that only you can see. Look it over on GitHub, where you can still edit, add and delete comments, then publish it with `revq pr submit 123` (`--event approve|request-changes` for other kinds). Don't use GitHub's own "Submit review" button: it publishes the comments but drops the review text, that is, the summary and any comments on code outside the diff. If you did, `revq pr submit` offers to post the dropped text as a separate comment, since GitHub can't add it to the published review.

Options for `post`: `--event comment|request-changes|approve` publishes directly instead of creating a draft, `--as USER` posts from another signed-in `gh` account, and `--dry-run` only shows the preview.

- GitHub accepts inline comments only on lines shown in the diff. Comments on other code go in the review text, with a link.
- GitHub allows one draft review per person per PR. If you already have one, revq stops and leaves it alone.
- You get a warning if the PR has new commits, is closed, or the file was already posted.

**Untrusted code.** Coding agents load settings from the folder they run in, so a PR could add for example a `.claude/settings.json` with a hook that runs commands on your machine. In PR snapshots, revq replaces agent configuration and instruction files (`.claude/`, `.codex/`, `.gemini/`, `.agents/`, `.mcp.json`, `CLAUDE.md`, `AGENTS.md`, `GEMINI.md` and similar, at any depth) with the base branch's version, and it doesn't run the repository's git hooks. The Claude commands that `revq setup` writes also use `--restricted`. Reviewer commands should always be read-only. A PR's text and code can still try to mislead a reviewer, so read the findings before you post them. Codex and agy can also read files outside the snapshot (they can't change any), so don't keep secrets in plain files if you review PRs from strangers.

## Workspaces and worktrees

Harnesses usually give each session its own git worktree. revq is built for that:

- **One queue per repository.** Data lives in the repository's main `.git` folder, which every worktree shares. `revq list --branch claude/foo`, run from your main checkout, shows a session's findings.
- **State per workspace.** Findings and round counts are tracked per branch. A worktree on a detached HEAD is tracked by its folder instead, and `revq enable` works there too.
- **New sessions are covered automatically.** `enable --repo` or `enable --auto 'claude/*'` applies to branches and worktrees created later.
- **Hooks check the right place.** The gate uses the folder the hook reports, so it checks that worktree's commit and changes.
- **Worktrees inside the repo don't cause false "uncommitted changes".** The uncommitted-changes check ignores other worktrees nested in this one (such as `.claude/worktrees/…`).
- **Reviewers run outside your workspaces.** They run in temporary worktrees inside `.git/revq/wt/`, which are removed afterwards.

**Not covered:**
- **Separate clones** each get their own queue.
- **Cloud or remote workspaces** aren't reachable.

## How each harness takes part

| Harness | Implementing | Reviewing |
|---|---|---|
| Claude Code | automatic, through the Stop hook | started by revq (`claude -p`), or interactively via the `revq` instructions/skill |
| Codex | follows the `~/.codex/AGENTS.md` block: runs `revq gate` before finishing | started by revq (`codex exec`), or interactively |
| Antigravity CLI (`agy`) | follows `~/.gemini/GEMINI.md` | started by revq (`agy -p`, read-only through permission rules), or interactively |
| Gemini CLI | follows `~/.gemini/GEMINI.md` | `gemini -p` is still configured, but switched off when agy is installed, because Gemini CLI's Google sign-in no longer works for individual accounts |
| anything else | call `revq gate` from its stop hook (exit 2 = blocked, reason on stderr), or tell it to run `revq gate` | any CLI that reads a prompt on stdin, configured as a `[[reviewer]]` |

You don't paste prompts. revq builds the review prompt itself: the diff, changes since the last review, earlier findings and how they were resolved, your rules, and the output format. Every `revq` command's output says what to do next. To review interactively in any harness, say "review this with revq". The instructions lead it to `revq review --reviewer <name>`, which prints the task and the `revq submit` command to run at the end.

## Configuration

`revq config` shows which files apply. Layers, with the last one winning:

1. `~/.config/revq/config.toml`: personal defaults
2. `.revq.toml` in the repository: optional, only for teams that want committed config (`revq init`). This file comes from whoever wrote the repository. Until you run `revq trust`, it may set only `max_rounds`, `block_on`, `wait_timeout` and `reviewer_timeout`. Reviewer commands, `auto_enable` and `[pr]` from it are ignored, so a cloned repository can't make your global hook run its own commands. Trust applies to the exact file contents, so any change to the file requires `revq trust` again. `revq init` trusts the file it writes.
3. `.git/revq/config.toml`: personal overrides for one repository (`revq config --path repo-local`)

All `review.md` files that exist are used together, from the matching places (`~/.config/revq/`, `.revq/`, `.git/revq/`).

```toml
max_rounds = 5             # automatic rounds per enabled branch; manual reviews don't count
block_on = ["blocker", "major"]
wait_timeout = 1500        # seconds the gate waits for reviewers
reviewer_timeout = 1200    # per reviewer
# base = "main"
# auto_enable = ["claude/*"]   # in the global file this applies to every repository

[pr]                       # `revq pr review`; merged key by key across layers
reviewers = ["codex", "agy", "claude"]   # by name, also entries with enabled = false
checker = "checker"        # the entry that merges and checks the findings
# dir = "~/.local/share/revq/pr"
# found_by = false         # no "Found by" footer under posted comments

[[reviewer]]
name = "codex"
cmd = 'codex exec --sandbox read-only --skip-git-repo-check --ephemeral -o {out} -'
```

The entry that `revq setup` writes for agy:

```toml
[[reviewer]]
name = "agy"
cmd = "agy --log-file {log} --settings '{\"permissions\":{\"allow\":[\"read_file(*)\"],\"deny\":[\"write_file(*)\",\"command(*)\"]}}' -p 'Read this file and carry out the code review task it describes, ending with the json block it asks for: '{prompt_file}"
prompt_extra = "Shell commands are disabled for you: use the diff files named below and read files directly."
diff_file = true
```

agy's headless mode doesn't read stdin, and Linux limits how long a single command-line argument can be, so agy reads the prompt from the file revq saves (`{prompt_file}`). In agy, deny rules win over allow rules. Without the deny rules, headless agy can create files and run commands such as `touch`. `prompt_extra` adds a reviewer-specific note to the prompt.

A layer that defines `[[reviewer]]` entries replaces the reviewer list from earlier layers. (`[pr]` can still name entries from those.) `cmd` runs through `/bin/sh` in the reviewer's worktree with the prompt on stdin. Placeholders, substituted already shell-quoted. Bare `{x}`, `"{x}"` and `'{x}'` all work:
- `{prompt_file}`: the saved prompt, for CLIs that can't read stdin.
- `{out}`: a file to read the answer from; without it, stdout is used.
- `{worktree}`: the reviewer's worktree.
- `{log}`: a file for the CLI's own log, kept in `.git/revq/runs/`.

Per-reviewer keys: `prompt_extra`, `diff_file`, `timeout`, `enabled`, `unset_env` (more variables to remove), `label` (how the reviewer is named in posted PR comments, instead of its model and harness).

### Which model did a review

revq stores the exact model, effort and harness version with every review, taken from what the harness itself recorded about that run, not from the command. So `--model sonnet` shows up as the model it stood for at the time, and settings from the harness's own config are included:

- **Codex**: the header it prints at the start of a run.
- **Claude Code**: the run's transcript in `~/.claude/projects/`, which has the model and effort of every answer.
- **agy**: its log, which needs `--log-file {log}` in the command. (Its output doesn't name the model, and parallel runs can overwrite each other's default log.)

If that fails, revq says so, and describes the model "as requested" in the command. `revq status` and `revq pr show` include this information; `revq log` has it under `agent`.

### What reviewers get

The prompt doesn't include the diff. It names the base commit and the commit under review, lists the commits and the files changed (`git diff --stat`), and tells the reviewer to inspect what it needs with read-only git commands. Reviewers that can't run git (agy, whose commands are all blocked) set `diff_file = true`: revq writes the diff to a file in `.git/revq/runs/` and gives its path instead.

From a reviewer's second round on a branch, the prompt names the commit it last reviewed and asks it to review only the changes since then, mostly the implementer's fixes, rather than the whole branch again. With `diff_file`, that diff gets its own file too. If the branch was rebased so the earlier commit is no longer an ancestor, the round is a full review.

Earlier findings are listed one line each. Only the ones this reviewer still has to give a verdict on include the implementer's note.

Reviewers don't inherit the variables that tie a process to the Claude Code session that started the gate (`CLAUDECODE`, `CLAUDE_CODE_SESSION_ID`, the messaging socket and similar). A Claude Code reviewer therefore runs as its own session, using the `claude` command-line tool's own sign-in. Your settings such as `ANTHROPIC_API_KEY` or `CLAUDE_CONFIG_DIR` are kept. A reviewer runs with `REVQ_REVIEWER=<name>` set, which turns the gate off inside it.

## Commands

```
revq setup [--dry-run|--uninstall]     one-time personal install
revq enable|disable [--repo | --auto PATTERN | --branch B]
revq status | config | guide | trust [--revoke]
revq gate                              hook or manual: review HEAD if needed, block on open findings
revq request [--wait] | wait [R3]
revq list [--all] [-v] [--json] | show F3
revq resolve F3 --fixed | --wontfix "reason" | --dup F1
revq comment F3 "text" | reopen F3
revq review --reviewer NAME            print a review task (interactive reviewers)
revq submit --reviewer NAME            record a result (stdin: JSON, or text with a json block)
revq export | log
revq pr review|show|post|submit PR     review a GitHub pull request, then post the edited findings
revq init                              teams only: committed config and adapters in the repository
```

`revq gate` detects whether it's running as a hook (hook JSON on stdin). In that case it blocks with exit 2 and the reason on stderr, and passes notes as `{"systemMessage": …}`. Run by hand, it prints plain text and exits 1 when blocking. On any internal error it lets the agent finish.

## Design

- **Storage.** An append-only JSONL event log in `$(git rev-parse --git-common-dir)/revq/`, with writes guarded by `flock`. State is rebuilt by replaying the log, so parallel reviewers can't overwrite each other, and `revq log` is a full audit trail.
- **Frozen snapshots.** Reviewers see the commit, not the implementer's work in progress.
- **Deduplication.** A finding with the same file and title as an open one is dropped. A "not fixed" verdict reopens the original finding. In PR reviews every finding is kept, and the checker merges them.
- **Fails open.** If reviewers fail, time out, or aren't configured, or the config is broken, the gate lets the agent finish and says why. Only open findings block.
- **Per-run logs.** Each run's prompt and output are in `.git/revq/runs/`.

## Status

This is a prototype. Tested:

- 76 tests (`python3 -m unittest -v tests/test_revq.py`), using a fake reviewer and test folders whose paths contain spaces and apostrophes. They cover:
  - the fix/reopen loop, deduplication, the round limit, wontfix, and failing reviewers;
  - setup and uninstall against a temporary home folder;
  - worktrees: shared queue, detached worktrees, auto-enable patterns, and nested worktrees not counting as uncommitted changes;
  - the gate failing open;
  - committed config not being trusted by default;
  - setup never changing an existing revq hook, and uninstall removing only the exact entry setup added;
  - filenames that aren't valid UTF-8;
  - the fallback config reader;
  - `revq pr` with a fake `gh`: merging and checking, retries, the findings file, what exactly is sent, and PRs that bring their own agent configuration.
- Real reviews with **Codex** (codex-cli 0.172), **agy** (1.5.27) and **Claude Code** (2.1.311). Both found the planted bugs. agy also recognised findings Codex had already filed and didn't report them again. agy's read-only permission rules were checked: creating files, editing files and running commands were all denied.
- `revq pr` on real pull requests with all three reviewers and the checker, and a draft review posted to a test PR. A planted `.claude/settings.json` hook ran with plain `claude -p`, but not with `--restricted`.

Not yet verified:

- An agy stop hook (agy has hooks; it currently follows the GEMINI.md instruction).
- Whether `~/.codex/skills` is picked up.
- A Codex stop hook (Codex has hooks; revq relies on the AGENTS.md instruction for now).

Ideas:

- Re-review when only resolutions changed (today a wontfix with no new commit isn't re-checked).
- Move findings' line numbers to follow later commits.
- A shared store location for setups that use clones instead of worktrees.

## License

[MIT](LICENSE)
