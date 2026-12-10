#!/usr/bin/env python3
"""Deterministic stand-in for a reviewer agent, used by the tests.

Reports every line containing "BUG" in app.py as a major finding, and gives
verdicts on findings the prompt lists as fixed: confirmed if the line is gone,
not_fixed otherwise. Prints some chatter before the json block, as real agents do.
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
