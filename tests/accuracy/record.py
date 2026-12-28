"""Records every call that really happens while a Python project's tests run.

    python record.py path/to/project calls.json    (in an environment where its tests pass)
"""
import json
import os
import sys
import threading

import pytest

root = os.path.realpath(sys.argv[1])
out = os.path.abspath(sys.argv[2])
seen = set()


def profile(frame, event, arg):
    if event == "call" and frame.f_back is not None:
        callee, caller = frame.f_code, frame.f_back.f_code
        if callee.co_filename.startswith(root) and caller.co_filename.startswith(root):
            seen.add((os.path.relpath(caller.co_filename, root).replace(os.sep, "/"), frame.f_back.f_lineno,
                      os.path.relpath(callee.co_filename, root).replace(os.sep, "/"), callee.co_name, callee.co_firstlineno))


os.chdir(root)
sys.path[:0] = [root, os.path.join(root, "src")]
threading.setprofile(profile)
sys.setprofile(profile)
pytest.main(["-q", "-p", "no:cacheprovider"] + sys.argv[3:])
sys.setprofile(None)
with open(out, "w", encoding="utf-8") as f:
    json.dump(sorted(seen), f)
