# -*- coding: utf-8 -*-
"""입력 처리 보강 회귀 테스트 — 긴 입력에서 처리 시간이 늘지 않고, 경로·화면에 쓰는 값은 형식을 지킨다.

    python3 -m pytest -q tests/test_input_hardening.py

지키는 계약:
  1) 장애 유형 정규화는 공백이 길게 이어진 값도 바로 끝나고, 나누는 결과는 예전과 같다
  2) 지역명 '수원시팔달구' 나누기는 예전 정규식 ^(.+?[시군])(.+구)$ 과 같은 결과를 낸다
  3) 발굴 후보 id 는 형식이 맞을 때만 후보 파일을 찾는다('/'·'..' 이 섞이면 '후보 없음')
  4) 크롤러 본문 정제 폴백은 공백·속성이 붙은 닫는 태그("</script >")까지 지운다
"""
import ast
import re
import sys
import time
from pathlib import Path

import pytest

BASE = Path(__file__).resolve().parents[1]
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

_TH_SRC = (BASE / "tool_handlers.py").read_text(encoding="utf-8")


def _load_tool_helpers():
    """tool_handlers 는 import 때 외부 클라이언트를 만들므로 필요한 정의만 떼어 낸다."""
    tree = ast.parse(_TH_SRC)
    want = {"_split_city_gu", "_DISABILITY_ALIASES", "_DISABILITY_KEYWORDS", "_SPACE_RUN_RE",
            "_DISABILITY_SPLIT_RE", "normalize_disabilities"}
    nodes = []
    for n in tree.body:
        names = [n.name] if isinstance(n, ast.FunctionDef) else \
            [t.id for t in getattr(n, "targets", []) if isinstance(t, ast.Name)]
        if set(names) & want:
            nodes.append(n)
    ns = {"re": re}
    exec(compile(ast.Module(body=nodes, type_ignores=[]), "tool_handlers.py", "exec"), ns)
    return ns


TH = _load_tool_helpers()


# --- 1) 장애 유형 정규화 ------------------------------------------------------
@pytest.mark.parametrize("value, expected", [
    ("시각장애 및 청각장애", ["시각장애", "청각장애"]),
    ("시각장애  및   청각장애", ["시각장애", "청각장애"]),
    ("휠체어 and 유모차", ["휠체어", "영유아동반"]),
    ("시각장애/청각장애", ["시각장애", "청각장애"]),
    ("", ["지체장애"]),
])
def test_normalize_disabilities_split(value, expected):
    assert TH["normalize_disabilities"](value) == expected


def test_normalize_disabilities_long_whitespace_is_fast():
    t = time.perf_counter()
    TH["normalize_disabilities"]("시각" + " " * 50000 + "장애")
    TH["normalize_disabilities"](["a" + " " * 50000 + "b"])
    assert time.perf_counter() - t < 1.0


# --- 2) 지역명 시·군 + 구 나누기 -----------------------------------------------
_OLD_CITY_GU = re.compile(r"^(.+?[시군])(.+구)$")


@pytest.mark.parametrize("r", [
    "수원시팔달구", "성남시분당구", "안양시", "만안구", "시구", "시흥시", "군포시", "가평군",
    "a시b구", "a시구", "시시구", "군군군구", "시ab구", "", "구", "a군a군a군구",
])
def test_split_city_gu_matches_old_regex(r):
    m = _OLD_CITY_GU.match(r)
    assert TH["_split_city_gu"](r) == ((m.group(1), m.group(2)) if m else None)


def test_split_city_gu_long_input_is_fast():
    t = time.perf_counter()
    TH["_split_city_gu"]("a군" * 50000 + "x")
    assert time.perf_counter() - t < 1.0


# --- 3) 발굴 후보 id ---------------------------------------------------------
def test_candidate_id_format(tmp_path, monkeypatch):
    dc = pytest.importorskip("discovery_core")
    monkeypatch.setattr(dc, "_CAND_DIR", tmp_path)
    (tmp_path / "C20261204120000123456.json").write_text('{"status": "pending"}', encoding="utf-8")
    (tmp_path.parent / "outside.json").write_text('{"status": "x"}', encoding="utf-8")
    assert dc.get_candidate("C20261204120000123456") == {"status": "pending"}
    for bad in ("../outside", "C1/../../outside", "..", "", None, "X123", "C" + "1" * 60):
        assert dc._cand_file(bad) is None
        assert dc.get_candidate(bad) == {"error": "후보 없음"}
        assert dc.set_status(bad, "rejected") == {"ok": False, "error": "후보 없음"}


# --- 4) 크롤러 본문 정제 폴백 ---------------------------------------------------
def test_regex_fallback_strips_spaced_end_tags(monkeypatch):
    sys.path.insert(0, str(BASE / "policy_db" / "crawler"))
    det = pytest.importorskip("detectors")
    monkeypatch.setattr(det, "_soup_clean", lambda raw: None)      # BeautifulSoup 없는 경로
    html = ("<p>본문 앞</p><script>var a=1;</script ><p>본문 가운데</p>"
            "<style>p{color:red}</style\n><p>본문 끝</p>").encode("utf-8")
    out = det._normalize_html_text(html, mask_dates=False)
    assert "var a" not in out and "color" not in out
    assert "본문 앞" in out and "본문 가운데" in out and "본문 끝" in out
