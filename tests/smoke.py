"""Runs the commands the way a user does (`uv run`), on a repo with accents, spaces and Windows line endings,
without UTF-8 mode: what a plain Windows console gives. CI runs it on Linux, macOS and Windows."""
import json
import os
import pathlib
import subprocess
import sys
import tempfile

CFM = pathlib.Path(__file__).resolve().parent.parent / "scripts" / "cfm.py"


def main():
    sys.stdout.reconfigure(encoding="utf-8")  # this script's own printing, not the tool's
    root = pathlib.Path(tempfile.mkdtemp()) / "mi proyecto ñ"
    (root / "app").mkdir(parents=True)
    (root / "app" / "__init__.py").write_bytes(b"")
    (root / "app" / "cobro.py").write_bytes("# Cobra el pedido → devuelve el total\r\ndef cobrar(pedido):\r\n    return pedido['total']\r\n".encode())
    (root / "app" / "main.py").write_bytes(b"from .cobro import cobrar\r\n\r\ndef pagar(p):\r\n    return cobrar(p)\r\n\r\npagar({})\r\n")

    def git(*args):
        subprocess.run(["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@t", *args], check=True, capture_output=True)

    git("init", "-q")
    git("add", "-A")
    git("commit", "-qm", "first")
    (root / "app" / "cobro.py").write_bytes("def cobrar(pedido):\r\n    return pedido.get('total', 0)  # sin excepción\r\n".encode())

    env = {k: v for k, v in os.environ.items() if k not in ("PYTHONUTF8", "PYTHONIOENCODING")}

    def run(*args, expect, stdin=None):
        p = subprocess.run(["uv", "run", "-q", str(CFM), *args], cwd=root, env=env, capture_output=True, input=stdin)
        out = p.stdout.decode("utf-8")
        print(f"$ cfm {' '.join(args)}\n{out}{p.stderr.decode('utf-8', 'replace')}", flush=True)
        assert p.returncode == 0, f"{args[0]} exited with {p.returncode}"
        assert expect in out, f"{args[0]}: {expect!r} not in the output"

    run("overview", expect="source files")
    run("show", "cobrar", expect="excepción")
    run("impact", "cobrar", expect="pagar")
    run("path", "pagar", "cobrar", expect="cobrar")
    run("draft", "pagar", "--out", "draft.json", expect="draft.json")
    run("diff", "HEAD", "--out", "diff.json", expect="cobrar")
    run("stamp", "draft.json", expect="")
    run("check", "draft.json", expect="")
    run("build", "draft.json", "--out", "map.html", "--lang", "es", expect="map.html")
    run("build", "draft.json", "--out", "docs/map.md", "--lang", "es", "--code", expect="map.md")
    assert "sin excepción" in (root / "docs" / "map.md").read_text(encoding="utf-8")
    assert json.loads((root / "draft.json").read_text(encoding="utf-8"))["cards"]

    # a real traceback from this machine, with its own path separators
    failing = [sys.executable, "-c", "import app.main"]
    (root / "app" / "cobro.py").write_bytes(b"def cobrar(pedido):\r\n    return pedido['total']\r\n")
    trace = subprocess.run(failing, cwd=root, capture_output=True, env=env).stderr
    run("trace", expect="cobrar (app/cobro.py:2)", stdin=trace)
    print("smoke: ok")


if __name__ == "__main__":
    main()
