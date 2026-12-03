"""Every text file the program reads or writes names UTF-8.

Without it, Windows uses the ANSI code page (cp1252): the weekly report crashed on the owner's PC
writing a player name with 'ć' (30 Nov 2026). Checked on the source so a new call can't regress."""

from __future__ import annotations

import ast
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src" / "fpl_agent"


def _text_calls_without_encoding(tree: ast.AST) -> list[int]:
    bad = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        f = node.func
        name = f.attr if isinstance(f, ast.Attribute) else getattr(f, "id", None)
        kw = {k.arg for k in node.keywords}
        if name in ("read_text", "write_text") and "encoding" not in kw:
            bad.append(node.lineno)
        elif name == "open" and "encoding" not in kw:
            mode = node.args[1] if len(node.args) > 1 else None
            mode = mode.value if isinstance(mode, ast.Constant) else "r"
            # Path.open() / open(path[, mode]) in text mode; skip binary, urllib openers, revisions
            target = f.value if isinstance(f, ast.Attribute) else None
            path_like = isinstance(f, ast.Name) or (
                isinstance(target, ast.Name) and target.id in ("path", "p", "fh")
            )
            if path_like and "b" not in str(mode):
                bad.append(node.lineno)
    return bad


def test_text_io_names_utf8():
    found = {}
    for p in SRC.rglob("*.py"):
        bad = _text_calls_without_encoding(ast.parse(p.read_text(encoding="utf-8")))
        if bad:
            found[str(p.relative_to(SRC))] = bad
    assert not found, f"text I/O without encoding='utf-8': {found}"


def test_the_weekly_report_is_written_as_utf8(tmp_path, monkeypatch):
    import locale

    from fpl_agent import agent

    monkeypatch.setattr(locale, "getpreferredencoding", lambda *a, **k: "cp1252")
    res = agent.RunResult("ok")
    res.gw, res.report = 13, "transfer: Kovačić -> Mbeumo"
    agent.write_outputs(tmp_path, res, "dry")
    assert "Kovačić" in (tmp_path / "gw13.md").read_text(encoding="utf-8")
