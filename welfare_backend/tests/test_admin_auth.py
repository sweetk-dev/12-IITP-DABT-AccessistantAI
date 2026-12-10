# -*- coding: utf-8 -*-
"""관리자 경로 접근 확인(admin_auth) — 자격 없음·틀림·맞음, 설정 누락, 다른 사이트 요청, 실패 누적."""
import ast
import base64
from pathlib import Path

import pytest
from fastapi import APIRouter, Depends, FastAPI
from fastapi.testclient import TestClient

import admin_auth

_APP_DIR = Path(__file__).resolve().parents[1]
_PW = "correct horse battery"


def _basic(name, password):
    return {"Authorization": "Basic " + base64.b64encode(("%s:%s" % (name, password)).encode("utf-8")).decode("ascii")}


@pytest.fixture()
def client(monkeypatch):
    # 반복 수를 낮춘 해시로 시험 시간을 줄인다(검증 경로는 저장값의 반복 수를 따른다).
    monkeypatch.setenv("ADMIN_USERS", "ops:" + admin_auth.make_hash(_PW, iterations=1000))
    monkeypatch.delenv("ADMIN_AUTH", raising=False)
    monkeypatch.setattr(admin_auth, "_dummy_hash", admin_auth.make_hash("x", iterations=1000))
    admin_auth._ok_cache.clear()
    admin_auth._fails.clear()
    router = APIRouter(dependencies=[Depends(admin_auth.require_admin)])

    @router.get("/admin/api/ping")
    def ping():
        return {"ok": True}

    @router.post("/admin/api/change")
    def change():
        return {"ok": True}

    app = FastAPI()
    app.include_router(router)
    return TestClient(app)


def test_hash_roundtrip_and_format():
    stored = admin_auth.make_hash(_PW, iterations=1000)
    assert stored.startswith("pbkdf2_sha256.1000.")
    assert "$" not in stored            # 환경 파일에서 변수 치환으로 읽히는 글자를 쓰지 않는다
    assert admin_auth.verify_hash(_PW, stored)
    assert not admin_auth.verify_hash(_PW + "x", stored)
    for broken in ("", "plain", "pbkdf2_sha256.x.y.z", "md5.1.AA==.AA==", "pbkdf2_sha256.0.AA==.AA=="):
        assert not admin_auth.verify_hash(_PW, broken)


def test_no_credentials_gets_challenge(client):
    r = client.get("/admin/api/ping")
    assert r.status_code == 401
    assert r.headers["www-authenticate"].startswith("Basic realm=")


def test_wrong_password_and_unknown_user_rejected(client):
    assert client.get("/admin/api/ping", headers=_basic("ops", "nope")).status_code == 401
    assert client.get("/admin/api/ping", headers=_basic("nobody", _PW)).status_code == 401
    assert client.get("/admin/api/ping", headers={"Authorization": "Basic !!!"}).status_code == 401
    assert client.get("/admin/api/ping", headers={"Authorization": "Bearer abc"}).status_code == 401


def test_correct_credentials_pass(client):
    assert client.get("/admin/api/ping", headers=_basic("ops", _PW)).json() == {"ok": True}
    # 두 번째는 캐시로 통과한다
    assert client.get("/admin/api/ping", headers=_basic("ops", _PW)).status_code == 200


def test_missing_config_closes_admin(client, monkeypatch):
    monkeypatch.setenv("ADMIN_USERS", "")
    assert client.get("/admin/api/ping", headers=_basic("ops", _PW)).status_code == 503
    # 평문 비밀번호 형식은 설정으로 받지 않는다
    monkeypatch.setenv("ADMIN_USERS", "ops:" + _PW)
    assert client.get("/admin/api/ping", headers=_basic("ops", _PW)).status_code == 503


def test_off_mode_skips_check(client, monkeypatch):
    monkeypatch.setenv("ADMIN_AUTH", "off")
    assert client.get("/admin/api/ping").status_code == 200


def test_cross_site_write_rejected(client):
    h = _basic("ops", _PW)
    assert client.post("/admin/api/change", headers=h).status_code == 200                      # 출처 헤더 없음(명령행)
    assert client.post("/admin/api/change", headers={**h, "Origin": "http://testserver"}).status_code == 200
    assert client.post("/admin/api/change", headers={**h, "Origin": "https://other.example"}).status_code == 403
    # 표준이 아닌 포트로 연 화면 — 앞단이 Host 를 포트 없이 넘겨도 같은 사이트로 본다
    hp = {**h, "Host": "console.example", "Origin": "https://console.example:12443"}
    assert client.post("/admin/api/change", headers=hp).status_code == 200
    hp = {**h, "Host": "console.example", "Referer": "https://console.example:12443/admin"}
    assert client.post("/admin/api/change", headers=hp).status_code == 200
    # 호스트 이름이 다르면 포트가 같아도 거부
    hp = {**h, "Host": "console.example:12443", "Origin": "https://console.example.evil.test:12443"}
    assert client.post("/admin/api/change", headers=hp).status_code == 403
    assert client.post("/admin/api/change", headers={**h, "Referer": "https://other.example/x"}).status_code == 403
    # 읽기 요청은 출처를 따지지 않는다
    assert client.get("/admin/api/ping", headers={**h, "Origin": "https://other.example"}).status_code == 200


def test_repeated_failures_throttled(client, monkeypatch):
    monkeypatch.setattr(admin_auth, "_FAIL_LIMIT", 3)
    for _ in range(3):
        assert client.get("/admin/api/ping", headers=_basic("ops", "bad")).status_code == 401
    r = client.get("/admin/api/ping", headers=_basic("ops", _PW))
    assert r.status_code == 429 and r.headers.get("retry-after")


def test_forwarded_address_skips_proxy_hops(client, monkeypatch):
    """실패 횟수는 앞단 대역을 건너뛴 첫 주소로 센다 — 앞단이 여러 겹이어도 요청이 한 주소로 묶이지 않고,
    보내는 쪽이 넣은 앞쪽 값을 바꿔 가며 제한을 피할 수도 없다."""
    monkeypatch.setattr(admin_auth, "_FAIL_LIMIT", 3)
    for i in range(3):
        h = {**_basic("ops", "bad"), "X-Forwarded-For": "203.0.113.%d, 198.51.100.7, 172.18.0.1" % i}
        assert client.get("/admin/api/ping", headers=h).status_code == 401
    h = {**_basic("ops", _PW), "X-Forwarded-For": "203.0.113.99, 198.51.100.7, 172.18.0.1"}
    assert client.get("/admin/api/ping", headers=h).status_code == 429
    # 같은 앞단을 거친 다른 접속 주소는 별개로 센다
    h = {**_basic("ops", _PW), "X-Forwarded-For": "198.51.100.8, 172.18.0.1"}
    assert client.get("/admin/api/ping", headers=h).status_code == 200


def test_client_addr_resolution(monkeypatch):
    class _Req:
        def __init__(self, xff, peer):
            self.headers = {"x-forwarded-for": xff} if xff else {}
            self.client = type("C", (), {"host": peer})()

    monkeypatch.delenv("ADMIN_TRUSTED_PROXIES", raising=False)
    assert admin_auth._client_addr(_Req("198.51.100.7", "172.18.0.2")) == "198.51.100.7"
    assert admin_auth._client_addr(_Req("203.0.113.9, 198.51.100.7, 192.168.122.1", "127.0.0.1")) == "198.51.100.7"
    assert admin_auth._client_addr(_Req("", "198.51.100.7")) == "198.51.100.7"
    # 앞단 대역 안에서만 온 요청·형식이 틀린 값은 주소를 가려내지 않는다
    assert admin_auth._client_addr(_Req("10.0.0.5", "172.18.0.2")) == ""
    assert admin_auth._client_addr(_Req("198.51.100.7, zz", "172.18.0.2")) == ""
    # 앞단 대역을 지정하면 그 대역만 건너뛴다
    monkeypatch.setenv("ADMIN_TRUSTED_PROXIES", "172.18.0.0/16")
    assert admin_auth._client_addr(_Req("198.51.100.7, 10.0.0.5", "172.18.0.2")) == "10.0.0.5"


def test_unknown_address_counts_per_account(client, monkeypatch):
    """접속 주소를 가려낼 수 없으면 계정별로 센다 — 한 계정의 실패가 다른 계정을 막지 않는다."""
    monkeypatch.setattr(admin_auth, "_FAIL_LIMIT", 3)
    h = {"X-Forwarded-For": "10.0.0.5, 172.18.0.1"}
    for _ in range(3):
        assert client.get("/admin/api/ping", headers={**_basic("nobody", "bad"), **h}).status_code == 401
    assert client.get("/admin/api/ping", headers={**_basic("nobody", "bad"), **h}).status_code == 429
    assert client.get("/admin/api/ping", headers={**_basic("ops", _PW), **h}).status_code == 200


def test_oversized_header_rejected(client):
    assert client.get("/admin/api/ping", headers={"Authorization": "Basic " + "A" * 5000}).status_code == 401


def test_check_runs_off_the_event_loop():
    import inspect
    assert not inspect.iscoroutinefunction(admin_auth.require_admin)


def test_admin_router_is_guarded_as_a_whole():
    """관리자 라우터는 라우터 단위로 확인을 건다 — 경로를 새로 추가해도 빠지지 않는다."""
    tree = ast.parse((_APP_DIR / "admin_router.py").read_text(encoding="utf-8"))
    routers = [n for n in ast.walk(tree)
               if isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "router" for t in n.targets)]
    assert len(routers) == 1
    src = ast.unparse(routers[0].value)
    assert "dependencies=[Depends(require_admin)]" in src
    # 다른 APIRouter·app 직접 등록으로 /admin 경로를 만들지 않는다
    for path in (_APP_DIR / "main.py", _APP_DIR / "admin_router.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.args:
                first = node.args[0]
                if isinstance(first, ast.Constant) and isinstance(first.value, str) and first.value.startswith("/admin"):
                    assert isinstance(node.func.value, ast.Name) and node.func.value.id == "router", (path.name, first.value)
