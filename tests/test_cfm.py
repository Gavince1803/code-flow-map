import json, pathlib, re, subprocess, sys
import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "scripts"))
import cfm


def repo(tmp_path, **files):
    for name, text in files.items():
        p = tmp_path / name.replace("__", "/", 1).replace("_DOT_", ".")
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
    return cfm.Repo(tmp_path)


def go(r, caller, name):
    c = next(c for c in r.calls if c.caller and c.caller.qual == caller and c.name == name)
    return c.level, sorted(t.qual for t in c.targets)


# one small program per language: run() calls helper()
BASIC = {
    "py": "def helper():\n    pass\n\ndef run():\n    helper()\n",
    "js": "function helper() {}\nfunction run() { helper(); }\n",
    "ts": "const helper = (): void => {};\nexport function run() { helper(); }\n",
    "tsx": "const Helper = () => null;\nexport const run = () => <Helper />;\n",
    "go": "package a\nfunc helper() {}\nfunc run() { helper() }\n",
    "rs": "fn helper() {}\nfn run() { helper(); }\n",
    "php": "<?php\nfunction helper() {}\nfunction run() { helper(); }\n",
    "rb": "def helper(x)\nend\ndef run\n  helper(1)\nend\n",
    "java": "class A {\n  void helper() {}\n  void run() { helper(); }\n}\n",
    "cs": "class A {\n  void helper() {}\n  void run() { helper(); }\n}\n",
}


@pytest.mark.parametrize("ext", BASIC)
def test_every_language(tmp_path, ext):
    r = repo(tmp_path, **{f"src__a_DOT_{ext}": BASIC[ext]})
    c = next(c for c in r.calls if c.name.lower() == "helper")
    assert c.caller.name == "run" and [t.name.lower() for t in c.targets] == ["helper"] and c.level != "external"


def test_java_overloads_and_interfaces(tmp_path):
    r = repo(tmp_path, s__I_DOT_java="interface I { void go(int a); }", s__X_DOT_java="class X implements I { public void go(int a) {} }",
             s__Y_DOT_java="class Y implements I { public void go(int a) {} }",
             s__M_DOT_java="class M {\n  I i;\n  void f(int a) {}\n  void f(int a, int b) {}\n  void run() { i.go(1); f(1, 2); }\n}")
    assert go(r, "M.run", "go") == ("dispatch", ["X.go", "Y.go"])
    c = next(c for c in r.calls if c.name == "f")
    assert c.level == "exact" and c.targets[0].start == 4


def test_library_type_is_not_ours(tmp_path):
    r = repo(tmp_path, s__N_DOT_java="class Entry { String getKey() { return null; } }",
             s__M_DOT_java="class M { void run(Map.Entry<String, String> e) { e.getKey(); } }")
    assert go(r, "M.run", "getKey") == ("external", [])


def test_typescript_imports_choose_the_file(tmp_path):
    r = repo(tmp_path, src__a_DOT_ts="export function save() {}", src__b_DOT_ts="export function save() {}",
             src__m_DOT_ts='import { save as keep } from "./b";\nexport function run() { keep(); }')
    c = next(c for c in r.calls if c.name == "keep")
    assert c.level == "exact" and c.targets[0].file == "src/b.ts"


def test_function_inside_several_wrappers(tmp_path):
    r = repo(tmp_path, s__a_DOT_ts="const load = () => 1;\nexport const POST = route(once(async () => { load(); }));\n")
    assert r.find("POST")[0].kind == "func" and go(r, "POST", "load") == ("exact", ["load"])


def test_local_functions_stay_local(tmp_path):
    r = repo(tmp_path, t__a_DOT_ts="it('a', () => {\n  const go = () => 1;\n  go();\n});\nit('b', () => {\n  const go = () => 2;\n  go();\n});\n")
    assert [(c.line, c.targets[0].start) for c in r.calls if c.name == "go"] == [(3, 2), (7, 6)]


def test_unknown_receiver_is_only_a_guess(tmp_path):
    r = repo(tmp_path, a__a_DOT_py="class Box:\n    def add(self, x): pass\n\ndef run(things):\n    things.add(1)\n")
    assert go(r, "run", "add") == ("guess", ["Box.add"])


@pytest.fixture
def flow(tmp_path):
    r = repo(tmp_path, a__a_DOT_py="def one():\n    two()\n\ndef two():\n    HOOKS['x']()\n\ndef three():\n    pass\n\nHOOKS = {'x': three}\n")

    def load(edge, **extra):
        cards = [{"id": i, "symbol": i} for i in ("one", "two", "three")]
        (tmp_path / "f.json").write_text(json.dumps({"title": "t", "cards": cards, "edges": [edge], **extra}))
        return cfm.load_flow(r, tmp_path / "f.json")
    return load


def test_true_arrow_is_exact(flow):
    f, errors, _ = flow({"from": "one", "to": "two", "at": "two()"})
    assert not errors and f["edges"][0]["trust"] == "exact"


def test_false_arrow_is_refused(flow):
    assert "nothing in the code links" in flow({"from": "one", "to": "three", "at": "two()"})[1][0]


def test_invented_text_is_refused(flow):
    assert "is not in the code" in flow({"from": "one", "to": "two", "at": "launch()"})[1][0]


def test_dynamic_link_needs_a_real_quote(flow):
    e = {"from": "two", "to": "three", "at": "HOOKS['x']()"}
    assert flow(dict(e))[1]
    assert "proof not found" in flow({**e, "proof": [{"file": "a/a.py", "text": "nope"}]})[1][0]
    f, errors, _ = flow({**e, "proof": [{"file": "a/a.py", "text": "{'x': three}"}]})
    assert not errors and f["edges"][0]["trust"] == "proof"
    assert flow({**e, "unsure": True})[0]["edges"][0]["trust"] == "unsure"


def test_diff_finds_users_and_missing_tests(tmp_path, capsys):
    import subprocess
    g = lambda *a: subprocess.run(["git", "-C", str(tmp_path), "-c", "user.name=t", "-c", "user.email=t@t", *a], check=True, capture_output=True)
    repo(tmp_path, a__a_DOT_py="def low():\n    return 1\n\ndef top():\n    return low()\n\ndef alone():\n    return 1\n",
         tests__test_a_DOT_py="from a.a import top\n\ndef test_top():\n    top()\n")
    g("init", "-q"); g("add", "."); g("commit", "-qm", "x")
    (tmp_path / "a/a.py").write_text("def low():\n    return 2\n\ndef top():\n    return low()\n\ndef alone():\n    return 2\n")
    r, out = cfm.Repo(tmp_path), tmp_path / "d.json"
    cfm.cmd_diff(r, type("A", (), {"base": "HEAD", "max": 9, "out": str(out)}))
    text = capsys.readouterr().out
    assert "2 functions changed" in text and "1 test files reach it" in text and "no test seen calling it" in text
    flow, errors, _ = cfm.load_flow(r, out)
    by = {c["id"]: c for c in flow["cards"]}
    assert not errors and by["low"]["changed"] == [2] and "changed" not in by["top"] and flow["edges"][0]["trust"] == "exact"


def test_diff_reports_removed_class_and_removed_lines(tmp_path, capsys):
    commit(tmp_path, m_DOT_py="class Mailer:\n    pass\n", c_DOT_py="LIMIT = 10\nMAX = 5\n",
           app_DOT_py="from m import Mailer\n\ndef go():\n    return Mailer()\n")
    (tmp_path / "m.py").write_text("X = 1\n")
    (tmp_path / "c.py").write_text("MAX = 6\n")
    out = diff(tmp_path, capsys)
    assert "REMOVED Mailer" in out and "app.py:4" in out and "- 1: LIMIT = 10" in out and "+ 1: MAX = 6" in out


def test_check_fails_when_noted_code_changes(tmp_path, capsys):
    r = repo(tmp_path, a_DOT_py="def pay(x):\n    return x > 0\n")
    f = tmp_path / "f.json"
    f.write_text(json.dumps({"cards": [{"id": "pay", "symbol": "pay", "note": "n"}]}))
    cfm.cmd_check(r, args(flows=[str(f)]))
    assert "not stamped" in capsys.readouterr().out
    cfm.cmd_stamp(r, args(flows=[str(f)]))
    cfm.cmd_check(cfm.Repo(tmp_path), args(flows=[str(f)]))
    (tmp_path / "a.py").write_text("def pay(x):\n    return x != 0\n")
    with pytest.raises(SystemExit):
        cfm.cmd_check(cfm.Repo(tmp_path), args(flows=[str(f)]))
    assert "code changed since" in capsys.readouterr().err


def test_bare_secrets_in_config_files(tmp_path):
    r = repo(tmp_path, app_DOT_yml="db:\n  password: hunter2hunter2\n  token_ttl: true\n  secret: ${VAULT}\n")
    (tmp_path / "f.json").write_text(json.dumps({"cards": [{"id": "a", "file": "app.yml", "ranges": [[1, 4]]}]}))
    flow, errors, _ = cfm.load_flow(r, tmp_path / "f.json")
    text = "\n".join(t for _, t in flow["cards"][0]["code"])
    assert not errors and "hunter2" not in text and "true" in text and "${VAULT}" in text


def test_broken_flow_gets_a_message(tmp_path):
    for bad in ("{oops", "[]", '{"cards": []}'):
        (tmp_path / "f.json").write_text(bad)
        with pytest.raises(SystemExit, match="f.json"):
            cfm.load_flow(None, tmp_path / "f.json")


def test_quiz_is_checked(flow):
    q = [{"q": "?", "options": ["a"], "answer": 3, "card": "one"}]
    assert flow({"from": "one", "to": "two", "at": "two()"}, quiz=q)[1]


def test_cannot_read_outside_or_secrets(tmp_path):
    (tmp_path / "secret.txt").write_text("x")
    r = repo(tmp_path / "r", a__a_DOT_py="x = 1\n", a___DOT_env="KEY=1\n")
    assert r.text("../secret.txt") is None and r.text("a/.env") is None


def test_page_escapes_code(tmp_path):
    r = repo(tmp_path, a__a_DOT_js="function run() { return '</script><i>'; }\n")
    (tmp_path / "f.json").write_text(json.dumps({"title": "<x>", "cards": [{"id": "run", "symbol": "run"}], "edges": []}))
    out = tmp_path / "o.html"
    cfm.cmd_build(r, type("A", (), {"flows": [str(tmp_path / "f.json")], "out": str(out), "lang": "en", "name": None, "editor": False}))
    page = out.read_text()
    assert "</script><i>" not in page and "<title>&lt;x&gt;</title>" in page


def commit(tmp_path, **files):
    import subprocess
    repo(tmp_path, **files)
    for a in (["init", "-q"], ["add", "."], ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "x"]):
        subprocess.run(["git", "-C", str(tmp_path), *a], check=True, capture_output=True)


def args(**k):
    return type("A", (), {"base": "HEAD", "max": 9, "out": None, "file": None, "limit": 3, "lines": 80, "depth": 3, "most": 40, **k})


def diff(tmp_path, capsys):
    cfm.cmd_diff(cfm.Repo(tmp_path), args())
    return capsys.readouterr().out


def test_every_command_runs(tmp_path, capsys):
    r = repo(tmp_path, a__a_DOT_py="def low():\n    return 1\n\ndef main():\n    return low()\n")
    cfm.cmd_overview(r, args())
    cfm.cmd_show(r, args(symbol="low"))
    cfm.cmd_impact(r, args(symbol="low"))
    cfm.cmd_path(r, args(start="main", end="low"))
    cfm.cmd_draft(r, args(symbol="main", out=str(tmp_path / "f.json")))
    cfm.cmd_check(r, args(flows=[str(tmp_path / "f.json")]))
    out = capsys.readouterr().out
    assert "Most used" in out and "low (a.py)" in out and "calls checked in the code" in out


def test_diff_reports_removed_function_still_called(tmp_path, capsys):
    commit(tmp_path, auth_DOT_py="def check(u):\n    return u\n\ndef helper():\n    return 1\n",
           app_DOT_py="from auth import check\n\ndef view(u):\n    return check(u)\n")
    (tmp_path / "auth.py").write_text("def helper():\n    return 1\n")
    out = diff(tmp_path, capsys)
    assert "REMOVED check" in out and "view (app.py:4)" in out and "0 functions changed and 1 removed" in out
    (tmp_path / "auth.py").unlink()
    assert "REMOVED helper" in diff(tmp_path, capsys)


def test_diff_reports_changes_outside_functions(tmp_path, capsys):
    commit(tmp_path, a_DOT_py="MAX = 5\n\ndef f(n):\n    return n < MAX\n")
    (tmp_path / "a.py").write_text("MAX = 500\n\ndef f(n):\n    return n < MAX\n")
    out = diff(tmp_path, capsys)
    assert "Changed outside any function" in out and "1: MAX = 500" in out


def test_diff_ignores_git_prefix_settings_and_reads_accents(tmp_path, capsys):
    import subprocess
    commit(tmp_path, **{"cálculo_DOT_py": "def f():\n    a = 1\n    return a\n"})
    subprocess.run(["git", "-C", str(tmp_path), "config", "diff.mnemonicprefix", "true"], check=True)
    (tmp_path / "cálculo.py").write_text("def f():\n    return a\n")  # only a removed line
    assert "1 functions changed" in diff(tmp_path, capsys)


def test_quote_that_does_not_name_the_destination_warns(flow, capsys):
    e = {"from": "two", "to": "three", "at": "HOOKS['x']()"}
    for text in ("pass", "def three():"):
        f, errors, _ = flow({**e, "proof": [{"file": "a/a.py", "text": text}]})
        assert not errors and f["edges"][0]["trust"] == "proof" and "no quote names three" in capsys.readouterr().err
    flow({**e, "proof": [{"file": "a/a.py", "text": "{'x': three}"}]})
    assert "no quote names" not in capsys.readouterr().err


def test_routes_and_variable_names_are_not_secrets():
    for line in ('mcpTokens: "/api/mcp-tokens",', 'API_KEY: "REVENUECAT_API_KEY",', 'x ? "new-password" : "current-password"'):
        assert cfm.redact(line, [0]) == line
    assert "hunter2hunter" not in cfm.redact('"password": "hunter2hunter"', [0])


def test_secrets_never_reach_the_page(tmp_path):
    key = "sk-" + "FAKE1234567890"
    r = repo(tmp_path, a_DOT_py=f'API_KEY = "{key}"\nDB = "postgres://me:hunter2pass@host/db"\ntoken = load_token()\n', _DOT_npmrc="x=1\n", credentials_DOT_json="{}\n")
    assert r.text(".npmrc") is None and r.text("credentials.json") is None
    (tmp_path / "f.json").write_text(json.dumps({"title": "t", "cards": [{"id": "a", "file": "a.py", "ranges": [[1, 3]]}], "edges": []}))
    cfm.cmd_build(r, args(flows=[str(tmp_path / "f.json")], out=str(tmp_path / "o.html"), lang="en", name=None, editor=False))
    page = (tmp_path / "o.html").read_text()
    assert key not in page and "hunter2pass" not in page and "load_token()" in page


def test_python_overload_stubs_are_not_the_target(tmp_path):
    r = repo(tmp_path, a_DOT_py="from typing import overload\n\n@overload\ndef f(x: int) -> int: ...\n@overload\ndef f(x: str) -> str: ...\ndef f(x):\n    return x\n\ndef run():\n    f(1)\n")
    c = next(c for c in r.calls if c.name == "f")
    assert c.level == "exact" and c.targets[0].start == 7


def test_creating_an_object_reaches_its_constructor(tmp_path):
    r = repo(tmp_path, a_DOT_py="class Base:\n    def __init__(self):\n        pass\n\nclass Kid(Base):\n    pass\n", tests__test_a_DOT_py="from a import Kid\n\ndef test_kid():\n    Kid()\n")
    assert cfm.tests_of(r, r.one("Base.__init__")[0]) == (["tests/test_a.py"], [])


def test_properties_decorators_and_handed_functions_count_as_use(tmp_path):
    r = repo(tmp_path, a_DOT_py="class Box:\n    @property\n    def size(self):\n        return 1\n\n    def show(self):\n        return self.size\n\ndef deco(f):\n    return f\n\ndef cb():\n    pass\n\n@deco\ndef run(go):\n    go(key=cb)\n")
    assert go(r, "Box.show", "size") == ("exact", ["Box.size"])
    assert go(r, "run", "cb") == ("exact", ["cb"])
    assert any(c.name == "deco" and c.level == "exact" for c in r.calls)


def test_parameter_hides_the_function_of_the_same_name(tmp_path):
    r = repo(tmp_path, a_DOT_py="def send():\n    pass\n\ndef run(send):\n    send()\n", b_DOT_ts="function find() {}\nclass A { find() { return find(); } }\n")
    assert go(r, "run", "send") == ("external", [])
    assert go(r, "A.find", "find") == ("exact", ["find"])


def test_same_class_name_in_two_files(tmp_path):
    r = repo(tmp_path, v3_DOT_ts="export class Type { parse() {} run() { this.parse(); } }", v4_DOT_ts="export class Type { parse() {} }",
             use_DOT_ts="import { Type } from './v4';\nfunction go(t: Type) { t.parse(); }\n")
    file = lambda q: next(c.targets[0].file for c in r.calls if c.name == "parse" and c.caller.qual == q and c.level == "exact")
    assert file("Type.run") == "v3.ts" and file("go") == "v4.ts"


def test_type_of_a_chained_result_is_unknown(tmp_path):
    r = repo(tmp_path, a_DOT_py="class Spec:\n    def has(self): pass\n    def rng(self): pass\n\nclass Range:\n    def has(self): pass\n\ndef run():\n    x = Spec().rng()\n    x.has()\n")
    assert go(r, "run", "has")[0] == "guess"


def test_go_library_type_and_bare_calls(tmp_path):
    r = repo(tmp_path, go_DOT_mod="module x.com/m\n", a_DOT_go='package m\nimport "net/http"\ntype Handler struct{}\nfunc (h Handler) Serve() {}\nfunc Mark() {}\nfunc (h Handler) Mark() { Mark() }\nfunc run(n http.Handler) { n.Serve() }\n')
    assert go(r, "run", "Serve") == ("external", [])
    assert go(r, "Handler.Mark", "Mark") == ("exact", ["Mark"])


def test_private_js_method_can_be_named(tmp_path):
    r = repo(tmp_path, a_DOT_js="class A { #go() {} run() { this.#go(); } }\n")
    assert r.one("A.#go")[1] is None and r.one("A#run")[1] is None and go(r, "A.run", "#go")[0] == "exact"


PY = "def used(x):\n    if x:\n        return 1\n    return 2\n\ndef unused():\n    return 3\n"
REPORTS = {
    "json": json.dumps({"files": {"src/a.py": {"executed_lines": [1, 2, 3, 6], "missing_lines": [4, 7]}}}),
    "lcov": "SF:/ci/build/src/a.py\nDA:1,1\nDA:2,1\nDA:3,1\nDA:4,0\nDA:6,1\nDA:7,0\nend_of_record\n",
    "cobertura": '<coverage><class filename="a.py"><lines>' + "".join(f'<line number="{n}" hits="{h}"/>' for n, h in ((1, 1), (2, 1), (3, 1), (4, 0), (6, 1), (7, 0))) + "</lines></class></coverage>",
    "jacoco": '<report><package name="src"><sourcefile name="a.py">' + "".join(f'<line nr="{n}" mi="0" ci="{h}"/>' for n, h in ((2, 1), (3, 4), (4, 0), (7, 0))) + "</sourcefile></package></report>",
    "go": "mode: set\nx.com/m/src/a.py:2.1,3.9 2 1\nx.com/m/src/a.py:4.1,4.9 1 0\nx.com/m/src/a.py:7.1,7.9 1 0\n",
}


@pytest.mark.parametrize("kind", REPORTS)
def test_coverage_formats_agree(tmp_path, kind):
    r = repo(tmp_path, src__a_DOT_py=PY)
    (tmp_path / "cov").write_text(REPORTS[kind])
    cov = cfm.read_coverage(r, tmp_path / "cov")
    assert cfm.ran(cov, r.one("used")[0]) == (2, 3) and cfm.ran(cov, r.one("unused")[0]) == (0, 1)


def test_coverage_that_does_not_fit_is_refused(tmp_path):
    r = repo(tmp_path, src__a_DOT_py=PY)
    for bad in ("hello", "{}", "SF:other.py\nDA:1,1\n", "<!DOCTYPE x [<!ENTITY a 'b'>]><x/>"):
        (tmp_path / "cov").write_text(bad)
        with pytest.raises(SystemExit):
            cfm.read_coverage(r, tmp_path / "cov")


def test_diff_uses_coverage(tmp_path, capsys):
    commit(tmp_path, src__a_DOT_py=PY)
    (tmp_path / "src/a.py").write_text(PY.replace("return 3", "return 30").replace("return 2", "return 20"))
    (tmp_path / "cov").write_text(REPORTS["lcov"])
    cfm.cmd_diff(cfm.Repo(tmp_path), args(coverage=str(tmp_path / "cov")))
    out = capsys.readouterr().out
    assert "NOT RUN BY THE TESTS" in out and "tests run 2 of its 3 lines, 0 of the 1 changed" in out and "1 changed functions are not run" in out


def page_flow(r, tmp_path, **extra):
    (tmp_path / "f.json").write_text(json.dumps({"title": "t", "edges": [], **extra}))
    return cfm.load_flow(r, tmp_path / "f.json")


JAVA = """class W {
  static void write(String f) { write(f, null); }
  static void write(String f, String c) { }
  static void go() { write("a"); }
}
interface Op { void run(); }
class Sort implements Op { public void run() { } }
class Cut implements Op { public void run() { } }
class Main { void main(Op op) { op.run(); } }
"""


def test_skipped_overload_is_refused_even_with_a_quote(tmp_path):
    r = repo(tmp_path, W_DOT_java=JAVA)
    cards = [{"id": "go", "symbol": "W.go"}, {"id": "w", "symbol": "W.write@3"}]
    e = {"from": "go", "to": "w", "at": "write(", "proof": [{"file": "W.java", "text": "write(f, null)"}]}
    assert "calls another W.write, at line 2" in page_flow(r, tmp_path, cards=cards, edges=[e])[1][0]
    cards[1]["symbol"] = "W.write@2"
    f, errors, _ = page_flow(r, tmp_path, cards=cards, edges=[e])
    assert not errors and f["edges"][0]["trust"] == "exact"


def test_call_through_an_interface_has_its_own_mark(tmp_path):
    r = repo(tmp_path, W_DOT_java=JAVA)
    cards = [{"id": "m", "symbol": "Main.main"}, {"id": "s", "symbol": "Sort.run"}]
    e = {"from": "m", "to": "s", "at": "op.run()"}
    assert page_flow(r, tmp_path, cards=cards, edges=[e])[0]["edges"][0]["trust"] == "maybe"
    e["proof"] = [{"file": "W.java", "text": "class Sort implements Op"}]
    assert page_flow(r, tmp_path, cards=cards, edges=[e])[0]["edges"][0]["trust"] == "via"


def test_quiz_kinds_and_terms(tmp_path):
    r = repo(tmp_path, W_DOT_java=JAVA)
    cards, o = [{"id": "go", "symbol": "W.go", "note": "Uses an overload"}], ["x", "y", "z"]
    q = lambda **k: {"q": "?", "card": "go", **k}
    good = [q(options=o, answer=1), q(options=o, answer=[0, 2]), q(answer="go"), q(points=["a"])]
    f, errors, _ = page_flow(r, tmp_path, cards=cards, quiz=good, terms=[{"term": "Overload", "means": "m"}])
    assert not errors and [x["kind"] for x in f["quiz"]] == ["one", "many", "card", "open"]
    for bad in (q(options=o, answer=3), q(options=o, answer=[0]), q(options=o, answer=[0, 1, 2]), q(answer="nope"), q(options=o, answer=True), {"q": "?", "points": ["a"], "card": "nope"}):
        assert page_flow(r, tmp_path, cards=cards, quiz=[bad])[1], bad
    assert "appears in no note" in page_flow(r, tmp_path, cards=cards, terms=[{"term": "monad", "means": "m"}])[1][0]


def test_show_takes_several_and_names_are_short_but_unique(tmp_path, capsys):
    r = repo(tmp_path, x__a_DOT_py="def low():\n    return 1\n", y__a_DOT_py="def high():\n    return 1\n", y__b_DOT_py="def mid():\n    return 1\n")
    assert [cfm.brief(r, f) for f in ("x/a.py", "y/b.py")] == ["x/a.py", "b.py"]
    cfm.cmd_show(r, args(symbol=["low", "high"], brief=True))
    out = capsys.readouterr().out
    assert "=== low" in out and "=== high" in out and "return 1" not in out


def test_show_says_when_the_flow_leaves_the_repo(tmp_path, capsys):
    r = repo(tmp_path, s__App_DOT_java="class App extends Framework {\n  static void main(String[] a) {\n    new App().run(a);\n    Lists.of(a);\n  }\n}")
    cfm.show_one(r, r.one("App.main")[0], 0)
    out = capsys.readouterr().out
    assert "run -> probably inherited from Framework" in out
    assert "also calls, not followed: of:4" in out


def test_library_call_in_python_is_not_called_inherited(tmp_path, capsys):
    r = repo(tmp_path, a_DOT_py="class A(Base):\n    def go(self):\n        print(1)\n        self.start()\n")
    cfm.show_one(r, r.one("A.go")[0], 0)
    out = capsys.readouterr().out
    assert "start -> probably inherited from Base" in out and "print -> probably" not in out


def test_overview_counts_a_class_and_its_constructor_once(tmp_path, capsys):
    r = repo(tmp_path, s__E_DOT_java="class E { E() {} }", s__M_DOT_java="class M { void a() { new E(); } void b() { new E(); } }")
    cfm.cmd_overview(r, None)
    used = capsys.readouterr().out.split("Most used:")[1]
    assert used.count("E (E.java)") == 1 and "E.E" not in used


def test_overview_leaves_out_tests_and_generated_files(tmp_path, capsys):
    r = repo(tmp_path, a_DOT_py="from tests.fake import helper\n\ndef go():\n    helper()\n", tests__fake_DOT_py="def helper():\n    pass\n",
             setup_DOT_cfg="[options.entry_points]\n")
    (tmp_path / "x.egg-info").mkdir()
    (tmp_path / "x.egg-info" / "entry_points.txt").write_text("[console_scripts]\n")
    cfm.cmd_overview(cfm.Repo(str(tmp_path)), None)
    out = capsys.readouterr().out
    assert "helper" not in out.split("Most used:")[1]
    assert "setup.cfg" in out and "egg-info" not in out


def test_output_folders_are_created(tmp_path):
    cfm.save(tmp_path / "a" / "b" / "x.json", "{}")
    assert (tmp_path / "a" / "b" / "x.json").read_text() == "{}"


def test_link_to_a_secret_file_is_not_read(tmp_path):
    (tmp_path / ".env").write_text("hunter2\n")
    (tmp_path / "notes.txt").symlink_to(".env")
    assert repo(tmp_path, a_DOT_py="x = 1\n").text("notes.txt") is None


def test_diff_points_at_names_written_as_text(tmp_path):
    r = repo(tmp_path, p_DOT_py="def line_total():\n    pass\n", r_DOT_py='COLUMNS = {"total": "line_total"}\n', tests__t_DOT_py='x = "line_total"\n')
    assert cfm.named_in_strings(r, r.one("line_total")[0]) == ["r.py:1"]


def test_quote_can_name_a_card_that_is_not_a_symbol(tmp_path):
    r = repo(tmp_path, a_DOT_py="x = 1\n")
    card = {"file": "001_init.sql", "name": "tabla orders"}
    assert cfm.names_it(r, {"file": "o.ts", "text": 'from("orders")', "line": 1}, card)
    assert not cfm.names_it(r, {"file": "o.ts", "text": 'from("users")', "line": 1}, card)


@pytest.mark.parametrize("flow", [
    {"cards": [{"id": 1}]}, {"cards": [{"id": "a", "file": "a.py", "ranges": [1, 2]}]},
    {"cards": [{"id": "a"}], "edges": [{"from": "a", "to": "a", "at": 5}]},
    {"cards": [{"id": "a"}], "edges": [{"from": "a", "to": "a", "proof": "b"}]},
])
def test_malformed_flow_is_explained(tmp_path, flow):
    (tmp_path / "f.json").write_text(json.dumps(flow))
    with pytest.raises(SystemExit, match="format.md"):
        cfm.read_flow(tmp_path / "f.json")


def test_code_with_placeholders_does_not_break_the_page(tmp_path):
    r = repo(tmp_path, a_DOT_py='def a():\n    return "/*FONTS*/ __DATA__ __LANG__"\n')
    (tmp_path / "f.json").write_text(json.dumps({"cards": [{"id": "a", "symbol": "a"}]}))
    cfm.cmd_build(r, args(flows=[str(tmp_path / "f.json")], out=str(tmp_path / "p.html"), lang="en", coverage=None, name=None, editor=False))
    assert "/*FONTS*/ __DATA__ __LANG__" in (tmp_path / "p.html").read_text()


def git_init(path):
    for a in (["init", "-q", "-b", "main"], ["config", "user.email", "a@b.c"], ["config", "user.name", "a"]):
        subprocess.run(["git", "-C", str(path), *a], check=True)


def commit_all(path):
    subprocess.run(["git", "-C", str(path), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(path), "commit", "-qm", "x"], check=True)


def test_diff_of_a_branch_leaves_out_what_the_base_did_since(tmp_path, capsys):
    git_init(tmp_path)
    (tmp_path / "m.py").write_text("def a():\n    return 1\n\ndef b():\n    return 1\n")
    commit_all(tmp_path)
    subprocess.run(["git", "-C", str(tmp_path), "checkout", "-qb", "feat"], check=True)
    (tmp_path / "m.py").write_text("def a():\n    return 2\n\ndef b():\n    return 1\n")
    commit_all(tmp_path)
    subprocess.run(["git", "-C", str(tmp_path), "checkout", "-q", "main"], check=True)
    (tmp_path / "other.py").write_text("def c():\n    return 3\n")
    commit_all(tmp_path)
    subprocess.run(["git", "-C", str(tmp_path), "checkout", "-q", "feat"], check=True)
    cfm.cmd_diff(cfm.Repo(str(tmp_path)), args(base="main", coverage=None, max=12, out=None))
    out = capsys.readouterr().out
    assert "1 functions changed and 0 removed" in out and "REMOVED" not in out and "where this branch left main" in out


def test_commonjs_require_and_module_exports(tmp_path):
    r = repo(tmp_path, lib__users_DOT_js="function list() {}\nexports.save = function () {}\nmodule.exports.list = list\n",
             lib__make_DOT_js="function build() {}\nmodule.exports = build\n",
             app_DOT_js='const users = require("./lib/users")\nconst { save: keep } = require("./lib/users")\nconst make = require("./lib/make")\n'
                        'function run(app) {\n  users.list()\n  keep()\n  make()\n  app.get("/", users.list)\n}\n')
    assert go(r, "run", "list") == ("exact", ["list"])
    assert go(r, "run", "keep") == ("external", []) or go(r, "run", "keep")[1] == ["save"]
    assert go(r, "run", "make") == ("exact", ["build"])
    assert [c.line for c in r.callers[r.one("list", "lib/users.js")[0].key]] == [5, 8]


def test_a_library_from_require_is_not_a_local_function(tmp_path):
    r = repo(tmp_path, a_DOT_js='const session = require("express-session")\nfunction run() { session() }\n')
    assert go(r, "run", "session") == ("external", [])


def test_impact_counts_code_outside_functions(tmp_path, capsys):
    r = repo(tmp_path, users_DOT_js="function listUsers() {}\nmodule.exports = { listUsers }\n",
             app_DOT_js='const { listUsers } = require("./users")\napp.get("/users", listUsers)\n')
    cfm.cmd_impact(r, args(symbol="listUsers", file=None, depth=4, most=40))
    out = capsys.readouterr().out
    assert "(top level) (app.js:2)" in out and "1 found" in out


def test_python_module_inside_a_package_does_not_shadow_the_library(tmp_path):
    r = repo(tmp_path, pkg__json_DOT_py="def dumps(x):\n    pass\n", pkg____init___DOT_py="",
             m_DOT_py="import json\n\ndef run():\n    json.dumps(1)\n")
    assert go(r, "run", "dumps") == ("external", [])


def test_vue_script_and_template(tmp_path):
    r = repo(tmp_path, u_DOT_ts="export function money(n) {}\n",
             C_DOT_vue='<template>\n  <button @click="save">{{ money(1) }}</button>\n</template>\n<script setup lang="ts">\nimport { money } from "./u"\nfunction save() {}\n</script>\n'
                       '<style>\n.a { color: rgb(0,0,0) }\n</style>\n')
    assert r.one("save")[0].start == 6 and not r.broken
    assert sorted((c.name, c.line, c.level) for c in r.calls if c.level != "external") == [("money", 2, "exact"), ("save", 2, "exact")]


def test_languages_without_a_parser_are_named(tmp_path, capsys):
    r = repo(tmp_path, a_DOT_py="def f():\n    pass\n", B_DOT_kt="fun g() {}\n")
    cfm.cmd_overview(r, None)
    cfm.cmd_impact(r, args(symbol="f", file=None, depth=4, most=40))
    out = capsys.readouterr().out
    assert "NOT READ" in out and "Not read, so callers there do not show: Kotlin 1" in out
    assert "Not read: Kotlin 1" in r.one("g")[1]


def test_windows_line_endings_do_not_change_the_code(tmp_path):
    (tmp_path / "a.py").write_bytes(b"def f():\r\n    return 1\r\n")
    r = cfm.Repo(tmp_path)
    assert r.lines["a.py"][:2] == ["def f():", "    return 1"]


def test_big_repo_index_is_reused_until_a_file_changes(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.setenv("CFM_CACHE_AFTER", "0")
    (tmp_path / "p").mkdir()
    (tmp_path / "p" / "a.py").write_text("def one():\n    pass\n")
    assert [s.name for s in cfm.open_repo(tmp_path / "p").syms] == ["one"]
    saved = cfm.cache_path((tmp_path / "p").resolve())
    assert saved.is_file()
    monkeypatch.setattr(cfm.Repo, "__init__", None)  # a second run must not index
    assert [s.name for s in cfm.open_repo(tmp_path / "p").syms] == ["one"]
    monkeypatch.undo()
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.setenv("CFM_CACHE_AFTER", "0")
    (tmp_path / "p" / "a.py").write_text("def two():\n    pass\n")
    assert [s.name for s in cfm.open_repo(tmp_path / "p").syms] == ["two"]


TRACES = {
    "py": ('Traceback (most recent call last):\n  File "/home/x/My Project/src/a.py", line 6, in run\n    helper()\n  File "/home/x/My Project/src/a.py", line 2, in helper\nValueError\n',
           "def helper():\n    raise ValueError\n\n\ndef run():\n    helper()\n", [6, 2]),
    "js": ("/srv/app/src/a.js:2\n  return x.a\n\nTypeError: no\n    at helper (/srv/app/src/a.js:2:10)\n    at run (/srv/app/src/a.js:5:3)\n    at node:internal/x:1:1\n",
           "function helper(x) {\n  return x.a\n}\nfunction run() {\n  helper()\n}\n", [5, 2]),
    "java": ("java.lang.RuntimeException\n\tat com.x.A.helper(A.java:2)\n\tat com.x.A.run(A.java:3)\n\tat java.base/Thread.run(Thread.java:833)\n",
             "class A {\n  void helper() {}\n  void run() { helper(); }\n}\n", [3, 2]),
    "go": ("panic: no\n\ngoroutine 1 [running]:\nmain.helper(...)\n\t/go/src/p/src/a.go:2 +0x1d\nmain.run()\n\t/go/src/p/src/a.go:3 +0x2\n",
           "package main\nfunc helper() { panic(1) }\nfunc run() { helper() }\n", [3, 2]),
}


@pytest.mark.parametrize("ext", TRACES)
def test_trace_reads_a_stack_back_caller_first(tmp_path, capsys, ext):
    log, code, lines = TRACES[ext]
    name = "src__com__x__A_DOT_java" if ext == "java" else f"src__a_DOT_{ext}"
    r = repo(tmp_path, **{name.replace("__com__x__", "__"): code})
    (tmp_path / "log.txt").write_text(log)
    cfm.cmd_trace(r, args(log=str(tmp_path / "log.txt"), out=str(tmp_path / "t.json")))
    got = [int(x) for x in re.findall(r"^\d+\. .*:(\d+)\)", capsys.readouterr().out, re.M)]
    assert got == lines
    flow = json.loads((tmp_path / "t.json").read_text())
    assert len(flow["edges"]) == 1 and not flow["edges"][0].get("unsure")
    assert not cfm.load_flow(r, tmp_path / "t.json")[1]


def test_build_writes_markdown_with_a_diagram(tmp_path):
    r = repo(tmp_path, a_DOT_py="def low():\n    pass\n\ndef run():\n    low()\n")
    (tmp_path / "f.json").write_text(json.dumps({"title": "T", "cards": [{"id": "run", "symbol": "run", "note": "Starts."}, {"id": "low", "symbol": "low"}],
                                                 "edges": [{"from": "run", "to": "low", "at": "low()", "label": 'say "hi"'}]}))
    cfm.cmd_build(r, args(flows=[str(tmp_path / "f.json")], out=str(tmp_path / "docs" / "m.md"), lang="en", coverage=None, name=None, editor=False))
    md = (tmp_path / "docs" / "m.md").read_text()
    assert 'n_run -->|"say \'hi\'"| n_low' in md and "```mermaid" in md and md.startswith("## T")
    assert "1. **run** · [`a.py:4`](<../a.py#L4>): Starts." in md and "```py" not in md and "<details>" not in md
    cfm.cmd_build(r, args(flows=[str(tmp_path / "f.json")], out=str(tmp_path / "m2.md"), lang="en", coverage=None, name=None, editor=False, code=True))
    assert "```py\ndef run():" in (tmp_path / "m2.md").read_text()


def test_trace_keeps_the_stacks_of_a_log_apart(tmp_path, capsys):
    r = repo(tmp_path, a_DOT_py="def one():\n    raise ValueError\n\ndef two():\n    raise KeyError\n\ndef run():\n    one()\n    two()\n")
    tb = 'Traceback (most recent call last):\n  File "a.py", line {0}, in run\n    x()\n    ^^^\n  File "a.py", line {1}, in x\n    raise\nError\n'
    log = "INFO start\n" + tb.format(8, 2) + "INFO retry\n" + tb.format(9, 5) + "INFO retry\n" + tb.format(8, 2)
    (tmp_path / "log.txt").write_text(log)
    cfm.cmd_trace(r, args(log=str(tmp_path / "log.txt"), out=str(tmp_path / "t.json")))
    said = capsys.readouterr().out
    assert "2 different stacks" in said and "seen 2 times" in said
    flow = json.loads((tmp_path / "t.json").read_text())
    assert sorted((e["from"], e["to"]) for e in flow["edges"]) == [("run", "one"), ("run", "two")]  # nothing from one to run


def test_languages_without_a_parser_can_still_be_mapped_by_hand(tmp_path):
    r = repo(tmp_path, A_DOT_kt="class Checkout(val repo: Repo) {\n  fun pay() {\n    repo.save()\n  }\n}\n", B_DOT_kt="class Repo {\n  fun save() {}\n}\n")
    flow = {"title": "T", "cards": [{"id": "pay", "name": "Checkout.pay", "file": "A.kt", "ranges": [[2, 4]]},
                                    {"id": "save", "name": "Repo.save", "file": "B.kt", "ranges": [[2, 2]]}],
            "edges": [{"from": "pay", "to": "save", "at": "repo.save()", "proof": [{"file": "A.kt", "text": "val repo: Repo"}]}]}
    path = tmp_path / "f.json"
    path.write_text(json.dumps(flow))
    built, errors, _ = cfm.load_flow(r, path)
    assert not errors and built["edges"][0]["trust"] == "proof"
    del flow["edges"][0]["proof"][0]["text"]
    path.write_text(json.dumps(flow))
    with pytest.raises(SystemExit, match="proof must look like"):
        cfm.load_flow(r, path)


def test_an_import_inside_a_function_stays_inside_it(tmp_path):
    r = repo(tmp_path, pkg__init___DOT_py="", pkg__a_DOT_py="def go():\n    pass\n", pkg__b_DOT_py="def go():\n    pass\n",
             pkg__main_DOT_py="def one():\n    from .a import go\n    go()\n\ndef two():\n    from .b import go\n    go()\n\n"
                              "def pager():\n    from .a import pager\n    return pager()\n\ndef echo():\n    pager()\n",
             pkg__extra_DOT_py="")
    (tmp_path / "pkg" / "a.py").write_text("def go():\n    pass\n\ndef pager():\n    pass\n")
    r = cfm.Repo(tmp_path)
    at = lambda line: next((c.level, [t.ref.split(" (")[1].split(":")[0] for t in c.targets]) for c in r.calls if c.line == line and c.file == "pkg/main.py")
    assert at(3) == ("exact", ["pkg/a.py"]) and at(7) == ("exact", ["pkg/b.py"])
    assert at(11) == ("exact", ["pkg/a.py"]) and at(14) == ("exact", ["pkg/main.py"])  # outside, the module's own def


def test_what_depends_on_runtime_is_not_called_exact(tmp_path):
    r = repo(tmp_path, pkg__init___DOT_py="", pkg__win_DOT_py="def stream():\n    pass\n",
             pkg__main_DOT_py="import sys\nif sys.platform == 'win32':\n    from .win import stream\nelse:\n    def stream():\n        pass\n\n"
                              "def use():\n    stream()\n\n"
                              "class Cache:\n    def __init__(self, size=None):\n        if size:\n            self.size = size\n\n"
                              "    def size(self, v):\n        return 1\n\n    def add(self, v):\n        return self.size(v)\n\n"
                              "def split(sep):\n    if callable(sep):\n        check = sep\n    else:\n        def check(x):\n            return x == sep\n    return check(1)\n")
    level = lambda caller, name: go(r, caller, name)[0]
    assert level("use", "stream") == "dispatch" and len(go(r, "use", "stream")[1]) == 2
    assert level("Cache.add", "size") == "dispatch"
    assert level("split", "check") == "dispatch"


def test_a_browser_global_is_not_a_repo_type_with_the_same_name(tmp_path):
    r = repo(tmp_path, src__types_DOT_ts="export interface Response {\n  text(): string\n}\nexport class Event {\n  static stop() {}\n}\n",
             src__a_DOT_ts="export async function load(res: Response) {\n  await res.text()\n  Event.stop()\n}\n",
             src__b_DOT_ts="import type { Response } from './types'\nexport function read(res: Response) {\n  res.text()\n}\n")
    level = lambda f, name: next(c.level for c in r.calls if c.file == f and c.name == name)
    assert level("src/a.ts", "text") == "external" and level("src/a.ts", "stop") == "external"
    assert level("src/b.ts", "text") != "external"


def test_a_type_import_does_not_bind_a_call_and_a_folder_import_skips_its_tests(tmp_path):
    r = repo(tmp_path, src__index_DOT_ts="export type Child = string\n",
             src__a_DOT_test_DOT_ts="export function Child() {}\nexport function helper() {}\n",
             src__main_DOT_ts="import type { Child } from '.'\nimport { helper } from '.'\n"
                              "const Child = vi.fn(() => 1)\nexport function run() {\n  Child()\n  helper()\n}\n")
    found = {c.name: (c.level, [t.file for t in c.targets]) for c in r.calls if c.file == "src/main.ts"}
    assert found["Child"][1] == ["src/main.ts"] and found["helper"][0] != "exact"


def test_a_destructured_local_is_not_the_function_of_the_same_name(tmp_path):
    r = repo(tmp_path, src__a_DOT_js="export function produce() {}\nit('x', () => {\n  const { produce } = make()\n  produce()\n})\nexport function run() {\n  produce()\n}\n")
    assert [c.level for c in sorted(r.calls, key=lambda c: c.line) if c.name == "produce"] == ["external", "exact"]


def test_a_minified_bundle_is_left_out(tmp_path, capsys):
    r = repo(tmp_path, src__a_DOT_js="export function run() {}\n", public__app_DOT_js="function a(){};" * 600 + "\n")
    assert [s.name for s in r.syms] == ["run"]
    cfm.cmd_overview(r, args())
    assert "minified" in capsys.readouterr().out


def test_tables_are_grouped_in_the_diagram_and_run_directly_scripts_are_listed(tmp_path, capsys):
    r = repo(tmp_path, main_DOT_py="def save(db):\n    db.run('INSERT INTO orders VALUES (1)')\n\nif __name__ == '__main__':\n    save(None)\n",
             db__schema_DOT_sql="CREATE TABLE orders (id int);\n")
    flow = {"title": "T", "cards": [{"id": "save", "symbol": "save"},
                                    {"id": "orders", "name": "tabla orders + trigger x", "group": "Base de datos", "file": "db/schema.sql", "ranges": [[1, 1]]}],
            "edges": [{"from": "save", "to": "orders", "at": "INSERT INTO orders", "proof": [{"file": "db/schema.sql", "text": "CREATE TABLE orders"}]}]}
    (tmp_path / "f.json").write_text(json.dumps(flow))
    cfm.cmd_build(r, args(flows=[str(tmp_path / "f.json")], out=str(tmp_path / "m.md"), lang="es", coverage=None, name=None, editor=False, code=False))
    md, err = (tmp_path / "m.md").read_text(encoding="utf-8"), capsys.readouterr().err
    assert 'subgraph g1["Base de datos"]' in md and "-.->" in md and "<details>" in md and "según una cita" not in md
    assert "no quote names" not in err  # "tabla orders + trigger x" is named by CREATE TABLE orders
    seed = {"name": "datos iniciales", "file": "db/schema.sql"}
    assert cfm.names_it(r, {"file": "main.py", "line": 1, "text": 'open("db/schema.sql")'}, seed)  # the file name still counts
    assert not cfm.names_it(r, {"file": "main.py", "line": 1, "text": "a table"}, {"name": "tabla table", "file": "db/schema.sql"})
    cfm.cmd_overview(r, args())
    assert "main.py:4 (run directly)" in capsys.readouterr().out


def test_docstrings_are_folded_but_the_code_under_them_is_not():
    rows = ["def f(a):", '    """Summary.', "", "    Long story.", "    More.", '    """', "    return g(a)"]
    card = {"code": [[i + 1, t] for i, t in enumerate(rows)]}
    cfm.fold(card, {7})
    assert [len(r) == 3 for r in card["code"]] == [False, False, True, True, True, True, False]
    sql = {"code": [[1, "def f(db):"], [2, "    db.run("], [3, '        """select *'], [4, "        from a"], [5, "        where b"], [6, '        """)']]}
    cfm.fold(sql, set())
    assert not any(len(r) == 3 for r in sql["code"])
