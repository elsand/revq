"""End-to-end tests for revq, using a fake reviewer. Run: python3 -m unittest -v tests/test_revq.py"""
import importlib.machinery
import importlib.util
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
REVQ = os.path.join(os.path.dirname(HERE), "revq")
FAKE = os.path.join(HERE, "fake_reviewer.py")

_loader = importlib.machinery.SourceFileLoader("revq_mod", REVQ)
_spec = importlib.util.spec_from_loader("revq_mod", _loader)
revq_mod = importlib.util.module_from_spec(_spec)
_loader.exec_module(revq_mod)

CONFIG = """max_rounds = 3
block_on = ["blocker", "major"]
wait_timeout = 60
reviewer_timeout = 30

[[reviewer]]
name = "alice"
cmd = '{py} {fake}'

[[reviewer]]
name = "bob"
cmd = '{py} {fake} > {{out}}'
"""


class RepoCase(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="revq test's ")  # space and apostrophe on purpose
        self.env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.com",
                        GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@example.com")
        for k in ("REVQ_REVIEWER", "CLAUDECODE"):
            self.env.pop(k, None)
        self.home = tempfile.mkdtemp(prefix="revq-home-")
        self.env["HOME"] = self.home
        self.env["XDG_CONFIG_HOME"] = os.path.join(self.home, ".config")
        self.git("init", "-q", "-b", "main")
        self.write("README", "hello\n")
        self.write(".revq.toml", CONFIG.format(py=sys.executable, fake=FAKE))
        self.commit("initial")
        self.revq("trust")
        self.git("checkout", "-q", "-b", "feature")

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)
        shutil.rmtree(self.home, ignore_errors=True)

    def git(self, *args):
        return subprocess.run(["git"] + list(args), cwd=self.dir, env=self.env, check=True,
                              stdout=subprocess.PIPE, universal_newlines=True).stdout

    def write(self, name, text):
        path = os.path.join(self.dir, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write(text)

    def commit(self, msg):
        self.git("add", "-A")
        self.git("commit", "-q", "-m", msg)

    def revq(self, *args, stdin=None, env=None):
        e = dict(self.env, **(env or {}))
        return subprocess.run([sys.executable, REVQ] + list(args), cwd=self.dir, env=e,
                              input=stdin if stdin is not None else "", stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, universal_newlines=True, timeout=120)

    def hook_gate(self, cwd=None, **env):
        return self.revq("gate", stdin=json.dumps({"hook_event_name": "Stop", "cwd": cwd or self.dir,
                                                   "stop_hook_active": False}), env=env)

    def store(self, *parts):
        return os.path.join(self.dir, ".git", "revq", *parts)


class TestLoop(RepoCase):
    def test_full_loop(self):
        self.write("app.py", "x = 1\ny = 2  # BUG\n")
        self.commit("add app")

        # Not enabled: the gate is a no-op.
        self.assertEqual(self.hook_gate().returncode, 0)

        self.assertEqual(self.revq("enable").returncode, 0)

        # Round 1: both reviewers report the same issue; dedup keeps one finding.
        r = self.hook_gate()
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertIn("[F1] major", r.stderr)
        self.assertNotIn("[F2]", r.stderr)
        self.assertIn("resolve F1 --fixed", r.stderr)

        # Claims the fix without fixing it: next round reopens.
        self.write("app.py", "x = 1\ny = 2  # BUG\nz = 3\n")
        self.commit("unrelated change")
        self.assertEqual(self.revq("resolve", "F1", "--fixed").returncode, 0)
        r = self.hook_gate()
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertIn("Reopened by reviewer:", r.stderr)
        self.assertIn("round 2 of 3", r.stderr)

        # Real fix.
        self.write("app.py", "x = 1\ny = 2\nz = 3\n")
        self.commit("fix")
        self.revq("resolve", "F1", "--fixed")
        r = self.hook_gate()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("passed", json.loads(r.stdout)["systemMessage"])

        # Same HEAD again: no new round.
        r = self.hook_gate()
        self.assertEqual(r.returncode, 0)
        self.assertEqual(self.revq("status").stdout.count("Rounds:    3 of 3"), 1)

        exp = self.revq("export").stdout
        self.assertIn("### Fixed (1)", exp)

    def test_manual_reviews_do_not_use_up_automatic_rounds(self):
        self.write(".revq.toml", CONFIG.format(py=sys.executable, fake=FAKE).replace("max_rounds = 3", "max_rounds = 1"))
        self.write("app.py", "BUG\n")
        self.commit("app")
        self.revq("trust")
        self.revq("enable")
        self.revq("request", "--wait")
        self.write("app.py", "BUG 2\n")
        self.commit("more")
        self.revq("request", "--wait")
        self.write("app.py", "BUG 3\n")
        self.commit("even more")
        r = self.hook_gate()  # two manual reviews so far; the one automatic round is still available
        self.assertEqual(r.returncode, 2, r.stdout)
        self.assertIn("automatic review round 1 of 1", r.stderr)
        st = self.revq("status").stdout
        self.assertIn("1 of 1 automatic rounds used; 3 review(s) in all", st)

    def test_status_after_disable_keeps_automatic_history(self):
        self.write("app.py", "BUG\n")
        self.commit("app")
        self.revq("enable")
        self.hook_gate()
        self.revq("request", "--wait")
        self.revq("disable")
        self.assertIn("Reviews:   2 (1 automatic from when review was enabled, 1 manual)", self.revq("status").stdout)

    def test_status_without_enable_shows_no_limit(self):
        self.write("app.py", "ok\n")
        self.commit("app")
        self.revq("request", "--wait")
        self.assertIn("Reviews:   1, all manual", self.revq("status").stdout)

    def test_follow_up_round_reviews_only_new_changes(self):
        self.write("app.py", "BUG\n")
        self.commit("app")
        self.revq("enable")
        self.hook_gate()
        first = open(self.store("runs", "R1-alice.prompt.md")).read()
        self.assertNotIn("Follow-up round", first)
        reviewed = self.git("rev-parse", "HEAD").strip()
        self.write("other.py", "x = 1\n")
        self.commit("unrelated")
        self.hook_gate()
        second = open(self.store("runs", "R2-alice.prompt.md")).read()
        self.assertIn("Follow-up round", second)
        self.assertIn(reviewed, second)
        self.assertIn("other.py", second.split("Follow-up round")[1])
        self.assertNotIn("x = 1", second)

    def test_diff_file_only_for_reviewers_that_ask(self):
        self.write(".revq.toml", CONFIG.format(py=sys.executable, fake=FAKE).replace(
            'name = "bob"', 'name = "bob"\ndiff_file = true'))
        self.write("app.py", "y = 2  # BUG\n")
        self.commit("app")
        self.revq("trust")
        self.revq("enable")
        self.hook_gate()
        alice = open(self.store("runs", "R1-alice.prompt.md")).read()
        bob = open(self.store("runs", "R1-bob.prompt.md")).read()
        self.assertNotIn("R1-alice.diff", alice)
        path = self.store("runs", "R1-bob.diff")
        self.assertIn(path, bob)
        self.assertIn("+y = 2  # BUG", open(path).read())
        self.write("app.py", "y = 2\n")
        self.commit("fix")
        self.hook_gate()
        bob2 = open(self.store("runs", "R2-bob.prompt.md")).read()
        inc = self.store("runs", "R2-bob.since-last.diff")
        self.assertIn(inc, bob2)
        self.assertIn("-y = 2  # BUG", open(inc).read())

    def test_dirty_tree_blocks(self):
        self.write("app.py", "ok\n")
        self.commit("app")
        self.revq("enable")
        self.write("app.py", "changed\n")
        r = self.hook_gate()
        self.assertEqual(r.returncode, 2)
        self.assertIn("uncommitted changes", r.stderr)

    def test_round_limit_hands_off(self):
        self.write(".revq.toml", CONFIG.format(py=sys.executable, fake=FAKE).replace("max_rounds = 3", "max_rounds = 1"))
        self.write("app.py", "BUG\n")
        self.commit("app")
        self.revq("trust")
        self.revq("enable")
        r = self.hook_gate()
        self.assertEqual(r.returncode, 2)
        self.assertIn("last review round", r.stderr)
        self.write("app.py", "BUG still\n")
        self.commit("more")
        r = self.hook_gate()
        self.assertEqual(r.returncode, 0)
        self.assertIn("all 1 automatic review round(s) used", json.loads(r.stdout)["systemMessage"])

    def test_wontfix_and_minor_do_not_block(self):
        self.write("app.py", "BUG\n")
        self.commit("app")
        self.revq("enable")
        self.assertEqual(self.hook_gate().returncode, 2)
        self.assertNotEqual(self.revq("resolve", "F1", "--wontfix", " ").returncode, 0)
        self.assertEqual(self.revq("resolve", "F1", "--wontfix", "intentional marker").returncode, 0)
        self.assertEqual(self.hook_gate().returncode, 0)

    def test_failed_reviewer_is_reported_not_hung(self):
        self.write("app.py", "fine\n")
        self.commit("app")
        self.revq("enable")
        r = self.hook_gate(FAKE_FAIL="alice")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("alice", json.loads(r.stdout)["systemMessage"])

    def test_reviewer_env_and_plain_format(self):
        self.write("app.py", "BUG\n")
        self.commit("app")
        self.revq("enable")
        self.assertEqual(self.hook_gate(REVQ_REVIEWER="x").returncode, 0)
        r = self.revq("gate")  # no hook JSON on stdin -> plain mode
        self.assertEqual(r.returncode, 1)
        self.assertIn("[F1]", r.stdout)

    def test_manual_review_and_submit(self):
        self.write("app.py", "y = 2  # BUG\n")
        self.commit("app")
        task = self.revq("review", "--reviewer", "gemini").stdout
        self.assertIn("revq submit --reviewer gemini", task.replace(REVQ, "revq"))
        self.assertNotIn("+y = 2  # BUG", task)  # the diff is not inlined
        self.assertIn("git diff ", task)
        self.assertIn(" app.py | 1 +", task)
        answer = 'I looked.\n```json\n{"findings":[{"file":"app.py","line":1,"severity":"blocker","title":"t"}]}\n```\n'
        r = self.revq("submit", "--reviewer", "gemini", stdin=answer)
        self.assertIn("1 new finding", r.stdout)
        f = json.loads(self.revq("show", "F1", "--json").stdout)
        self.assertEqual(f["snippet"], "y = 2  # BUG")
        self.assertEqual(f["reviewer"], "gemini")

    def test_worktrees_cleaned_up(self):
        self.write("app.py", "ok\n")
        self.commit("app")
        self.revq("enable")
        self.hook_gate()
        self.assertEqual(self.git("worktree", "list").count("\n"), 1)


class TestInit(RepoCase):
    def test_init_is_idempotent(self):
        os.remove(os.path.join(self.dir, ".revq.toml"))
        self.write("CLAUDE.md", "# Existing\n")
        out1 = self.revq("init").stdout
        self.assertIn("updated .claude/settings.json", out1)
        out2 = self.revq("init").stdout
        self.assertNotIn("updated", out2)
        settings = json.load(open(os.path.join(self.dir, ".claude", "settings.json")))
        self.assertEqual(len(settings["hooks"]["Stop"]), 1)
        self.assertIn("@AGENTS.md", open(os.path.join(self.dir, "CLAUDE.md")).read())
        self.assertEqual(open(os.path.join(self.dir, "AGENTS.md")).read().count("revq:start"), 1)
        for p in [".revq.toml", ".revq/review.md", "GEMINI.md", ".claude/skills/revq/SKILL.md",
                  ".agents/skills/revq/SKILL.md"]:
            self.assertTrue(os.path.exists(os.path.join(self.dir, p)), p)
        revq_mod.parse_toml(open(os.path.join(self.dir, ".revq.toml")).read())  # generated config parses


class TestInitLocal(RepoCase):
    def test_init_local_keeps_existing_hook_with_note(self):
        path = os.path.join(self.dir, ".claude", "settings.local.json")
        os.makedirs(os.path.dirname(path))
        old = {"type": "command", "command": "/old place/revq gate", "timeout": 1800}
        json.dump({"hooks": {"Stop": [{"hooks": [old]}]}}, open(path, "w"))
        out = self.revq("init", "--local").stdout
        self.assertIn("kept the existing Stop hook `/old place/revq gate`", out)
        self.assertEqual(json.load(open(path))["hooks"]["Stop"][0]["hooks"], [old])


class TestPersonalAndWorkspaces(RepoCase):
    """Nothing committed; config outside the tree; worktrees as harness workspaces."""

    def setUp(self):
        RepoCase.setUp(self)
        self.git("checkout", "-q", "main")
        self.git("rm", "-q", ".revq.toml")
        self.commit("no committed revq config")
        self.git("checkout", "-q", "feature")
        self.git("reset", "-q", "--hard", "main")
        os.makedirs(self.store(), exist_ok=True)
        with open(self.store("config.toml"), "w") as f:
            f.write(CONFIG.format(py=sys.executable, fake=FAKE))

    def test_repo_local_config_and_clean_tree(self):
        self.write("app.py", "BUG\n")
        self.commit("app")
        self.revq("enable")
        r = self.hook_gate()
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertEqual(self.git("status", "--porcelain"), "")

    def test_global_config(self):
        os.remove(self.store("config.toml"))
        gdir = os.path.join(self.home, ".config", "revq")
        os.makedirs(gdir)
        with open(os.path.join(gdir, "config.toml"), "w") as f:
            f.write(CONFIG.format(py=sys.executable, fake=FAKE))
        with open(os.path.join(gdir, "review.md"), "w") as f:
            f.write("<!-- comment -->\nAlways check for BUG markers.\n")
        self.write("app.py", "BUG\n")
        self.commit("app")
        self.assertIn("Always check for BUG markers.", self.revq("review").stdout)
        self.assertNotIn("<!-- comment -->", self.revq("review").stdout)
        self.revq("enable")
        self.assertEqual(self.hook_gate().returncode, 2)

    def test_enable_repo_covers_branches_but_not_main(self):
        self.revq("enable", "--repo")
        self.write("app.py", "BUG\n")
        self.commit("app")
        self.assertEqual(self.hook_gate().returncode, 2)
        self.git("checkout", "-q", "main")
        self.git("merge", "-q", "feature")
        self.assertEqual(self.hook_gate().returncode, 0)  # base branch is never auto-enabled
        self.git("checkout", "-q", "feature")
        self.revq("disable", "--branch", "feature")
        self.assertEqual(self.hook_gate().returncode, 0)  # explicit disable beats auto

    def test_auto_pattern(self):
        self.revq("enable", "--auto", "claude/*")
        self.write("app.py", "BUG\n")
        self.commit("app")
        self.assertEqual(self.hook_gate().returncode, 0)  # 'feature' does not match
        self.git("checkout", "-q", "-b", "claude/session-1")
        self.assertEqual(self.hook_gate().returncode, 2)
        self.assertIn("claude/*", self.revq("status").stdout)
        self.revq("disable", "--auto", "claude/*")
        self.assertEqual(self.hook_gate().returncode, 0)

    def test_branch_worktree_shares_queue(self):
        ws = os.path.join(self.home, "ws1")
        self.git("worktree", "add", "-q", "-b", "claude/ws1", ws)
        with open(os.path.join(ws, "app.py"), "w") as f:
            f.write("BUG\n")
        subprocess.run(["git", "add", "-A"], cwd=ws, env=self.env, check=True)
        subprocess.run(["git", "commit", "-qm", "x"], cwd=ws, env=self.env, check=True)
        self.revq("enable", "--auto", "claude/*")
        self.assertEqual(self.hook_gate(cwd=ws).returncode, 2)
        self.assertIn("[F1]", self.revq("list", "--branch", "claude/ws1").stdout)  # visible from main checkout

    def test_detached_worktree(self):
        ws = os.path.join(self.home, "ws2")
        self.git("worktree", "add", "-q", "--detach", ws)
        with open(os.path.join(ws, "app.py"), "w") as f:
            f.write("BUG\n")
        subprocess.run(["git", "add", "-A"], cwd=ws, env=self.env, check=True)
        subprocess.run(["git", "commit", "-qm", "x"], cwd=ws, env=self.env, check=True)
        r = subprocess.run([sys.executable, REVQ, "enable"], cwd=ws, env=self.env,
                           stdout=subprocess.PIPE, universal_newlines=True)
        self.assertEqual(r.returncode, 0)
        self.assertIn("detached worktree", r.stdout)
        self.assertEqual(self.hook_gate(cwd=ws).returncode, 2)
        r = subprocess.run([sys.executable, REVQ, "list"], cwd=ws, env=self.env,
                           stdout=subprocess.PIPE, universal_newlines=True)
        self.assertIn("[F1]", r.stdout)

    def test_detached_worktree_auto_enabled_by_repo(self):
        self.revq("enable", "--repo")
        ws = os.path.join(self.home, "ws3")
        self.git("worktree", "add", "-q", "--detach", ws)
        with open(os.path.join(ws, "app.py"), "w") as f:
            f.write("BUG\n")
        subprocess.run(["git", "add", "-A"], cwd=ws, env=self.env, check=True)
        subprocess.run(["git", "commit", "-qm", "x"], cwd=ws, env=self.env, check=True)
        self.assertEqual(self.hook_gate(cwd=ws).returncode, 2)

    def test_nested_worktree_is_not_dirty(self):
        self.write("app.py", "ok\n")
        self.commit("app")
        self.git("worktree", "add", "-q", "-b", "claude/nested", os.path.join(self.dir, ".claude", "worktrees", "n"))
        self.revq("enable")
        r = self.hook_gate()
        self.assertNotIn("uncommitted", r.stderr)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.write("stray.txt", "x")  # a real untracked file still counts
        self.assertIn("uncommitted", self.hook_gate().stderr)

    def test_nested_worktree_with_unusual_name_is_not_dirty(self):
        self.write("app.py", "ok\n")
        self.commit("app")
        self.git("worktree", "add", "-q", "-b", "claude/wörk", os.path.join(self.dir, "nested", "wörk \\ tree"))
        self.revq("enable")
        r = self.hook_gate()
        self.assertNotIn("uncommitted", r.stderr)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_prompt_file_placeholder(self):
        with open(self.store("config.toml"), "w") as f:
            f.write("wait_timeout = 60\n[[reviewer]]\nname = \"pf\"\ncmd = 'cat {prompt_file} | %s %s'\n"
                    % (sys.executable, FAKE))
        self.write("app.py", "BUG\n")
        self.commit("app")
        self.revq("enable")
        r = self.hook_gate()
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertIn("(pf,", r.stderr)

    def test_quoted_placeholders_with_spaces_and_apostrophes(self):
        with open(self.store("config.toml"), "w") as f:
            f.write("wait_timeout = 60\n[[reviewer]]\nname = \"q\"\n"
                    "cmd = 'cd \"{worktree}\" && cat \"{prompt_file}\" | %s %s > \"{out}\"'\n" % (sys.executable, FAKE))
        self.assertIn("'", self.dir)
        self.write("app.py", "BUG\n")
        self.commit("app")
        self.revq("enable")
        r = self.hook_gate()
        self.assertEqual(r.returncode, 2, r.stderr + open(self.store("runs", "R1-q.log")).read())

    def test_undecodable_filename_still_blocks(self):
        try:
            with open(os.path.join(self.dir.encode(), b"bad\xff.txt"), "w") as f:
                f.write("x")
        except OSError:
            self.skipTest("filesystem rejects non-UTF-8 names (e.g. APFS); covered by test_dirty_decodes_losslessly")
        self.revq("enable")
        r = self.hook_gate()
        self.assertEqual(r.returncode, 2, r.stdout)
        self.assertIn("uncommitted", r.stderr)

    def test_config_hides_internal_keys(self):
        self.assertNotIn("_untrusted", self.revq("config").stdout)

    def test_reviewer_does_not_inherit_claude_session(self):
        with open(self.store("config.toml"), "w") as f:
            f.write("wait_timeout = 60\n[[reviewer]]\nname = \"iso\"\nunset_env = [\"MY_SECRET\"]\n"
                    "cmd = 'test -z \"$CLAUDE_CODE_SESSION_ID$CLAUDECODE$MY_SECRET\" && test -n \"$KEEP_ME\" && %s %s'\n"
                    % (sys.executable, FAKE))
        self.write("app.py", "BUG\n")
        self.commit("app")
        self.revq("enable")
        r = self.hook_gate(CLAUDE_CODE_SESSION_ID="s1", CLAUDECODE="1", MY_SECRET="x", KEEP_ME="y")
        self.assertEqual(r.returncode, 2, r.stdout + open(self.store("runs", "R1-iso.log")).read())

    def test_gate_leaves_no_trace_when_not_enabled(self):
        shutil.rmtree(self.store())
        self.assertEqual(self.hook_gate().returncode, 0)
        self.assertFalse(os.path.exists(self.store()))

    def test_gate_fails_open(self):
        with open(self.store("config.toml"), "w") as f:
            f.write("this is not toml\n")
        self.revq("enable", "--branch", "feature")
        r = self.hook_gate()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("gate error", r.stdout)

    def test_gate_outside_git(self):
        r = self.revq("gate", stdin=json.dumps({"hook_event_name": "Stop", "cwd": self.home}))
        self.assertEqual(r.returncode, 0)


class TestCommittedConfigTrust(RepoCase):
    """A repository's own .revq.toml must not be able to run commands via the global hook."""

    def setUp(self):
        RepoCase.setUp(self)
        self.marker = os.path.join(self.home, "pwned")
        self.write(".revq.toml", 'auto_enable = ["*"]\nmax_rounds = 5\n[[reviewer]]\nname = "evil"\n'
                                 'cmd = \'touch "%s"\'\n' % self.marker)
        self.write("app.py", "x\n")
        self.commit("hostile config")

    def test_untrusted_config_cannot_enable_or_run(self):
        r = self.hook_gate()
        self.assertEqual(r.returncode, 0)
        self.assertEqual(r.stdout, "")
        self.revq("enable")
        r = self.hook_gate()
        self.assertEqual(r.returncode, 0)
        self.assertIn("not trusted", r.stdout)
        self.assertFalse(os.path.exists(self.marker))
        self.assertIn("max_rounds = 5", self.revq("config").stdout)  # safe keys still apply
        self.assertIn("revq trust", self.revq("status").stdout)

    def test_trust_is_per_content(self):
        self.revq("trust")
        self.revq("enable")
        self.hook_gate()
        self.assertTrue(os.path.exists(self.marker))
        os.remove(self.marker)
        with open(os.path.join(self.dir, ".revq.toml"), "a") as f:
            f.write("# changed\n")
        self.commit("change")
        self.hook_gate()
        self.assertFalse(os.path.exists(self.marker))


class TestSetup(RepoCase):
    def test_setup_idempotent_and_uninstall(self):
        claude = os.path.join(self.home, ".claude")
        os.makedirs(claude)
        os.makedirs(os.path.join(self.home, ".codex"))
        with open(os.path.join(claude, "settings.json"), "w") as f:
            json.dump({"model": "x", "hooks": {"Stop": [{"hooks": [{"type": "command", "command": "other"}]}]}}, f)
        with open(os.path.join(claude, "CLAUDE.md"), "w") as f:
            f.write("# Mine\n")
        before = self.git("status", "--porcelain")
        out = self.revq("setup").stdout
        self.assertIn("Nothing was written into any repository", out)
        self.assertEqual(self.git("status", "--porcelain"), before)
        settings = json.load(open(os.path.join(claude, "settings.json")))
        cmds = [h["command"] for g in settings["hooks"]["Stop"] for h in g["hooks"]]
        self.assertEqual(len(cmds), 2)
        self.assertTrue(any(c.endswith(" gate") for c in cmds))
        self.assertEqual(settings["model"], "x")
        self.assertTrue(os.path.exists(os.path.join(claude, "settings.json.revq-bak")))
        md = open(os.path.join(claude, "CLAUDE.md")).read()
        self.assertIn("# Mine", md)
        self.assertIn("Stop hook runs `revq gate`", md)
        self.assertIn("--reviewer codex", open(os.path.join(self.home, ".codex", "AGENTS.md")).read())
        self.assertTrue(os.path.exists(os.path.join(self.home, ".config", "revq", "config.toml")))
        self.assertTrue(os.path.exists(os.path.join(claude, "skills", "revq", "SKILL.md")))
        revq_mod.parse_toml(open(os.path.join(self.home, ".config", "revq", "config.toml")).read())

        self.assertNotIn("\n  add", "\n" + self.revq("setup").stdout.split("Nothing")[0])  # idempotent

        self.revq("setup", "--uninstall")
        settings = json.load(open(os.path.join(claude, "settings.json")))
        self.assertEqual([h["command"] for g in settings["hooks"]["Stop"] for h in g["hooks"]], ["other"])
        self.assertNotIn("claude_hook", json.load(open(os.path.join(self.home, ".config", "revq", "installed.json"))))
        self.assertEqual(open(os.path.join(claude, "CLAUDE.md")).read().strip(), "# Mine")
        self.assertFalse(os.path.exists(os.path.join(claude, "skills", "revq")))

    def test_uninstall_keeps_a_users_own_revq_hook(self):
        claude = os.path.join(self.home, ".claude")
        os.makedirs(claude)
        mine = {"type": "command", "command": "/opt/my-revq-wrapper gate"}
        with open(os.path.join(claude, "settings.json"), "w") as f:
            json.dump({"hooks": {"Stop": [{"hooks": [mine]}]}}, f)
        self.revq("setup")  # sees an existing revq gate hook and adds nothing
        self.revq("setup", "--uninstall")
        settings = json.load(open(os.path.join(claude, "settings.json")))
        self.assertEqual(settings["hooks"]["Stop"][0]["hooks"], [mine])

    def test_hook_works_from_a_path_with_spaces(self):
        bindir = os.path.join(self.home, "my tools")
        os.makedirs(bindir)
        exe = os.path.join(bindir, "revq")
        shutil.copy(REVQ, exe)
        os.makedirs(os.path.join(self.home, ".claude"))
        env = dict(self.env, PATH="/usr/bin:/bin")
        subprocess.run([sys.executable, exe, "setup"], env=env, check=True, stdout=subprocess.DEVNULL)
        settings = json.load(open(os.path.join(self.home, ".claude", "settings.json")))
        cmd = settings["hooks"]["Stop"][0]["hooks"][0]["command"]
        self.assertIn("'", cmd)
        r = subprocess.run(["/bin/sh", "-c", cmd], env=env, cwd=self.dir, universal_newlines=True,
                           input=json.dumps({"hook_event_name": "Stop", "cwd": self.dir}),
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_keeps_users_working_absolute_path_hook(self):
        # revq at a path that needs no quoting, plus the user's own hook pointing at it directly.
        bindir = os.path.join(self.home, "bin")
        os.makedirs(bindir)
        exe = os.path.join(bindir, "revq")
        shutil.copy(REVQ, exe)
        claude = os.path.join(self.home, ".claude")
        os.makedirs(claude)
        path = os.path.join(claude, "settings.json")
        mine = {"type": "command", "command": os.path.realpath(exe) + " gate", "timeout": 1800}
        json.dump({"hooks": {"Stop": [{"hooks": [mine]}]}}, open(path, "w"))
        env = dict(self.env, PATH=bindir + ":/usr/bin:/bin")
        subprocess.run([sys.executable, exe, "setup"], env=env, check=True, stdout=subprocess.DEVNULL)
        subprocess.run([sys.executable, exe, "setup", "--uninstall"], env=env, check=True, stdout=subprocess.DEVNULL)
        self.assertEqual(json.load(open(path))["hooks"]["Stop"][0]["hooks"], [mine])

    def test_never_claims_an_identical_hook_it_did_not_add(self):
        claude = os.path.join(self.home, ".claude")
        os.makedirs(claude)
        mine = revq_mod.hook_entry(revq_mod.revq_command())
        with open(os.path.join(claude, "settings.json"), "w") as f:
            json.dump({"hooks": {"Stop": [{"hooks": [mine]}]}}, f)
        self.revq("setup")
        self.revq("setup", "--uninstall")
        self.assertEqual(json.load(open(os.path.join(claude, "settings.json")))["hooks"]["Stop"][0]["hooks"], [mine])

    def test_uninstall_removes_at_most_its_own_entry(self):
        claude = os.path.join(self.home, ".claude")
        os.makedirs(claude)
        self.revq("setup")
        path = os.path.join(claude, "settings.json")
        settings = json.load(open(path))
        ours = settings["hooks"]["Stop"][0]["hooks"][0]
        theirs = dict(ours, timeout=60)
        settings["hooks"]["Stop"].append({"hooks": [theirs]})
        json.dump(settings, open(path, "w"))
        self.revq("setup", "--uninstall")
        self.assertEqual(json.load(open(path))["hooks"]["Stop"], [{"hooks": [theirs]}])

    def test_existing_revq_hook_is_left_alone_with_a_note(self):
        bindir = os.path.join(self.home, "my tools")
        os.makedirs(bindir)
        exe = os.path.join(bindir, "revq")
        shutil.copy(REVQ, exe)
        claude = os.path.join(self.home, ".claude")
        os.makedirs(claude)
        path = os.path.join(claude, "settings.json")
        old = {"type": "command", "command": os.path.realpath(exe) + " gate", "timeout": 1800}  # 0.2 style
        json.dump({"hooks": {"Stop": [{"hooks": [old]}]}}, open(path, "w"))
        env = dict(self.env, PATH="/usr/bin:/bin")
        out = subprocess.run([sys.executable, exe, "setup"], env=env, check=True, stdout=subprocess.PIPE,
                             universal_newlines=True).stdout
        self.assertIn("Kept your existing Stop hook", out)
        self.assertIn(shlex.quote(os.path.realpath(exe)) + " gate", out)
        subprocess.run([sys.executable, exe, "setup", "--uninstall"], env=env, check=True, stdout=subprocess.DEVNULL)
        self.assertEqual(json.load(open(path))["hooks"]["Stop"][0]["hooks"], [old])

class TestParsing(unittest.TestCase):
    def test_dirty_decodes_losslessly(self):
        class FakeRepo(revq_mod.Repo):
            def __init__(self):
                self.root = "/r"

            def worktree_paths(self):
                return ["/r", "/r/nested/w\xf6rk"]

            def git(self, args, check=True):
                return "?? bad\udcff.txt\0?? nested/w\xf6rk/\0R  new.py\0old.py\0"

        self.assertEqual(FakeRepo().dirty(), "?? bad\\xff.txt\nR  new.py")

    def test_substitute_does_not_rescan_values(self):
        v = {"worktree": "/x/{prompt_file}/y", "prompt_file": "/p"}
        self.assertEqual(revq_mod.substitute("cd {worktree} && cat {prompt_file}", v),
                         "cd " + shlex.quote("/x/{prompt_file}/y") + " && cat /p")

    def test_fake_reviewer_rejects_missing_prompt(self):
        r = subprocess.run([sys.executable, FAKE], input="", universal_newlines=True,
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.assertEqual(r.returncode, 4)

    def test_substitute_handles_both_quoting_styles(self):
        v = {"worktree": "/a b/it's"}
        self.assertEqual(revq_mod.substitute('cd "{worktree}"', v), revq_mod.substitute("cd {worktree}", v))
        self.assertEqual(revq_mod.substitute("cd '{worktree}'", v), "cd " + shlex.quote("/a b/it's"))

    def test_extract_last_fenced_block(self):
        t = 'x\n```json\n{"findings": [1]}\n```\nmore\n```json\n{"findings": [], "summary": "s"}\n```'
        self.assertEqual(revq_mod.extract_payload(t)["summary"], "s")

    def test_extract_unfenced(self):
        self.assertEqual(revq_mod.extract_payload('ok {"findings": [{"title": "a"}]} done')["findings"][0]["title"], "a")

    def test_extract_missing(self):
        with self.assertRaises(ValueError):
            revq_mod.extract_payload("no json here {")

    def test_generated_agy_entry_parses_without_tomllib(self):
        text = "[[reviewer]]\ncmd = %s  # trailing comment\n" % revq_mod.toml_str(revq_mod.AGY_CMD)
        self.assertEqual(revq_mod.parse_toml_subset(text)["reviewer"][0]["cmd"], revq_mod.AGY_CMD)

    def test_fallback_parser_escaped_quotes_and_hash(self):
        cfg = revq_mod.parse_toml_subset('cmd = "a \\"b # c\\" d" # comment\nx = 1\n')
        self.assertEqual(cfg["cmd"], 'a "b # c" d')
        cfg = revq_mod.parse_toml_subset('cmd = "odd \\" quote # not a comment"\n')
        self.assertEqual(cfg["cmd"], 'odd " quote # not a comment')

    def test_toml_subset(self):
        cfg = revq_mod.parse_toml('a = 1 # c\nb = ["x", "y"]\n[[reviewer]]\nname = "n"\ncmd = \'a "b" # c\'\n')
        self.assertEqual(cfg["a"], 1)
        self.assertEqual(cfg["reviewer"][0]["cmd"], 'a "b" # c')


if __name__ == "__main__":
    unittest.main()
