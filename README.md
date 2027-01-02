# code-flow-map

Understand a codebase one flow at a time. Real functions as cards on a canvas, joined by arrows that a program has checked.

An AI agent (or you) traces a flow. The program copies the code from the repo and resolves every call. **Black arrows are calls it verified, dashed when they go through an interface. Red ones it could not: read them before trusting them.** An arrow with no call behind it is refused unless the author backs it with a quote from the repo or marks it unverified.

![One step of a flow: the code, the exact call that leaves it, and the index](docs/screenshot.png)

- **Walk** the flow step by step: what each piece does in plain words, what happens there to one concrete example, and why it is like that
- **Quiz**: pick, point at a card, or explain in your own words, and say how sure you are. The result starts with what you were sure of and got wrong. If you don't know, it explains instead. Every answer shows the line of the repo behind it
- **Front page**: everything the project does, which parts have a map, how much of each you understand, and what the AI did not look at
- **Wider text**: drag the edge of the panel; the width is remembered
- **Terms**: words you may not know, explained on the first card that uses them
- One self-contained HTML file. No server and no account. The script runs on your machine, but the AI agent reads your code to make the map: check you are allowed to share it

## Install

Paste this into Claude Code:

> Install the skill from https://github.com/Gavince1803/code-flow-map into ~/.claude/skills/code-flow-map, following the Install section of its README.

Needs [Claude Code](https://code.claude.com/docs/en/overview), git and [uv](https://docs.astral.sh/uv/getting-started/installation/). Used by hand on macOS. The automated tests run on Linux, macOS and Windows; the install steps below have not been tried on Windows.

Steps, for you or your agent:

1. Check `git --version` and `uv --version`. If one is missing, ask the person before installing it.
2. `git clone https://github.com/Gavince1803/code-flow-map ~/.claude/skills/code-flow-map`. If that folder is already a clone of this repo, run `git -C ~/.claude/skills/code-flow-map pull` instead. If it is something else, stop and ask.
3. Check: `uv run ~/.claude/skills/code-flow-map/scripts/cfm.py --help` lists the commands. The first run downloads the parsers.
4. Tell the person to open a new Claude Code session inside their project and type `/code-flow-map`.

## What it is for

| You are | Ask for | You get |
|---|---|---|
| new to a repo | one short flow that crosses every layer | an explained walk, then a quiz |
| the owner of code you no longer understand, or that an AI wrote | the quiz first | what you can and cannot explain |
| documenting a system | several flows in one page, or as Markdown with a diagram; `check` in CI | docs that fail when they go stale |

Not for jumping to a definition (your editor does that) or for a poster of the whole architecture (nobody reads it).

## Use it

### In Claude Code

[Install](#install) it once and it works in every project. Inside any repo:

```
/code-flow-map
/code-flow-map what happens when a user logs in
```

With nothing after it, you get a guided tour: what the project is, everything it does grouped by feature, and a map of the flow that explains the most. The list is kept in `.code-flow-map/index.json` and becomes the front page, so `/code-flow-map siguiente` continues where you left off and `/code-flow-map todos` joins all your maps in one page. It makes one map at a time on purpose. Maps are saved in `.code-flow-map/`. To update: `git -C ~/.claude/skills/code-flow-map pull`. The skill's instructions are in Spanish; it answers in your language.

### By hand

```sh
uv run scripts/cfm.py overview --root ~/my-repo
uv run scripts/cfm.py show OrderService.create PaymentGateway.charge --root ~/my-repo
uv run scripts/cfm.py build flow.json --root ~/my-repo --out flow.html
uv run scripts/cfm.py build flow.json --root ~/my-repo --out docs/flow.md   # Mermaid diagram and a line per card (--code: with the code)
```

After writing the explanations, `stamp flow.json` records the code they describe. From then on `check flow.json` fails if that code changes, or if an arrow stops holding, so a map can live in CI (commit the JSON, and in the job: `git clone https://github.com/Gavince1803/code-flow-map /tmp/cfm && uv run /tmp/cfm/scripts/cfm.py check .code-flow-map/*.json`). Unstamped ones can go stale without notice.

Try it on a real project: [examples/httpx-get.json](examples/httpx-get.json) maps `httpx.get()`, the one in the screenshot.

```sh
git clone https://github.com/encode/httpx && git -C httpx checkout e347fb5e93b91f7cf63a575f595f33db8d90fe20
uv run scripts/cfm.py build examples/httpx-get.json --root httpx --out httpx.html
```

Reads Python, Java, JavaScript, TypeScript, Go, Rust, C#, PHP and Ruby, and the scripts inside Vue, Svelte and Astro files. It says which files it could not read (Kotlin, Swift, C…); those can still be mapped by hand, with a quote behind each arrow. The map format is in [references/format.md](references/format.md).

## How often is "exact" right?

Calls marked `exact`, compared with what really happens: the calls recorded while the project's tests ran (Python), or the compiler's own answer (December 2026).

| Language | Repos | Reference | Agree |
|---|---|---|---|
| Python | click, rich, jinja, marshmallow, packaging, attrs, werkzeug, itsdangerous, Flask, httpx | recorded test run | 9,665 of 9,666 |
| Python | pluggy, cachetools, boltons | recorded test run | 1,820 of 1,822 |
| TypeScript | Hono, zod, h3, zustand | TypeScript checker | 18,247 of 18,286 |
| TypeScript | immer, nanostores, tinybench | TypeScript checker | 2,778 of 2,779 |
| JavaScript (CommonJS) | Express | TypeScript checker | 1,085 of 1,085 |
| Go | cobra, gin, chi, mux, urfave/cli, viper, websocket | go/types | 8,351 of 8,364 |
| Java | commons-csv, commons-cli, commons-lang, Gson, one private project | javac | 38,457 of 38,495 |

**Expect worse on your code.** These repos have been used to find and fix mistakes. The first time the engine met Express's CommonJS style, only 1,465 of its 2,153 "exact" calls were right. That one is fixed; a style it has not met can do the same. This also says nothing about calls marked `guess`, which are often wrong, or about calls it misses. Rust, C#, PHP and Ruby have basic tests but no accuracy measurement.

The scripts for Python and TypeScript are in [tests/accuracy](tests/accuracy), so you can measure your own project.

## Limits

- Static analysis. It does not see reflection, dependency injection, events or HTTP routes. Those links need a quote from the repo.
- A quoted arrow (red) only means the quote exists. It can be irrelevant and the arrow false. `check` warns when no quote names the destination, which catches some cases, not all.
- Secrets: credential files are never read, and values that look like secrets are redacted. It is a pattern filter. Read the page before sharing it.
- The explanations, the example and the quiz answers are written by the AI. The program checks that the quoted lines exist, not that they prove anything. The example is not run: read the code when it matters.
- It explains how a flow works. It does not tell you what breaks if you change something: that needs nearly every call, and static analysis misses too many.
- `guess` means only the name matches. In dynamic code that is a large share of calls.
- The page contains the code it shows. Think before sharing a map of a private repo.
- On big repos the index is kept in `~/.cache/code-flow-map` (`%LOCALAPPDATA%` on Windows) so the next command is fast. It is a copy of your code: delete it whenever you like, or set `CFM_NO_CACHE=1`.

## Tests

```sh
uv run --with pytest --with tree-sitter --with tree-sitter-python --with tree-sitter-java --with tree-sitter-javascript --with tree-sitter-typescript --with tree-sitter-go --with tree-sitter-rust --with tree-sitter-c-sharp --with tree-sitter-php --with tree-sitter-ruby pytest
```

Built with Claude. MIT license. Embedded fonts: Commit Mono and Schibsted Grotesk, SIL Open Font License 1.1. The screenshot shows code from [httpx](https://github.com/encode/httpx) (BSD-3-Clause, © Encode OSS Ltd).
