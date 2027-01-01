#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.10"
# dependencies = [
#   "tree-sitter>=0.25", "tree-sitter-python", "tree-sitter-java", "tree-sitter-javascript",
#   "tree-sitter-typescript", "tree-sitter-go", "tree-sitter-rust", "tree-sitter-c-sharp",
#   "tree-sitter-php", "tree-sitter-ruby",
# ]
# ///
"""code-flow-map: trace a real flow through a codebase and draw it, checking every arrow.

The program never guesses silently. Each call is resolved to a level:
  exact     one possible target after looking at scope, imports, declared types and inheritance
  dispatch  the type is known but several implementations can answer
  guess     only the name matches
"""
import argparse, collections, difflib, functools, gc, hashlib, importlib, json, os, pathlib, pickle, posixpath, re, subprocess, sys, time

HERE = pathlib.Path(__file__).resolve().parent
LANGS = {
    "python": (["py"], "tree_sitter_python", "language"),
    "java": (["java"], "tree_sitter_java", "language"),
    "javascript": (["js", "jsx", "mjs", "cjs"], "tree_sitter_javascript", "language"),
    "typescript": (["ts", "mts", "cts"], "tree_sitter_typescript", "language_typescript"),
    "tsx": (["tsx"], "tree_sitter_typescript", "language_tsx"),
    "go": (["go"], "tree_sitter_go", "language"),
    "rust": (["rs"], "tree_sitter_rust", "language"),
    "csharp": (["cs"], "tree_sitter_c_sharp", "language"),
    "php": (["php"], "tree_sitter_php", "language_php"),
    "ruby": (["rb"], "tree_sitter_ruby", "language"),
}
EXT = {e: l for l, (es, _, _) in LANGS.items() for e in es}
MIXED = ("vue", "svelte", "astro")  # markup with a script inside: the script is read as TypeScript
EXT.update({e: "typescript" for e in MIXED})
UNREAD = {"kt": "Kotlin", "kts": "Kotlin", "swift": "Swift", "c": "C", "h": "C/C++ headers", "cc": "C++", "cpp": "C++", "cxx": "C++", "hpp": "C++",
          "m": "Objective-C", "mm": "Objective-C", "dart": "Dart", "scala": "Scala", "ex": "Elixir", "exs": "Elixir", "lua": "Lua", "r": "R", "jl": "Julia",
          "sh": "Shell", "ps1": "PowerShell", "tf": "Terraform", "clj": "Clojure", "hs": "Haskell", "erl": "Erlang", "zig": "Zig", "pl": "Perl",
          "sol": "Solidity", "groovy": "Groovy", "ipynb": "Jupyter notebooks"}
SCRIPT = re.compile(rb"(<script\b[^>]*>)(.*?)</script\s*>", re.S | re.I)
FRONT = re.compile(rb"\A(\s*---\r?\n)(.*?)\n---", re.S)
# in markup: a function named in an event attribute, or called inside an expression
HANDLER = re.compile(r"""(?:@[\w.:-]+|v-on:[\w.:-]+|on:[\w|]+|\bon[a-zA-Z]+)\s*=\s*["{]\s*([A-Za-z_$][\w$]*)\s*["}]|(?<![\w.$#-])([A-Za-z_$][\w$]*)\(""")


def only_script(f, src):
    """The same file with everything but its code blanked, so line numbers stay true."""
    spans = [m.span(2) for m in SCRIPT.finditer(src)]
    if f.endswith(".astro") and (m := FRONT.match(src)):
        spans.append(m.span(2))
    out = bytearray(b if b in (10, 13) else 32 for b in src)
    for a, b in spans:
        out[a:b] = src[a:b]
    return bytes(out)


def unread(files):
    """Code this tool cannot read, by language. Silence about it would look like "nothing calls this"."""
    return collections.Counter(n for f in files if (n := UNREAD.get(f.rsplit(".", 1)[-1].lower())) and not SKIP & set(pathlib.PurePath(f).parts[:-1]))


def unread_note(r):
    n = unread(r.all_files)
    return ", ".join(f"{k} {v}" for k, v in n.most_common(6))
SKIP = {"node_modules", "dist", "build", "target", "vendor", ".git", ".next", ".venv", "venv", "__pycache__", "coverage", "out"}
CLASSES = {"class_definition", "class_declaration", "abstract_class_declaration", "interface_declaration", "enum_declaration",
           "record_declaration", "annotation_type_declaration", "struct_declaration", "trait_declaration", "type_spec",
           "struct_item", "enum_item", "trait_item", "class", "module"}
FUNCS = {"function_definition", "method_declaration", "constructor_declaration", "function_declaration",
         "generator_function_declaration", "method_definition", "method_signature", "abstract_method_signature",
         "function_item", "function_signature_item", "local_function_statement", "method", "singleton_method"}
ARROWS = {"arrow_function", "function_expression", "generator_function", "function"}
SELF = {"this", "self", "super", "super()", "$this", "cls", "Self", "static", "parent", "base"}
JS = {"javascript", "typescript", "tsx"}
# names every JavaScript file sees without importing them: a repo type called the same is another thing
WEB = set("""AbortController AbortSignal Array ArrayBuffer Audio Blob Boolean Buffer Cache Comment Console Crypto CryptoKey Date
Document DOMException Element Error Event EventTarget File FileReader FormData Function Headers History HTMLElement Image Iterator JSON
Location Lock Map Math MessageChannel MessagePort Navigator Node Notification Number Object Option Performance Promise Proxy Range
RegExp ReadableStream Request Response Screen Selection Set Storage String Symbol Text TextDecoder TextEncoder TransformStream URL
URLSearchParams WeakMap WeakSet WebSocket Window Worker WritableStream""".split())
CTORS = ("__init__", "__new__", "__post_init__", "constructor", "initialize", "__construct")
# places where a bare name hands a function over instead of calling it
HANDS = {"arguments", "argument_list", "decorator", "keyword_argument", "pair", "list", "tuple", "array", "return_statement",
         "assignment", "assignment_expression", "variable_declarator", "jsx_expression"}
SECRET = re.compile(r"(^|/)(\.env(\.(?!example|sample|template)[^/]*)?|\.(npmrc|pypirc|netrc|pgpass|htpasswd|git-credentials)"
                    r"|(credentials|secrets?|service[-_]?account)[^/]*\.(json|ya?ml|toml|ini|properties|xml|txt)"
                    r"|[^/]*\.(pem|key|p12|pfx|jks|keystore)|id_(rsa|dsa|ecdsa|ed25519)[^/]*)$", re.I)
TOKENS = re.compile(r"\b(sk-(?=[\w-]*\d)[\w-]{8,}|(sk|rk)_live_\w{8,}|gh[pousr]_\w{16,}|github_pat_\w{20,}|npm_\w{8,}|AKIA[0-9A-Z]{16}"
                    r"|AIza[\w-]{30,}|xox[abprs]-[\w-]{10,}|eyJ[\w-]{8,}\.[\w-]{8,}\.[\w-]{8,})")
# a quoted literal given to a name that says it is secret
ASSIGNED = re.compile(r"""((?:api[_-]?key|secret|token|passw(?:or)?d|passwd|private[_-]?key|auth[_-]?key|access[_-]?key)[\w-]*["']?\s*(?::\s*[\w\[\]]+\s*)?(?:=|:|:=|=>)\s*[rbf]?(["'`]))((?!/|(?-i:[A-Z0-9_]+["'`])|(?:current|new)-password["'`])[^"'`\s$<{]{6,})(\2)""", re.I)
URLPASS = re.compile(r"(\b[a-z][a-z0-9+.-]*://[^/\s:@\"']+:)([^@/\s\"'${]{3,})(@)", re.I)
# config files write values without quotes
CONFIG = re.compile(r"\.(ya?ml|toml|ini|cfg|conf|properties|env[\w.]*)$", re.I)
BARE = re.compile(r"""^(\s*(?:-\s*)?(?:export\s+)?[\w.-]*(?:secret|token|passw(?:or)?d|passwd|api[_.-]?key|private[_.-]?key|access[_.-]?key)[\w.-]*\s*[:=]\s*)(?!["'$<{\[|>&*]|(?:true|false|null|none)\b)([^\s#]{4,})""", re.I)
HIDDEN = "«redacted»"
TESTS = re.compile(r"(^|/)(tests?|__tests__|spec|testing)/|(\.|_)(test|spec)\.\w+$|(^|/)test_|Tests?\.java$")


class Sym:
    __slots__ = "name qual kind file start end parent bases lang calls abstract arity scope prop body params member".split()

    def __init__(self, **k):
        self.calls = []
        for a in self.__slots__:
            if a != "calls":
                setattr(self, a, k.get(a))

    @property
    def key(self):
        return (self.file, self.qual, self.start)

    @property
    def ref(self):
        return f"{self.qual} ({self.file}:{self.start})"


class Call:
    __slots__ = "name recv line new ref caller file lang targets level args prop".split()

    def __init__(self, name, recv, line, new=False, ref=False, prop=False):
        self.name, self.recv, self.line, self.new, self.ref = name, recv, line, new, ref
        self.targets, self.level, self.args, self.prop = [], None, None, prop


@functools.lru_cache(None)
def parser(lang):
    import tree_sitter as T
    _, mod, fn = LANGS[lang]
    return T.Parser(T.Language(getattr(importlib.import_module(mod), fn)()))


def txt(n):
    return n.text.decode("utf-8", "replace") if n is not None else ""


def wraps(n, depth=0):
    """memo(() => ...), route(idempotent(async () => ...)): a function handed to one or more wrappers."""
    args = n.child_by_field_name("arguments") if n.type == "call_expression" else None
    return args is not None and depth < 4 and any(a.type in ARROWS or wraps(a, depth + 1) for a in args.named_children)


def redact(value, count):
    """Blank out what looks like a secret in everything that goes into the page. A pattern filter, not a guarantee."""
    if isinstance(value, dict):
        return {k: redact(v, count) for k, v in value.items()}
    if isinstance(value, list):
        if len(value) >= 2 and isinstance(value[0], int) and isinstance(value[1], str):  # a line of code
            return [value[0], redact(value[1], count), *value[2:]]
        return [redact(v, count) for v in value]
    if not isinstance(value, str):
        return value
    value, a = TOKENS.subn(HIDDEN, value)
    value, b = ASSIGNED.subn(lambda m: m[1] + HIDDEN + m[4], value)
    value, c = URLPASS.subn(lambda m: m[1] + HIDDEN + m[3], value)
    count[0] += a + b + c
    if "PRIVATE KEY-----" in value:
        count[0] += 1
        return HIDDEN
    return value


ASSIGNS = re.compile(r"^[ \t]*([A-Za-z_]\w*)[ \t]*(?::[^=\n]+)?=(?!=)|\b(?:const|let|var)\s+([\w$]+)\b(?!\s*=\s*(?:async\b|function\b|\())"
                     r"|\b(?:for|as)\s+([A-Za-z_]\w*)\b|(?<![\w.])([A-Za-z_]\w*)\s*:=", re.M)
UNPACKS = re.compile(r"\b(?:const|let|var)\s*[\[{]([^=;]{0,400})=")


REQUIRED = re.compile(r"""\b(?:const|let|var)\s+(?:\{[^}]*\}|[\w$]+)\s*=\s*(?:await\s+)?(?:require|import)\(\s*['"][^\n]*""")


rx = functools.lru_cache(None)(re.compile)  # patterns are built per variable name: keep them all


def chained(text, i):
    """`x = Spec(">1").to_range()`: what is assigned is the result of the last call, not a Spec. `i` is the opening bracket."""
    if text[i] not in "(":
        return False
    depth = 0
    for j in range(i, min(len(text), i + 4000)):
        depth += (text[j] in "([{") - (text[j] in ")]}")
        if not depth:
            return re.match(r"\s*\??\.\s*[A-Za-z_#]", text[j + 1:j + 80]) is not None
    return False


def list_files(root):
    try:
        out = subprocess.run(["git", "-C", str(root), "ls-files", "-co", "--exclude-standard", "-z"],
                             capture_output=True, check=True).stdout.decode("utf-8", "replace")
        names = [f for f in out.split("\0") if f]
    except (subprocess.CalledProcessError, FileNotFoundError):
        names = [p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()]
    return sorted(f for f in set(names) if not SKIP & set(pathlib.PurePath(f).parts[:-1]))


class Repo:
    def __init__(self, root):
        self.root = pathlib.Path(root).resolve()
        if not self.root.is_dir():
            sys.exit(f"Not a folder: {root}")
        self.all_files = list_files(self.root)
        self.syms, self.calls, self.lines, self.imports, self.broken, self.default = [], [], {}, {}, [], {}
        self.local_imports, self.minified = collections.defaultdict(list), []
        self.type_only, self.unpacked = collections.defaultdict(set), collections.defaultdict(list)
        self.static, self._outer, self._by_file, self._funcs, self._text = collections.defaultdict(list), {}, {}, collections.defaultdict(list), {}
        self._types, self._elsewhere, self._holds, self._tops, self._kin = {}, {}, set(), [], {}
        for f in self.all_files:
            lang = EXT.get(f.rsplit(".", 1)[-1].lower())
            p = self.root / f
            if not lang or not p.is_file() or p.is_symlink() or p.stat().st_size > 800_000:
                continue
            src = p.read_bytes()
            if lang in JS and len(src) > 5000 and len(src) > 200 * (src.count(b"\n") + 1):  # a committed bundle, not code anyone reads
                self.minified.append(f)
                continue
            self._file(f, lang, src)
        mod = self.root / "go.mod"
        m = re.search(r"^module\s+(\S+)", mod.read_text(encoding="utf-8", errors="replace"), re.M) if mod.is_file() else None
        self._module_name = m.group(1) if m else ""
        self.by_name, self.kids = collections.defaultdict(list), collections.defaultdict(list)
        self.members, self.classes = collections.defaultdict(list), collections.defaultdict(list)
        for s in self.syms:
            self.by_name[s.name].append(s)
            if s.kind == "class":
                self.classes[s.name].append(s)
                for b in s.bases or []:
                    self.kids[b].append(s)
            if s.parent:
                self.members[(s.parent, s.name)].append(s)
        for x in self.syms:
            if x.kind == "func":
                self._funcs[x.file].append(x)
        self._holds = {(k.name, k.file) for v in self.classes.values() for k in v}
        self._tops = [k for v in self.classes.values() for k in v if k.scope is None and k.lang in JS]
        self.callers, self._props = collections.defaultdict(list), {s.name for s in self.syms if s.prop}
        for c in self.calls:
            c.targets, c.level = self.resolve(c)
            for t in {t.key: t for t in self.lands(c)}.values():
                self.callers[t.key].append(c)
        # a value passed along that turned out to be no function is not a call: forget it
        noise = lambda c: c.ref and c.recv is not None and not c.targets
        self.calls = [c for c in self.calls if not noise(c)]
        for x in self.syms:
            x.calls = [c for c in x.calls if not noise(c)]

    def lands(self, c):
        """Where a call really arrives: creating an object also runs its constructor."""
        out = list(c.targets)
        for t in c.targets:
            if t.kind == "class" and not c.ref:
                for name in (t.name,) if t.lang in ("java", "csharp") else CTORS:
                    up = self._family(t.name, name, start=[t])[0]
                    out += self._narrow(c, up)[0] if up else []
        return out

    def text(self, f):
        if f not in self.lines:
            p = (self.root / f).resolve()
            if self.root not in p.parents or not p.is_file() or SECRET.search(f) or SECRET.search(p.relative_to(self.root).as_posix()):
                return None
            self.lines[f] = p.read_text(encoding="utf-8", errors="replace").split("\n")
        return self.lines[f]

    # ---------- reading one file
    def _template(self, f, code):
        """Calls made from the markup around a script: event handlers and expressions."""
        style = False
        for i, (line, script) in enumerate(zip(self.lines[f], code.decode("utf-8", "replace").split("\n")), 1):
            style = (style or "<style" in line) and "</style>" not in line
            if style or script.strip() or "<script" in line:
                continue
            for m in HANDLER.finditer(line):
                c = Call(m[1] or m[2], None, i, ref=bool(m[1]))
                c.caller, c.file, c.lang = None, f, "typescript"
                self.calls.append(c)

    def _file(self, f, lang, src):
        mixed = f.rsplit(".", 1)[-1].lower() in MIXED
        code = only_script(f, src) if mixed else src
        tree = parser(lang).parse(code)
        if tree.root_node.has_error:
            self.broken.append(f)
        self.lines[f] = src.decode("utf-8", "replace").replace("\r\n", "\n").split("\n")  # Windows checkouts
        self.imports[f] = {}
        before = len(self.syms)
        stack = [(tree.root_node, None, None, None)]
        while stack:
            n, scope, cls, inside = stack.pop()
            t = n.type
            made = self._define(n, t, f, lang, scope, cls)
            if made:
                made.scope, scope = inside, made
                if made.kind == "class":
                    cls = made.name
            elif t == "impl_item":
                cls = re.sub(r"<.*", "", txt(n.child_by_field_name("type")))
                trait = re.sub(r"<.*", "", txt(n.child_by_field_name("trait")))
                if trait:
                    self.syms.append(Sym(name=cls, qual=cls, kind="impl", file=f, start=n.start_point[0] + 1,
                                         end=n.end_point[0] + 1, bases=[trait], lang=lang))
                    self.syms[-1].kind = "class"
            if "import" in t or t == "use_declaration" or t == "variable_declarator" and lang in JS:
                if t == "variable_declarator" and (k := n.child_by_field_name("name")) is not None and k.type.endswith("_pattern") \
                        and not re.match(r"\(?\s*(?:await\s+)?(?:require|import)\(", txt(n.child_by_field_name("value"))):
                    a, b = inside or (1, len(self.lines[f]))  # `const { x } = thing`: x is that, whatever else is called x
                    self.unpacked[f] += [(a, b, name) for name in re.findall(r"(?:^|[{\[,:])\s*(?:\.\.\.)?([\w$]+)\s*(?=[,}\]=]|$)", txt(k))]
                got = {} if inside else self.imports[f]
                self._import(n, t, f, lang, got)
                if inside:
                    self.local_imports[f] += [(*inside, name, source) for name, source in got.items()]
            if lang in JS and t in ("export_statement", "assignment_expression"):
                self._exported(n, t, f)
            for c in self._calls(n, t, lang):
                c.caller, c.file, c.lang = scope, f, lang
                self.calls.append(c)
                if scope:
                    scope.calls.append(c)
            if t in FUNCS or t in ARROWS or t == "lambda":
                inside = (n.start_point[0] + 1, n.end_point[0] + 1)  # what is defined in here is only visible in here
            stack.extend((k, scope, cls, inside) for k in reversed(n.named_children))
        if mixed:
            self._template(f, code)
        # an import written inside a function also counts for the whole file, unless the name means something else there
        taken = {x.name for x in self.syms[before:] if x.parent is None and x.scope is None}
        inner = collections.defaultdict(set)
        for *_, name, source in self.local_imports.get(f, ()):
            inner[name].add(source)
        for name, sources in inner.items():
            if name not in taken and len(sources) == 1:
                self.imports[f].setdefault(name, next(iter(sources)))

    def _define(self, n, t, f, lang, scope, cls):
        kind, name, node, assigned, owner = None, None, n, False, None
        if t in CLASSES and n.child_by_field_name("name"):
            kind, name = "class", txt(n.child_by_field_name("name"))
        elif t in FUNCS and n.child_by_field_name("name"):
            kind, name = "func", txt(n.child_by_field_name("name"))
        elif t in ("variable_declarator", "public_field_definition", "field_definition", "pair") and lang in JS:
            v = n.child_by_field_name("value")
            k = n.child_by_field_name("name") or n.child_by_field_name("property") or n.child_by_field_name("key")
            if v is None or k is None or k.type.endswith("pattern"):
                return None
            if t == "variable_declarator" and re.match(r"\(?\s*(?:await\s+)?(?:require|import)\(\s*['\"]", txt(v)):
                return None  # an import, not something defined here
            wrapped = wraps(v)
            top = t == "variable_declarator" and n.parent.parent is not None and n.parent.parent.type in ("program", "export_statement")
            if v.type in ARROWS or (wrapped and t != "pair") or top:
                kind, name = ("func" if v.type in ARROWS or wrapped else "var"), txt(k).strip("'\"")
                if t == "variable_declarator":
                    node = n.parent if n.parent.parent.type != "export_statement" else n.parent.parent
        elif t == "assignment_expression" and lang in JS:
            left, v = n.child_by_field_name("left"), n.child_by_field_name("right")
            if left is None or v is None or v.type not in ARROWS:
                return None
            m = re.fullmatch(r"((?:module\.)?exports|this|[A-Za-z_$][\w$]*(?:\.prototype)?)\.([A-Za-z_$][\w$]*)", txt(left))
            if not m or m[1] not in ("this", "exports", "module.exports") and not m[1].endswith(".prototype") and scope is not None:
                return None
            if txt(left) == "module.exports":
                if v.child_by_field_name("name") is None:
                    return None
                name, owner = txt(v.child_by_field_name("name")), None
            else:
                name, owner = m[2], None if m[1].endswith("exports") else cls if m[1] == "this" else m[1].removesuffix(".prototype")
            kind, node, assigned = "func", n.parent if n.parent.type == "expression_statement" else n, True
        if not name:
            return None
        if t == "function_declaration" and n.parent.type == "export_statement" or t.endswith("class_declaration") and n.parent.type == "export_statement":
            node = n.parent
        if n.parent is not None and n.parent.type == "decorated_definition":
            node = n.parent
        parent = cls
        if lang == "go" and t == "method_declaration":
            m = re.search(r"(\w+)(?:\[[^\]]*\])?\s*\)$", txt(n.child_by_field_name("receiver")))
            parent = m.group(1) if m else None
        if kind == "class":
            parent = None
        elif lang in JS or lang == "python":
            if scope is not None and scope.kind != "class":
                parent = scope.qual
        if assigned:
            parent = owner
        s = Sym(name=name, qual=f"{parent}.{name}" if parent else name, kind=kind, file=f, lang=lang, parent=parent,
                start=node.start_point[0] + 1, end=node.end_point[0] + 1, bases=self._bases(n) if kind == "class" else [],
                abstract=kind == "func" and "signature" in t or kind == "func" and lang in ("java", "csharp") and t == "method_declaration" and n.child_by_field_name("body") is None)
        deco = " ".join(txt(k) for k in node.named_children if k.type == "decorator") if node.type == "decorated_definition" else ""
        s.member = lang in JS and t not in ("variable_declarator", "function_declaration", "generator_function_declaration") and kind == "func" and not (assigned and owner is None)
        if kind == "func":
            s.prop = bool(re.search(r"@(?:[\w.]*\bproperty|[\w.]*cached_property)\b", deco)) or lang in JS and t == "method_definition" and any(k.type == "get" for k in n.children)
            s.abstract = s.abstract or bool(re.search(r"@(?:\w+\.)?overload\b", deco))
            fn = n if n.child_by_field_name("body") else n.child_by_field_name("value") or n.child_by_field_name("right")
            b = fn.child_by_field_name("body") if fn is not None else None
            s.body = b.start_point[0] + 1 + (lang != "python") if b is not None else None
            given = fn and (fn.child_by_field_name("parameters") or fn.child_by_field_name("parameter"))
            s.params = set(re.findall(r"[A-Za-z_$][\w$]*", txt(given))) if given else set()
        ps = n.child_by_field_name("parameters") if kind == "func" and lang in ("java", "csharp") else None
        if ps is not None:
            named = [k for k in ps.named_children if "parameter" in k.type and k.type != "receiver_parameter"]
            s.arity = (len(named), any(k.type == "spread_parameter" or txt(k).startswith("params ") for k in named))
        self.syms.append(s)
        return s

    @staticmethod
    def _bases(n):
        out = []
        for c in n.children:
            if c.type in ("argument_list", "superclass", "super_interfaces", "extends_interfaces", "class_heritage", "extends_type_clause",
                          "base_list", "base_clause", "class_interface_clause", "trait_bounds"):
                flat = re.sub(r"<[^<>]*>", "", re.sub(r"<[^<>]*>", "", txt(c)))
                flat = re.sub(r"\b\w+\s*=\s*[^,)]+", "", flat)
                out += [w.split(".")[-1] for w in re.findall(r"[A-Za-z_][\w.]*", flat) if w not in ("extends", "implements", "with")]
        return out

    def _exported(self, n, t, f):
        """What a file hands over as its default: a name of its own, or the file it passes through."""
        if t == "export_statement":
            if not any(k.type == "default" for k in n.children):
                return
            v = n.child_by_field_name("declaration") or n.child_by_field_name("value")
        elif txt(n.child_by_field_name("left")) == "module.exports":
            v = n.child_by_field_name("right")
        else:
            return
        while v is not None and v.type == "assignment_expression":
            v = v.child_by_field_name("right")
        if v is None:
            return
        if v.type == "identifier":
            self.default[f] = ("name", txt(v))
        elif v.child_by_field_name("name") is not None:
            self.default[f] = ("name", txt(v.child_by_field_name("name")))
        elif m := re.match(r"""require\(\s*['"](\.[^'"]*)['"]\s*\)$""", txt(v)):
            self.default[f] = ("from", m[1])

    def _default_of(self, f, mod, hops=0):
        """The function or class that `require(mod)` or `import x from mod` gives, seen from file `f`."""
        if not mod.startswith(".") or hops > 3:
            return []
        want = posixpath.normpath(posixpath.join(os.path.dirname(f), mod))
        stem = "" if want == "." else want
        for g in [want] + [f"{stem}{e}" for e in (".js", ".ts", ".tsx", ".jsx", ".mjs", ".cjs")] + [f"{stem}{'/' if stem else ''}index{e}" for e in (".js", ".ts", ".tsx")]:
            if g in self.default:
                kind, v = self.default[g]
                if kind == "from":
                    return self._default_of(g, v, hops + 1)
                return [s for s in self.by_name.get(v, []) if s.file == g and s.parent is None and s.kind != "var"]
        return []

    def _imports_at(self, f, line):
        """What each imported name means on this line: a function's own imports win inside it."""
        near = [(a, name, source) for a, b, name, source in self.local_imports.get(f, ()) if a <= line <= b]
        base = self.imports.get(f, {})
        return {**base, **{name: source for _, name, source in sorted(near, key=lambda x: x[0])}} if near else base

    def _import(self, n, t, f, lang, imp):
        s = txt(n)
        if lang in JS and t == "variable_declarator":  # const x = require("./y"), const {a, b: c} = await import("./y")
            k, v = n.child_by_field_name("name"), n.child_by_field_name("value")
            m = v is not None and re.match(r"""(?:await\s+)?(?:require|import)\(\s*['"]([^'"]+)['"]\s*\)(?:\s*\.\s*([\w$]+))?\s*\)?\s*$""", txt(v).lstrip("( "))
            if m and k is not None:
                if k.type == "identifier":
                    imp[txt(k)] = (m[1], m[2])
                elif k.type == "object_pattern":
                    for part in re.finditer(r"([\w$]+)(?:\s*:\s*([\w$]+))?", txt(k)):
                        imp[part[2] or part[1]] = (m[1], part[1])
        elif lang in JS and t == "import_statement":
            m = re.search(r"""['"]([^'"]+)['"]\s*;?\s*$""", s)
            if m:
                for part in re.findall(r"[\w$]+(?:\s+as\s+[\w$]+)?", re.sub(r"\bfrom\b.*$|^import(\s+type)?|\btype\b", " ", s, flags=re.S)):
                    w = re.split(r"\s+as\s+", part)
                    imp[w[-1]] = (m.group(1), w[0])
                    if re.match(r"import\s+type\b", s) or re.search(rf"\btype\s+(?:[\w$]+\s+as\s+)?{re.escape(w[-1])}\b", s):
                        self.type_only[f].add(w[-1])
        elif lang == "python" and t == "import_from_statement":
            mod = txt(n.child_by_field_name("module_name"))
            for c in n.children_by_field_name("name"):
                w = re.split(r"\s+as\s+", txt(c))
                imp[w[-1]] = (mod, w[0])
        elif lang == "python" and t == "import_statement":
            for c in n.children_by_field_name("name"):
                w = re.split(r"\s+as\s+", txt(c))
                imp[w[-1]] = (w[0], None)
        elif lang == "java" and t == "import_declaration":
            m = re.search(r"import\s+(static\s+)?([\w.]+)", s)
            if m:
                parts = m.group(2).split(".")
                imp[parts[-1]] = (".".join(parts[:-1] if m.group(1) else parts), parts[-1])
                if m.group(1):
                    self.static[f, parts[-1]].append(parts[-2])
        elif lang == "go" and t == "import_spec":
            path = txt(n.child_by_field_name("path")).strip('"`')
            imp[txt(n.child_by_field_name("name")) or path.split("/")[-1]] = (path, None)

    def _calls(self, n, t, lang):
        fn = n.child_by_field_name
        out = []

        def add(node, recv=None, **k):
            if node is not None:
                name = re.sub(r"<.*", "", txt(node), flags=re.S).split(".")[-1].split("::")[-1].strip()
                if re.fullmatch(r"#?[\w$]+[!?]?", name):
                    out.append(Call(name, re.sub(r"\s+", "", txt(recv)) if recv is not None else None, node.end_point[0] + 1, **k))
                    if lang in ("java", "csharp") and not k.get("ref") and fn("arguments") is not None:
                        out[-1].args = len([x for x in fn("arguments").named_children if "comment" not in x.type])
        if t in ("call", "call_expression", "invocation_expression", "function_call_expression"):
            c = fn("function")
            if lang == "ruby":
                if txt(fn("method")) == "new" and fn("receiver"):
                    add(fn("receiver"), new=True)
                else:
                    add(fn("method"), fn("receiver"))
            elif c is not None:
                if c.type in ("generic_function", "instantiation_expression"):
                    c = c.child_by_field_name("function") or c.named_children[0]
                g = c.child_by_field_name
                r = g("object") or g("operand") or g("value") or g("expression") or g("path")
                add(g("attribute") or g("property") or g("field") or g("name") or (c if c.type in ("identifier", "name", "qualified_name") else None), r)
        elif t == "method_invocation":
            add(fn("name"), fn("object"))
        elif t in ("member_call_expression", "nullsafe_member_call_expression"):
            add(fn("name"), fn("object"))
        elif t == "scoped_call_expression":
            add(fn("name"), fn("scope"))
        elif t == "object_creation_expression":
            add(fn("type") or next((k for k in n.named_children if k.type in ("name", "qualified_name")), None), new=True)
        elif t == "new_expression":
            add(fn("constructor"), new=True)
        elif t == "method_reference" and len(n.named_children) > 1:
            add(n.named_children[-1], n.named_children[0], ref=True)
        elif t in ("jsx_self_closing_element", "jsx_opening_element") and fn("name") and txt(fn("name"))[:1].isupper():
            add(fn("name"))
        elif t in HANDS and lang in JS | {"python", "go"} and not (t == "assignment_expression" and re.match(r"(module\.)?exports\b", txt(fn("left")))):  # exporting is not using
            named = fn("name") or fn("left") or fn("key")
            for k in n.named_children:
                if k.type == "identifier" and k != named:
                    add(k, ref=True)
                elif k.type in ("member_expression", "attribute") and k != named:
                    add(k.child_by_field_name("property") or k.child_by_field_name("attribute"), k.child_by_field_name("object"), ref=True)
        elif t in ("attribute", "member_expression") and lang in JS | {"python"}:
            up = n.parent
            if not (up.type in ("call", "call_expression") and up.child_by_field_name("function") == n) and up.child_by_field_name("left") != n:
                add(fn("attribute") or fn("property"), fn("object"), prop=True)
        return out

    # ---------- resolving a call to its possible targets
    def _homes(self, cls, file, line):
        """Which classes called `cls` this place of the code can mean. Different files often repeat a name."""
        ks = self.classes.get(cls, [])
        if len(ks) < 2:
            return ks
        if file not in {k.file for k in ks} if len(ks) < 9 else (cls, file) not in self._holds:
            if (cls, file) not in self._elsewhere:
                self._elsewhere[cls, file] = self._abroad(cls, ks, file)
            return self._elsewhere[cls, file]
        if (cls, file, line) not in self._elsewhere:
            self._elsewhere[cls, file, line] = self._local(ks, file, line) or self._abroad(cls, ks, file)
        return self._elsewhere[cls, file, line]

    def _local(self, ks, file, line):
        here = [k for k in ks if k.file == file and (k.scope is None or k.scope[0] <= line <= k.scope[1])]
        if here:
            around = [k for k in here if k.start <= line <= k.end]
            if around:
                here = [max(around, key=lambda k: k.start)] if ks[0].lang == "python" else around
            deep = max(k.scope[0] if k.scope else 0 for k in here)
            here = [k for k in here if (k.scope[0] if k.scope else 0) == deep]
            if ks[0].lang == "python":
                here = [max([k for k in here if k.start <= line] or here, key=lambda k: k.start)]
        return here

    def _abroad(self, cls, ks, file):
        source = self.imports.get(file, {}).get(cls)
        found = self._module(file, source[0], [k for k in self.classes.get(source[1] or cls, []) if k.scope is None]) if source else []
        if source and not found and ks[0].lang in JS:  # export { Hono as HonoBase }: the module holds one class under another name
            there = self._module(file, source[0], self._tops)
            found = there if len(there) == 1 else []
        if not found and file.endswith(".java"):
            found = [k for k in ks if os.path.dirname(k.file) == os.path.dirname(file)]
        return found or [k for k in ks if k.scope is None] or ks

    def _family(self, cls, name, at=None, start=None):
        """Methods called `name` that an object declared as `cls` can answer with, seen from `at` = (file, line)."""
        todo = start or (self._homes(cls, *at) if at else self.classes.get(cls, []))
        if todo and todo[0].lang == "go" and at:  # a Go type and its methods live in one folder
            dirs = {os.path.dirname(k.file) for k in todo}
            dirs = {os.path.dirname(at[0])} & dirs or dirs
            up, down = self._family_by_name(cls, name)
            return [m for m in up if os.path.dirname(m.file) in dirs or m.parent != cls], down
        if not todo or todo[0].lang not in JS | {"python", "java"}:
            return self._family_by_name(cls, name)
        own = lambda k: [m for m in self.members.get((k.name, name), []) if m.file == k.file and k.start <= m.start <= k.end]
        first, up, seen = todo, [], set()
        while todo and not up:  # one level of inheritance at a time
            up = [m for k in todo for m in own(k)]
            seen |= {k.key for k in todo}
            todo = [b for k in todo for x in k.bases or [] for b in self._homes(x, k.file, k.start) if b.key not in seen]
        key = tuple(k.key for k in first)
        if key not in self._kin:
            below, todo, seen = [], list(first), set(key)
            while todo:
                k = todo.pop()
                for kid in self.kids.get(k.name, []):
                    if kid.key not in seen and any(h.key == k.key for h in self._homes(k.name, kid.file, kid.start)):
                        seen.add(kid.key)
                        below.append(kid)
                        todo.append(kid)
            self._kin[key] = below
        below = self._kin[key]
        ms = self.members
        return up, [m for k in below if (k.name, name) in ms for m in own(k)]

    def _family_by_name(self, cls, name):
        up, todo, seen = [], [cls], set()
        while todo and not up:
            c = todo.pop(0)
            if c in seen:
                continue
            seen.add(c)
            up = self.members.get((c, name), [])
            todo += [b for k in self.classes.get(c, []) for b in k.bases or []]
        down, todo, seen = [], [cls], set()
        while todo:
            for k in self.kids.get(todo.pop(), []):
                if k.name not in seen:
                    seen.add(k.name)
                    down += self.members.get((k.name, name), [])
                    todo.append(k.name)
        return up, down

    def _narrow(self, c, found):
        """Same name several times: choose by number of arguments, or by the nearest definition above the call."""
        found = list({s.key: s for s in found}.values())
        if c.lang == "python" or c.lang in JS:  # overload signatures only declare, the real one comes after
            real = {(s.file, s.qual) for s in found if not s.abstract}
            found = [s for s in found if not s.abstract or (s.file, s.qual) not in real]
        if c.args is not None and len(found) > 1:
            fits = [s for s in found if s.arity is None or s.arity[0] == c.args or s.arity[1] and c.args >= s.arity[0] - 1]
            found = fits or found
        if c.lang in JS or c.lang == "python":
            near = {}
            for s in found:
                k = (s.file, s.qual)
                if c.lang == "python" and s.scope is None and s.parent is None and self.lines[s.file][s.start - 1][:1].isspace():
                    k += (s.start,)  # defined inside an if/else or try: which one exists depends on the machine
                old = near.get(k)
                if old is None or s.file == c.file and s.start <= c.line and (old.start > c.line or s.start > old.start):
                    near[k] = s
            found = list(near.values())
        return found, "exact" if len(found) == 1 else "dispatch"

    def _pick(self, c, up, down):
        fit = self._narrow(c, up)[0] if up else []
        real = [s for s in fit if not s.abstract]
        found, level = self._narrow(c, real + (self._narrow(c, down)[0] if down else []) or fit)
        return found, "dispatch" if not up and level == "exact" else level  # only a subclass has it: not sure

    def _module(self, f, mod, cands):
        """Candidates that live in the module `mod` as imported from file `f`."""
        base = os.path.dirname(f)
        if mod.startswith("."):
            if f.endswith(".py"):
                up = len(mod) - len(mod.lstrip("."))
                for _ in range(up - 1):
                    base = os.path.dirname(base)
                want = posixpath.normpath(posixpath.join(base, mod.lstrip(".").replace(".", "/")))
            else:
                want = posixpath.normpath(posixpath.join(base, mod))
            hit = lambda s: (r := re.sub(r"\.\w+$", "", s.file)) == want or re.sub(r"\.\w+$", "", want) == r or re.sub(r"/(index|__init__|mod)$", "", r) == want \
                or os.path.dirname(s.file) == want and (not TESTS.search(s.file) or bool(TESTS.search(f)))
        else:
            tail = re.sub(r"^[@~]/", "", mod)
            tail = tail.replace(".", "/") if f.endswith((".py", ".java")) else tail
            local = mod[:1] in "@~" or f.endswith((".py", ".java", ".go"))
            def hit(s):
                for x in (re.sub(r"\.\w+$", "", s.file), re.sub(r"/(index|__init__)\.\w+$", "", s.file), os.path.dirname(s.file)):
                    if local and ("/" + x).endswith("/" + tail):
                        above = x[:-len(tail)].rstrip("/")
                        if not (f.endswith(".py") and above and f"{above}/__init__.py" in self.lines):  # `json` is not `flask/json`
                            return True
                return False
        return [s for s in cands if hit(s)]

    def _type_of(self, c):
        """Declared type of a simple receiver, read from the function, then its class, then the file."""
        v = c.recv
        m = re.fullmatch(r"(?:this\.|self\.|\$this->)?(\w+)", v or "")
        if not m:
            m = re.fullmatch(r"(?:new)?([A-Z]\w*)\(.*\)", v or "")
            return m.group(1) if m and m.group(1) in self.classes else None
        v, whole = re.escape(m.group(1)), "." in c.recv or "->" in c.recv
        lines = self.lines[c.file]
        spans = [(c.caller.start, c.line)] if c.caller and not whole else []
        if c.caller and c.caller.parent in self.classes:
            spans += [(k.start, k.end) for k in self.classes[c.caller.parent] if k.file == c.file]
        spans.append((1, len(lines)))
        pats = [rf"\b{v}\s*(?::=|=)\s*(?:await\s+)?(?:new\s+|&)?([A-Z]\w*)\s*[({{<]"]
        pats += [rf"(?<![\w.])((?:[A-Z]\w*\.)*[A-Z]\w*)(?:<[^;=(){{}}]*>)?(?:\[\])?\s+{v}\b"] if c.lang in ("java", "csharp", "php") else \
                [rf"\b{v}\s+[*&]?((?:\w+\.)?[A-Z]\w*)\b"] if c.lang == "go" else [rf"\b{v}\s*\??\s*:\s*&?(?:mut\s+)?['\"]?([A-Z]\w*)\b"]
        if not whole and spans and c.file not in self._outer:
            inside = {i for s in self._funcs[c.file] for i in range(s.start, s.end + 1)}
            self._outer[c.file] = [("" if i in inside else t) for i, t in enumerate(lines, 1)]
        for i, (a, b) in enumerate(spans):
            outer = not whole and (i or not c.caller)
            k = (c.file, a, b, outer, v)
            if k not in self._types:
                block = "\n".join((self._outer[c.file] if outer else lines)[a - 1:b])
                self._types[k] = self._declared(c, v, pats, block) if m.group(1) in block else (False, None)
            known, typ = self._types[k]
            if known:
                return typ
        return None

    def _declared(self, c, v, pats, block):
        """(settled, type) for the variable `v` in this piece of text."""
        for p in pats:
            hits = [m[1] for m in rx(p).finditer(block) if p is not pats[0] or not chained(block, m.end() - 1)]
            if hits:
                first, last = hits[-1].split(".")[0], hits[-1].split(".")[-1]
                if c.lang == "go" and first != last:  # pkg.Type is ours only if that package is a folder of this repo
                    path = self.imports[c.file].get(first, ("",))[0]
                    dirs = {os.path.dirname(k.file) for k in self.classes.get(last, [])}
                    ours = any(path == (self._module_name + "/" + d).rstrip("/") for d in dirs) if self._module_name else False
                    return True, last if ours else hits[-1]
                return True, last if first in self.classes else hits[-1]
        if re.search(rf"\b{v}\s*(:=|=(?!=))|\bas\s+{v}\b|\bfor\s+.*\b{v}\b.*\b(in|of|range)\b|\b{v}\s*(,[^()\n]*)?\)?\s*(->|=>)|(?m:^)[ \t]*(?:\w+[ \t]*,[ \t]*)*{v}[ \t]*(?:,[ \t]*\w+[ \t]*)*=(?!=)", block):
            return True, None  # assigned here from something we cannot type: do not borrow a type from elsewhere
        return False, None

    def _global(self, c, name, imp):
        """Is `name` here the one every JavaScript file has, and not a class of this repo?"""
        return c.lang in JS and name in WEB and name not in imp and not any(k.file == c.file for k in self.classes.get(name, ()))

    def _replaced(self, cls, name, at):
        """Some instance puts its own `self.name = ...` over the method of that name."""
        assign = rx(rf"\bself\.{re.escape(name)}\s*=(?!=)")
        todo, seen = list(self._homes(cls, *at)), set()
        while todo:
            k = todo.pop()
            if k.key in seen:
                continue
            seen.add(k.key)
            if any(assign.search(t) for t in self.lines[k.file][k.start - 1:k.end]):
                return True
            todo += [b for x in k.bases or [] for b in self._homes(x, k.file, k.start)]
        return False

    def _shadowed(self, c):
        """The bare name is a parameter or a local variable here, not the function of the same name."""
        for s in self._funcs[c.file]:
            if s.start <= c.line <= s.end:
                if c.name in (s.params or ()):
                    return True
                if s.key not in self._text:  # every name this function assigns, read once
                    text = REQUIRED.sub("", "\n".join(self.lines[s.file][s.start:s.end]))  # a local require is an import
                    names = {x for m in ASSIGNS.findall(text) for x in m if x}
                    for m in UNPACKS.findall(text):
                        names |= set(re.findall(r"[A-Za-z_$][\w$]*", m))
                    self._text[s.key] = names
                if c.name in self._text[s.key]:
                    return True
        return False

    def resolve(self, c):
        if c.prop:
            if c.name not in self._props:
                return [], "external"
            found, level = self._resolve(c)
            found = [s for s in found if s.prop]
            return (found, level) if found else ([], "external")
        if c.ref and c.recv is None and c.name in self.by_name and self._shadowed(c):
            return [], "external"
        found, level = self._resolve(c)
        if c.ref and c.recv is not None and c.lang in JS | {"python"}:  # `user.name` passed along is rarely a function
            found = [s for s in found if s.kind == "func" and not s.prop]
            return (found, level) if found and level != "guess" else ([], "external")
        return found, level

    def _resolve(self, c):
        ok = [s for s in self.by_name.get(c.name, []) if (s.lang in JS) == (c.lang in JS) and (s.lang == c.lang or s.lang in JS)]
        if c.recv is None and (c.lang in JS or c.lang == "python"):
            ok = [s for s in ok if (s.scope is None or s.file == c.file and s.scope[0] <= c.line <= s.scope[1]) and not s.member]
            local = [s for s in ok if s.scope and s.kind == "func"]
            if local and c.name not in self._imports_at(c.file, c.line):
                deep = max(s.scope[0] for s in local)
                found, level = self._narrow(c, [s for s in local if s.scope[0] == deep])
                if level == "exact" and c.lang == "python":  # `check = sep` in one branch, `def check` in the other
                    a, b = found[0].scope
                    if any(rx(rf"^\s*{re.escape(c.name)}\s*=(?!=)").match(t) for t in self.lines[c.file][a - 1:b]):
                        level = "dispatch"
                return found, level
        if c.ref and c.recv is None:
            ok = [s for s in ok if s.kind == "func"]
        if c.recv is None and not c.ref and c.lang in JS | {"python", "go"} and ok and self._shadowed(c):
            return [], "external"  # calls a parameter or local variable
        if c.recv is None and not c.new and c.lang in JS and any(a <= c.line <= b and n == c.name for a, b, n in self.unpacked.get(c.file, ())):
            return [], "external"
        imp, at = self._imports_at(c.file, c.line), (c.file, c.line)
        one = lambda found: self._narrow(c, found)
        if c.new or c.recv is None:
            source = imp.get(c.name)
            if source and c.name in self.type_only.get(c.file, ()):  # `import type` gives no function to call
                source = None
            if source:
                real = [s for s in self.by_name.get(source[1] or c.name, []) if s.parent is None]
                here = self._module(c.file, source[0], real)
                if here:
                    inside = any(a <= c.line <= b and n == c.name for a, b, n, _ in self.local_imports.get(c.file, ()))
                    own = [s for s in ok if s.file == c.file and s.parent is None and s.scope is None and s.kind != "var"]
                    if own and not inside and not any(s.file == c.file for s in here):  # imported or defined, depending on a condition
                        return one(here)[0] + one(own)[0], "dispatch"
                    return one(here)
                if c.lang in JS and source[1] in (None, "default", c.name) and (given := self._default_of(c.file, source[0])):
                    return one(given)
                if c.lang == "java" and (m := [x for k in self.static[c.file, c.name] for x in self._family(k, c.name, at)[0]]):
                    return one(m)
                chain = [s for s in real if s.lang in JS] if source[0][:1] in ".@~" else []
                return (one(chain)[0], "guess") if chain else ([], "external")
            if c.new or c.lang == "python":
                near = [s for s in ok if s.kind == "class" and (s.file == c.file or c.lang not in JS | {"python"})]
                if near:
                    same = [s for s in near if os.path.dirname(s.file) == os.path.dirname(c.file)]
                    return one(same or near)
            if c.new:
                return [], "external"
            if c.lang not in JS | {"python", "go", "rust", "php"} and c.caller and c.caller.parent:
                up, down = self._family(c.caller.parent, c.name, at)
                if up or down:
                    return self._pick(c, up, down)
            scope = c.caller.qual if c.caller else None
            while scope:
                inner = [s for s in ok if s.file == c.file and s.parent == scope]
                if inner and (c.lang not in ("python", "go", "rust", "php") or scope not in self.classes):
                    return one(inner)
                scope = scope.rpartition(".")[0]
            here = [s for s in ok if s.file == c.file and s.parent is None]
            if here:
                return one(here)
            if c.lang == "go":
                here = [s for s in ok if os.path.dirname(s.file) == os.path.dirname(c.file) and s.parent is None]
                return one(here) if here else ([], "external")
            if c.lang in JS | {"python"}:
                return [], "external"
            free = [s for s in ok if s.kind == "func"]
            return (free, "guess") if free else ([], "external")
        if c.recv in SELF:
            up, down = self._family(c.caller.parent, c.name, at) if c.caller and c.caller.parent else ([], [])
            if c.recv in ("super", "super()", "parent", "base"):
                up = [m for k in self._homes(c.caller.parent, *at) for b in k.bases or [] for m in self._family(b, c.name, (k.file, k.start))[0]] if c.caller else []
                down = []
            if not (up or down):
                return [], "external"
            found, level = self._pick(c, up, down)
            if level == "exact" and c.lang == "python" and c.recv == "self" and self._replaced(c.caller.parent, c.name, at):
                level = "dispatch"
            return found, level
        if c.recv in imp:
            mod, orig = imp[c.recv]
            if (orig or c.recv) in self.classes or c.recv in self.classes:
                up, down = self._family(c.recv if c.recv in self.classes and orig in (None, c.recv) else orig or c.recv, c.name, at, self._module(c.file, mod, self.classes.get(orig or c.recv, [])) or None)
                if up:
                    return self._pick(c, up, [])
            here = self._module(c.file, mod if orig is None or c.lang in JS else f"{mod}.{orig}", [s for s in ok if s.parent is None])
            if here:
                return one(here)
            nested = [s for s in ok if s.parent == (orig or c.recv)]
            return one(nested) if nested else ([], "external")
        if c.recv in self.classes and c.lang != "go":
            if self._global(c, c.recv, imp):
                return [], "external"
            up, _ = self._family(c.recv, c.name, at)
            return self._pick(c, up, []) if up else ([], "external")
        own = [s for s in ok if s.parent == c.recv and s.file == c.file]
        if own:
            return one(own)
        typ = self._type_of(c)
        if typ:
            if typ not in self.classes or self._global(c, typ, imp):
                return [], "external"
            up, down = self._family(typ, c.name, at)
            return self._pick(c, up, down) if up or down else ([], "external")
        guess = list({s.key: s for s in ok if s.parent and s.kind == "func"}.values())
        return (guess, "guess") if guess else ([], "external")

    def within(self, s):
        """Calls made by a symbol, including those in functions nested inside it."""
        if s.kind == "class":
            return s.calls
        if s.file not in self._by_file:
            self._by_file[s.file] = [c for c in self.calls if c.file == s.file]
        return [c for c in self._by_file[s.file] if s.start <= c.line <= s.end]

    # ---------- finding symbols by name
    def find(self, spec, file=None):
        if re.match(r"[^:]*\.\w+:[^:]", spec):  # path/file.ext:symbol
            file, spec = spec.split(":", 1)
        m = re.fullmatch(r"(.+?)(?:@(\d+))?", spec.strip())
        want, line = re.sub(r"(?<=[\w)])#", ".", m.group(1)).replace("::", "."), int(m.group(2) or 0)
        got = [s for s in self.syms if (s.qual == want or s.qual.endswith("." + want) or s.name == want) and (not file or s.file == file or s.file.endswith("/" + file))]
        got = [s for s in got if s.qual == want] or got
        return [s for s in got if s.start <= line <= s.end] if line else got

    def one(self, spec, file=None):
        got = self.find(spec, file)
        if len(got) == 1:
            return got[0], None
        if not got:
            note = unread_note(self)
            return None, f"'{spec}' not found" + (f" in {file}" if file else "") + (f". Not read: {note}" if note else "")
        real = [s for s in got if not s.abstract]
        if len(real) == 1:
            return real[0], None
        return None, f"'{spec}' is ambiguous, add \"file\" or write FILE:{got[0].qual} or {got[0].qual}@LINE: " + "; ".join(s.ref for s in got[:8])


# ---------- commands for exploring
def cache_path(root):
    home = os.environ.get("XDG_CACHE_HOME") or (os.name == "nt" and os.environ.get("LOCALAPPDATA")) or pathlib.Path.home() / ".cache"
    return pathlib.Path(home) / "code-flow-map" / (hashlib.sha1(str(root).encode()).hexdigest() + ".idx")


def state(root, files):
    """What the index depends on: this program and every file it read."""
    h = hashlib.sha256(HERE.joinpath("cfm.py").read_bytes() + sys.version.encode())
    for f in files:
        if f.rsplit(".", 1)[-1].lower() in EXT or f == "go.mod":
            try:
                st = (root / f).stat()
            except OSError:
                continue
            h.update(f"{f}\0{st.st_mtime_ns}\0{st.st_size}\0".encode())
    return h.hexdigest().encode()


def open_repo(folder):
    """Index a repo. One that takes seconds is kept in the user's cache, outside the repo, until a file changes."""
    root = pathlib.Path(folder).resolve()
    if os.environ.get("CFM_NO_CACHE") or not root.is_dir():
        return Repo(folder)
    files, path = list_files(root), cache_path(root)
    key = state(root, files)
    try:
        with open(path, "rb") as f:
            if f.readline().strip() == key:
                gc.disable()
                try:
                    r = pickle.load(f)
                finally:
                    gc.enable()
                r.all_files = files
                return r
    except Exception:
        pass  # no cache, or one that cannot be read: index again
    start = time.monotonic()
    r = Repo(folder)
    if time.monotonic() - start > float(os.environ.get("CFM_CACHE_AFTER", 2)):
        try:
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            tmp = path.with_suffix(f".{os.getpid()}")
            with open(tmp, "wb") as f:
                f.write(key + b"\n")
                pickle.dump(r, f, protocol=5)
            os.replace(tmp, path)
        except Exception:
            pass  # the cache only saves time
    return r


def brief(r, f):
    """Shortest ending of a path that no other file shares: agents pay for every repeated folder."""
    if not hasattr(r, "_brief"):
        names, r._brief = collections.Counter(), {}
        for g in r.imports:
            p = g.split("/")
            names.update("/".join(p[-n:]) for n in range(1, len(p) + 1))
        for g in r.imports:
            p = g.split("/")
            r._brief[g] = next(("/".join(p[-n:]) for n in range(1, len(p) + 1) if names["/".join(p[-n:])] == 1), g)
    return r._brief.get(f, f)


def at(r, s):
    f = brief(r, s.file)
    return f"{s.qual}@{s.start}" if f.split(".")[0] == s.qual.split(".")[0] else f"{s.qual} ({f}:{s.start})"  # the class already names the file


def by(r, c):
    return f"{c.caller.qual if c.caller else '(top level)'} ({brief(r, c.file)}:{c.line})"


def where(c):
    return f"{c.caller.qual if c.caller else '(top level)'} ({c.file}:{c.line})"


def cmd_overview(r, a):
    langs = collections.Counter(EXT[f.rsplit('.', 1)[-1].lower()] for f in r.imports)
    lv = collections.Counter(c.level for c in r.calls)
    own = sum(v for k, v in lv.items() if k != "external")
    print(f"{len(r.imports)} source files, {len(r.syms)} symbols. " + ", ".join(f"{k} {v}" for k, v in langs.most_common()))
    print(f"Calls inside the repo: {own}. " + ", ".join(f"{k} {lv[k]} ({100 * lv[k] // max(own, 1)}%)" for k in ("exact", "dispatch", "guess")))
    if note := unread_note(r):
        print(f"NOT READ, there is no parser for these: {note}. show, impact and diff do not see them: read them yourself, make cards with file and ranges, back arrows with proof.")
    if r.minified:
        print(f"Left out as minified bundles: {len(r.minified)}, e.g. {', '.join(r.minified[:2])}")
    if r.broken:
        print(f"Files with syntax the parser did not fully read: {len(r.broken)}, e.g. {', '.join(r.broken[:3])}")
    print("\nFolders:")
    dirs = collections.Counter("/".join(f.split("/")[:3]) if f.count("/") > 2 else os.path.dirname(f) or "." for f in r.imports if not TESTS.search(f))
    for d, n in dirs.most_common(14):
        print(f"  {n:5} {d}")
    print("\nPossible entry points:")
    ent = [s for s in r.syms if not TESTS.search(s.file) and s.kind == "func" and (s.name in ("main", "Main") or
           re.search(r"(^|/)(route|page|middleware|proxy)\.[jt]sx?$", s.file) and s.name in ("GET", "POST", "PUT", "PATCH", "DELETE", "middleware", "proxy") or
           re.match(r"\s*@(\w+\.)?(route|get|post|put|delete|patch|command|cli|task|app|GetMapping|PostMapping|RequestMapping|Scheduled|EventListener)\b", (r.lines[s.file][s.start - 1:s.start] or [""])[0]))]
    for s in ent[:25]:
        print("  " + at(r, s))
    scripts = [(f, n) for f in r.imports if f.endswith(".py") and not TESTS.search(f)
               for n, t in enumerate(r.lines[f], 1) if re.match(r"""if __name__\s*==\s*['"]__main__['"]""", t)]
    for f, n in scripts[:10]:
        print(f"  {f}:{n} (run directly)")
    if len(ent) > 25:
        print(f"  ... and {len(ent) - 25} more")
    print("\nMost used:")
    used = collections.defaultdict(set)  # overloads count together
    for (f, q, _), cs in r.callers.items():
        head, _, last = q.rpartition(".")  # a class and its constructor are one entry
        if head and (last in CTORS or head.rpartition(".")[2] == last):
            q = head
        if TESTS.search(f):
            continue
        used[f, q] |= {(c.file, c.line) for c in cs if c.level != "guess" and not TESTS.search(c.file)}
    for n, (f, q) in sorted(((len(v), k) for k, v in used.items()), reverse=True)[:15]:
        print(f"  {n:5} {q} ({brief(r, f)})")
    dyn = [f for f in r.all_files if ".egg-info/" not in f and not TESTS.search(f) and re.search(r"(^|/)(setup\.(py|cfg)|pyproject\.toml)$|META-INF/services/|spring\.factories|entry_points|plugin\.(json|ya?ml)$|urls\.py$|routes?\.(rb|php|ya?ml)$", f)]
    if dyn:
        print("\nFiles that wire code by configuration (read them, no call shows these links):")
        print("\n".join("  " + f for f in dyn[:20]))


def cmd_show(r, a):
    given = a.symbol if isinstance(a.symbol, list) else [a.symbol]
    missing = []
    for want in given:
        got = r.find(want, a.file)
        if not got:
            near = [at(r, s) for s in r.syms if want.lower().split(".")[-1] in s.name.lower()][:8]
            missing.append(f"'{want}' not found." + (" Similar: " + "; ".join(near) if near else ""))
            continue
        if len(got) > a.limit:
            print(f"{len(got)} matches, showing {a.limit}. All: " + "; ".join(at(r, s) for s in got[:20]) + "\n")
        for s in got[:a.limit]:
            show_one(r, s, 0 if getattr(a, "brief", False) else a.lines)
    if missing:
        sys.exit("\n".join(missing))


def show_one(r, s, most):
    print(f"=== {s.ref}" + (f"  extends/implements {', '.join(s.bases)}" if s.bases else ""))
    rows = r.lines[s.file][s.start - 1:min(s.end, s.start + most - 1)] if most else []
    cut = min((len(t) - len(t.lstrip()) for t in rows if t.strip()), default=0)
    for i, t in enumerate(rows, s.start):
        print(f"{i} {t[cut:].rstrip()}")
    if most and s.end >= s.start + most:
        print(f"... until line {s.end}")
    groups = collections.OrderedDict()  # the same call on several lines is one row
    for c in r.within(s):
        if c.targets:
            groups.setdefault((c.name, c.level, tuple(t.key for t in c.targets)), (c, []))[1].append(str(c.line))
    if groups:
        print("--- calls:")
    for c, lines in groups.values():
        n = len(c.targets)
        print(f"  :{','.join(dict.fromkeys(lines))} {c.name} [{c.level}{f' x{n}' if n > 1 else ''}] -> "
              + "; ".join(at(r, t) for t in c.targets[:3 if n < 4 else 2]) + (f"; +{n - 2}" if n > 3 else ""))
    show_outside(r, s)
    if s.kind == "class" and r.kids.get(s.name):
        kids = sorted({k.name for k in r.kids[s.name]})
        print("--- subclasses/implementations: " + ", ".join(kids[:25]) + (f", +{len(kids) - 25}" if len(kids) > 25 else ""))
    cs = r.callers.get(s.key, [])
    sure = [c for c in cs if c.level != "guess"]
    code, tests = [c for c in sure if not TESTS.search(c.file)], [c for c in sure if TESTS.search(c.file)]
    print(f"--- called from: {len(code)} in code, {len(tests)} in tests, {len(cs) - len(sure)} by name only")
    for c in code[:12] + tests[:3]:
        print(f"  {by(r, c)}" + (" [dispatch]" if c.level == "dispatch" else ""))
    print()


def outside_base(r, c):
    """The library class a call is probably inherited from: our class has no such method and extends something not in the repo."""
    if c.recv in SELF or c.recv is None and c.lang in ("java", "csharp") and (c.file, c.name) not in r.static and c.name not in r.imports.get(c.file, {}):
        cls = c.caller.parent if c.caller else None
    else:
        cls = c.recv if c.recv in r.classes else r._type_of(c) if c.recv else None
    todo, seen = list(r._homes(cls, c.file, c.line)) if cls in r.classes else [], set()
    while todo:
        k = todo.pop()
        if k.key in seen:
            continue
        seen.add(k.key)
        for b in k.bases or []:
            if b in ("object", "Object"):
                continue
            if b not in r.classes:
                return b
            todo += r._homes(b, k.file, k.start)
    return None


def show_outside(r, s):
    """Calls that leave the repo. Leaving them out reads as "the flow ends here"."""
    inherited, other = {}, {}
    for c in r.within(s):
        if c.targets or c.new or c.ref or c.prop:
            continue
        base = outside_base(r, c)
        if base:
            inherited.setdefault((c.name, base), []).append(str(c.line))
        else:
            other.setdefault(c.name, c.line)
    for (name, base), lines in inherited.items():
        print(f"  ! :{','.join(dict.fromkeys(lines))} {name} -> probably inherited from {base}, not in this repo: the flow goes on inside that library, follow it by hand")
    if other:
        names = [f"{n}:{l}" for n, l in other.items()]
        print("--- also calls, not followed: " + ", ".join(names[:12]) + (f", +{len(names) - 12}" if len(names) > 12 else ""))


_EXTS = "|".join(sorted(EXT, key=len, reverse=True))
# tried in order: Python's quoted path and `(path:line)` may hold spaces; then bare `path:line`, `path:line 7`, `x.php(12)`
FRAMES = [re.compile(rf'''"([^"]+\.(?:{_EXTS}))", line (\d+)'''),
          re.compile(rf"\(((?:[^()]|\([^()]*\))+?\.(?:{_EXTS})):(\d+)"),
          re.compile(rf"((?:[A-Za-z]:)?(?:[\w$@\-./\\\[\]+~]|\([\w-]+\)/)+\.(?:{_EXTS}))(?::line\s+|:|\()(\d+)")]
OUTSIDE = re.compile(r"(^|/)(node_modules|site-packages|dist-packages|vendor)/|^/usr/|^node:|<frozen")


def frame_file(r, path, line):
    """The files of the repo that a path printed by a runtime can mean."""
    p = path.replace("\\", "/").removeprefix("webpack://").removeprefix("file://")
    if OUTSIDE.search(p):
        return []
    hits = [f for f in r.imports if p == f or p.endswith("/" + f)]
    if hits:
        return [max(hits, key=len)]
    hits = [f for f in r.imports if f.endswith("/" + p.removeprefix("./"))]
    if len(hits) > 1:  # Java prints only the file name: the package on the same line tells them apart
        said = [f for f in hits if (m := re.search(r"\bat\s+((?:[a-z_]\w*\.)+)", line)) and m[1].replace(".", "/") + p in f]
        hits = said or hits
    return hits


NEW_STACK = re.compile(r"^\s*(Traceback \(most recent call last\)|Caused by:|goroutine \d+ \[)")


def read_stacks(r, text):
    """The different stacks in a log, each caller first, with how often each shows up,
    and how many lines point outside the repo."""
    stacks, outside, gap, cur = [], 0, 0, None
    for row in text.splitlines():
        if NEW_STACK.search(row):
            cur = None
        m = next((m for rx_ in FRAMES if (m := rx_.search(row))), None)
        if not m:
            gap += 1
            continue
        if cur is None or gap > 3:  # other log lines in between: another stack
            cur = {"frames": [], "python": m.re is FRAMES[0]}
            stacks.append(cur)
        gap = 0
        n = int(m[2])
        files = [f for f in frame_file(r, m[1], row) if 0 < n <= len(r.lines[f])]
        if not files:
            outside += 1
        elif not cur["frames"] or cur["frames"][-1][:2] != (files[0], n):  # Node prints the failing line twice
            inside = [s for s in r._funcs.get(files[0], []) if s.start <= n <= s.end]
            cur["frames"].append((files[0], n, min(inside, key=lambda s: s.end - s.start) if inside else None, files[1:]))
    seen = {}
    for stack in stacks:
        if stack["frames"]:
            frames = stack["frames"] if stack["python"] else stack["frames"][::-1]  # only Python prints the caller first
            seen.setdefault(tuple((f, n) for f, n, _, _ in frames), [frames, 0])[1] += 1
    longer = {frame for key in seen if len(key) > 1 for frame in key}
    return [v for key, v in seen.items() if len(key) > 1 or key[0] not in longer], outside


def cmd_trace(r, a):
    """A stack trace or error log, read back into the functions of this repo."""
    text = pathlib.Path(a.log).read_text(encoding="utf-8", errors="replace") if a.log and a.log != "-" else sys.stdin.read()
    stacks, outside = read_stacks(r, text)
    if not stacks:
        sys.exit("No line of this repo found in that text." + (f" {outside} point outside it." if outside else ""))
    if len(stacks) > 1:
        print(f"{len(stacks)} different stacks in this text" + (", the first 6 shown" if len(stacks) > 6 else "") + ".")
    stacks = stacks[:6]
    for k, (frames, times) in enumerate(stacks, 1):
        head = f"Stack {k}: " if len(stacks) > 1 else ""
        print(f"\n{head}{len(frames)} frames in this repo, caller first" + (f", seen {times} times" if times > 1 else "") + ":\n")
        for i, (f, n, s, others) in enumerate(frames, 1):
            print(f"{i}. {s.qual if s else '(top level)'} ({f}:{n})" + (f"  or: {', '.join(others[:3])}" if others else ""))
            print(f"     {redact(r.lines[f][n - 1].strip(), [0])[:160]}")
    if outside:
        print(f"\n{outside} lines point outside the repo and are not shown.")
    print("\nThe last frame is where it was raised. The cause is often earlier: follow where its values come from with `show`.")
    if not a.out:
        return
    used, cards, edges, raised = set(), {}, [], {}
    for frames, _ in stacks:
        for f, n, s, _ in frames:
            if s and s.key not in cards:
                cards[s.key] = (slug(s.qual, used), s)
        if frames[-1][2]:
            raised[frames[-1][2].key] = frames[-1][1]
        for (f, n, s, _), (g, _, t, _) in zip(frames, frames[1:]):
            if not s or not t or s.key == t.key or any(e["from"] == cards[s.key][0] and e["to"] == cards[t.key][0] for e in edges):
                continue
            direct = [c for c in r.within(s) if c.line == n and c.level != "guess" and any(x.key == t.key for x in r.lands(c))]
            edge = {"from": cards[s.key][0], "to": cards[t.key][0], "at": direct[0].name if direct else r.lines[f][n - 1].strip(), "line": n, "label": ""}
            edges.append(edge if direct else {**edge, "unsure": True})
    flow = {"title": "Error trace", "summary": "", "quiz": [], "edges": edges,
            "cards": [{"id": i, "symbol": f"{s.qual}@{s.start}" if len(r.find(s.qual, s.file)) > 1 else s.qual, "file": s.file, "note": "",
                       **({"warn": f"Raised here, line {raised[s.key]}."} if s.key in raised else {})} for i, s in cards.values()]}
    save(a.out, json.dumps(flow, ensure_ascii=False, indent=1))
    print(f"{len(cards)} cards, {len(edges)} arrows -> {a.out}. Add title and notes, then build.")


def tests_of(r, s):
    """(test files that reach it by resolved calls, others that only might, because some name matches)."""
    def files(guess):
        return {c.file for _, c in upstream(r, s, 12, guess) if TESTS.search(c.file)} | \
               {c.file for c in r.callers.get(s.key, []) if TESTS.search(c.file) and (guess or c.level != "guess")}
    sure = files(False)
    return sorted(sure), [] if sure else sorted(files(True))


def read_coverage(r, path):
    """{file: {line: hits}} from lcov, coverage.py JSON, Cobertura or JaCoCo XML, or a Go cover profile."""
    p = pathlib.Path(path)
    try:
        text = p.read_text(encoding="utf-8", errors="replace")
    except OSError as e:
        sys.exit(f"Cannot read the coverage report: {e}")
    raw = collections.defaultdict(dict)

    def put(f, n, hits):
        raw[f][n] = max(raw[f].get(n, 0), hits)
    try:
        if text.lstrip()[:1] == "{":
            for f, d in json.loads(text)["files"].items():
                for n in d["executed_lines"]:
                    put(f, n, 1)
                for n in d["missing_lines"]:
                    put(f, n, 0)
        elif text.lstrip()[:1] == "<":
            if "<!ENTITY" in text:
                sys.exit("The coverage report declares XML entities, refusing to read it")
            import xml.etree.ElementTree as X
            for x in X.fromstring(text).iter():
                if x.tag == "class" and x.get("filename"):
                    for l in x.iter("line"):
                        put(x.get("filename"), int(l.get("number")), int(l.get("hits")))
                elif x.tag == "package":
                    for sf in x.findall("sourcefile"):
                        for l in sf.findall("line"):
                            put(x.get("name") + "/" + sf.get("name"), int(l.get("nr")), int(l.get("ci")))
        elif text.startswith("mode:"):
            for m in re.finditer(r"^(.+):(\d+)\.\d+,(\d+)\.\d+ \d+ (\d+)$", text, re.M):
                for n in range(int(m[2]), int(m[3]) + 1):
                    put(m[1], n, int(m[4]))
        else:
            f = None
            for l in text.splitlines():
                if l.startswith("SF:"):
                    f = l[3:].strip()
                elif l.startswith("DA:") and f:
                    n, hits = l[3:].split(",")[:2]
                    put(f, int(n), int(hits))
    except (ValueError, KeyError, TypeError, SyntaxError) as e:
        sys.exit(f"{path}: not a coverage report this tool reads (lcov, coverage.py JSON, Cobertura, JaCoCo, Go): {e}")
    out, base = {}, collections.defaultdict(list)
    for f in r.imports:
        base[os.path.basename(f)].append(f)
    for f, lines in raw.items():  # reports write paths from other folders: match by the longest common ending
        f = f.replace("\\", "/")
        fits = [g for g in base[os.path.basename(f)] if ("/" + f).endswith("/" + g) or ("/" + g).endswith("/" + f)]
        if fits:
            best = max(fits, key=len)
            if len([g for g in fits if len(g) == len(best)]) == 1:
                out[best] = lines
    if not out:
        sys.exit(f"{path}: no file of this repo appears in the coverage report")
    old = [f for f in out if (r.root / f).stat().st_mtime > p.stat().st_mtime + 1]
    if old:
        print(f"warning: {len(old)} source files are newer than the coverage report, e.g. {old[0]}. Run the tests again", file=sys.stderr)
    return out


def ran(cov, s, only=None):
    """(lines the tests executed, lines the report measures) in the body of a function. None if it cannot tell."""
    lines = cov.get(s.file)
    if lines is None or not s.body:
        return None
    body = [n for n in range(s.body, s.end + 1) if n in lines and n > s.start and (only is None or n in only)]
    return (sum(lines[n] > 0 for n in body), len(body)) if body else None


def upstream(r, start, depth, guess=False, top=False):
    """Who reaches `start`. With `top`, also code outside any function: routes, scripts, module setup."""
    seen, layer, out = {start.key}, [start.key], []
    for d in range(1, depth + 1):
        nxt = []
        for k in layer:
            for c in r.callers.get(k, []):
                if not guess and c.level == "guess":
                    continue
                if c.caller and c.caller.key not in seen:
                    seen.add(c.caller.key)
                    nxt.append(c.caller.key)
                    out.append((d, c))
                elif top and not c.caller and c.file not in seen:
                    seen.add(c.file)
                    out.append((d, c))
        layer = nxt
    return out


def cmd_impact(r, a):
    s, err = r.one(a.symbol, a.file)
    if err:
        sys.exit(err)
    rows = upstream(r, s, a.depth, top=True)
    print(f"If you change {s.ref}, these can notice it (up to {a.depth} jumps):")
    for d, c in rows[:a.most]:
        print(f"  {'  ' * (d - 1)}{d}. {by(r, c)}{'  [test]' if TESTS.search(c.file) else ''}{'  [dispatch]' if c.level == 'dispatch' else ''}")
    if len(rows) > a.most:
        print(f"  ... {len(rows) - a.most} more, the farthest ones. See them with --most")
    g = [c for c in r.callers.get(s.key, []) if c.level == "guess"]
    print(f"{len(rows)} found. {len(g)} more calls share only the name and need a look." if g else f"{len(rows)} found.")
    if note := unread_note(r):
        print(f"Not read, so callers there do not show: {note}")


def cmd_path(r, a):
    (s, e1), (t, e2) = r.one(a.start), r.one(a.end)
    if e1 or e2:
        sys.exit(e1 or e2)
    prev, todo = {s.key: None}, collections.deque([s])
    while todo:
        x = todo.popleft()
        if x.key == t.key:
            break
        for c in r.within(x):
            if c.level != "guess":
                for y in r.lands(c):
                    if y.key not in prev:
                        prev[y.key] = (x, c)
                        todo.append(y)
    if t.key not in prev:
        sys.exit("No static path. Look for a callback, a registry, an event or an interface in between.")
    steps, k = [], t.key
    while prev[k]:
        x, c = prev[k]
        steps.append(f"{x.ref}\n    :{c.line} {c.name} [{c.level}]")
        k = x.key
    print("\n".join(reversed(steps)) + f"\n{t.ref}")


def slug(s, used):
    b = re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-") or "card"
    k, i = b, 2
    while k in used:
        k, i = f"{b}-{i}", i + 1
    used.add(k)
    return k


def cmd_draft(r, a):
    s, err = r.one(a.symbol, a.file)
    if err:
        sys.exit(err)
    used, cards, edges, todo = set(), {}, [], collections.deque([(s, 0)])
    cards[s.key] = (slug(s.qual, used), s)
    while todo:
        x, d = todo.popleft()
        if d >= a.depth:
            continue
        for c in r.within(x):
            if c.level != "exact" or c.targets[0].kind != "func" or c.targets[0].file == x.file and x.start <= c.targets[0].start <= x.end or TESTS.search(c.targets[0].file):
                continue
            y = c.targets[0]
            if y.key not in cards:
                if len(cards) >= a.max:
                    continue
                cards[y.key] = (slug(y.qual, used), y)
                todo.append((y, d + 1))
            e = {"from": cards[x.key][0], "to": cards[y.key][0], "at": c.name, "line": c.line, "label": ""}
            if not any((q["from"], q["to"]) == (e["from"], e["to"]) for q in edges):
                edges.append(e)
    flow = {"title": s.qual, "summary": "", "cards": [{"id": i, "symbol": f"{x.qual}@{x.start}" if len(r.find(x.qual, x.file)) > 1 else x.qual, "file": x.file, "group": "", "note": ""} for i, x in cards.values()], "edges": edges, "quiz": []}
    out = json.dumps(flow, ensure_ascii=False, indent=1)
    save(a.out, out) if a.out else print(out)
    if a.out:
        print(f"{len(cards)} cards, {len(edges)} arrows -> {a.out}. Draft only: exact calls, no notes, no dynamic links.")


def save(path, text):
    p = pathlib.Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")


def git(r, *args):
    p = subprocess.run(["git", "-C", str(r.root), *args], capture_output=True)
    if p.returncode:
        sys.exit("git: " + (p.stderr.decode("utf-8", "replace").strip() or f"cannot run {' '.join(args[:3])}"))
    return p.stdout.decode("utf-8", "replace")


def units(repo, f):
    """Functions of a file that are not inside another function, and the lines that belong to none."""
    funcs, out = sorted((s for s in repo.syms if s.file == f and s.kind == "func"), key=lambda s: (s.start, -s.end)), []
    for s in funcs:
        if not out or s.start > out[-1].end:
            out.append(s)
    inside = {n for s in out for n in range(s.start, s.end + 1)}
    return out, [(n, t.rstrip()) for n, t in enumerate(repo.lines[f], 1) if n not in inside and t.strip()]


def before(r, base, f):
    """The file as it was at `base`, indexed on its own."""
    old = Repo.__new__(Repo)
    old.local_imports, old.type_only, old.unpacked = collections.defaultdict(list), collections.defaultdict(set), collections.defaultdict(list)
    old.syms, old.calls, old.lines, old.imports, old.broken, old.static = [], [], {}, {}, [], collections.defaultdict(list)
    old.default = {}
    p = subprocess.run(["git", "-C", str(r.root), "show", f"{base}:./{f}"], capture_output=True)
    if p.returncode or len(p.stdout) > 800_000:
        return None
    old._file(f, EXT[f.rsplit(".", 1)[-1].lower()], p.stdout)
    return old


def marked(new, old):
    """Positions in `new` that differ from `old`; a pure removal marks the line next to it."""
    out = set()
    for op, _, _, j1, j2 in difflib.SequenceMatcher(None, old, new, autojunk=False).get_opcodes():
        if op != "equal" and new:
            out |= set(range(j1, j2)) or {min(j1, len(new) - 1)}
    return out


def changes(r, base):
    """(files changed, {key: (symbol, lines)}, removed symbols, {file: [(line, text)]} outside functions)."""
    listed = git(r, "diff", "--name-status", "-z", "--no-renames", "--relative", base, "--").split("\0")
    files = {f: st for st, f in zip(listed[::2], listed[1::2])}
    files.update({f: "A" for f in git(r, "ls-files", "-o", "--exclude-standard", "-z").split("\0") if f})
    hit, removed, outside = {}, [], {}
    for f, st in files.items():
        if f.rsplit(".", 1)[-1].lower() not in EXT or SKIP & set(pathlib.PurePath(f).parts[:-1]):
            continue
        new = units(r, f) if f in r.imports else ([], [])
        was = None if st == "A" else before(r, base, f)
        old = units(was, f) if was else ([], [])
        body = lambda repo, s: [t.rstrip() for t in repo.lines[f][s.start - 1:s.end]]
        left = collections.defaultdict(list)
        for s in old[0]:
            left[s.qual].append(s)
        fresh = []
        for s in new[0]:  # first pair what did not change (overloads share a name)
            same = next((o for o in left[s.qual] if body(was, o) == body(r, s)), None)
            if same:
                left[s.qual].remove(same)
            else:
                fresh.append(s)
        for s in fresh:
            o = left[s.qual].pop(0) if left[s.qual] else None
            pos = marked(body(r, s), body(was, o)) if o else range(s.end - s.start + 1)
            hit[s.key] = (s, {s.start + i for i in pos})
        kept = {s.name for s in r.syms if s.file == f and s.kind == "class"}
        lost = [s for s in (was.syms if was else []) if s.kind == "class" and s.name not in kept]
        removed += lost + [o for group in left.values() for o in group if o.parent not in {s.name for s in lost}]
        rows = []
        for op, i1, i2, j1, j2 in difflib.SequenceMatcher(None, [t for _, t in old[1]], [t for _, t in new[1]], autojunk=False).get_opcodes():
            if op != "equal":
                rows += [("-", *x) for x in old[1][i1:i2]] + [("+", *x) for x in new[1][j1:j2]]
        if rows:
            outside[f] = rows
    return files, hit, removed, outside


def named_in_strings(r, s):
    """getattr, registries, reflection: places that write a function's name as text, where no call shows."""
    if s.name.lower() in GENERIC or len(s.name) < 4:
        return []
    word = re.compile(rf"""(["'`]){re.escape(s.name)}\1""" + (rf"|(?<![\w:]):{re.escape(s.name)}(?![\w?!])" if s.lang == "ruby" else ""))
    return [f"{f}:{n}" for f in r.imports if not TESTS.search(f) for n, t in enumerate(r.lines[f], 1) if word.search(t)]


def cmd_diff(r, a):
    """What a change touches: changed and removed functions, who calls them, which tests reach them."""
    if a.base.startswith("-"):
        sys.exit("The base must be a branch, tag or commit")
    tip = git(r, "rev-parse", "--verify", "--quiet", a.base + "^{commit}").strip()
    fork = subprocess.run(["git", "-C", str(r.root), "merge-base", tip, "HEAD"], capture_output=True).stdout.decode().strip()
    base = fork or a.base
    if fork and fork != tip:
        print(f"Compared with {fork[:9]}, where this branch left {a.base}. What {a.base} changed since then is not counted.")
    lines, hit, removed, outside = changes(r, base)
    code = [(s, n) for s, n in hit.values() if not TESTS.search(s.file)]
    removed = [s for s in removed if not TESTS.search(s.file)]
    print(f"{len(lines)} files changed against {a.base}. {len(code)} functions changed and {len(removed)} removed or renamed, outside tests.\n")
    for s in removed:
        if s.kind == "class":  # also used as a type or a base class: any mention counts
            word = re.compile(rf"(?<![\w$]){re.escape(s.name)}(?![\w$])")
            left = [f"{f}:{n}" for f in r.imports for n, t in enumerate(r.lines[f], 1) if word.search(t)]
            what = "lines still mention it"
        else:
            left = [where(c) for c in r.calls if c.name == s.name and (c.lang in JS) == (s.lang in JS) and c.level in ("external", "guess")]
            what = "calls to that name are still there"
        print(f"REMOVED {s.qual} ({s.file}, line {s.start} before)\n    " + (f"{len(left)} {what}, check them:" if left else "nothing else found by that name"))
        for x in left[:6]:
            print(f"    {x}")
    ranked = []
    for s, n in code:
        up = upstream(r, s, 6, top=True)
        tests = tests_of(r, s)
        users = [c for c in r.callers.get(s.key, []) if c.level != "guess" and not TESTS.search(c.file) and not (c.caller and c.caller.key == s.key)]
        ranked.append((len({c.caller.key if c.caller else c.file for _, c in up if not TESTS.search(c.file)}), s, n, users, tests))
    ranked.sort(key=lambda x: -x[0])
    cov, blind, unseen = read_coverage(r, a.coverage) if getattr(a, "coverage", None) else None, 0, 0
    for reach, s, n, users, tests in ranked:
        sure, maybe = tests
        full, part = (ran(cov, s), ran(cov, s, n)) if cov is not None else (None, None)
        if full:
            say = "NOT RUN BY THE TESTS (coverage)" if not full[0] else f"tests run {full[0]} of its {full[1]} lines" + (f", {part[0]} of the {part[1]} changed" if part else "")
            blind += not full[0]
        else:
            say = f"{len(sure)} test files reach it" if sure else f"no test seen calling it, {len(maybe)} test files might" if maybe else "no test seen calling it"
            say += " (not in the coverage report)" if cov is not None else ""
            unseen += not sure
        print(f"{s.ref}\n    {len(n)} lines changed, {reach} functions reach it, {say}")
        for c in users[:4]:
            print(f"    used by {where(c)}")
        named = named_in_strings(r, s)
        if named:
            print(f"    ! its name is also written as text, it may be called that way: {', '.join(named[:4])}" + (f" and {len(named) - 4} more" if len(named) > 4 else ""))
    if blind:
        print(f"\n{blind} changed functions are not run by any test.")
    if unseen and cov is None:
        print(f"\n{unseen} changed functions with no test seen. This is a weak signal: calls through frameworks, objects and hooks are invisible here. "
              "For a real answer, run the tests with coverage and pass --coverage REPORT.")
    if outside:
        print("\nChanged outside any function (constants, fields, imports, config). Who reads these is NOT traced:")
        for f, rows in outside.items():
            print(f"  {f}")
            for sign, n, t in rows[:8]:
                print(f"    {sign} {n}: {redact(t.strip(), [0])[:100]}")
            if len(rows) > 8:
                print(f"    ... {len(rows) - 8} more lines")
    other = [f for f in lines if f.rsplit(".", 1)[-1].lower() not in EXT]
    if other:
        print("\nChanged files without code this tool reads: " + ", ".join(other[:15]))
    if not a.out:
        return
    used, cards = set(), {}
    top = sorted(ranked, key=lambda x: -len(x[2]))[:a.max]  # the map shows where most of the change is
    pick, callers = [x[1] for x in top], {}
    for x in top:
        for c in x[3]:
            if c.caller:
                callers.setdefault(c.caller.key, c.caller)
    room = max(3, a.max - len(pick))
    chosen = {s.key: s for s in [c for c in callers.values() if c.key not in hit][:room] + pick}
    edges = {}
    for s in chosen.values():
        for c in r.within(s):
            for t in [t for t in r.lands(c) if t in c.targets or any(t.parent == k.name for k in c.targets)] if c.level != "guess" else []:
                if t.key in chosen and t.key != s.key and (s.key, t.key) not in edges:
                    edges[s.key, t.key] = c
    order, left = [], dict(chosen)  # callers before what they call
    while left:
        free = next((k for k in left if not any(b == k and x in left for x, b in edges)), next(iter(left)))
        order.append(left.pop(free))
    for s in order:
        cards[s.key] = slug(s.qual, used)
    many = lambda s: len(r.find(s.qual, s.file)) > 1
    flow = {"title": f"{r.root.name}: {a.base}", "summary": "", "cards": [
        {"id": cards[s.key], "symbol": f"{s.qual}@{s.start}" if many(s) else s.qual, "file": s.file, "note": "", **({"changed": sorted(hit[s.key][1])} if s.key in hit else {})} for s in order],
        "edges": [{"from": cards[x], "to": cards[y], "at": c.name, "line": c.line, "label": ""} for (x, y), c in edges.items()], "quiz": []}
    save(a.out, json.dumps(flow, ensure_ascii=False, indent=1))
    print(f"\n{len(order)} cards, {len(edges)} arrows -> {a.out}. Add title, notes and quiz, then build.")


# ---------- checking and drawing a flow
GENERIC = {"index", "route", "page", "main", "mod", "init", "__init__", "src", "app", "get", "post", "put", "patch", "delete",
           "constructor", "initialize", "__construct", "run", "handle"}
# words that say what a card without a symbol is, not which one it is
KINDS = {"table", "tabla", "trigger", "policy", "file", "config", "queue", "route", "job", "view", "schema", "the", "de", "la", "el", "and", "rls"}


def names_it(r, proof, card):
    """Does this quote say anything about the destination? The destination's own definition does not count."""
    sym, f, text = card.get("_sym"), card.get("file", ""), proof["text"]
    stem = os.path.basename(f).split(".")[0]
    named = {sym.name, sym.parent} if sym else {w for w in re.findall(r"[A-Za-z_][\w.]*", card.get("name", "")) if w.lower() not in KINDS}
    words = {w for w in {stem} | named if w and w.lower() not in GENERIC}
    if sym and proof.get("file") == f and sym.start <= proof["line"] <= sym.end:
        lines = r.text(f)
        own = next((n for n in range(sym.start, sym.end + 1) if sym.name in lines[n - 1] and not lines[n - 1].lstrip().startswith("@")), None)
        if proof["line"] == own:
            return False
    if any(re.search(rf"(?<![A-Za-z0-9_]){re.escape(w)}(?![A-Za-z0-9_])", text, re.I) for w in words):
        return True
    if re.fullmatch(r"(route|page)\.[jt]sx?", os.path.basename(f)):  # a URL that reaches a file-system route
        parts = [x for x in os.path.dirname(f).split("/") if x and not x.startswith("(") and x not in ("src", "app", "pages")]
        fixed = [x for x in parts if not x.startswith("[")]
        return bool(fixed) and all(re.search(rf"/{re.escape(x)}(?![\w-])", text) for x in fixed)
    return not words and bool(text.strip())


def shape(flow):
    """The first field with the wrong type, or None."""
    for c in flow["cards"]:
        if not all(isinstance(c.get(k, ""), str) for k in ("id", "symbol", "file", "name", "note")):
            return "a card's id, symbol, file, name and note must be text"
        rng = c.get("ranges", [])
        if not (isinstance(rng, list) and all(isinstance(x, list) and len(x) == 2 and all(isinstance(n, int) for n in x) for x in rng)):
            return f"card '{c.get('id', '?')}': ranges must look like [[start, end]]"
    if not (isinstance(flow["edges"], list) and all(isinstance(e, dict) for e in flow["edges"])):
        return "\"edges\" must be a list of arrows"
    for e in flow["edges"]:
        tag = f"arrow {e.get('from')} -> {e.get('to')}"
        if not all(isinstance(e.get(k, ""), str) for k in ("from", "to", "at", "label")):
            return f"{tag}: from, to, at and label must be text"
        proof = e.get("proof", [])
        if not (isinstance(proof, list) and all(isinstance(x, dict) and isinstance(x.get("file", ""), str) and isinstance(x.get("text"), str) and x["text"].strip() for x in proof)):
            return f"{tag}: proof must look like [{{\"file\": ..., \"text\": ...}}]"


def read_flow(path):
    try:
        flow = json.loads(pathlib.Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        sys.exit(f"{path}: cannot read the flow: {e}")
    if not (isinstance(flow, dict) and isinstance(flow.get("cards"), list) and flow["cards"] and all(isinstance(c, dict) for c in flow["cards"])):
        sys.exit(f"{path}: a flow needs a \"cards\" list, see references/format.md")
    flow.setdefault("edges", [])
    bad = shape(flow)
    if bad:
        sys.exit(f"{path}: {bad}, see references/format.md")
    flow.setdefault("title", pathlib.Path(path).stem)
    flow.pop("stale", None)
    return flow


def load_flow(r, path, cov=None):
    flow = read_flow(path)
    errors, cards = [], {}
    for c in flow["cards"]:
        cid = c.get("id", "?")
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", cid):
            errors.append(f"card '{cid}': id must be lowercase letters, digits and hyphens")
        if cid in cards:
            errors.append(f"card '{cid}': repeated id")
        cards[cid] = c
        sym = None
        if c.get("symbol"):
            sym, err = r.one(c["symbol"], c.get("file"))
            if err:
                errors.append(f"card '{cid}': {err}")
                c["code"] = []
                continue
            c["file"], rng = sym.file, [[sym.start, sym.end]]
        else:
            rng = c.get("ranges") or []
        lines = r.text(c.get("file", ""))
        if lines is None or not rng:
            errors.append(f"card '{cid}': needs a \"symbol\", or a readable \"file\" with \"ranges\"")
            c["code"] = []
            continue
        if any(not 1 <= s <= e <= len(lines) for s, e in rng):
            errors.append(f"card '{cid}': range outside the file ({len(lines)} lines)")
            c["code"] = []
            continue
        c["_sym"] = sym
        c["name"] = c.get("name") or (sym.qual if sym else os.path.basename(c["file"]))
        c["start"] = rng[0][0]
        c["code"] = [[n, lines[n - 1].rstrip("\r").expandtabs(2)] for s, e in rng for n in range(s, e + 1)]
        ind = min((len(t) - len(t.lstrip()) for n, t in c["code"][1:] or c["code"] if t.strip()), default=0)
        ind = min(ind, *(len(t) - len(t.lstrip()) for n, t in c["code"] if t.strip())) if c["code"] else 0
        c["code"] = [[n, t[ind:]] for n, t in c["code"]]
        c["_print"] = hashlib.sha1("\n".join(t.rstrip() for _, t in c["code"]).encode()).hexdigest()[:12]
        if CONFIG.search(c["file"]):
            for row in c["code"]:
                row[1] = BARE.sub(lambda m: m[1] + HIDDEN, row[1])
        body = False  # a private key spans several lines
        for row in c["code"]:
            body = body or "PRIVATE KEY-----" in row[1] and "BEGIN" in row[1]
            if body:
                body, row[1] = not ("-----END" in row[1]), HIDDEN
    stats = collections.Counter()
    for c in flow["cards"]:
        now = c.pop("_print", None)
        if c.get("hash") and now and c["hash"] != now:
            flow.setdefault("stale", []).append(c.get("id"))
        elif now and not c.get("hash") and (c.get("note") or c.get("warn")):
            stats["unstamped"] += 1
        c["now"] = now
    for e in flow["edges"]:
        tag = f"arrow {e.get('from')} -> {e.get('to')}"
        if e.get("from") not in cards or e.get("to") not in cards:
            errors.append(f"{tag}: unknown card")
            continue
        a, b = cards[e["from"]], cards[e["to"]]
        hits = [n for n, t in a["code"] if e.get("at") and e["at"] in t]
        if e.get("line"):
            hits = [n for n in hits if n == e["line"]]
        if not a["code"] or not b["code"]:
            continue
        if not hits:
            errors.append(f"{tag}: '{e.get('at')}' is not in the code of '{e['from']}'" + (f" at line {e['line']}" if e.get("line") else ""))
            continue
        if len(hits) > 1:
            errors.append(f"{tag}: '{e['at']}' appears on lines {hits}, add \"line\"")
            continue
        e["line"] = hits[0]
        bad = False
        for p in e.get("proof", []):
            lines = r.text(p.get("file", ""))
            at = next((i + 1 for i, t in enumerate(lines or []) if p.get("text") and p["text"] in t), None)
            if at is None:
                errors.append(f"{tag}: proof not found, '{p.get('text')}' in {p.get('file')}")
                bad = True
            p["line"] = at
        if bad:
            continue
        sa, sb = a.get("_sym"), b.get("_sym")
        if e.get("proof") and not any(names_it(r, p, b) for p in e["proof"]):
            print(f"warning, {tag}: no quote names {b['name']}. The quote exists, but read it and make sure it really links them.", file=sys.stderr)
        near = [c for c in r.calls if c.file == a["file"] and c.line == e["line"] and c.targets and re.search(rf"(?<!\w){re.escape(c.name)}(?!\w)", e["at"])]
        keys = {sb.key} if sb else set()
        if sb and sb.kind == "class":
            keys |= {s.key for s in r.syms if s.parent == sb.name and s.file == sb.file}
        ctor = sb and sb.name in (sb.parent, "__init__", "constructor", "initialize", "__construct")
        match = [c for c in near if any(t.key in keys or ctor and t.kind == "class" and t.name == sb.parent for t in c.targets)]
        best = min(match, key=lambda c: ("exact", "dispatch", "guess").index(c.level), default=None)
        twins = [t for c in near for t in c.targets if sb and t.qual == sb.qual and t.file == sb.file]
        if twins and not match and sb.kind == "func":
            errors.append(f"{tag}: line {e['line']} calls another {sb.qual}, at line {' or '.join(str(n) for n in sorted({t.start for t in twins}))}, not the one at line {sb.start}. "
                          "Add that step as a card, or point the arrow to it. A quote does not fix this")
            continue
        if best and best.level == "exact":
            e["trust"], e["of"] = "exact", 1
        elif e.get("proof") and best and best.level == "dispatch":  # a real call; the quote says which implementation answers
            e["trust"], e["of"] = "via", len(best.targets)
            if len({t.start for t in twins}) > 1:
                print(f"warning, {tag}: {sb.qual} has overloads at lines {', '.join(str(n) for n in sorted({t.start for t in twins}))} that fit this call. Check it is the right one.", file=sys.stderr)
        elif e.get("proof"):
            e["trust"] = "proof"
        elif best:
            e["trust"], e["of"] = "maybe", len(best.targets)
        elif e.get("unsure"):
            e["trust"] = "unsure"
        else:
            what = "; ".join(f"{c.name} -> {', '.join(t.ref for t in c.targets[:3])}" for c in near) or "no call to code of this repo"
            errors.append(f"{tag}: nothing in the code links line {e['line']} to {b['name']} (found: {what}). Add \"proof\" with a quote from the repo, or \"unsure\": true")
            continue
        stats[e["trust"]] += 1
    check_quiz(flow, cards, errors)
    said = " ".join([flow.get("summary", "")] + [c.get("note", "") + " " + c.get("warn", "") + " ".join(t for _, t, *_ in c.get("code", [])) for c in flow["cards"]]
                    + [q.get("why", "") + " " + q.get("q", "") for q in flow.get("quiz", [])]).lower()
    for t in flow.get("terms", []):
        if not (t.get("term") and t.get("means")):
            errors.append("terms: each one needs \"term\" and \"means\"")
        elif t["term"].lower() not in said:
            errors.append(f"term '{t['term']}': it appears in no note, question or code of this map")
    if errors:
        return flow, errors, stats
    layout(flow, cards)
    inmap = {c["_sym"].key for c in cards.values() if c.get("_sym")}
    for c in cards.values():
        s = c.pop("_sym", None)
        marks = {e["line"] for e in flow["edges"] if e["from"] == c["id"]} | set(c.get("changed", []))
        fold(c, marks | set(c.get("keep", [])))
        c["users"], c["users_total"], c["reach"] = [], 0, 0
        if s:
            cs = sorted({(TESTS.search(x.file) is not None, x.level == "guess", x.caller.qual if x.caller else "", x.file, x.line) for x in r.callers.get(s.key, [])})
            sure = [x for x in cs if not x[1]]
            c["users_total"], c["maybe_total"] = len(sure), len(cs) - len(sure)
            c["users"] = [{"name": q, "file": f, "line": n, "test": t} for t, _, q, f, n in sure[:12]]
            up = upstream(r, s, 6)
            c["reach"] = len({x.caller.key for _, x in up if not TESTS.search(x.file)})
            c["tests"], c["maybe_tests"] = tests_of(r, s)
            c["maybe_tests"] = len(c["maybe_tests"])
            c["ran"] = ran(cov, s) if cov is not None else None
            seen, outs = set(), []
            for x in r.within(s):
                for t in x.targets if x.level == "exact" else []:
                    if t.key not in seen and t.key not in inmap and not (t.file == s.file and s.start <= t.start <= s.end):
                        seen.add(t.key)
                        outs.append({"name": t.qual, "file": t.file, "line": t.start})
            c["uses"] = outs[:12]
    return flow, errors, stats


def check_quiz(flow, cards, errors):
    """Four kinds: one option, several options, a card of the map, or an open answer with the points it must cover."""
    quiz = flow.get("quiz", [])
    for i, q in enumerate(quiz, 1):
        ans, opts = q.get("answer"), q.get("options", [])
        inside = lambda n: isinstance(n, int) and not isinstance(n, bool) and 0 <= n < len(opts)
        if not q.get("q") or q.get("card") not in cards:
            errors.append(f"quiz {i}: needs \"q\" and \"card\", an existing card")
        elif q.get("points"):
            q["kind"] = "open"
        elif isinstance(ans, list) and len(set(ans)) > 1 and all(inside(n) for n in ans) and len(ans) < len(opts):
            q["kind"] = "many"
        elif isinstance(ans, str) and ans in cards and not opts:
            q["kind"] = "card"
        elif inside(ans) and len(opts) > 1:
            q["kind"] = "one"
            rest = [len(o) for n, o in enumerate(opts) if n != ans]
            if len(opts[ans]) > 1.5 * max(rest) and len(opts[ans]) > 30:
                print(f"warning, quiz {i}: the right option is much longer than the others, which gives it away", file=sys.stderr)
        else:
            errors.append(f"quiz {i}: \"answer\" must be the position of an option, a list of several positions, or the id of a card; an open question needs \"points\"")
    if len(quiz) > 2 and all(q.get("kind") == "one" for q in quiz):
        print("warning, quiz: only single-choice questions. Those can be passed by elimination: add an open one and a card one", file=sys.stderr)


def docstring(code):
    """Rows of the docstring after its first line: prose that pushes the code off the screen."""
    body = next((i + 1 for i, (_, t) in enumerate(code) if t.rstrip().endswith(":")), len(code))
    while body < len(code) and not code[body][1].strip():
        body += 1
    head = code[body][1].strip().lstrip("rRbBuU") if body < len(code) else ""
    q = head[:3]
    if q not in ('"""', "'''") or q in head[3:]:
        return set()
    end = next((i for i in range(body + 1, len(code)) if q in code[i][1]), body)
    first = body + 1 if head[3:].strip() else body + 2  # the summary may sit under the quotes
    return set(range(first, end + 1))


def fold(c, marks):
    """Hide docstrings and the middle of long functions, always keeping the lines that arrows leave from."""
    if c.get("full"):
        return
    doc = {i for i in docstring(c["code"]) if c["code"][i][0] not in marks}
    if len(doc) < 3:
        doc = set()
    code = [row for i, row in enumerate(c["code"]) if i not in doc]
    for i in doc:
        c["code"][i].append(1)
    n = len(code)
    if n <= 26:
        return
    keep = set()
    for i, (ln, _) in enumerate(code):
        if i < 4 or i >= n - 1 or ln in marks:
            keep |= {j for j in range(i - (1 if ln in marks else 0), i + (2 if ln in marks else 1)) if 0 <= j < n}
    idx = sorted(keep)
    for x, y in zip(idx, idx[1:]):
        if y - x <= 2:
            keep |= set(range(x, y))
    if n - len(keep) >= 6:
        for i, row in enumerate(code):
            if i not in keep:
                row.append(1)


def layout(flow, cards):
    order = {c["id"]: i for i, c in enumerate(flow["cards"])}
    col = {}
    for c in flow["cards"]:
        before = [col[e["from"]] for e in flow["edges"] if e["to"] == c["id"] and e["from"] in col and order[e["from"]] < order[c["id"]]]
        col[c["id"]] = c.get("col", max(before) + 1 if before else 0)
        c["col"] = col[c["id"]]


def report(errors, stats):
    if errors:
        print("Nothing generated:\n- " + "\n- ".join(errors), file=sys.stderr)
        sys.exit(1)
    names = {"exact": "calls checked in the code", "via": "through an interface, the quote says which implementation", "proof": "backed by a quote", "maybe": "one of several possible targets", "unsure": "not verified"}
    print("; ".join(f"{stats[k]} {v}" for k, v in names.items() if stats[k]))


def stale_messages(path, flow):
    return [f"{os.path.basename(path)}: card '{i}': its code changed since the note was stamped. Reread note and quiz, then run stamp"
            for i in flow.get("stale", [])]


def cmd_check(r, a):
    errors, stats = [], collections.Counter()
    for f in a.flows:
        flow, e, s = load_flow(r, f)
        errors += [f"{os.path.basename(f)}: {x}" for x in e] + stale_messages(f, flow)
        stats += s
    report(errors, stats)
    if stats["unstamped"]:
        print(f"{stats['unstamped']} notes are not stamped: check cannot tell whether they still describe the code")


def cmd_stamp(r, a):
    """Record which version of the code each note was written for."""
    for f in a.flows:
        flow, e, _ = load_flow(r, f)
        if e:
            report([f"{os.path.basename(f)}: {x}" for x in e], {})
        now = {c["id"]: c["now"] for c in flow["cards"] if c.get("now")}
        raw = read_flow(f)
        for c in raw["cards"]:
            if c.get("id") in now:
                c["hash"] = now[c["id"]]
        pathlib.Path(f).write_text(json.dumps(raw, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        print(f"{len(now)} cards stamped in {f}")


def markdown(data, out, code=False):
    """The same flows as a document with a diagram, to paste into a README, a wiki or a pull request.
    Without `code` it stays short and goes stale more slowly: the links lead to the real lines."""
    es = data["lang"] == "es"
    say = lambda s, e: s if es else e
    flat = lambda t: re.sub(r"\s+", " ", str(t)).strip()
    safe = lambda t: flat(t).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "'").replace("|", "/")
    base = os.path.dirname(os.path.abspath(out))
    md = []
    for flow in data["flows"]:
        names = {c["id"]: c.get("name") or c.get("symbol", "").split("@")[0] or os.path.basename(c["file"]) for c in flow["cards"]}
        node = lambda i: "n_" + i.replace("-", "_")
        md += [f"## {flow['title']}", "", flow.get("summary", ""), "", "```mermaid", "flowchart TD"]
        groups = {}
        for i, c in enumerate(flow["cards"], 1):
            groups.setdefault(flat(c.get("group", "")), []).append(f'{node(c["id"])}["{i}. {safe(names[c["id"]])}"]')
        for k, (group, nodes) in enumerate(groups.items()):
            md += [f'  subgraph g{k}["{safe(group)}"]', *(f"    {n}" for n in nodes), "  end"] if group else [f"  {n}" for n in nodes]
        direct = lambda e: e.get("trust") in ("exact", "via")
        for e in flow["edges"]:
            doubt = say(" (sin comprobar)", " (not verified)") if e.get("trust") in ("maybe", "unsure") else ""
            label = flat(e.get("label", "")) + doubt
            md.append(f'  {node(e["from"])} {"-->" if direct(e) else "-.->"}' + (f'|"{safe(label)}"|' if label.strip() else "") + f' {node(e["to"])}')
        md += ["```", ""]
        if not all(direct(e) for e in flow["edges"]):
            md += [say("Línea continua: una función llama a otra. Punteada: la relación no es una llamada directa (una consulta, un disparador, configuración…).",
                       "Solid line: one function calls another. Dotted: not a direct call (a query, a trigger, configuration…)."), ""]
        for i, c in enumerate(flow["cards"], 1):
            rows = c.get("code", [])
            first = rows[0][0] if rows else 1
            try:
                link = os.path.relpath(os.path.join(data["root"], c["file"]), base).replace(os.sep, "/")
            except ValueError:  # another drive on Windows
                link = c["file"]
            where_ = f"[`{c['file']}:{first}`](<{link}#L{first}>)"
            if not code:
                line = f"{i}. **{names[c['id']]}** · {where_}" + (f": {flat(c['note'])}" if c.get("note") else "")
                md += [line + "\\", f"   ⚠️ {flat(c['warn'])}"] if c.get("warn") else [line]
                continue
            md += [f"### {i}. {names[c['id']]}", "", where_, ""]
            if c.get("note"):
                md += [c["note"], ""]
            if c.get("warn"):
                md += [f"> ⚠️ {flat(c['warn'])}", ""]
            body, skipped = [], False
            for row in rows:
                if len(row) > 2:
                    skipped = True
                    continue
                body += ["    …"] * skipped + [row[1].rstrip()]
                skipped = False
            fence = "```"
            while any(fence in t for t in body):
                fence += "`"
            md += [fence + c["file"].rsplit(".", 1)[-1], *body, fence, ""]
        proofs = [e for e in flow["edges"] if e.get("proof")]
        if proofs:
            md += ["", "<details>", "<summary>" + say("En qué se apoyan las líneas sin llamada directa", "What the other links rest on") + "</summary>", ""]
            md += [f"- {safe(names[e['from']])} → {safe(names[e['to']])}: " + "; ".join(f"`{p['file']}:{p['line']}`" for p in e["proof"]) for e in proofs]
            md += ["", "</details>"]
        if flow.get("terms"):
            md += ["", say("**Términos**", "**Terms**"), ""] + [f"- **{t['term']}**: {flat(t['means'])}" for t in flow["terms"]]
        md.append("")
    return "\n".join(md)


def cmd_build(r, a):
    flows, errors, stats = [], [], collections.Counter()
    cov = read_coverage(r, a.coverage) if getattr(a, "coverage", None) else None
    for f in a.flows:
        flow, e, s = load_flow(r, f, cov)
        errors += [f"{os.path.basename(f)}: {x}" for x in e]
        for m in stale_messages(f, flow):
            print("warning, " + m, file=sys.stderr)
        stats += s
        flows.append(flow)
    report(errors, stats)
    try:
        rev = subprocess.run(["git", "-C", str(r.root), "rev-parse", "--short", "HEAD"], capture_output=True, check=True).stdout.decode().strip()
    except (subprocess.CalledProcessError, FileNotFoundError):
        rev = ""
    data = {"repo": a.name or r.root.name, "rev": rev, "lang": a.lang, "editor": f"vscode://file/{r.root.as_posix().lstrip('/')}/" if a.editor else "", "flows": flows}
    hidden = [0]
    data = redact(data, hidden)
    if hidden[0]:
        print(f"{hidden[0]} values that look like secrets were redacted in the page")
    if str(a.out).lower().endswith((".md", ".markdown")):
        save(a.out, markdown({**data, "root": str(r.root)}, a.out, getattr(a, "code", False)))
        print(f"-> {a.out}")
        return
    blob = json.dumps(data, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c").replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")
    page = (HERE.parent / "assets" / "template.html").read_text(encoding="utf-8")
    title = flows[0]["title"] if len(flows) == 1 else data["repo"]
    title = title.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    fill = {"__TITLE__": title, "__LANG__": a.lang, "__DATA__": blob, "/*FONTS*/": (HERE.parent / "assets" / "fonts.css").read_text(encoding="utf-8")}
    save(a.out, re.sub("|".join(map(re.escape, fill)), lambda m: fill[m[0]], page))
    print(f"-> {a.out}")


def main():
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)

    def cmd(name, fn, help):
        q = sub.add_parser(name, help=help)
        q.add_argument("--root", default=".", help="repository folder")
        q.set_defaults(fn=fn)
        return q
    cmd("overview", cmd_overview, "size, folders, entry points and most used code")
    q = cmd("show", cmd_show, "code of a symbol, what it calls and who calls it")
    q.add_argument("symbol", nargs="+"); q.add_argument("--brief", action="store_true", help="calls and callers only, without the code")
    q.add_argument("--file"); q.add_argument("--lines", type=int, default=80); q.add_argument("--limit", type=int, default=3)
    q = cmd("impact", cmd_impact, "everything that reaches a symbol")
    q.add_argument("symbol"); q.add_argument("--file"); q.add_argument("--depth", type=int, default=4); q.add_argument("--most", type=int, default=40)
    q = cmd("path", cmd_path, "shortest call path between two symbols")
    q.add_argument("start"); q.add_argument("end")
    q = cmd("draft", cmd_draft, "first version of a flow from an entry point")
    q.add_argument("symbol"); q.add_argument("--file"); q.add_argument("--depth", type=int, default=3); q.add_argument("--max", type=int, default=12); q.add_argument("--out")
    q = cmd("trace", cmd_trace, "find the functions a stack trace or error log passed through")
    q.add_argument("log", nargs="?", help="file with the trace; without it, read from standard input"); q.add_argument("--out")
    q = cmd("diff", cmd_diff, "what a change touches, who uses it and which tests reach it")
    q.add_argument("base", nargs="?", default="HEAD", help="branch, tag or commit to compare with"); q.add_argument("--coverage", help="report of your test run: lcov, coverage.py JSON, Cobertura or JaCoCo XML, Go cover profile"); q.add_argument("--max", type=int, default=12); q.add_argument("--out")
    q = cmd("stamp", cmd_stamp, "record the code each note was written for, so check can tell when it changes")
    q.add_argument("flows", nargs="+")
    q = cmd("check", cmd_check, "verify flows against the current code")
    q.add_argument("flows", nargs="+")
    q = cmd("build", cmd_build, "verify flows and write the interactive page")
    q.add_argument("flows", nargs="+"); q.add_argument("--out", required=True); q.add_argument("--lang", choices=["es", "en"], default="en"); q.add_argument("--coverage", help="report of your test run: lcov, coverage.py JSON, Cobertura or JaCoCo XML, Go cover profile")
    q.add_argument("--code", action="store_true", help="Markdown only: include the code of every card")
    q.add_argument("--name"); q.add_argument("--editor", action="store_true", help="link lines to VS Code (writes your local path in the page)")
    a = p.parse_args()
    a.fn(open_repo(a.root), a)


if __name__ == "__main__":
    import signal
    if hasattr(signal, "SIGPIPE"):  # `cfm.py overview | head` ends quietly
        signal.signal(signal.SIGPIPE, signal.SIG_DFL)
    main()
