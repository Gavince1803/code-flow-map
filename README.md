# code-flow-map

Understand a codebase one flow at a time. Real functions as cards on a canvas, joined by arrows that a program has checked.

An AI agent (or you) traces a flow. The program copies the code from the repo and resolves every call. **Black arrows are calls it verified, dashed when they go through an interface. Red ones it could not: read them before trusting them.** An arrow with no call behind it is refused unless the author backs it with a quote from the repo or marks it unverified.

![One step of a flow: the code, the exact call that leaves it, and the index](docs/screenshot.png)

- **Walk** the flow step by step, with the reason each piece exists
- **Impact**: pick a card and see what can notice a change
- **Quiz**: pick, point at a card, or explain in your own words, and say how sure you are. The result starts with what you were sure of and got wrong
- **Terms**: words you may not know, explained where they appear
- One self-contained HTML file. No server and no account. The script runs on your machine, but the AI agent reads your code to make the map: check you are allowed to share it

## Install

Paste this into Claude Code:

> Install the skill from https://github.com/Gavince1803/code-flow-map into ~/.claude/skills/code-flow-map, following the Install section of its README.

Needs [Claude Code](https://code.claude.com/docs/en/overview), git and [uv](https://docs.astral.sh/uv/getting-started/installation/). Tested on macOS and Linux, not on Windows.

Steps, for you or your agent:

1. Check `git --version` and `uv --version`. If one is missing, ask the person before installing it.
2. `git clone https://github.com/Gavince1803/code-flow-map ~/.claude/skills/code-flow-map`. If that folder is already a clone of this repo, run `git -C ~/.claude/skills/code-flow-map pull` instead. If it is something else, stop and ask.
3. Check: `uv run ~/.claude/skills/code-flow-map/scripts/cfm.py --help` lists the commands. The first run downloads the parsers.
4. Tell the person to open a new Claude Code session inside their project and type `/code-flow-map`.

## What it is for

| You are | Ask for | You get |
|---|---|---|
| new to a repo | one short flow that crosses every layer | a walk with notes, then a quiz |
| the owner of code you no longer understand, or that an AI wrote | the quiz first | what you can and cannot explain |
| reviewing a pull request | `diff main --coverage lcov.info` | changed functions, who uses them, which changed lines no test runs |
| about to change something | `impact` | who notices |
| documenting a system | several flows in one page, `check` in CI | docs that fail when they go stale |

Not for jumping to a definition (your editor does that) or for a poster of the whole architecture (nobody reads it).

## Use it

### In Claude Code

[Install](#install) it once and it works in every project. Inside any repo:

```
/code-flow-map
/code-flow-map what happens when a user logs in
/code-flow-map diff main
/code-flow-map impact OrderService.create
```

With nothing after it, you get a guided tour: what the project is, everything it does grouped by feature, and a map of the flow that explains the most. The list is kept in `.code-flow-map/index.md`, so `/code-flow-map siguiente` continues where you left off and `/code-flow-map todos` joins all your maps in one page. It makes one map at a time on purpose. Maps are saved in `.code-flow-map/`. To update: `git -C ~/.claude/skills/code-flow-map pull`. The skill's instructions are in Spanish; it answers in your language.

### By hand

```sh
uv run scripts/cfm.py overview --root ~/my-repo
uv run scripts/cfm.py show OrderService.create PaymentGateway.charge --root ~/my-repo
uv run scripts/cfm.py impact OrderService.create --root ~/my-repo
uv run scripts/cfm.py diff main --root ~/my-repo --out change.json
uv run scripts/cfm.py build flow.json --root ~/my-repo --out flow.html
```

After writing the notes, `stamp flow.json` records the code they describe. From then on `check flow.json` fails if that code changes, or if an arrow stops holding, so a map can live in CI. Unstamped notes can go stale without notice.

Try it on a real project: [examples/httpx-get.json](examples/httpx-get.json) maps `httpx.get()`, the one in the screenshot.

```sh
git clone https://github.com/encode/httpx && git -C httpx checkout e347fb5e93b91f7cf63a575f595f33db8d90fe20
uv run scripts/cfm.py build examples/httpx-get.json --root httpx --out httpx.html
```

Reads Python, Java, JavaScript, TypeScript, Go, Rust, C#, PHP and Ruby. The map format is in [references/format.md](references/format.md).

## How often is "exact" right?

Calls marked `exact`, compared with what really happens: the compiler's own answer, or for Python the calls recorded while the project's tests ran (December 2026).

**Blind**: public repos the engine had never seen, measured once, before any fix they inspired.

| Language | Repos | Reference | Agree |
|---|---|---|---|
| Python | pluggy, cachetools, boltons | calls recorded running the tests | 1,893 of 1,899 |
| TypeScript | immer, nanostores, tinybench | TypeScript language service | 1,735 of 1,755 |
| Go | viper, websocket | go/types | 834 of 846 |
| Java | commons-csv, commons-cli, commons-lang | javac | 29,444 of 29,476 |

**Tuned**: repos used to find and fix mistakes, so these flatter the engine.

| Language | Repos | Agree |
|---|---|---|
| Python | click, rich, jinja, marshmallow, packaging, attrs, werkzeug, itsdangerous | 9,938 of 9,944 |
| Python (Jedi as reference) | httpx, Flask | 1,708 of 1,719 |
| TypeScript | one private app, Hono, zod, h3, zustand | 27,913 of 28,039 |
| Go | cobra, gin, chi, mux, urfave/cli | 7,517 of 7,518 |
| Java | one unnamed project, Gson | 9,013 of 9,019 |

This says nothing about calls marked `guess`, which are often wrong, or about calls it misses. Not counted: calls the reference could not resolve and lines where a name appears twice. Landing on the implementation of a declared overload or interface method counts as agreement. Rust, C#, PHP and Ruby have basic tests but no accuracy measurement.

## Which tests cover a change?

Guessing this from calls does not work well, so give it a coverage report:

```sh
uv run scripts/cfm.py diff main --root ~/my-repo --coverage lcov.info
```

It reads lcov (Jest, Vitest, `coverage lcov`), coverage.py JSON, Cobertura and JaCoCo XML, and Go cover profiles, and says how many of the changed lines the tests ran. On click it matched a recording of the test run in 513 of 514 functions.

Without a report it falls back to calls. Measured on 11 Python projects: "N test files reach it" was right for 95% of functions, but **"no test seen calling it" was wrong for 62%**: frameworks, hooks and untyped objects hide the call. Treat it as a question, not an answer.

## Limits

- Static analysis. It does not see reflection, dependency injection, events or HTTP routes. Those links need a quote from the repo.
- A quoted arrow (red) only means the quote exists. It can be irrelevant and the arrow false. `check` warns when no quote names the destination, which catches some cases, not all.
- Secrets: credential files are never read, and values that look like secrets are redacted. It is a pattern filter. Read the page before sharing it.
- `diff` compares functions before and after. It does not trace who reads a changed constant or field, and a removed method is matched to leftover calls by name.
- `guess` means only the name matches. In dynamic code that is a large share of calls.
- The page contains the code it shows. Think before sharing a map of a private repo.

## Tests

```sh
uv run --with pytest --with tree-sitter --with tree-sitter-python --with tree-sitter-java --with tree-sitter-javascript --with tree-sitter-typescript --with tree-sitter-go --with tree-sitter-rust --with tree-sitter-c-sharp --with tree-sitter-php --with tree-sitter-ruby pytest
```

Built with Claude. MIT license. Embedded fonts: Commit Mono and Schibsted Grotesk, SIL Open Font License 1.1. The screenshot shows code from [httpx](https://github.com/encode/httpx) (BSD-3-Clause, © Encode OSS Ltd).
