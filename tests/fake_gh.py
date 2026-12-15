#!/usr/bin/env python3
"""Stand-in for the GitHub CLI, used by the tests. Serves FAKE_GH_DIR/state.json and appends every
call to FAKE_GH_DIR/calls.jsonl."""
import json
import os
import sys

here = os.environ["FAKE_GH_DIR"]
args = sys.argv[1:]
state = json.load(open(os.path.join(here, "state.json")))
call = {"args": args, "token": os.environ.get("GH_TOKEN")}
if "--input" in args:
    call["input"] = json.loads(sys.stdin.read())
with open(os.path.join(here, "calls.jsonl"), "a") as f:
    f.write(json.dumps(call) + "\n")

if args[:2] == ["pr", "view"]:
    print(json.dumps(state["pr"]))
elif args[:2] == ["auth", "token"]:
    print("token-of-" + args[args.index("--user") + 1])
elif args[:2] == ["api", "user"]:
    print((os.environ.get("GH_TOKEN") or "token-of-me").replace("token-of-", ""))
elif args[:2] == ["api", "graphql"]:
    for t in state.get("threads", []):
        print(json.dumps(t))
elif args[0] == "api" and any(x.endswith("/events") for x in args):
    print("{}")
elif args[0] == "api" and args[1].endswith("/reviews/7"):
    if not state.get("review"):
        sys.exit("gh: Not Found (HTTP 404)")
    print(json.dumps(state["review"]))
elif args[0] == "api" and "/reviews/7/comments" in " ".join(args):
    print("11\n12")
elif args[0] == "api" and "POST" in args:
    print(json.dumps({"id": 7, "html_url": state["pr"]["url"] + "#pullrequestreview-7"}))
elif args[0] == "api" and "/reviews?" in " ".join(args):
    print("\n".join(state.get("pending", [])))
else:
    sys.exit("fake gh: unexpected call: %r" % args)
