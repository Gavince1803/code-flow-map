"""Opens a generated page in a real browser: it must load without errors, walk, and finish the quiz."""
import json
import os
import pathlib
import subprocess
import sys

import pytest

sync = pytest.importorskip("playwright.sync_api")
CFM = pathlib.Path(__file__).resolve().parent.parent / "scripts" / "cfm.py"


@pytest.fixture(scope="module")
def page_file(tmp_path_factory):
    CITE = [{"file": "shop.py", "text": "return pay(sum(cart))"}]
    d = tmp_path_factory.mktemp("viewer")
    (d / "shop.py").write_text("def pay(total):\n    return total\n\n\ndef checkout(cart):\n    return pay(sum(cart))\n")
    flow = {"title": "Checkout", "summary": "From cart to payment",
            "cards": [{"id": "checkout", "symbol": "checkout", "file": "shop.py", "note": "Adds up the cart."},
                      {"id": "pay", "symbol": "pay", "file": "shop.py", "note": "Returns the total."}],
            "edges": [{"from": "checkout", "to": "pay", "at": "pay", "line": 6, "label": "total"}],
            "terms": [{"term": "cart", "means": "The list of prices."}],
            "quiz": [{"card": "pay", "q": "What does pay get?", "options": ["The total", "The cart"], "answer": 0, "why": "sum first", "proof": CITE},
                     {"card": "pay", "q": "Which are true?", "options": ["checkout sums", "pay returns it", "pay sums"], "answer": [0, 1], "why": "x", "proof": CITE},
                     {"card": "pay", "q": "Where is the charge?", "answer": "pay", "why": "x", "proof": CITE},
                     {"card": "checkout", "q": "Explain the flow of the cart", "points": ["sums", "pays", "returns"], "why": "x", "proof": CITE}]}
    (d / "flow.json").write_text(json.dumps(flow))
    subprocess.run([sys.executable, str(CFM), "build", str(d / "flow.json"), "--root", str(d), "--out", str(d / "map.html")], check=True)
    return d / "map.html"


@pytest.mark.parametrize("width,height", [(1440, 860), (390, 760)])
def test_walk_and_quiz(page_file, width, height):
    with sync.sync_playwright() as p:
        exe = os.environ.get("CFM_BROWSER")
        browser = p.chromium.launch(executable_path=exe, args=["--no-sandbox"] if exe else [])
        page = browser.new_page(viewport={"width": width, "height": height})
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on("console", lambda m: m.type == "error" and errors.append(m.text))
        page.goto(page_file.as_uri())
        assert page.locator("article").count() == 2
        if width > 600:  # a narrow screen already opens on the first card
            page.click("#next")
        page.click("#next")
        assert page.locator("article.now").get_attribute("data-id") == "pay"
        page.click("#quiz")
        for _ in range(4):
            if page.locator("#qc").count():
                page.select_option("#qc", "pay")
            elif page.locator("#qt").count():
                page.fill("#qt", "it sums and pays")
                page.click("[data-cmp]")
                page.click("[data-pick='0']")
            else:
                page.click("[data-pick='0']")
            page.click("[data-sure='1']")
            assert "return pay(sum(cart))" in page.locator(".why q").inner_text()
            page.click("[data-nextq]")
        assert page.locator("[data-again]").count() == 1
        assert not errors, errors
        browser.close()


def test_a_big_map_opens_on_the_first_card(tmp_path):
    names = [f"step{i}" for i in range(24)]
    (tmp_path / "chain.py").write_text("".join(f"def {n}():\n    return {m}()\n\n\n" for n, m in zip(names, names[1:])) + "def step23():\n    return 1\n")
    flow = {"title": "Chain", "summary": "s", "cards": [{"id": n, "symbol": n, "file": "chain.py"} for n in names],
            "edges": [{"from": n, "to": m, "at": m + "(", "label": "next"} for n, m in zip(names, names[1:])]}
    (tmp_path / "flow.json").write_text(json.dumps(flow))
    subprocess.run([sys.executable, str(CFM), "build", str(tmp_path / "flow.json"), "--root", str(tmp_path), "--out", str(tmp_path / "map.html")], check=True)
    with sync.sync_playwright() as p:
        exe = os.environ.get("CFM_BROWSER")
        browser = p.chromium.launch(executable_path=exe, args=["--no-sandbox"] if exe else [])
        page = browser.new_page(viewport={"width": 1440, "height": 900})
        page.goto((tmp_path / "map.html").as_uri())
        assert page.locator("article.now").get_attribute("data-id") == "step0"
        page.wait_for_timeout(600)  # it zooms in on the first card with a short animation
        near = page.locator("article").first.bounding_box()["width"]
        assert near > 400, near  # readable: a 600px card at 0.72 or more
        page.click("#fit")  # the whole map is one click away
        page.wait_for_timeout(600)
        assert page.locator("article").first.bounding_box()["width"] < near
        browser.close()


def test_no_wire_in_the_overview_runs_behind_a_box(tmp_path):
    """A wire behind a box reads as a call that is not there. Wide level, a call back up and recursion."""
    kids = [f"k{i}" for i in range(7)]
    (tmp_path / "a.py").write_text("def root(n):\n" + "".join(f"    {k}(n)\n" for k in kids) + "    return root(n - 1)\n\n\n"
                                   + "".join(f"def {k}(n):\n    return root(n)\n\n\n" for k in kids))
    edges = [{"from": "root", "to": k, "at": k + "(", "label": "x"} for k in kids]
    edges += [{"from": "k0", "to": "root", "at": "root(", "label": "back"}, {"from": "root", "to": "root", "at": "root(n - 1", "label": "again"}]
    flow = {"title": "Wide", "summary": "s", "cards": [{"id": x, "symbol": x, "file": "a.py"} for x in ["root", *kids]], "edges": edges}
    (tmp_path / "flow.json").write_text(json.dumps(flow))
    subprocess.run([sys.executable, str(CFM), "build", str(tmp_path / "flow.json"), "--root", str(tmp_path), "--out", str(tmp_path / "map.html")], check=True)
    with sync.sync_playwright() as p:
        exe = os.environ.get("CFM_BROWSER")
        browser = p.chromium.launch(executable_path=exe, args=["--no-sandbox"] if exe else [])
        page = browser.new_page(viewport={"width": 1440, "height": 900})
        page.goto((tmp_path / "map.html").as_uri())
        page.click("#fit")
        page.wait_for_timeout(500)
        hidden = page.evaluate("""() => {
            const E = JSON.parse(document.getElementById('data').textContent).flows[0].edges;
            const boxes = [...document.querySelectorAll('article')];
            return [...document.querySelectorAll('#svg g path')].flatMap((path, i) => {
                for (let s = 0; s <= path.getTotalLength(); s += 4) {
                    const q = path.getPointAtLength(s);
                    for (const a of boxes) {
                        if (a.dataset.id === E[i].from || a.dataset.id === E[i].to) continue;
                        const x = parseFloat(a.style.left), y = parseFloat(a.style.top);
                        if (q.x > x + 1 && q.x < x + a.offsetWidth - 1 && q.y > y + 1 && q.y < y + a.offsetHeight - 1)
                            return [E[i].from + ' > ' + E[i].to + ' behind ' + a.dataset.id];
                    }
                }
                return [];
            });
        }""")
        assert not hidden, hidden
        browser.close()


def build(tmp_path, *names):
    subprocess.run([sys.executable, str(CFM), "build", *[str(tmp_path / n) for n in names], "--root", str(tmp_path), "--out", str(tmp_path / "map.html")], check=True)
    return (tmp_path / "map.html").as_uri()


def open_page(p, url, width=1440, height=900):
    exe = os.environ.get("CFM_BROWSER")
    browser = p.chromium.launch(executable_path=exe, args=["--no-sandbox"] if exe else [])
    page = browser.new_page(viewport={"width": width, "height": height})
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(url)
    return browser, page, errors


def chain(tmp_path):
    (tmp_path / "shop.py").write_text("def start(cart):\n    log(cart)\n    return checkout(cart)\n\n\ndef checkout(cart):\n    return pay(sum(cart))\n\n\n"
                                      "def pay(total):\n    return total\n\n\ndef log(x):\n    print(x)\n")
    flow = {"title": "Checkout", "cards": [{"id": n, "symbol": n, "file": "shop.py"} for n in ("start", "checkout", "pay", "log")],
            "edges": [{"from": "start", "to": "checkout", "at": "checkout("}, {"from": "checkout", "to": "pay", "at": "pay("}, {"from": "start", "to": "log", "at": "log("}]}
    (tmp_path / "flow.json").write_text(json.dumps(flow))


@pytest.mark.parametrize("width", [1440, 390])
def test_guessing_the_next_call(tmp_path, width):
    """The next card stays hidden until its line is clicked, and nothing else gives it away."""
    chain(tmp_path)
    with sync.sync_playwright() as p:
        browser, page, errors = open_page(p, build(tmp_path, "flow.json"), width)
        page.click("#guess")
        now = lambda: page.locator("article.now").get_attribute("data-id")
        shown = lambda: page.locator("article:visible").count()
        line = lambda card, n: page.locator(f"article[data-id={card}] [data-n='{n}']").dispatch_event("click")
        assert now() == "start" and shown() == 1
        loud = lambda: page.evaluate("""() => [...document.querySelectorAll('#world article mark')].filter(m => m.offsetParent && getComputedStyle(m.closest('article')).visibility !== 'hidden')
            .filter(m => { const c = getComputedStyle(m); return c.backgroundColor !== 'rgba(0, 0, 0, 0)' || parseFloat(c.borderBottomWidth) > 0 || c.color !== getComputedStyle(m.parentElement).color }).map(m => m.textContent)""")
        assert loud() == []  # nothing on screen singles out the answer
        assert page.locator("#svg g").count() == 0
        page.keyboard.press("ArrowRight")  # the arrow keys do not give it away either
        assert now() == "start" and shown() == 1
        line("start", 2)  # calls log: part of the walk, but later
        assert page.locator(".which b").inner_text() and shown() == 1
        line("start", 3)
        assert now() == "checkout" and shown() == 2
        assert loud() == ["checkout("]  # the call already guessed, and nothing else
        page.locator("article[data-id=checkout] [data-n='7']").focus()
        page.keyboard.press("Enter")
        assert now() == "pay" and shown() == 3
        assert page.locator("#next").inner_text().startswith("Back to")  # the next call is in an earlier card
        page.click("#next")
        assert now() == "start" and shown() == 3
        page.click("#next")  # show me
        assert now() == "log" and shown() == 4
        assert "1 of 3" in page.locator("#steps .which").inner_text()
        page.click("[data-restart]")
        assert now() == "start" and shown() == 1
        page.click("#walk")
        assert shown() == 4
        assert not errors, errors
        browser.close()


def test_front_page_opens_a_feature(tmp_path):
    chain(tmp_path)
    (tmp_path / "index.json").write_text(json.dumps({"title": "Shop", "about": "Sells things.", "features": [
        {"group": "Buying", "name": "Checkout", "does": "Charges the cart", "map": "flow.json"}, {"group": "After", "name": "Refunds"}], "unseen": ["Scheduled jobs"]}))
    with sync.sync_playwright() as p:
        browser, page, errors = open_page(p, build(tmp_path, "index.json", "flow.json"))
        home = page.locator("#home")
        assert home.is_visible() and "0 of 4 understood" in home.inner_text() and "No map yet" in home.inner_text()
        assert "Scheduled jobs" in home.inner_text() and "something may be missing" in home.inner_text()
        page.keyboard.press("ArrowRight")  # the map behind the front page does not move
        page.click("[data-open='0']")
        assert not home.is_visible()
        page.click("#next")
        page.click("[data-know]")
        page.click("#all")
        assert "1 of 4 understood" in home.inner_text()
        assert not errors, errors
        browser.close()


def test_guessing_hides_a_red_call_too(tmp_path):
    (tmp_path / "a.py").write_text("def go(x):\n    HOOKS[x]()\n\n\ndef hit():\n    pass\n\n\nHOOKS = {1: hit}\n")
    flow = {"title": "Hooks", "cards": [{"id": n, "symbol": n} for n in ("go", "hit")],
            "edges": [{"from": "go", "to": "hit", "at": "HOOKS[x]()", "proof": [{"file": "a.py", "text": "HOOKS = {1: hit}"}]}]}
    (tmp_path / "flow.json").write_text(json.dumps(flow))
    with sync.sync_playwright() as p:
        browser, page, errors = open_page(p, build(tmp_path, "flow.json"))
        page.click("#guess")
        colors = page.evaluate("() => { const m = document.querySelector('#world mark'); return [getComputedStyle(m).color, getComputedStyle(m.parentElement).color] }")
        assert colors[0] == colors[1] and not errors
        browser.close()
