// How many calls marked "exact" are the function the TypeScript checker says they are.
// An overload, or the interface a method implements, counts as the same thing.
//   npm install typescript@5
//   node typescript.js path/to/project
const ts = require("typescript"), fs = require("fs"), path = require("path"), { execFileSync } = require("child_process");
const root = path.resolve(process.argv[2]);
const dump = `
import sys, json, pathlib; sys.path.insert(0, sys.argv[1]); import cfm
r = cfm.Repo(pathlib.Path(sys.argv[2]))
print(json.dumps([{"file": c.file, "line": c.line, "name": c.name, "targets": [[t.file, t.start, t.end, t.name] for t in r.lands(c)]}
                  for c in r.calls if c.level == "exact" and not c.ref and not c.prop and c.lang in cfm.JS]))`;
const calls = JSON.parse(execFileSync("uv", ["run", "-q", "--with", "tree-sitter", "--with", "tree-sitter-javascript",
  "--with", "tree-sitter-typescript", "python", "-c", dump, path.join(__dirname, "../../scripts"), root], { maxBuffer: 1 << 28 }));
const files = [...new Set(calls.flatMap(c => [c.file, ...c.targets.map(t => t[0])]))].map(f => path.join(root, f)).filter(f => /\.[cm]?[jt]sx?$/.test(f));
const program = ts.createProgram(files, { allowJs: true, noEmit: true, target: 99, module: 99, moduleResolution: 100, jsx: 1,
  baseUrl: root, paths: { "@/*": ["src/*", "*"], "~/*": ["app/*", "*"] }, skipLibCheck: true, allowImportingTsExtensions: true });
const checker = program.getTypeChecker();
const nodeAt = (sf, pos) => { let found; (function walk(n) { if (pos >= n.getStart(sf) && pos < n.getEnd()) { found = n; ts.forEachChild(n, walk); } })(sf); return found; };
const where = d => { const f = d.getSourceFile(); return { file: path.relative(root, f.fileName).split(path.sep).join("/"),
  line: f.getLineAndCharacterOfPosition(d.getStart(f)).line + 1, end: f.getLineAndCharacterOfPosition(d.getEnd()).line + 1, d }; };
let agree = 0, total = 0;
const wrong = [];
for (const c of calls) {
  const sf = program.getSourceFile(path.join(root, c.file));
  if (!sf) continue;
  const found = [...sf.text.split("\n")[c.line - 1].matchAll(new RegExp("(?<![\\w$])" + c.name.replace(/\$/g, "\\$") + "(?![\\w$])", "g"))];
  if (found.length !== 1) continue; // two of that name on one line
  const node = nodeAt(sf, sf.getPositionOfLineAndCharacter(c.line - 1, found[0].index));
  if (!node) continue;
  let sym = node.parent && ts.isShorthandPropertyAssignment(node.parent) ? checker.getShorthandAssignmentValueSymbol(node.parent) : checker.getSymbolAtLocation(node);
  for (let i = 0; sym && sym.flags & ts.SymbolFlags.Alias && i < 8; i++) sym = checker.getAliasedSymbol(sym);
  const decls = (sym && sym.declarations) || [];
  if (!decls.length) continue; // the checker cannot say
  total++;
  const own = decls.filter(d => { const f = d.getSourceFile().fileName; return f.startsWith(root) && !f.includes("node_modules") && !f.endsWith(".d.ts"); });
  const typed = (checker.getTypeAtLocation(node).getSymbol() || {}).declarations || []; // a destructured import, a bound method
  const same = a => c.targets.some(t => t[0] === a.file && (a.line >= t[1] && a.line <= t[2] || t[1] >= a.line && t[1] <= a.end));
  const ok = own.map(where).some(same) || typed.map(where).some(same)
    || own.some(d => (ts.isMethodSignature(d) || ts.isPropertySignature(d)) && c.targets.some(t => t[3] === c.name))
    // plain JavaScript with its types in a .d.ts beside it
    || decls.some(d => { const f = d.getSourceFile().fileName; return f.endsWith(".d.ts") && c.targets.some(t => path.join(root, t[0]).replace(/\.[cm]?js$/, "") === f.slice(0, -5)); });
  if (ok) agree++; else wrong.push(`${c.file}:${c.line} ${c.name} -> ${c.targets[0].slice(0, 2).join(":")}`);
}
console.log(`${agree} of ${total} agree`);
for (const w of wrong.slice(0, 20)) console.log("  ", w);
