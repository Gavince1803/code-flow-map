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
    d = tmp_path_factory.mktemp("viewer")
    (d / "shop.py").write_text("def pay(total):\n    return total\n\n\ndef checkout(cart):\n    return pay(sum(cart))\n")
    flow = {"title": "Checkout", "summary": "From cart to payment",
            "cards": [{"id": "checkout", "symbol": "checkout", "file": "shop.py", "note": "Adds up the cart."},
                      {"id": "pay", "symbol": "pay", "file": "shop.py", "note": "Returns the total."}],
            "edges": [{"from": "checkout", "to": "pay", "at": "pay", "line": 6, "label": "total"}],
            "terms": [{"term": "cart", "means": "The list of prices."}],
            "quiz": [{"card": "pay", "q": "What does pay get?", "options": ["The total", "The cart"], "answer": 0, "why": "sum first"},
                     {"card": "pay", "q": "Which are true?", "options": ["checkout sums", "pay returns it", "pay sums"], "answer": [0, 1], "why": "x"},
                     {"card": "pay", "q": "Where is the charge?", "answer": "pay", "why": "x"},
                     {"card": "checkout", "q": "Explain the flow of the cart", "points": ["sums", "pays", "returns"], "why": "x"}]}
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
            page.click("[data-nextq]")
        assert page.locator("[data-again]").count() == 1
        assert not errors, errors
        browser.close()


def test_a_big_map_opens_on_the_first_card(tmp_path):
    names = [f"step{i}" for i in range(14)]
    (tmp_path / "chain.py").write_text("".join(f"def {n}():\n    return {m}()\n\n\n" for n, m in zip(names, names[1:])) + "def step13():\n    return 1\n")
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
