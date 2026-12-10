"""End-to-end tests for revq, using a fake reviewer. Run: python3 -m unittest -v tests/test_revq.py"""
import importlib.machinery
import importlib.util
import json
import os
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
        self.dir = tempfile.mkdtemp(prefix="revq-test-")
        self.env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.com",
                        GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@example.com")
        for k in ("REVQ_REVIEWER", "CLAUDECODE"):
            self.env.pop(k, None)
        self.git("init", "-q", "-b", "main")
        self.write("README", "hello\n")
        self.write(".revq.toml", CONFIG.format(py=sys.executable, fake=FAKE))
        self.commit("initial")
        self.git("checkout", "-q", "-b", "feature")

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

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

    def hook_gate(self, **env):
        return self.revq("gate", stdin=json.dumps({"hook_event_name": "Stop", "cwd": self.dir,
                                                   "stop_hook_active": False}), env=env)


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
        self.revq("enable")
        r = self.hook_gate()
        self.assertEqual(r.returncode, 2)
        self.assertIn("last review round", r.stderr)
        self.write("app.py", "BUG still\n")
        self.commit("more")
        r = self.hook_gate()
        self.assertEqual(r.returncode, 0)
        self.assertIn("round limit", json.loads(r.stdout)["systemMessage"])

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
        self.assertIn("+y = 2  # BUG", task)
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
        revq_mod.load_config(self.dir)  # generated config parses


class TestParsing(unittest.TestCase):
    def test_extract_last_fenced_block(self):
        t = 'x\n```json\n{"findings": [1]}\n```\nmore\n```json\n{"findings": [], "summary": "s"}\n```'
        self.assertEqual(revq_mod.extract_payload(t)["summary"], "s")

    def test_extract_unfenced(self):
        self.assertEqual(revq_mod.extract_payload('ok {"findings": [{"title": "a"}]} done')["findings"][0]["title"], "a")

    def test_extract_missing(self):
        with self.assertRaises(ValueError):
            revq_mod.extract_payload("no json here {")

    def test_toml_subset(self):
        cfg = revq_mod.parse_toml('a = 1 # c\nb = ["x", "y"]\n[[reviewer]]\nname = "n"\ncmd = \'a "b" # c\'\n')
        self.assertEqual(cfg["a"], 1)
        self.assertEqual(cfg["reviewer"][0]["cmd"], 'a "b" # c')


if __name__ == "__main__":
    unittest.main()
