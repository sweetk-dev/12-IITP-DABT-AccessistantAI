# admin_auth.py
# 관리자 콘솔(/admin, /admin/api/*) 접근 확인.
#
# 관리자 경로는 정책 데이터 수정·수집 실행·모델 설정 변경을 할 수 있다. 이 확인은 서비스 화면의
# 로그인과 별개로 동작한다 — 서비스 화면을 로그인 없이 열어 두어도 관리자 경로는 계속 막혀 있어야
# 하고, 앞단(프록시)의 설정이 바뀌거나 앱 포트로 직접 들어와도 같은 확인을 거쳐야 하기 때문이다.
#
# 방식: HTTP Basic. 브라우저가 로그인 창을 직접 띄우므로 콘솔 화면 코드는 바뀌지 않는다.
#   ADMIN_USERS  "계정:해시,계정:해시" — 해시는 `python admin_auth.py hash <계정>` 으로 만든다.
#                평문 비밀번호는 받지 않는다.
#   ADMIN_AUTH   기본 "required". "off" 는 로컬 개발 전용(확인을 건너뛰고 기동 로그에 경고).
#   ADMIN_AUTH_REALM  로그인 창에 보이는 이름(기본 "AccessistantAI admin").
#   ADMIN_TRUSTED_PROXIES  앞단(프록시) 주소 대역, 콤마 구분 CIDR. 비우면 사설·루프백 대역을 앞단으로 본다.
# ADMIN_USERS 가 비어 있고 off 도 아니면 관리자 경로는 503 으로 닫힌다(설정 누락을 열림으로 두지 않는다).
import base64
import binascii
import hashlib
import hmac
import ipaddress
import logging
import os
import threading
import time
from urllib.parse import urlsplit

from fastapi import HTTPException, Request

logger = logging.getLogger("admin_auth")

_ALGO = "pbkdf2_sha256"
_ITERATIONS = 240_000
_OK_TTL_S = 600            # 확인에 성공한 자격은 이 시간 동안 다시 계산하지 않는다(콘솔은 요청이 잦다)
_FAIL_WINDOW_S = 300
_FAIL_LIMIT = 10           # 같은 주소(가려낼 수 없으면 같은 계정)에서 창 안에 이만큼 틀리면 잠시 거부한다
_UNSAFE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}

_lock = threading.Lock()
_ok_cache = {}             # sha256(계정\0비밀번호\0해시) → 만료 시각
_fails = {}                # 접속 주소 또는 "acct:계정" → [실패 시각, ...]
_dummy_hash = None         # 없는 계정일 때 대신 계산할 저장값(한 번만 만든다)


def make_hash(password: str, *, iterations: int = _ITERATIONS, salt: bytes = None) -> str:
    """비밀번호를 저장용 문자열 "pbkdf2_sha256.반복수.salt.hash" 로 만든다.

    구분자가 점인 이유: 환경 파일에서 `$` 는 변수 치환으로 읽혀 값이 잘린다.
    """
    salt = salt if salt is not None else os.urandom(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    return "%s.%d.%s.%s" % (_ALGO, iterations,
                            base64.b64encode(salt).decode("ascii"),
                            base64.b64encode(dk).decode("ascii"))


def verify_hash(password: str, stored: str) -> bool:
    """저장용 문자열과 비밀번호가 맞는지. 형식이 틀린 저장값은 불일치로 끝난다."""
    try:
        algo, iters, salt_b64, dk_b64 = stored.split(".")
        if algo != _ALGO:
            return False
        iterations = int(iters)
        if not 1 <= iterations <= 5_000_000:
            return False
        salt = base64.b64decode(salt_b64, validate=True)
        expected = base64.b64decode(dk_b64, validate=True)
    except (ValueError, binascii.Error):
        return False
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    return hmac.compare_digest(dk, expected)


def _mode() -> str:
    return (os.environ.get("ADMIN_AUTH") or "required").strip().lower()


def _users() -> dict:
    """ADMIN_USERS 를 {계정: 저장용 해시} 로 읽는다. 형식이 틀린 항목은 버린다."""
    out = {}
    for item in (os.environ.get("ADMIN_USERS") or "").split(","):
        name, sep, stored = item.strip().partition(":")
        name = name.strip()
        if sep and name and stored.strip().startswith(_ALGO + "."):
            out[name] = stored.strip()
    return out


def _realm() -> str:
    realm = os.environ.get("ADMIN_AUTH_REALM") or "AccessistantAI admin"
    return realm.replace('"', "").replace("\r", "").replace("\n", "")[:80]


def _challenge(detail: str) -> HTTPException:
    return HTTPException(status_code=401, detail=detail, headers={
        "WWW-Authenticate": 'Basic realm="%s", charset="UTF-8"' % _realm(),
        "Cache-Control": "no-store"})


# 앞단으로 보는 기본 대역: RFC 1918 사설(10/8 · 172.16/12 · 192.168/16), 루프백(127/8), 링크 로컬(169.254/16)
# 과 IPv6 의 같은 종류. IPv4 는 (시작 주소 정수, 접두 길이)로 적는다.
_DEFAULT_PROXY_NETS = [ipaddress.ip_network(n) for n in (
    (0x0A000000, 8), (0xAC100000, 12), (0xC0A80000, 16), (0x7F000000, 8), (0xA9FE0000, 16),
    "::1/128", "fc00::/7", "fe80::/10")]


def _proxy_nets():
    nets = []
    for item in (os.environ.get("ADMIN_TRUSTED_PROXIES") or "").split(","):
        try:
            if item.strip():
                nets.append(ipaddress.ip_network(item.strip(), strict=False))
        except ValueError:
            logger.warning("ADMIN_TRUSTED_PROXIES 항목을 읽지 못했습니다: %s", item.strip()[:40])
    return nets or _DEFAULT_PROXY_NETS


def _is_proxy(ip, nets) -> bool:
    ip = getattr(ip, "ipv4_mapped", None) or ip
    return any(ip.version == n.version and ip in n for n in nets)


def _client_addr(request: Request) -> str:
    """앞단을 거쳐 온 요청의 실제 접속 주소. 가려낼 수 없으면 "".

    X-Forwarded-For 는 앞단마다 자기가 본 주소를 뒤에 덧붙인다. 앞단이 여러 겹이면 마지막 값은
    바로 앞 프록시의 주소라 모든 요청이 같은 값이 되고, 첫 값은 요청을 보내는 쪽이 넣을 수 있다.
    그래서 연결 주소부터 거꾸로 훑어 앞단 대역이 아닌 첫 주소를 쓴다. 형식이 틀린 값이 나오면
    그 앞쪽은 믿지 않는다.
    """
    chain = [v.strip() for v in (request.headers.get("x-forwarded-for") or "")[:512].split(",") if v.strip()]
    nets = _proxy_nets()
    peer = (request.client.host if request.client else "") or ""
    try:
        ip = ipaddress.ip_address(peer)
        if not _is_proxy(ip, nets):
            return str(getattr(ip, "ipv4_mapped", None) or ip)
    except ValueError:
        pass                      # 연결 주소가 IP 가 아니면(유닉스 소켓 등) 앞단으로 본다
    for value in reversed(chain):
        try:
            ip = ipaddress.ip_address(value.strip("[]"))
        except ValueError:
            return ""
        if not _is_proxy(ip, nets):
            return str(getattr(ip, "ipv4_mapped", None) or ip)
    return ""


def _fail_key(request: Request, name: str) -> str:
    # 접속 주소를 가려낼 수 없으면(앞단 대역 안에서 온 요청) 주소 하나에 모든 요청이 묶이지 않게
    # 계정 이름으로 센다.
    addr = _client_addr(request)
    if addr:
        return addr
    return "acct:" + "".join(ch for ch in name[:64] if ch.isalnum() or ch in "._-@")


def _too_many_failures(key: str, now: float) -> bool:
    with _lock:
        recent = [t for t in _fails.get(key, ()) if now - t < _FAIL_WINDOW_S]
        if recent:
            _fails[key] = recent
        else:
            _fails.pop(key, None)
        return len(recent) >= _FAIL_LIMIT


def _note_failure(key: str, now: float) -> None:
    with _lock:
        _fails.setdefault(key, []).append(now)
        if len(_fails) > 2000:          # 주소를 바꿔 가며 두드려도 표가 끝없이 커지지 않게
            for k in sorted(_fails, key=lambda k: _fails[k][-1])[:1000]:
                _fails.pop(k, None)


def _parse_basic(header: str):
    """Authorization 헤더에서 (계정, 비밀번호) 를 꺼낸다. Basic 형식이 아니면 None."""
    if not header or len(header) > 1024:      # 큰 헤더는 풀어 보기 전에 버린다
        return None
    scheme, _, value = header.partition(" ")
    if scheme.lower() != "basic" or not value.strip():
        return None
    try:
        raw = base64.b64decode(value.strip(), validate=True).decode("utf-8")
    except (ValueError, binascii.Error, UnicodeDecodeError):
        return None
    name, sep, password = raw.partition(":")
    if not sep or not name or len(raw) > 512:
        return None
    return name, password


def _same_site(request: Request) -> bool:
    """내용을 바꾸는 요청이 이 사이트 화면에서 왔는지.

    Basic 자격은 브라우저가 다른 사이트에서 보낸 요청에도 실어 보낸다. 다른 사이트의 화면이
    관리자 브라우저를 빌려 정책 반영·삭제를 부르지 못하게, Origin(없으면 Referer)의 호스트가
    요청의 Host 와 같을 때만 받는다. 둘 다 없는 요청(명령행 도구)은 자격 확인만으로 받는다.
    포트는 비교하지 않는다 — 앞단 프록시가 Host 를 포트 없이 넘기는 구성(`proxy_set_header Host $host`)에서는
    표준이 아닌 포트로 연 화면의 Origin(`호스트:포트`)과 Host 가 포트만 달라 같은 화면의 요청까지 막힌다.
    """
    src = request.headers.get("origin") or request.headers.get("referer")
    if not src:
        return True
    host = (request.headers.get("x-forwarded-host") or request.headers.get("host") or "").split(",")[0].strip()
    try:
        want = urlsplit("//" + host).hostname if host else None
        got = urlsplit(src).hostname
    except ValueError:
        return False
    return bool(want) and bool(got) and got.lower() == want.lower()


def require_admin(request: Request) -> str:
    """관리자 경로 의존성. 통과하면 계정 이름(확인을 끈 경우 "")을 돌려준다.

    async 가 아닌 일반 함수로 둔다 — 비밀번호 확인 계산(PBKDF2)이 수십~수백 ms 걸리는데, 일반 함수
    의존성은 작업 스레드에서 돌아 그 동안 상담·음성 연결을 처리하는 이벤트 루프를 막지 않는다.
    """
    if _mode() == "off":
        return ""
    users = _users()
    if not users:
        raise HTTPException(status_code=503, detail="관리자 인증이 설정되지 않았습니다(ADMIN_USERS)")
    cred = _parse_basic(request.headers.get("authorization"))
    if cred is None:
        raise _challenge("관리자 로그인이 필요합니다")
    name, password = cred
    now = time.time()
    key = _fail_key(request, name)
    if _too_many_failures(key, now):
        raise HTTPException(status_code=429, detail="로그인 실패가 많습니다. 잠시 뒤 다시 시도하세요",
                            headers={"Retry-After": str(_FAIL_WINDOW_S)})
    stored = users.get(name)
    token = hashlib.sha256(("%s\0%s\0%s" % (name, password, stored)).encode("utf-8")).hexdigest()
    with _lock:
        cached = _ok_cache.get(token, 0) > now
    if not cached:
        # 없는 계정도 같은 계산을 거친다 — 응답 시간으로 계정 유무를 가를 수 없게
        global _dummy_hash
        if _dummy_hash is None:
            _dummy_hash = make_hash(base64.b64encode(os.urandom(18)).decode("ascii"))
        ok = verify_hash(password, stored or _dummy_hash) and stored is not None
        if not ok:
            _note_failure(key, now)
            logger.warning("관리자 로그인 실패 (주소 %s)", key)
            raise _challenge("계정 또는 비밀번호가 맞지 않습니다")
        with _lock:
            if len(_ok_cache) > 200:
                _ok_cache.clear()
            _ok_cache[token] = now + _OK_TTL_S
    if request.method.upper() in _UNSAFE_METHODS and not _same_site(request):
        raise HTTPException(status_code=403, detail="다른 사이트에서 온 요청은 받지 않습니다")
    return name


def startup_check() -> None:
    """기동 로그에 관리자 인증 상태를 남긴다."""
    if _mode() == "off":
        logger.warning("ADMIN_AUTH=off — 관리자 경로를 확인 없이 엽니다(로컬 개발 전용)")
    elif not _users():
        logger.error("ADMIN_USERS 미설정 — 관리자 경로(/admin)가 503 으로 닫힙니다")


if __name__ == "__main__":
    import getpass
    import sys

    if len(sys.argv) != 3 or sys.argv[1] != "hash":
        raise SystemExit("사용법: python admin_auth.py hash <계정>   → ADMIN_USERS 에 넣을 한 줄을 출력")
    first = getpass.getpass("비밀번호: ")
    if len(first) < 10:
        raise SystemExit("비밀번호는 10자 이상으로 정하세요")
    if first != getpass.getpass("한 번 더: "):
        raise SystemExit("두 입력이 다릅니다")
    print("%s:%s" % (sys.argv[2], make_hash(first)))
