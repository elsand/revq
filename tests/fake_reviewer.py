#!/usr/bin/env python3
"""Deterministic stand-in for a reviewer agent, used by the tests.

Reports every line containing "BUG" in app.py as a major finding, and gives
verdicts on findings the prompt lists as fixed: confirmed if the line is gone,
not_fixed otherwise. Prints some chatter before the json block, as real agents do.

Given a checker's task, merges findings on the same line: rejected if the line contains "FINE",
else confirmed. FAKE_CHECK=fail exits, FAKE_CHECK=omit leaves the last finding out.
"""
import json
import os
import re
import sys

prompt = sys.stdin.read()
name = os.environ.get("REVQ_REVIEWER", "fake")
if "## Output" not in prompt:
    sys.stderr.write("fake reviewer: no review prompt received\n")
    sys.exit(4)
lines = open("app.py").read().splitlines() if os.path.exists("app.py") else []
bug_lines = [i + 1 for i, l in enumerate(lines) if "BUG" in l]

if os.environ.get("FAKE_LIST"):
    with open(os.environ["FAKE_LIST"], "w") as f:
        for root, dirs, files in os.walk("."):
            for x in files:
                path = os.path.normpath(os.path.join(root, x))
                f.write("%s: %s\n" % (path, open(path).readline().strip()))

if "## Findings to check" in prompt:
    if os.environ.get("FAKE_CHECK") == "fail":
        sys.exit(5)
    groups = {}
    found = re.findall(r"^### (F\d+) \(by (\w+), \w+\) app\.py:(\d+)$", prompt, re.M)
    for fid, _, n in found[:-1] if os.environ.get("FAKE_CHECK") == "omit" else found:
        groups.setdefault(int(n), []).append(fid)
    print("```json\n%s\n```" % json.dumps({"summary": "Checked summary.", "comments": [
        {"sources": ids, "check": "rejected" if "FINE" in lines[n - 1] else "confirmed",
         "reason": "looked at app.py:%d" % n, "already_raised": "app.py:%d (someone)" % n in prompt,
         "file": "app.py", "line": n, "severity": "major", "body": "Please remove the marker on line %d." % n}
        for n, ids in sorted(groups.items())]}))
    sys.exit(0)

findings, verdicts = [], []
open_titles = set(re.findall(r"^- F\d+ \[open, \w+\] app\.py:\d+ (.*?) \(by", prompt, re.M))
for n in bug_lines:
    title = "BUG marker left in code"
    if title not in open_titles:
        findings.append({"file": "app.py", "line": n, "severity": "major", "title": title,
                         "body": "Line %d still contains a BUG marker." % n, "suggestion": "Remove it."})
for fid in re.findall(r"^- (F\d+) \[fixed,", prompt, re.M):
    verdicts.append({"id": fid, "verdict": "not_fixed" if bug_lines else "confirmed_fixed",
                     "note": "still there" if bug_lines else ""})

if os.environ.get("FAKE_FAIL") == name:
    sys.exit(3)
print("Looking at the diff... thinking about it.")
print("```json\n%s\n```" % json.dumps({"summary": "fake review", "findings": findings, "verdicts": verdicts}))
