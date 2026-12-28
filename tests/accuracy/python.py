"""How many calls marked "exact" land where the recording says they land.

    python python.py path/to/project calls.json
"""
import collections
import json
import pathlib
import re
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "scripts"))
import cfm  # noqa: E402

BUILDERS = ("__init__", "__new__", "__post_init__")
r = cfm.Repo(pathlib.Path(sys.argv[1]))
ran = collections.defaultdict(list)
for caller_file, line, file, name, first in json.loads(pathlib.Path(sys.argv[2]).read_text(encoding="utf-8")):
    ran[caller_file, line].append((file, name, first))
agree, total, wrong = 0, 0, []
for c in r.calls:
    if c.level != "exact" or c.ref or c.prop or c.lang != "python" or (c.file, c.line) not in ran:
        continue
    if len(re.findall(rf"(?<!\w){re.escape(c.name)}(?!\w)", r.lines[c.file][c.line - 1])) != 1:
        continue  # two of that name on one line: the recording cannot tell them apart
    targets = r.lands(c)
    same = [g for g in ran[c.file, c.line] if g[1] == c.name]
    if not same and any(t.kind == "class" for t in targets):
        continue  # a class with no __init__ of its own leaves no record
    same = same or [g for g in ran[c.file, c.line]
                    if g[1] in BUILDERS and (c.name[:1].isupper() or c.name in ("cls", "super") or any(t.name in BUILDERS for t in targets))]
    if not same:
        continue
    total += 1
    if any(file == t.file and t.start <= first <= t.end for file, _, first in same for t in targets):
        agree += 1
    else:
        wrong.append((c.file, c.line, c.name, [t.ref for t in targets][:2], same[:2]))
print(f"{agree} of {total} agree")
for w in wrong:
    print("  ", w)
