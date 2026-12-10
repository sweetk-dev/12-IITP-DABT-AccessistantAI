# -*- coding: utf-8 -*-
"""기본 응답 머리와 API 문서 화면 기본 꺼짐."""
import ast
from pathlib import Path

_SRC = (Path(__file__).resolve().parents[1] / "main.py").read_text(encoding="utf-8")


def test_docs_urls_follow_api_docs_switch():
    tree = ast.parse(_SRC)
    call = next(n.value for n in ast.walk(tree)
                if isinstance(n, ast.Assign) and getattr(n.targets[0], "id", "") == "app")
    kw = {k.arg: ast.unparse(k.value) for k in call.keywords}
    for name in ("docs_url", "redoc_url", "openapi_url"):
        assert kw[name].endswith("if _API_DOCS else None"), name


def test_base_headers_declared():
    for name in ("X-Content-Type-Options", "X-Frame-Options", "Referrer-Policy", "Permissions-Policy"):
        assert name in _SRC
    assert "resp.headers.setdefault" in _SRC
