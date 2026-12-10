# main.py
# Welfare Policy AI Bridge API v1.1
# - 5종 Function Calling 도구 모두 구현
# - Fat Tool Response 패턴 (보고서 v1.2 §7.2)
import asyncio
import logging
import os
from typing import Optional
from time import sleep

from fastapi import FastAPI, Depends, Query, HTTPException, WebSocket, Response
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, text
from dotenv import load_dotenv
from genai_client import make_client

from database import get_db, engine
import models

logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')

load_dotenv()  # GEMINI_API_KEY 로딩

# Gemini 임베딩 클라이언트 (도구 #5 의 자연어 → 768차원 벡터 변환용)
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY")
# API 버전을 명시해 만든다 — SDK 기본값이 바뀌면 모델 호출·음성 연결이 404 가 된다(genai_client.py)
ai_client = make_client(GEMINI_API_KEY)


# 임베딩 모델 — DB 청크 임베딩과 반드시 동일 모델 사용
EMBED_MODEL = os.environ.get("GEMINI_EMBED_MODEL", "gemini-embedding-001")
EMBED_DIM = int(os.environ.get("GEMINI_EMBED_DIM", "768"))


def _embed(text_query: str) -> list[float]:
    """자연어 → 768차원 임베딩. 가벼운 재시도(2회) 포함."""
    if ai_client is None:
        raise HTTPException(
            status_code=503,
            detail="GEMINI_API_KEY 미설정 — 벡터 검색 도구 사용 불가",
        )
    from google.genai import types as _gtypes
    last_err = None
    for attempt in range(2):
        try:
            cfg = _gtypes.EmbedContentConfig(output_dimensionality=EMBED_DIM)
            resp = ai_client.models.embed_content(
                model=EMBED_MODEL,
                contents=text_query,
                config=cfg,
            )
            return resp.embeddings[0].values
        except Exception as e:
            last_err = e
            sleep(2**attempt)
    raise HTTPException(status_code=502, detail=f"임베딩 API 실패: {last_err}")


import route_client
import kakao_local
import trial_recorder
import tool_handlers
from tool_handlers import expand_query

_API_DOCS = (os.environ.get("API_DOCS") or "").strip().lower() in ("1", "on", "true")

app = FastAPI(
    title="Welfare Policy AI Bridge API",
    version="1.2",
    description=(
        "장애인 복지 정책 DB(B001~B039) 검색 API. "
        "Gemini Multimodal Live API의 Function Calling 백엔드. "
        "Phase 3: 실시간 음성 WebSocket 브릿지 포함."
    ),
    # API 문서 화면(/docs·/redoc·/openapi.json)은 전체 경로 목록을 보여 주므로 기본은 끈다.
    # 로컬 개발에서 볼 때만 API_DOCS=on.
    docs_url="/docs" if _API_DOCS else None,
    redoc_url="/redoc" if _API_DOCS else None,
    openapi_url="/openapi.json" if _API_DOCS else None,
)

# 모든 응답에 싣는 기본 머리. 마이크·위치·카메라는 이 사이트 화면만 쓴다(음성 상담·길안내·현장 제보).
_BASE_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "SAMEORIGIN",
    "Referrer-Policy": "strict-origin-when-cross-origin",
    "Permissions-Policy": "microphone=(self), geolocation=(self), camera=(self)",
}


@app.middleware("http")
async def _base_headers(request, call_next):
    resp = await call_next(request)
    for k, v in _BASE_HEADERS.items():
        resp.headers.setdefault(k, v)
    return resp

# CORS 허용 오리진 — 환경변수 ALLOWED_ORIGINS(콤마 구분), 미설정 시 로컬 개발 오리진만 허용
_DEFAULT_ORIGINS = "http://127.0.0.1:18000,http://localhost:18000"
ALLOWED_ORIGINS = [
    o.strip()
    for o in os.environ.get("ALLOWED_ORIGINS", _DEFAULT_ORIGINS).split(",")
    if o.strip()
]

@app.middleware("http")
async def _client_tag_ctx(request, call_next):
    """사이트 인증 계정명(nginx 가 넣는 X-Remote-User)을 이 요청의 출처 태그로 둔다 (#298).

    경로 서버 호출(X-Client-Tag)과 호출 로그의 client 필드로 전달돼, 실증 참여자 계정의
    요청을 운영진 요청과 가를 수 있다. 외부에서 직접 보낸 헤더는 nginx 가 덮어쓴다.
    """
    token = route_client.set_client_tag(request.headers.get("x-remote-user"))
    try:
        return await call_next(request)
    finally:
        route_client.reset_client_tag(token)


app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOWED_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# 정적 페이지 서빙 (welfare_backend/static/ — accessistant.html 진입 페이지 등)
from fastapi.staticfiles import StaticFiles
import pathlib as _pl
_static_dir = _pl.Path(__file__).parent / "static"
if _static_dir.exists():
    app.mount("/static", StaticFiles(directory=str(_static_dir)), name="static")

# ─────────────────────────────────────────────────────────────
# 제품 분리 (v2.0.0) — 정책상담 / 이동경로 안내. 화면 파일은 하나이고 주소만 다르다.
# 화면이 주소(/navi 여부)를 보고 어느 제품인지 정한다.
# ─────────────────────────────────────────────────────────────
import re as _re
from fastapi import HTTPException as _HTTPException
from fastapi.responses import FileResponse as _FileResponse
from fastapi.responses import HTMLResponse as _HTMLResponse, JSONResponse as _JSONResponse


def _front_page():
    page = _static_dir / "accessistant.html"
    if not page.exists():
        raise _HTTPException(status_code=404, detail="화면 파일이 없습니다")
    return _FileResponse(str(page), media_type="text/html; charset=utf-8",
                         headers={"Cache-Control": "no-store"})


@app.get("/policy", include_in_schema=False)
async def page_policy():
    return _front_page()


@app.get("/navi", include_in_schema=False)
async def page_navi():
    return _front_page()


# ─────────────────────────────────────────────────────────────
# 웹에서 계정 바꾸기 (v2.35.0) — 사이트 기본 인증(nginx)은 브라우저가 계정을 기억해 두어
# 화면에서 지울 방법이 없다. 바꾸기를 누르면 표시 쿠키를 두고, 다음 화면 요청이 같은 계정으로
# 오면 한 번만 401(같은 realm)로 돌려 브라우저가 로그인 창을 다시 띄우게 한다.
# 로그인 창에 다른 계정을 넣으면 그대로 들어가고, 같은 계정을 다시 넣어도 두 번째부터는 들어간다.
# 앱(이동경로 안내)은 앱이 계정을 다루므로 이 경로를 쓰지 않는다.
# ─────────────────────────────────────────────────────────────
from fastapi import Request as _Request  # noqa: E402

_ACCT_COOKIE = "aa_acct_switch"
_ACCT_TTL_S = 300
_SITE_AUTH_REALM = os.environ.get("SITE_AUTH_REALM", "AccessistantAI (testers only)")


def _acct_name(v) -> str:
    return _re.sub(r"[^A-Za-z0-9_.-]", "", str(v or ""))[:40]


def _is_front_page_path(path: str) -> bool:
    p = (path or "").rstrip("/")
    return p in ("", "/policy", "/navi") or p.endswith("/accessistant.html")


@app.get("/api/v1/whoami", include_in_schema=False)
async def whoami(request: _Request):
    return {"user": _acct_name(request.headers.get("x-remote-user")) or None}


@app.post("/api/v1/account/switch", include_in_schema=False)
async def account_switch(request: _Request):
    user = _acct_name(request.headers.get("x-remote-user"))
    resp = _JSONResponse({"ok": bool(user)})
    if user:
        resp.set_cookie(_ACCT_COOKIE, "p." + user, max_age=_ACCT_TTL_S, path="/", httponly=True, samesite="lax", secure=True)
    return resp


_ACCT_PAGE = (
    "<!doctype html><html lang=\"ko\"><head><meta charset=\"utf-8\">"
    "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">"
    "<meta name=\"theme-color\" content=\"#ffffff\"><title>계정 바꾸기</title></head>"
    "<body style=\"font-family:sans-serif;padding:32px 20px;text-align:center;line-height:1.6\">"
    "<p style=\"font-size:20px;font-weight:700\">다른 계정으로 로그인해 주세요</p>"
    "<p>로그인 창이 뜨지 않았으면 아래 버튼을 눌러 주세요.</p>"
    "<p><a href=\"\" onclick=\"location.reload();return false;\" style=\"display:inline-block;padding:14px 22px;"
    "border-radius:12px;background:#2563EB;color:#fff;text-decoration:none;font-weight:700\">다시 열기</a></p>"
    "</body></html>")


@app.middleware("http")
async def _account_switch_gate(request, call_next):
    mark = request.cookies.get(_ACCT_COOKIE)
    if not mark or request.method != "GET" or not _is_front_page_path(request.url.path):
        return await call_next(request)
    user = _acct_name(request.headers.get("x-remote-user"))
    if user and mark == "p." + user:
        # 브라우저가 기억한 계정 그대로 왔다 — 한 번만 로그인 창을 띄운다
        resp = _HTMLResponse(_ACCT_PAGE, status_code=401, headers={
            "WWW-Authenticate": 'Basic realm="%s", charset="UTF-8"' % _SITE_AUTH_REALM, "Cache-Control": "no-store"})
        resp.set_cookie(_ACCT_COOKIE, "a." + user, max_age=_ACCT_TTL_S, path="/", httponly=True, samesite="lax", secure=True)
        return resp
    resp = await call_next(request)
    resp.delete_cookie(_ACCT_COOKIE, path="/")
    return resp


# 이동경로 안내 앱 배포본 — 앱이 새 버전 유무를 확인하고 내려받는다.
# APP_RELEASE_DIR 에 latest.json 과 설치 파일을 두면 된다(이미지를 다시 만들 필요 없음).
_APP_RELEASE_DIR = _pl.Path(os.environ.get("APP_RELEASE_DIR", "/data/app"))
_APK_NAME = _re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,80}\.apk$")


@app.get("/app/latest.json", include_in_schema=False)
async def app_latest():
    f = _APP_RELEASE_DIR / "latest.json"
    if not f.is_file():
        raise _HTTPException(status_code=404, detail="배포본 정보가 없습니다")
    return _FileResponse(str(f), media_type="application/json",
                         headers={"Cache-Control": "no-store"})


def _native_map_enabled() -> bool:
    """길안내 지도를 앱 지도(카카오맵 Android SDK)로 그릴지 — 배포본 latest.json 의 "native_map" 값.

    되돌리기 스위치다. 값이 없거나 파일을 읽지 못하면 False(웹 지도). 파일만 고치면 바로 적용되고
    (컨테이너 재시작 불필요), 화면은 다음에 열 때 이 값을 본다. 앱 지도를 못 쓰는 단말·브라우저는
    이 값과 상관없이 웹 지도를 쓴다.
    """
    try:
        import json as _json
        with open(_APP_RELEASE_DIR / "latest.json", encoding="utf-8") as fp:
            return _json.load(fp).get("native_map") is True
    except Exception:
        return False


@app.get("/app/download/{name}", include_in_schema=False)
async def app_download(name: str):
    if not _APK_NAME.match(name or ""):
        raise _HTTPException(status_code=400, detail="잘못된 파일 이름")
    f = _APP_RELEASE_DIR / name
    if not f.is_file():
        raise _HTTPException(status_code=404, detail="파일이 없습니다")
    return _FileResponse(str(f), media_type="application/vnd.android.package-archive",
                         filename=name, headers={"Cache-Control": "no-store"})


# 관리자 콘솔 라우터 (검토 큐 v1-1)
try:
    from admin_router import router as _admin_router
    app.include_router(_admin_router)
except Exception as _e:  # 라우터 로드 실패가 본 서비스 기동을 막지 않도록
    import logging as _lg
    _lg.getLogger("main").warning("admin_router 로드 실패: %s", _e)


# 운영 스케줄러(크롤/백업) 기동 — 단일 워커 전제
@app.on_event("startup")
async def _ensure_schema_migrations():
    """운영 DB 스키마를 최신 상태로 맞춘다(멱등). 실패해도 서비스는 계속 뜬다."""
    import logging as _lg
    try:
        from create_unresolved_table import ensure_migrations
        async with engine.begin() as conn:
            applied = await ensure_migrations(conn)
        if applied:
            _lg.getLogger("main").info("스키마 확장 적용: %s", ", ".join(applied))
    except Exception as _e:
        _lg.getLogger("main").warning("스키마 확장 실패 (무시하고 계속): %s", _e)


@app.on_event("startup")
def _start_ops_scheduler():
    try:
        import admin_auth as _admin_auth
        _admin_auth.startup_check()
    except Exception as _e:
        import logging as _lg
        _lg.getLogger("main").warning("관리자 인증 상태 확인 실패: %s", _e)
    try:
        import scheduler as _scheduler
        _scheduler.start()
    except Exception as _e:
        import logging as _lg
        _lg.getLogger("main").warning("scheduler 기동 실패: %s", _e)


# ─────────────────────────────────────────────────────────────
# Meta
# ─────────────────────────────────────────────────────────────
def _declared_tool_count() -> Optional[int]:
    """Live 세션에 선언되는 함수 도구 개수(웹검색 도구는 제외).

    live_bridge 는 google-genai 를 끌어오므로 지연 임포트한다.
    세지 못하면 거짓 숫자를 주는 대신 null 을 반환한다.
    """
    try:
        from live_bridge import build_tool_declarations
        return sum(len(getattr(t, "function_declarations", None) or [])
                   for t in build_tool_declarations() if t is not None)
    except Exception:
        return None


@app.get("/health", tags=["meta"])
async def health_check():
    """헬스체크 + DB 연결 + Gemini 클라이언트 상태."""
    db_ok = True
    db_msg = "connected"
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
    except Exception as e:
        # 오류 문구에는 DB 주소·계정 이름이 실릴 수 있다 — 공개 응답에는 상태만 주고 내용은 서버 기록에 남긴다
        db_ok = False
        db_msg = "unavailable"
        logging.getLogger("main").warning("헬스체크 DB 연결 실패: %s", type(e).__name__)
    return {
        "status": "ok" if db_ok else "degraded",
        "db": db_msg,
        "gemini_client": "ready" if ai_client else "missing GEMINI_API_KEY",
        # 모델에 실제로 선언되는 도구 수 — 하드코딩하면 도구가 늘어도 숫자가 안 따라온다.
        # 선언 빌더를 그대로 세어 항상 현행값을 보고한다.
        "tools_declared": _declared_tool_count(),
        "route_api": "ready" if route_client.enabled() else "disabled",
    }


# ─────────────────────────────────────────────────────────────
# 프런트 런타임 설정 — 지도 JS 키·기능 플래그 주입
# (키를 정적 파일에 하드코딩하지 않기 위한 엔드포인트)
# ─────────────────────────────────────────────────────────────
@app.get("/api/v1/config", tags=["meta"], summary="프런트 런타임 설정")
async def front_config():
    # 서비스 가능한 공간 범위 — 프런트가 "지역 밖입니다" 를 판단해 출발지 선택을 유도한다.
    # 경로 서비스가 없거나 응답하지 않으면 생략(기능 자체가 꺼진 상태이므로 무해).
    service_area = None
    if route_client.enabled():
        meta = await route_client.meta_network()
        if meta.get("status") != "error" and meta.get("bbox"):
            service_area = {
                "region": meta.get("region"),
                "bbox": meta["bbox"],
                "network_version": meta.get("network_version"),
            }

    return {
        "kakao_js_key": os.environ.get("KAKAO_JS_KEY", ""),
        "features": {
            "route": route_client.FEATURE_ROUTE and bool(route_client.BASE_URL),
            "tour": route_client.FEATURE_TOUR and bool(route_client.BASE_URL),
        },
        "service_area": service_area,
        "map": {
            # 안양시청 — 위치 권한 거부 시 지도 초기 중심
            "default_center": {"lat": 37.3943, "lng": 126.9568},
            "default_level": 5,
            # 앱 안에서 길안내 지도를 앱 지도로 그릴지(되돌리기 스위치, #363) — _native_map_enabled 참조
            "native_map": _native_map_enabled(),
        },
        # 기본 프로필은 전동 휠체어(#294, 02 v1.25.0). 프런트는 현재 프로필을 화면에 상시 표시한다
        "default_profile": tool_handlers.DEFAULT_PROFILE,
        "route_profiles": [
            {"id": "wheelchair_electric", "label": "전동 휠체어 (기본)"},
            {"id": "wheelchair_manual", "label": "수동 휠체어"},
            {"id": "crutch", "label": "목발·보행보조"},
            {"id": "visual", "label": "시각장애"},
            {"id": "walk", "label": "일반 보행"},
        ],
    }


# ─────────────────────────────────────────────────────────────
# 도구 #6~8 — 이동경로·무장애 관광 (REST 미러. 프런트가 직접 호출)
# ─────────────────────────────────────────────────────────────
@app.get("/api/v1/tools/find_bf_tour_spots", tags=["tools"],
         summary="[6] 장애 유형별 무장애 관광지 추천")
async def find_bf_tour_spots(
    disabilities: str = Query("지체장애", description="쉼표 구분. 예: '지체장애,시각장애'"),
    sigungu: str = Query("안양"),
    topk: int = Query(10, ge=1, le=50),
    origin_lat: float = Query(None, description="출발지 위도 — 주면 같은 충족도 등급 안에서 거리순"),
    origin_lng: float = Query(None, description="출발지 경도"),
    offset: int = Query(0, ge=0, description="거리순 목록에서 건너뛸 개수(무한스크롤)"),
):
    types_ = [d.strip() for d in disabilities.split(",") if d.strip()]
    return await tool_handlers.tool_find_bf_tour_spots(
        disabilities=types_, sigungu=sigungu, topk=topk,
        origin_lat=origin_lat, origin_lng=origin_lng, offset=offset,
    )


# ─────────────────────────────────────────────────────────────
# 길안내 TTS — v1.45.0 부터 Google Cloud Text-to-Speech(Neural2) 우선, Gemini 보이스는 폴백
# ─────────────────────────────────────────────────────────────
# 브라우저 내장 TTS 와 상담 음성의 톤 차이를 없애기 위해 같은 prebuilt 보이스를 사용.
# 안내 문장은 반복성이 높아 서버 캐시(LRU)로 비용·지연을 줄인다. 실패 시 프런트가
# 브라우저 TTS 로 폴백하므로 이 엔드포인트는 best-effort 로 동작하면 된다.
from collections import OrderedDict as _OrderedDict
import re as _re
import struct as _struct

GEMINI_TTS_MODEL = os.environ.get("GEMINI_TTS_MODEL", "gemini-3.1-flash-tts-preview")
_TTS_CACHE: "_OrderedDict[tuple, bytes]" = _OrderedDict()
_TTS_CACHE_MAX = 300
# v1.43.2 — 합성 결과를 디스크에도 둔다(재시작·재빌드에도 보존). Gemini TTS 는 무료 등급 일일 100회 한도가
# 있어(2026-09-03 실측 429 generate_requests_per_model_per_day=100) 같은 문장을 다시 합성하지 않는 것이 핵심.
# 한도 소진(429 per_day) 응답을 받으면 쿨다운 동안 즉시 503 을 돌려 화면이 지체 없이 기기 내장 TTS 로 넘어가게 한다.
import hashlib as _hashlib
import time as _time
_TTS_CACHE_DIR = os.environ.get("TTS_CACHE_DIR", "/data/tts_cache")
_TTS_QUOTA_BLOCK_UNTIL = 0.0
_TTS_SEM = asyncio.Semaphore(2)
# v1.45.0 — 길안내 음성을 Google Cloud Text-to-Speech(Neural2)로 합성한다.
# Gemini TTS 프리뷰 모델은 프로젝트 등급과 무관하게 일일 100회 한도라 실증 두세 번이면 소진됐다(2026-09-03).
# Cloud TTS 는 REST 한 번(text:synthesize, API 키)으로 WAV 헤더가 붙은 LINEAR16 을 돌려준다.
# 순서: gcloud → gemini → (프런트) 기기 내장 TTS. 상담 목소리(Zephyr)와 길안내 목소리가 달라지는 것은 감수한다.
GCLOUD_TTS_API_KEY = os.environ.get("GCLOUD_TTS_API_KEY", "")
TTS_PROVIDER = os.environ.get("TTS_PROVIDER", "gcloud" if GCLOUD_TTS_API_KEY else "gemini")
GCLOUD_TTS_ENDPOINT = os.environ.get("GCLOUD_TTS_ENDPOINT", "https://texttospeech.googleapis.com/v1/text:synthesize")
GCLOUD_TTS_VOICE_FEMALE = os.environ.get("GCLOUD_TTS_VOICE_FEMALE", "ko-KR-Neural2-A")
GCLOUD_TTS_VOICE_MALE = os.environ.get("GCLOUD_TTS_VOICE_MALE", "ko-KR-Neural2-C")
GCLOUD_TTS_RATE = int(os.environ.get("GCLOUD_TTS_RATE", "24000"))
GCLOUD_TTS_TIMEOUT_SEC = float(os.environ.get("GCLOUD_TTS_TIMEOUT_SEC", "8"))


def _tts_provider_order(provider: str, gcloud_key: str, gemini_ready: bool) -> list:
    """시도 순서. gcloud 가 켜져 있고 키가 있으면 gcloud 먼저, 그 다음 gemini. 둘 다 없으면 빈 목록."""
    order = []
    if provider == "gcloud" and gcloud_key:
        order.append("gcloud")
    if gemini_ready:
        order.append("gemini")
    if provider == "gemini" and gcloud_key and "gcloud" not in order:
        order.append("gcloud")                 # gemini 우선 설정이어도 키가 있으면 폴백으로 둔다
    return order


# 명시 지정 보이스명 형식(ko-KR-Neural2-B · ko-KR-Chirp3-HD-Aoede 등). 이 이름은 디스크 캐시 폴더 이름에도
# 쓰이므로 영문·숫자·'-' 만 받는다 — '/'·'.' 이 들어오면 캐시 경로가 캐시 폴더 밖을 가리킬 수 있다.
_GCLOUD_VOICE_RE = _re.compile(r"ko-kr-[a-z0-9-]{1,40}", _re.IGNORECASE)


def _gcloud_voice_for(requested: str, gemini_vname: str, male_vname: str) -> str:
    """요청 voice(male/female/제미나이 보이스명) → Cloud TTS 보이스명. 남성 카테고리·남성 기본 보이스만 남성."""
    req = (requested or "").strip().lower()
    if req == "male" or (gemini_vname and gemini_vname == male_vname):
        return GCLOUD_TTS_VOICE_MALE
    if _GCLOUD_VOICE_RE.fullmatch(req):           # 명시 지정(ko-KR-Neural2-B 등)
        return requested.strip()
    return GCLOUD_TTS_VOICE_FEMALE


def _gcloud_tts_payload(text: str, voice_name: str, rate: int = None) -> dict:
    return {
        "input": {"text": text},
        "voice": {"languageCode": "ko-KR", "name": voice_name},
        "audioConfig": {"audioEncoding": "LINEAR16", "sampleRateHertz": int(rate or GCLOUD_TTS_RATE)},
    }


async def _gcloud_synthesize(text: str, voice_name: str) -> bytes:
    """Cloud TTS 호출 → WAV bytes. 실패는 예외로 올린다(호출 쪽이 다음 provider 로 넘어간다)."""
    import base64 as _b64
    import httpx as _httpx
    async with _httpx.AsyncClient(timeout=GCLOUD_TTS_TIMEOUT_SEC) as cli:
        r = await cli.post(GCLOUD_TTS_ENDPOINT, params={"key": GCLOUD_TTS_API_KEY},
                           json=_gcloud_tts_payload(text, voice_name))
    if r.status_code != 200:
        raise RuntimeError("gcloud tts %s: %s" % (r.status_code, r.text[:200]))
    wav = _b64.b64decode((r.json() or {}).get("audioContent") or "")
    if len(wav) < 100 or wav[:4] != b"RIFF":     # LINEAR16 은 WAV 헤더를 포함해 온다
        raise RuntimeError("gcloud tts: 오디오가 비었거나 WAV 가 아니다 (%d bytes)" % len(wav))
    return wav


def _tts_disk_path(vname: str, text: str) -> str:
    """캐시 파일 경로. 결과가 캐시 폴더 밖이면 ValueError(호출 쪽은 캐시 없이 진행한다)."""
    # 캐시 파일 이름을 만드는 용도다(보안 용도 아님). 알고리즘을 바꾸면 쌓아 둔 캐시를 모두 다시 합성해야 한다.
    # 음성 이름은 폴더 이름이 된다 — 영문·숫자·._- 만 허용(경로 구분자·상위 폴더 표기 차단)
    if not _re.fullmatch(r"[A-Za-z0-9._-]{1,64}", vname or "") or vname in (".", ".."):
        raise ValueError("TTS 캐시 음성 이름 형식이 아닙니다")
    h = _hashlib.sha1(("%s|%s" % (vname, text)).encode("utf-8"), usedforsecurity=False).hexdigest()
    root = os.path.normpath(_TTS_CACHE_DIR)
    p = os.path.normpath(os.path.join(root, os.path.basename(vname), h[:2], h + ".wav"))
    if not p.startswith(root + os.sep):
        raise ValueError("TTS 캐시 경로가 캐시 폴더 밖입니다")
    return p


def _tts_disk_get(vname: str, text: str):
    try:
        p = _tts_disk_path(vname, text)
        if os.path.isfile(p):
            with open(p, "rb") as f:
                return f.read()
    except Exception:
        return None
    return None


def _tts_disk_put(vname: str, text: str, wav: bytes) -> None:
    try:
        p = _tts_disk_path(vname, text)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        tmp = p + ".tmp"
        with open(tmp, "wb") as f:
            f.write(wav)
        os.replace(tmp, p)
    except Exception as e:
        logging.getLogger(__name__).warning("TTS 디스크 캐시 저장 실패: %s", e)


def _tts_quota_delay_sec(err: str):
    """429 본문에서 일일 한도 소진 여부와 재시도 대기 시간을 읽는다. 아니면 None."""
    if "429" not in err and "RESOURCE_EXHAUSTED" not in err:
        return None
    if "per_day" in err or "PerDay" in err:
        m = _re.search(r"retryDelay': '(\d+)s", err)
        return int(m.group(1)) if m else 3600
    return 0  # 분당 한도 등 일시적 — 재시도 대상


def _pcm_to_wav(pcm: bytes, rate: int = 24000, channels: int = 1, width: int = 2) -> bytes:
    """원시 PCM(16bit) 을 WAV 컨테이너로 감싼다 — <audio>/WebAudio 에서 바로 재생 가능."""
    byte_rate = rate * channels * width
    block_align = channels * width
    header = b"RIFF" + _struct.pack("<I", 36 + len(pcm)) + b"WAVE"
    header += b"fmt " + _struct.pack("<IHHIIHH", 16, 1, channels, rate, byte_rate, block_align, width * 8)
    header += b"data" + _struct.pack("<I", len(pcm))
    return header + pcm


@app.get("/api/v1/tts", tags=["tools"], summary="[9] 길안내 음성 합성 (상담 보이스 통일)")
async def synthesize_tts(
    text: str = Query(..., min_length=1, max_length=300),
    voice: str = Query("female", description="male/female 또는 prebuilt voice 이름"),
):
    from live_bridge import resolve_voice, DEFAULT_VOICE_MALE
    from google.genai import types as _t

    # 음성 이름은 캐시 폴더 이름이 되므로 경로 문자('/', '\\', '..')를 한 번 더 걷어 낸다(정상 이름에는 없는 문자)
    gem_vname = resolve_voice(voice).replace("/", "").replace("\\", "").replace("..", "")
    order = _tts_provider_order(TTS_PROVIDER, GCLOUD_TTS_API_KEY, ai_client is not None)
    if not order:
        raise HTTPException(status_code=503, detail="TTS 키 미설정 (GCLOUD_TTS_API_KEY / GEMINI_API_KEY)")
    # 캐시 키·디렉터리는 실제로 소리를 내는 보이스 기준 — provider 마다 다르다 (v1.45.0)
    gc_vname = "gc-" + _gcloud_voice_for(voice, gem_vname, os.environ.get("GEMINI_LIVE_VOICE_MALE", DEFAULT_VOICE_MALE))
    gc_vname = gc_vname.replace("/", "").replace("\\", "").replace("..", "")
    vname = gc_vname if order[0] == "gcloud" else gem_vname
    key = (vname, text)
    cached = _TTS_CACHE.get(key)
    if cached is not None:
        _TTS_CACHE.move_to_end(key)
        return Response(content=cached, media_type="audio/wav",
                        headers={"X-TTS-Cache": "hit", "X-TTS-Provider": order[0], "Cache-Control": "max-age=86400"})
    disk = _tts_disk_get(vname, text)                       # v1.43.2
    if disk is not None:
        _TTS_CACHE[key] = disk
        while len(_TTS_CACHE) > _TTS_CACHE_MAX:
            _TTS_CACHE.popitem(last=False)
        return Response(content=disk, media_type="audio/wav",
                        headers={"X-TTS-Cache": "disk", "X-TTS-Provider": order[0], "Cache-Control": "max-age=86400"})
    global _TTS_QUOTA_BLOCK_UNTIL
    # ── gcloud (v1.45.0) ──
    if order[0] == "gcloud":
        try:
            async with _TTS_SEM:
                wav = await _gcloud_synthesize(text, gc_vname[3:])
            _tts_disk_put(gc_vname, text, wav)
            _TTS_CACHE[(gc_vname, text)] = wav
            while len(_TTS_CACHE) > _TTS_CACHE_MAX:
                _TTS_CACHE.popitem(last=False)
            return Response(content=wav, media_type="audio/wav",
                            headers={"X-TTS-Cache": "miss", "X-TTS-Provider": "gcloud",
                                     "Cache-Control": "max-age=86400"})
        except Exception as e:
            logging.getLogger(__name__).warning("Cloud TTS 합성 실패(%s) — 다음 provider 로: %s", gc_vname, e)
            if "gemini" not in order:
                raise HTTPException(status_code=502, detail="음성 합성에 실패했습니다")
            vname = gem_vname
            key = (vname, text)
            disk = _tts_disk_get(vname, text)
            if disk is not None:
                return Response(content=disk, media_type="audio/wav",
                                headers={"X-TTS-Cache": "disk", "X-TTS-Provider": "gemini",
                                         "Cache-Control": "max-age=86400"})
    if ai_client is None:
        raise HTTPException(status_code=503, detail="GEMINI_API_KEY 미설정")
    if _time.time() < _TTS_QUOTA_BLOCK_UNTIL:
        raise HTTPException(status_code=503, detail="음성 합성 일일 한도 소진",
                            headers={"X-TTS-Quota": "exhausted",
                                     "Retry-After": str(int(_TTS_QUOTA_BLOCK_UNTIL - _time.time()))})

    def _gen():
        return ai_client.models.generate_content(
            model=GEMINI_TTS_MODEL,
            contents=text,
            config=_t.GenerateContentConfig(
                response_modalities=["AUDIO"],
                speech_config=_t.SpeechConfig(
                    voice_config=_t.VoiceConfig(
                        prebuilt_voice_config=_t.PrebuiltVoiceConfig(voice_name=vname))),
            ),
        )

    last_err = None
    async with _TTS_SEM:                                    # 동시 합성 2개 (v1.43.2)
        for attempt in range(2):
            try:
                resp = await asyncio.to_thread(_gen)
                part = resp.candidates[0].content.parts[0]
                pcm = part.inline_data.data
                mime = part.inline_data.mime_type or ""
                m = _re.search(r"rate=(\d+)", mime)
                rate = int(m.group(1)) if m else 24000
                last_err = None
                break
            except Exception as e:
                last_err = e
                delay = _tts_quota_delay_sec(str(e))
                if delay:                                    # 일일 한도 소진 — 쿨다운 후 즉시 폴백
                    _TTS_QUOTA_BLOCK_UNTIL = _time.time() + min(delay, 6 * 3600)
                    logging.getLogger(__name__).warning(
                        "TTS 일일 한도 소진(%s) — %d초 동안 합성 요청을 바로 거절한다", vname, min(delay, 6 * 3600))
                    raise HTTPException(status_code=503, detail="음성 합성 일일 한도 소진",
                                        headers={"X-TTS-Quota": "exhausted"})
                if attempt == 0:
                    await asyncio.sleep(1.5)                 # 일시 오류(분당 한도·5xx) 1회 재시도
    if last_err is not None:
        logging.getLogger(__name__).warning("TTS 합성 실패(%s): %s", vname, last_err)
        raise HTTPException(status_code=502, detail="음성 합성에 실패했습니다")

    wav = _pcm_to_wav(pcm, rate)
    _tts_disk_put(vname, text, wav)                          # v1.43.2
    _TTS_CACHE[key] = wav
    while len(_TTS_CACHE) > _TTS_CACHE_MAX:
        _TTS_CACHE.popitem(last=False)
    return Response(content=wav, media_type="audio/wav",
                    headers={"X-TTS-Cache": "miss", "X-TTS-Provider": "gemini", "Cache-Control": "max-age=86400"})


@app.get("/api/v1/tools/plan_accessible_route", tags=["tools"],
         summary="[7] 현위치 → 목적지 무장애 경로")
async def plan_accessible_route(
    origin_lat: float = Query(...),
    origin_lng: float = Query(...),
    destination_poi_id: str = Query(""),
    destination_place: str = Query(""),
    destination_lat: float = Query(None, description="지도에서 직접 지정한 목적지 위도"),
    destination_lng: float = Query(None, description="지도에서 직접 지정한 목적지 경도"),
    destination_type: str = Query("tour"),
    profile: str = Query(tool_handlers.DEFAULT_PROFILE),
    mode: str = Query("", description="walk | walk_subway | walk_bus | walk_bus_subway | ''(자동 추천)"),
    low_floor: Optional[bool] = Query(None, description="저상버스 우선(#291). 생략하면 휠체어 프로필 on"),
    reason: str = Query("", description="계측용 요청 사유(#294): first | new | off_route | stale | low_floor | profile | mode"),
    prev_route_id: str = Query("", description="계측용 직전 route_id(#294)"),
    origin_station: str = Query("", description="역 안(승강장)에서 출발할 때 역 이름(#300)"),
    origin_travel: str = Query("", description="타고 온 열차의 진행 방향 north | south | ''(모름)"),
):
    return await tool_handlers.tool_plan_accessible_route(
        origin_station=origin_station,
        origin_travel=origin_travel,
        log_ctx={"reason": reason or None, "prev_route_id": prev_route_id or None},
        destination_poi_id=destination_poi_id,
        destination_place=destination_place,
        destination_lat=destination_lat,
        destination_lng=destination_lng,
        destination_type=destination_type,
        profile=profile,
        origin_lat=origin_lat,
        origin_lng=origin_lng,
        mode=mode,
        low_floor=low_floor,
    )


@app.get("/api/v1/tools/search_places", tags=["tools"],
         summary="[7-2] 이름으로 장소 찾기 (목적지·출발지 지정용)")
async def search_places(
    q: str = Query(..., min_length=1, description="장소 이름. 예: '안양시청', '노인종합복지관'"),
    limit: int = Query(8, ge=1, le=20),
):
    """관광지·지하철역·건물(시청·복지관·도서관 등)을 이름으로 찾아 좌표를 돌려준다.

    화면의 장소 검색과 음성 도구가 같은 출처를 쓰도록 02 `/poi/search` 를 그대로 미러한다.
    02 에 없으면 카카오 로컬(기관명·상호·도로명주소)로 서비스 지역 안을 한 번 더 본다
    (v1.42.0, `KAKAO_REST_API_KEY` 가 있을 때만) — 음성 도구의 장소 해석과 같은 순서다.
    """
    data = await route_client.poi_search(q, sigungu="안양", limit=limit)
    if data.get("status") == "error":
        return {"status": "error", "query": q, "count": 0, "items": [],
                "message": data.get("message")}
    items = list(data.get("items") or [])
    source = "route"
    if not items:
        try:
            khits = await kakao_local.search(q, bbox=await tool_handlers._service_bbox(), limit=limit)
        except Exception:
            khits = []
        items = [{"poi_id": None, "name": k.get("name"), "addr": k.get("addr"),
                  "lat": k["lat"], "lng": k["lng"], "type": "building",
                  "category": k.get("category"), "in_service_area": True}
                 for k in khits if k.get("in_service_area")]
        if items:
            source = "kakao"
    return {"status": "success", "query": q,
            "count": len(items), "items": items,
            "region": data.get("region"), "source": source}


@app.get("/api/v1/tools/find_emergency_support", tags=["tools"],
         summary="[13] 충전소·수리센터·장애인콜택시 근접 조회")
async def find_emergency_support(
    lat: float = Query(...),
    lng: float = Query(...),
    types: str = Query("", description="charge,repair,calltaxi — 비우면 전부"),
    radius_m: int = Query(2000, ge=300, le=10000),
):
    return await tool_handlers.tool_find_emergency_support(lat=lat, lng=lng, types=types, radius_m=radius_m)


@app.get("/api/v1/tools/find_toilet", tags=["tools"],
         summary="[14] 휠체어 접근 가능 화장실 근접 조회")
async def find_toilet(
    lat: float = Query(...),
    lng: float = Query(...),
    radius_m: int = Query(800, ge=100, le=3000),
):
    return await tool_handlers.tool_find_toilet(lat=lat, lng=lng, radius_m=radius_m)


@app.get("/api/v1/tools/find_accessible_restaurants", tags=["tools"],
         summary="[15] 휠체어로 갈 수 있는 음식점 조회")
async def find_accessible_restaurants(
    lat: float = Query(None),
    lng: float = Query(None),
    radius_m: int = Query(2000, ge=300, le=10000),
    accessible_only: bool = Query(False),
):
    return await tool_handlers.tool_find_accessible_restaurants(
        lat=lat, lng=lng, radius_m=radius_m, accessible_only=accessible_only)


@app.get("/api/v1/tools/find_culture_sports", tags=["tools"],
         summary="[15-1] 점자도서관·책나래 신청 도서관·장애인체육시설·장애인체육회 근접 조회")
async def find_culture_sports(
    lat: float = Query(...),
    lng: float = Query(...),
    types: str = Query("", description="braille_lib,booknarae_lib,sports_fac,sports_org — 비우면 전부"),
    radius_m: int = Query(5000, ge=500, le=20000),
):
    return await tool_handlers.tool_find_culture_sports(lat=lat, lng=lng, types=types, radius_m=radius_m)


@app.get("/api/v1/tools/lookup_local_stats", tags=["tools"],
         summary="[15-2] 지역 장애인 통계(등록장애인·복지시설·의료이용·의무고용·저상버스 노선)")
async def lookup_local_stats(
    topic: str = Query("", description="registered,welfare_facility,medical_usage,employment,low_floor_bus — 비우면 query 로 판단"),
    region: str = Query("안양시"),
    query: str = Query(""),
):
    return await tool_handlers.tool_lookup_local_stats(topic=topic, region=region, query=query)


@app.get("/api/v1/tools/transit_access_points", tags=["tools"],
         summary="[7-1] 휠체어 접근 가능한 정류장·역")
async def transit_access_points(
    lat: float = Query(...),
    lng: float = Query(...),
    radius_m: float = Query(800, ge=50, le=3000),
    profile: str = Query(tool_handlers.DEFAULT_PROFILE),
):
    return await route_client.transit_access(lat, lng, radius_m, profile)


# ─────────────────────────────────────────────────────────────
# 수집 장치화 (v1.34.0) — 안내 세션의 부산물이 데이터가 된다.
# 참여자 식별자는 받지도 넘기지도 않는다 (route_id 익명).
# ─────────────────────────────────────────────────────────────
from fastapi import Body as _Body  # noqa: E402
from fastapi.responses import JSONResponse as _JSONResponse  # noqa: E402
import photo_guard  # noqa: E402

# 주행 트랙 meta 에서 경로 서비스로 넘기는 항목 (v2.24.0).
# 경로 서비스 계약(TrackMeta: profile·network_version·planned_dist_m·geometry·started_at·
# finished_at·outcome)과 안내 화면 trackUpload 가 실제로 채우는 키가 이 일곱 개다.
# 그 밖의 키는 경로 서비스가 쓰지 않으므로 넘기지 않는다 — 화면 밖에서 임의 항목을 실어
# 저장 계층까지 보내는 통로를 닫고, 참여자 식별 정보가 섞여 들어가는 것을 막는다.
_TRACK_META_STR_KEYS = {"profile": 40, "network_version": 80, "started_at": 40,
                        "finished_at": 40, "outcome": 20}
_TRACK_GEOM_MAX = 2000   # 화면은 경로선을 약 300점으로 줄여 보낸다. 여유를 두되 상한은 둔다.


def _clean_track_meta(meta):
    """트랙 meta 를 허용 키만 남겨 정리한다. dict 가 아니면 None.

    값 형식도 경로 서비스 계약에 맞춘다 — 문자열은 길이를 자르고, planned_dist_m 은 정수(m),
    geometry 는 [위도, 경도] 숫자 쌍 목록만 남긴다. 형식이 다른 값은 그 키만 뺀다.
    """
    if not isinstance(meta, dict):
        return None
    out = {}
    for k, cap in _TRACK_META_STR_KEYS.items():
        v = meta.get(k)
        if isinstance(v, str) and v:
            out[k] = v[:cap]
    d = meta.get("planned_dist_m")
    if isinstance(d, (int, float)) and not isinstance(d, bool) and d == d and abs(d) < 1e7:
        out["planned_dist_m"] = int(round(d))
    g = meta.get("geometry")
    if isinstance(g, list):
        pts = []
        for pt in g[:_TRACK_GEOM_MAX]:
            if (isinstance(pt, (list, tuple)) and len(pt) >= 2
                    and all(isinstance(c, (int, float)) and not isinstance(c, bool) for c in pt[:2])):
                pts.append([float(pt[0]), float(pt[1])])
        if pts:
            out["geometry"] = pts
    return out or None


@app.get("/api/v1/tools/bus_arrivals", tags=["tools"],
         summary="[7-3] 정류장 실시간 도착정보·저상버스 (안내 화면 폴링용)")
async def bus_arrivals(
    station_id: str = Query(..., description="GBIS 정류소 ID (경로 스텝 leg_ref.board_station_id)"),
    route_id: str = Query("", description="지정 시 그 노선만"),
):
    """화면의 버스 구간 카드가 20초 간격으로 부른다. 음성 도구 get_bus_arrivals 와 같은 출처(02)를 쓴다."""
    return await tool_handlers.tool_get_bus_arrivals(station_id=station_id, route_id=route_id)


@app.get("/api/v1/tools/station_facilities", tags=["tools"],
         summary="[7-4] 역 편의시설 — 승강기·리프트 출입구, 화장실, 승강장")
async def station_facilities(
    station: str = Query(..., min_length=1, description="역 이름(예: '범계역')"),
):
    return await tool_handlers.tool_get_station_facilities(station=station)


@app.post("/api/v1/nav/track", tags=["collect"],
          summary="[10] 주행 GPS 트랙 업로드 (안내 종료 시 1회)")
async def nav_track(payload: dict = _Body(...)):
    pts = payload.get("points") or []
    if not isinstance(pts, list) or len(pts) > 5000:
        raise HTTPException(status_code=422, detail="points 는 5,000개 이하 배열이어야 합니다")
    # 경로 API 계약 밖 필드는 넘기지 않는다 (개인정보 유입 차단)
    clean = {"route_id": str(payload.get("route_id") or "")[:20],
             "points": pts, "meta": _clean_track_meta(payload.get("meta"))}
    if not clean["route_id"]:
        raise HTTPException(status_code=422, detail="route_id 가 필요합니다")
    return await route_client.log_track(clean)


@app.post("/api/v1/nav/report", tags=["collect"],
          summary="[11] 접근성 오류 제보 (원터치)")
async def nav_report(payload: dict = _Body(...)):
    try:
        lat, lng = float(payload.get("lat")), float(payload.get("lng"))
    except (TypeError, ValueError):
        raise HTTPException(status_code=422, detail="lat/lng 가 필요합니다")
    # 사진은 크기·형식·파일 시그니처를 여기서 확인하고, 통과한 것만 경로 서비스로 넘긴다
    # (근거·허용 목록은 photo_guard 모듈 주석). 형식 값은 요청이 적은 값이 아니라 바이트로
    # 판정한 값을 넘긴다. 거절은 400 + 화면이 그대로 보여 줄 수 있는 문구(message)로 돌려준다
    # — 안내 화면은 실패 응답의 message 를 상태 줄에 띄우고, 붙인 사진은 지우지 않아 다시 고를 수 있다.
    try:
        photo_b64, photo_mime = photo_guard.validate_report_photo(
            payload.get("photo_base64"), payload.get("photo_mime"))
    except photo_guard.PhotoRejected as e:
        return _JSONResponse(status_code=400, content={
            "status": "error", "error": "invalid_photo", "message": str(e)})
    clean = {"lat": lat, "lng": lng,
             "reason": str(payload.get("reason") or "etc")[:20],
             "detail": (str(payload.get("detail"))[:500]
                        if payload.get("detail") else None),
             "route_id": (str(payload.get("route_id"))[:20]
                          if payload.get("route_id") else None),
             "photo_base64": photo_b64,
             "photo_mime": photo_mime}
    return await route_client.report_accessibility(clean)


@app.get("/api/v1/tools/explain_route_segment", tags=["tools"],
         summary="[8] 경로 구간 사유 설명")
async def explain_route_segment(
    route_id: str = Query(...),
    step_idx: int = Query(None),
):
    # route_id 는 경로 서비스의 URL 경로에 들어간다 — 형식이 다르면 호출 전에 거절한다
    # (형식 근거는 route_client._PATH_ID_RE 주석).
    if not route_client.valid_path_id(route_id):
        raise HTTPException(status_code=422, detail="route_id 형식이 올바르지 않습니다")
    return await tool_handlers.tool_explain_route_segment(route_id=route_id, step_idx=step_idx)


# ─────────────────────────────────────────────────────────────
# 도구 #1 — search_policies_by_metadata
# ─────────────────────────────────────────────────────────────
@app.get(
    "/api/v1/tools/search_policies_by_metadata",
    tags=["tools"],
    summary="[1] 카테고리·중증도 메타데이터 필터링",
)
async def search_policies_by_metadata(
    category: Optional[str] = Query(None, description="교통/통신/의료/세제/소득지원/활동지원/문화·체육/보육·교육/주거/공공시설/기타"),
    severity: Optional[str] = Query(None, description="'심한 장애(중증)' 또는 '심하지 않은 장애(경증)'"),
    limit: int = Query(5, ge=1, le=20),
    db: AsyncSession = Depends(get_db),
):
    stmt = select(models.WelfarePolicy)
    if category:
        stmt = stmt.where(models.WelfarePolicy.category == category)
    if severity:
        # 중증도 칸이 빈 정책은 '중증도 제한 없음'이라 어느 중증도로 찾아도 함께 나와야 한다
        stmt = stmt.where(models.severity_filter(severity))
    stmt = stmt.limit(limit)
    result = await db.execute(stmt)
    policies = result.scalars().all()

    return {
        "status": "success",
        "tool_name": "search_policies_by_metadata",
        "matched_count": len(policies),
        "results": [
            {
                "policy_id": p.id,
                "title": p.title,
                "summary": p.short_summary,
                "category": p.category,
                "benefit_type": p.benefit_type,
                "severity_levels": p.severity_levels or [],
                "has_companion_benefit": p.has_companion_benefit,
                "has_income_criteria": p.has_income_criteria,
            }
            for p in policies
        ],
        "ai_instruction": (
            "위 결과를 3문장 이내로 음성 요약. 정책 ID는 노출 금지. "
            "상세 필요 시 get_policy_details(policy_id) 추가 호출."
        ),
    }


# ─────────────────────────────────────────────────────────────
# 도구 #2 — search_by_keyword (벡터 검색)
# ─────────────────────────────────────────────────────────────
@app.get(
    "/api/v1/tools/search_by_keyword",
    tags=["tools"],
    summary="[2] 자연어 키워드 벡터 검색 (모든 청크 대상)",
)
async def search_by_keyword(
    query: str = Query(..., description="자연어 질문"),
    top_k: int = Query(5, ge=1, le=15),
    expand: bool = Query(
        False,
        description="생활 언어 발화를 정책 어휘로 확장한 뒤 검색. "
                    "곤란·결핍을 호소하는 상태 발화일 때만 true.",
    ),
    db: AsyncSession = Depends(get_db),
):
    search_text = query
    expanded_query = None
    if expand:
        expanded_query = await expand_query(query)
        if expanded_query:
            search_text = expanded_query
    qvec = await asyncio.to_thread(_embed, search_text)
    stmt = (
        select(
            models.PolicyChunk.policy_id,
            models.PolicyChunk.chunk_type,
            models.PolicyChunk.content,
            models.WelfarePolicy.title,
            models.WelfarePolicy.short_summary,
            models.WelfarePolicy.category,
        )
        .join(models.WelfarePolicy, models.PolicyChunk.policy_id == models.WelfarePolicy.id)
        .order_by(models.PolicyChunk.embedding.cosine_distance(qvec))
        .limit(top_k)
    )
    rows = (await db.execute(stmt)).all()
    return {
        "status": "success",
        "tool_name": "search_by_keyword",
        "query": query,
        # 확장이 실제로 적용됐는지 관측 가능하게 노출 (미적용 시 None)
        "expanded_query": expanded_query,
        "results": [
            {
                "policy_id": r.policy_id,
                "title": r.title,
                "category": r.category,
                "policy_summary": r.short_summary,
                "matched_chunk_type": r.chunk_type,
                "matched_content": r.content,
            }
            for r in rows
        ],
        "ai_instruction": (
            "matched_content 우선 활용. 정책 단위로 묶어 3~4문장 음성 요약. "
            "expanded_query 가 있으면 사용자의 상태 발화를 정책 영역으로 해석한 결과이므로, "
            "먼저 어려움에 공감하는 한 문장을 말한 뒤 정책을 안내하고, "
            "마지막에 실제로 어떤 도움이 필요한지 되묻는 질문 하나로 마무리하세요."
        ),
    }


# ─────────────────────────────────────────────────────────────
# 도구 #3 — get_policy_details (Fat 응답)
# ─────────────────────────────────────────────────────────────
@app.get(
    "/api/v1/tools/get_policy_details",
    tags=["tools"],
    summary="[3] 특정 정책 전체 상세 + 출처 + 핵심 요약 한 번에",
)
async def get_policy_details(
    policy_id: str = Query(..., description="예: B001"),
    db: AsyncSession = Depends(get_db),
):
    stmt = select(models.WelfarePolicy).where(models.WelfarePolicy.id == policy_id)
    policy = (await db.execute(stmt)).scalar_one_or_none()
    if not policy:
        raise HTTPException(status_code=404, detail=f"정책 {policy_id} 없음")

    fd = policy.full_data or {}
    # Fat Tool Response — Gemini가 한 번 호출로 음성 답변 작성 가능하도록
    sources_top3 = (fd.get("sources") or [])[:3]
    return {
        "status": "success",
        "tool_name": "get_policy_details",
        "policy_id": policy.id,
        "title": policy.title,
        "summary": policy.short_summary,
        "supported_amount": fd.get("supported_amount"),
        "how_to_use": fd.get("how_to_use"),
        "application": fd.get("application"),
        "key_contact": (fd.get("contact") or [None])[0],
        # 이 정책 정보가 언제 확인된 것인지 — 금액·기준은 해마다 바뀌므로 답변에 반드시 실어야 한다
        "last_verified": fd.get("last_verified"),
        "sources_top3": [
            {"publisher": s.get("publisher"), "url": s.get("url"), "priority": s.get("priority")}
            for s in sources_top3
        ],
        "full_details": fd,  # 추가 깊은 정보 필요 시 AI가 직접 참조
        "ai_instruction": (
            "supported_amount, how_to_use, application 을 중심으로 3문장 이내 음성 요약. "
            "sources_top3 의 publisher 만 짧게 언급하고 URL은 음성으로 읽지 말 것. "
            "금액·기준을 말할 때는 last_verified 의 연도를 함께 안내할 것."
        ),
    }


# ─────────────────────────────────────────────────────────────
# 도구 #4 — check_eligibility_criteria
# ─────────────────────────────────────────────────────────────
@app.get(
    "/api/v1/tools/check_eligibility_criteria",
    tags=["tools"],
    summary="[4] 특정 정책의 자격 요건 청크 + 구조화된 메타 한 번에",
)
async def check_eligibility_criteria(
    policy_id: str = Query(..., description="예: B001"),
    db: AsyncSession = Depends(get_db),
):
    # 마스터 메타 (구조화된 빠른 판정용)
    p = (await db.execute(
        select(models.WelfarePolicy).where(models.WelfarePolicy.id == policy_id)
    )).scalar_one_or_none()
    if not p:
        raise HTTPException(status_code=404, detail=f"정책 {policy_id} 없음")

    # eligibility 청크 본문
    chunks = (await db.execute(
        select(models.PolicyChunk.content)
        .where(models.PolicyChunk.policy_id == policy_id)
        .where(models.PolicyChunk.chunk_type == "eligibility")
    )).scalars().all()

    fd = p.full_data or {}
    return {
        "status": "success",
        "tool_name": "check_eligibility_criteria",
        "policy_id": policy_id,
        "title": p.title,
        # Fat 응답 — 구조화 + 본문 둘 다 제공
        "structured": {
            "severity_levels": p.severity_levels or [],
            "has_companion_benefit": p.has_companion_benefit,
            "has_income_criteria": p.has_income_criteria,
            "age_min": p.age_min,
            "age_max": p.age_max,
            "income_criteria": (fd.get("eligibility") or {}).get("income_criteria"),
            "residency_criteria": (fd.get("eligibility") or {}).get("residency_criteria"),
        },
        "eligibility_details": "\n\n".join(chunks) if chunks else "자격 요건 상세 청크 없음.",
        "ai_instruction": (
            "structured 필드로 빠른 매칭(중증 여부·연령·소득기준) 후, "
            "eligibility_details 본문에서 미세 조건을 확인해 답변하세요. "
            "사용자가 본인 해당 여부를 물으면 '예/아니요/추가 확인 필요' 셋 중 명확히."
        ),
    }


# ─────────────────────────────────────────────────────────────
# 도구 #5 — find_operating_agencies (벡터 검색)
# ─────────────────────────────────────────────────────────────
@app.get(
    "/api/v1/tools/find_operating_agencies",
    tags=["tools"],
    summary="[5] 지역명·기관명 벡터 검색 (agency_specific + contact 청크)",
)
async def find_operating_agencies(
    query: str = Query(..., description="예: '서울에서 어디서 신청?'"),
    limit: int = Query(3, ge=1, le=10),
    db: AsyncSession = Depends(get_db),
):
    qvec = await asyncio.to_thread(_embed, query)
    stmt = (
        select(
            models.PolicyChunk.policy_id,
            models.PolicyChunk.chunk_type,
            models.PolicyChunk.content,
            models.PolicyChunk.metadata_,
            models.WelfarePolicy.title,
        )
        .join(models.WelfarePolicy, models.PolicyChunk.policy_id == models.WelfarePolicy.id)
        .where(models.PolicyChunk.chunk_type.in_(["agency_specific", "contact"]))
        .order_by(models.PolicyChunk.embedding.cosine_distance(qvec))
        .limit(limit)
    )
    rows = (await db.execute(stmt)).all()
    return {
        "status": "success",
        "tool_name": "find_operating_agencies",
        "query": query,
        "results": [
            {
                "policy_id": r.policy_id,
                "policy_title": r.title,
                "chunk_type": r.chunk_type,
                "agency_info": r.content,
                "metadata": r.metadata_,  # region·agency 등 부가 정보
            }
            for r in rows
        ],
        "ai_instruction": (
            "각 결과의 region/agency 메타와 본문에서 전화번호·신청 채널을 추출해 "
            "사용자에게 가장 가까운 신청처 1~2곳을 음성으로 안내."
        ),
    }


# ─────────────────────────────────────────────────────────────
# Phase 3 — Gemini Live API WebSocket 브릿지
# ─────────────────────────────────────────────────────────────
from live_bridge import handle_live_chat


@app.websocket("/ws/live-chat")
async def websocket_live_chat(websocket: WebSocket, voice: str = None, mode: str = None,
                              sid: str = None, resume: int = 0, greet: int = 1):
    """클라이언트 ↔ Gemini Live API ↔ DB 도구 실시간 중계.

    Query 파라미터:
      voice — Gemini Live prebuilt voice 이름(예: Charon, Kore) 또는 카테고리(male/female).
              미지정 시 기본값(여성 Kore).
      mode  — 세션 종류. "navi" 면 이동경로 안내(경로 안내용 인사말, 경로 도구 사용),
              그 밖은 정책상담 — 길안내 요청은 이동경로 안내로 넘긴다(v2.0.0).
      greet — 0 이면 시작 인사말을 생략한다. 화면이 곧바로 경로 안내를 시작할 때(이어서 안내·넘겨받은 목적지) 쓴다(v2.0.1).
      sid   — 단말이 만든 세션 식별자. resume=1 과 함께 오면 끊기기 전 대화를 이어받는다(v1.59.0).

    클라이언트 메시지 포맷:
      {"type":"audio_chunk", "data":"<base64 PCM 16kHz>"}
      {"type":"text", "content":"..."}
      {"type":"end_of_turn"}

    서버 → 클라이언트 메시지 포맷:
      {"type":"audio", "mime_type":"audio/pcm;rate=24000", "data":"<base64>"}
      {"type":"text", "content":"..."}
      {"type":"tool_call", "name":"...", "args":{...}}  (디버그/UX)
      {"type":"turn_complete"}
      {"type":"idle_warning", "message":"..."}
      {"type":"auto_close", "message":"..."}
      {"type":"error", "message":"..."}                 (fatal 필드 없음 = 치명, 세션 종료)
      {"type":"error", "fatal":false, "message":"..."}  (비치명 — 연결 유지, 화면은 재연결을 끄지 않는다)
    """
    if ai_client is None:
        await websocket.accept()
        await websocket.send_json({"type": "error", "message": "GEMINI_API_KEY 미설정"})
        await websocket.close()
        return
    # 음성 세션 안의 도구 호출도 같은 출처 태그를 쓴다 — 이 코루틴에서 만든 태스크는 문맥을 물려받는다(#298)
    route_client.set_client_tag(websocket.headers.get("x-remote-user"))
    # 실증 참여자 계정이면 대화·음성 기록기를 붙인다(#318) — 다른 계정은 None 이라 아무 일도 없다
    _trial = trial_recorder.session_for_ws(websocket)
    try:
        await handle_live_chat(websocket, ai_client, _embed, voice=voice, mode=mode,
                               sid=sid, resume=bool(resume), greet=bool(greet))
    finally:
        if _trial is not None:
            _trial.close()


# ─────────────────────────────────────────────────────────────
# 실증 참여자 계정 전용 기록 (#318) — 설정(TRIAL_RECORD_CLIENTS)에 없는 계정은
# status 가 enabled=false 이고, 나머지 두 엔드포인트는 아무것도 저장하지 않는다.
# ─────────────────────────────────────────────────────────────
from fastapi import Request as _Request  # noqa: E402


@app.get("/api/v1/trial/status", tags=["collect"], summary="실증 기록 대상 계정인지")
async def trial_status(request: _Request):
    return {"enabled": trial_recorder.enabled_for(request.headers.get("x-remote-user"))}


@app.post("/api/v1/trial/events", tags=["collect"], summary="실증 기록 — 단말 사건")
async def trial_events(request: _Request):
    user = request.headers.get("x-remote-user")
    if not trial_recorder.enabled_for(user):
        return {"ok": False}
    try:
        body = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="JSON 이 아닙니다")
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="형식 오류")
    n = trial_recorder.append_events(body.get("rid"), body.get("events"), "client",
                                     str(user).strip().lower())
    return {"ok": n > 0, "n": n}


@app.post("/api/v1/trial/audio", tags=["collect"], summary="실증 기록 — 단말 마이크 녹음 조각")
async def trial_audio(request: _Request, rid: str = Query(...), rec: str = Query(...),
                      seq: int = Query(..., ge=0), t0: Optional[int] = Query(None),
                      tc: Optional[int] = Query(None)):
    if not trial_recorder.enabled_for(request.headers.get("x-remote-user")):
        return {"ok": False}
    data = await request.body()
    if len(data) > trial_recorder.MAX_AUDIO_PART_BYTES:
        raise HTTPException(status_code=413, detail="조각이 너무 큽니다")
    meta = {"mime": (request.headers.get("content-type") or "")[:60]}
    if t0 is not None:
        meta["t0"] = t0
    if tc is not None:
        meta["tc"] = tc
    return {"ok": trial_recorder.save_mic_part(rid, rec, seq, data, meta)}
