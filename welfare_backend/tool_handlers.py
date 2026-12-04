# tool_handlers.py
# Gemini Live API 의 Function Calling 핸들러.
# main.py 의 5종 FastAPI 엔드포인트와 동일 로직을 "일반 async 함수" 형태로 재구현해
# Gemini SDK 가 직접 호출 가능하도록 합니다.
#
# FastAPI 엔드포인트는 Depends(get_db) 의존성 주입 때문에 Gemini Live tools 에
# 그대로 넣을 수 없어, 같은 DB 세션 헬퍼를 받는 일반 함수로 분리했습니다.
import asyncio
import inspect
import logging
import os
import re
import time
from typing import Optional

from sqlalchemy import select, or_
from sqlalchemy.ext.asyncio import AsyncSession

from database import AsyncSessionLocal
import models

logger = logging.getLogger(__name__)


# ─────────────────────────────────────────────────────────────
# 생활 언어 → 정책 어휘 질의 확장 (#229)
#
# 정책 청크는 행정 문체라 "배고파 죽겠어" 같은 생활 언어를 그대로 임베딩하면
# 코사인 거리가 붙지 않는다. 상태 발화일 때만 확장을 발동해
# 일반 질문의 응답 지연은 그대로 두고 검색 재현율만 끌어올린다.
#
# 원칙: 확장은 검색을 돕는 보조 단계다. 실패·지연 시 원 질의로 그대로 검색한다.
# ─────────────────────────────────────────────────────────────
EXPAND_MODEL = os.environ.get("GEMINI_EXPAND_MODEL", "gemini-flash-lite-latest")
EXPAND_TIMEOUT_S = float(os.environ.get("GEMINI_EXPAND_TIMEOUT_S", "3.0"))

_EXPAND_PROMPT = """사용자가 음성 상담에서 한 말을 복지 정책 문서 검색용 질의로 바꾸세요.

사용자 말: "{utterance}"

규칙:
- 사용자가 겪는 어려움이 어떤 지원 영역에 해당하는지 판단해 그 영역의 행정 용어로 바꿉니다.
- 관련 있는 제도명·급여명·지원 항목을 쉼표로 나열합니다. 3~6개.
- 장애인 복지 정책 문서에서 실제 쓰이는 표현을 씁니다.
- 설명·따옴표·머리말 없이 질의문 한 줄만 출력합니다.

예시:
"배고파 죽겠어" -> 식생활 지원, 생계급여, 긴급복지 생계지원, 식품 지원, 저소득 급식 지원
"집이 너무 추워" -> 연료비 지원, 난방비 감면, 도시가스 요금 감면, 전기요금 할인, 주거 지원
"병원비가 없어" -> 의료비 지원, 의료급여, 건강보험료 경감, 긴급복지 의료지원, 장애인 의료비"""

_expand_client = None


def _get_expand_client():
    """확장용 경량 모델 클라이언트 (지연 초기화). 키가 없으면 None."""
    global _expand_client
    if _expand_client is None:
        key = os.environ.get("GEMINI_API_KEY")
        if not key:
            return None
        from genai_client import make_client  # API 버전 명시(genai_client.py)
        _expand_client = make_client(key)
    return _expand_client


def _expand_query_sync(utterance: str) -> Optional[str]:
    client = _get_expand_client()
    if client is None:
        return None
    from google.genai import types as _gtypes
    resp = client.models.generate_content(
        model=EXPAND_MODEL,
        contents=_EXPAND_PROMPT.format(utterance=utterance[:200]),
        config=_gtypes.GenerateContentConfig(temperature=0.0, max_output_tokens=120),
    )
    out = (getattr(resp, "text", None) or "").strip()
    out = out.strip("\"'` \n")          # 모델이 따옴표·머리말을 붙이는 경우 방어
    if not out or len(out) > 300:
        return None
    return out


async def expand_query(utterance: str) -> Optional[str]:
    """확장 질의 반환. 실패·시간 초과 시 None (호출부는 원 질의로 계속 진행)."""
    try:
        return await asyncio.wait_for(
            asyncio.to_thread(_expand_query_sync, utterance),
            timeout=EXPAND_TIMEOUT_S,
        )
    except Exception as e:
        logger.info("질의 확장 생략 (원 질의로 검색): %s", str(e)[:120])
        return None


async def _with_session(handler):
    """도구 호출 1회마다 새 DB 세션을 빌려준다 (WebSocket 라이프사이클과 분리)."""
    async with AsyncSessionLocal() as db:
        return await handler(db)


# ─────────────────────────────────────────────────────────────
# 도구 #1
# ─────────────────────────────────────────────────────────────
def _top_sources_from_fd(fd, n: int = 3) -> list:
    """정책 full_data 의 sources 에서 화면 표시용 출처(기관명+URL) top-N 추출."""
    out, seen = [], set()
    for sc in (fd or {}).get("sources", []) or []:
        if not isinstance(sc, dict):
            continue
        url = (sc.get("url") or "").strip()
        if not url or url in seen:
            continue
        seen.add(url)
        out.append({"publisher": sc.get("publisher") or "출처", "url": url, "priority": sc.get("priority")})
        if len(out) >= n:
            break
    return out


async def tool_search_policies_by_metadata(
    category: Optional[str] = None,
    severity: Optional[str] = None,
    limit: int = 5,
) -> dict:
    """카테고리·중증도 메타데이터로 정책 후보를 빠르게 좁힙니다.

    Args:
        category: 정책 카테고리. 교통/통신/의료/세제/소득지원/활동지원/문화·체육/보육·교육/주거/공공시설/기타
        severity: 장애 정도. '심한 장애(중증)' 또는 '심하지 않은 장애(경증)' (중증도 제한이 없는 정책도 함께 나온다)
        limit: 최대 반환 개수 (1~20)
    """
    async def run(db: AsyncSession):
        stmt = select(models.WelfarePolicy).where(models.WelfarePolicy.active.isnot(False))
        if category:
            stmt = stmt.where(models.WelfarePolicy.category == category)
        if severity:
            # 중증도 칸이 빈 정책은 '중증도 제한 없음'이라 어느 중증도로 찾아도 함께 나와야 한다
            stmt = stmt.where(models.severity_filter(severity))
        stmt = stmt.limit(min(max(limit, 1), 20))
        rows = (await db.execute(stmt)).scalars().all()
        return {
            "matched_count": len(rows),
            "sources_top3": _top_sources_from_fd(rows[0].full_data) if rows else [],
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
                for p in rows
            ],
        }
    return await _with_session(run)


# ─────────────────────────────────────────────────────────────
# 도구 #2 (벡터 검색)
# ─────────────────────────────────────────────────────────────
def _kw_tokens(q: str) -> list:
    toks = [t for t in re.split(r"[\s,./?!()·:;]+", q or "") if len(t) >= 2]
    return toks[:6] or ([q] if q else [])


async def _keyword_text_search(query: str, top_k: int = 5) -> dict:
    """임베딩(벡터) 사용 불가 시(예: Gemini 크레딧 소진) 키워드 ILIKE 텍스트 검색 폴백."""
    toks = _kw_tokens(query)

    async def run(db: AsyncSession):
        conds = []
        for t in toks:
            like = f"%{t}%"
            conds.append(models.WelfarePolicy.title.ilike(like))
            conds.append(models.WelfarePolicy.short_summary.ilike(like))
        stmt = (select(models.WelfarePolicy)
                .where(models.WelfarePolicy.active.isnot(False))
                .where(or_(*conds))
                .limit(min(max(top_k, 1), 15)))
        rows = (await db.execute(stmt)).scalars().all()
        if not rows and toks:
            cconds = [models.PolicyChunk.content.ilike(f"%{t}%") for t in toks]
            cstmt = (select(models.WelfarePolicy)
                     .join(models.PolicyChunk, models.PolicyChunk.policy_id == models.WelfarePolicy.id)
                     .where(models.WelfarePolicy.active.isnot(False))
                     .where(or_(*cconds)).distinct()
                     .limit(min(max(top_k, 1), 15)))
            rows = (await db.execute(cstmt)).scalars().all()
        return {
            "query": query,
            "search_mode": "keyword_text_fallback",
            "ai_instruction": "벡터 검색을 쓸 수 없어 키워드 매칭으로 찾은 결과입니다. 관련성이 낮을 수 있으니 확실치 않으면 보건복지부 129 안내를 덧붙이세요.",
            "sources_top3": _top_sources_from_fd(rows[0].full_data) if rows else [],
            "results": [
                {
                    "policy_id": p.id,
                    "title": p.title,
                    "category": p.category,
                    "policy_summary": p.short_summary,
                    "matched_chunk_type": "text_match",
                    "matched_content": p.short_summary,
                }
                for p in rows
            ],
        }
    return await _with_session(run)


async def tool_search_by_keyword(query: str, top_k: int = 5, expand: bool = False,
                                 *, embed_fn) -> dict:
    """자연어 질문을 768차원 벡터로 변환한 뒤 모든 청크에서 의미적으로 가까운 결과를 찾습니다.

    Args:
        query: 자연어 질문
        top_k: 반환 개수
        expand: 생활 언어 발화를 정책 어휘로 확장한 뒤 검색할지 (상태 발화일 때 true)
        embed_fn: 임베딩 함수 (main.py 의 _embed)
    """
    search_text = query
    expanded = None
    if expand:
        expanded = await expand_query(query)
        if expanded:
            search_text = expanded
            logger.info("질의 확장: %r -> %r", query[:40], expanded[:80])
    try:
        qvec = await asyncio.to_thread(embed_fn, search_text)
    except Exception as e:
        logger.warning("임베딩 실패 — 키워드 텍스트 검색 폴백: %s", str(e)[:120])
        return await _keyword_text_search(search_text, top_k)

    async def run(db: AsyncSession):
        stmt = (
            select(
                models.PolicyChunk.policy_id,
                models.PolicyChunk.chunk_type,
                models.PolicyChunk.content,
                models.WelfarePolicy.title,
                models.WelfarePolicy.short_summary,
                models.WelfarePolicy.category,
                models.WelfarePolicy.full_data,
            )
            .join(models.WelfarePolicy, models.PolicyChunk.policy_id == models.WelfarePolicy.id)
            .order_by(models.PolicyChunk.embedding.cosine_distance(qvec))
            .limit(min(max(top_k, 1), 15))
        )
        rows = (await db.execute(stmt)).all()
        return {
            "query": query,
            # 확장이 실제로 적용됐는지 관측 가능하게 노출 (미적용 시 None)
            "expanded_query": expanded,
            "sources_top3": _top_sources_from_fd(rows[0].full_data) if rows else [],
            "results": [
                {
                    "policy_id": r.policy_id,
                    "title": r.title,
                    "category": r.category,
                    "policy_summary": r.short_summary,
                    "matched_chunk_type": r.chunk_type,
                    "matched_content": r.content,
                    "last_verified": (r.full_data or {}).get("last_verified"),
                }
                for r in rows
            ],
        }
    return await _with_session(run)


# ─────────────────────────────────────────────────────────────
# 도구 #3
# ─────────────────────────────────────────────────────────────
async def tool_get_policy_details(policy_id: str) -> dict:
    """특정 정책의 전체 정보(지원 금액·신청 방법·출처)를 한 번에 반환합니다.

    Args:
        policy_id: 정책 ID (예: 'B001')
    """
    async def run(db: AsyncSession):
        p = (await db.execute(
            select(models.WelfarePolicy).where(models.WelfarePolicy.id == policy_id, models.WelfarePolicy.active.isnot(False))
        )).scalar_one_or_none()
        if not p:
            return {"error": f"정책 {policy_id} 없음"}
        fd = p.full_data or {}
        sources_top3 = (fd.get("sources") or [])[:3]
        return {
            "policy_id": p.id,
            "title": p.title,
            "summary": p.short_summary,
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
        }
    return await _with_session(run)


# ─────────────────────────────────────────────────────────────
# 도구 #4
# ─────────────────────────────────────────────────────────────
async def tool_check_eligibility_criteria(policy_id: str) -> dict:
    """특정 정책의 자격 요건을 구조화 메타와 본문 청크로 동시에 반환.

    Args:
        policy_id: 정책 ID (예: 'B001')
    """
    async def run(db: AsyncSession):
        p = (await db.execute(
            select(models.WelfarePolicy).where(models.WelfarePolicy.id == policy_id, models.WelfarePolicy.active.isnot(False))
        )).scalar_one_or_none()
        if not p:
            return {"error": f"정책 {policy_id} 없음"}
        chunks = (await db.execute(
            select(models.PolicyChunk.content)
            .where(models.PolicyChunk.policy_id == policy_id)
            .where(models.PolicyChunk.chunk_type == "eligibility")
        )).scalars().all()
        fd = p.full_data or {}
        return {
            "policy_id": policy_id,
            "title": p.title,
            "structured": {
                "severity_levels": p.severity_levels or [],
                "has_companion_benefit": p.has_companion_benefit,
                "has_income_criteria": p.has_income_criteria,
                "age_min": p.age_min,
                "age_max": p.age_max,
                "income_criteria": (fd.get("eligibility") or {}).get("income_criteria"),
            "last_verified": fd.get("last_verified"),
                "residency_criteria": (fd.get("eligibility") or {}).get("residency_criteria"),
            },
            "eligibility_details": "\n\n".join(chunks) if chunks else "자격 요건 상세 청크 없음.",
        }
    return await _with_session(run)


# ─────────────────────────────────────────────────────────────
# 도구 #5 (벡터 검색)
# ─────────────────────────────────────────────────────────────
async def tool_find_operating_agencies(query: str, limit: int = 3, *, embed_fn) -> dict:
    """지역명·기관명 관련 자연어 질문으로 운영기관·연락처 청크를 찾습니다.

    Args:
        query: 자연어 질문 (예: '부산에서 어디서 신청해요?')
        limit: 반환 개수
        embed_fn: 임베딩 함수
    """
    try:
        qvec = await asyncio.to_thread(embed_fn, query)
    except Exception as e:
        logger.warning("임베딩 실패 — 기관 키워드 텍스트 검색 폴백: %s", str(e)[:120])
        return await _keyword_text_search(query, limit)

    async def run(db: AsyncSession):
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
            .limit(min(max(limit, 1), 10))
        )
        rows = (await db.execute(stmt)).all()
        return {
            "query": query,
            "results": [
                {
                    "policy_id": r.policy_id,
                    "policy_title": r.title,
                    "chunk_type": r.chunk_type,
                    "agency_info": r.content,
                    "metadata": r.metadata_,
                }
                for r in rows
            ],
        }
    return await _with_session(run)


# ─────────────────────────────────────────────────────────────
# 도구 #6~8 — 이동경로·무장애 관광 (02-IITP-DABT-Route 연동)
# 경로/관광은 별도 API 서비스가 담당한다. 이 비서는 호출만 하고,
# 실패해도 정책 상담이 멈추지 않도록 오류를 값으로 돌려준다.
# ─────────────────────────────────────────────────────────────
import route_client
import kakao_local  # 기관명·주소 폴백 (v1.42.0)


def _fac_labels(facilities: dict) -> list:
    """01 통합DB `poi_tour_bf_facility` 실제 컬럼명 기준 (2026-07-13 실측)."""
    label = {
        "toilet_yn": "장애인 화장실",
        "elevator_yn": "엘리베이터",
        "parking_yn": "장애인 주차장",
        "slope_yn": "경사로",
        "subway_yn": "지하철 접근",
        "bus_stop_yn": "버스정류장 접근",
        "wheelchair_rent_yn": "휠체어 대여",
        "tactile_map_yn": "촉지도",
        "audio_guide_yn": "오디오 가이드",
        "nursing_room_yn": "수유실",
        "accessible_room_yn": "무장애 객실",
        "stroller_rent_yn": "유아차 대여",
    }
    return [v for k, v in label.items() if (facilities or {}).get(k)]


# ── 장애 유형 값 정규화 (v2.26.0) ──
# 경로 서비스의 관광지 추천은 정해진 유형 이름만 안다. 모르는 이름이 하나라도 섞이면 조건이 비어
# 추천이 0건이 된다 — 음성 모델이 "지체장애/휠체어"처럼 여러 유형을 한 값으로 넘기거나
# "wheelchair" 같은 다른 표기를 넘겨 실제로 0건이 나왔다(현장 실증 2026-10-22, 리허설 2026-10-16).
# 여기서 받은 값을 쪼개고(빗금·쉼표·가운뎃점) 아는 이름으로 바꾼다. 모르는 값은 버린다.
DISABILITY_TYPES = ("지체장애", "휠체어", "시각장애", "청각장애", "영유아동반")
_DISABILITY_ALIASES = {
    # 지체·휠체어 — 휠체어 이용자의 관광지 조건은 '지체장애'(화장실·승강기·주차·경사로·휠체어 대여)가 기준
    "지체장애": "지체장애", "지체": "지체장애", "지체장애인": "지체장애", "physical": "지체장애",
    "휠체어": "휠체어", "wheelchair": "휠체어", "전동휠체어": "휠체어", "수동휠체어": "휠체어",
    "휠체어이용자": "휠체어", "전동": "휠체어", "수동": "휠체어",
    "wheelchair_electric": "휠체어", "wheelchair_manual": "휠체어",
    "시각장애": "시각장애", "시각": "시각장애", "시각장애인": "시각장애", "visual": "시각장애", "blind": "시각장애",
    "청각장애": "청각장애", "청각": "청각장애", "청각장애인": "청각장애", "hearing": "청각장애", "deaf": "청각장애",
    "영유아동반": "영유아동반", "영유아": "영유아동반", "유아동반": "영유아동반", "유아동행": "영유아동반",
    "유모차": "영유아동반", "유아차": "영유아동반", "infant": "영유아동반", "stroller": "영유아동반",
}
# 공백은 먼저 한 칸으로 줄인 뒤 나눈다 — "\s+및\s+" 처럼 공백 반복을 정규식 안에 두면 공백이 길게 이어진
# 입력에서 시작 위치마다 공백 끝까지 다시 훑어 처리 시간이 공백 길이의 제곱으로 는다.
_SPACE_RUN_RE = re.compile(r"\s+")
_DISABILITY_SPLIT_RE = re.compile(r"[/,·ㆍ、|&+]+| 및 | and ", re.IGNORECASE)
# 구분자 없이 이어 온 값("시각장애와 청각장애")에서 찾을 낱말 — 긴 것부터 본다
_DISABILITY_KEYWORDS = (("휠체어", "휠체어"), ("지체", "지체장애"), ("시각", "시각장애"), ("청각", "청각장애"),
                        ("영유아", "영유아동반"), ("유모차", "영유아동반"), ("유아", "영유아동반"))


def normalize_disabilities(values) -> list:
    """장애 유형 값을 경로 서비스가 아는 이름 목록으로 바꾼다.

    values: 문자열 하나 또는 목록(음성 모델·화면이 넘긴 그대로).
    반환: DISABILITY_TYPES 안의 이름만, 받은 순서대로, 중복 없이. 알아볼 값이 하나도 없으면
    ["지체장애"](이 서비스의 기본 이용자 = 휠체어 이용자).
    """
    if values is None:
        values = []
    elif isinstance(values, str):
        values = [values]
    out = []
    for v in values:
        for tok in _DISABILITY_SPLIT_RE.split(_SPACE_RUN_RE.sub(" ", str(v or ""))):
            key = tok.strip().lower().replace(" ", "")
            name = _DISABILITY_ALIASES.get(key)
            if name:
                if name not in out:
                    out.append(name)
                continue
            # 별칭에 없는 값 — 안에 든 낱말로 찾는다("시각장애와청각장애" → 시각장애, 청각장애)
            for kw, kname in _DISABILITY_KEYWORDS:
                if kw in key and kname not in out:
                    out.append(kname)
    return out or ["지체장애"]


# 실내 시설로 보는 이름 (v2.29.0) — 관광지 자료에 실내·실외 구분이 없어 시설 이름으로 고른다.
# 공원·하천·거리·운동장은 '실내'가 이름에 함께 있을 때만(예: 종합운동장(실내·외수영장)) 실내로 본다.
_INDOOR_RE = re.compile(r"박물관|미술관|전시|기념관|과학관|도서관|문화원|문화센터|문화회관|예술회관|아트센터|아트홀|"
                        r"공연장|극장|체육관|빙상장|수영장|실내|파빌리온|체험관|백화점|쇼핑")


def is_indoor_name(name: str) -> bool:
    return bool(_INDOOR_RE.search(name or ""))


# 장소 찾기 결과는 한 곳씩 (v2.29.4) — 한 번에 여러 곳을 들으면 이동 중에 기억하기 어렵다
_ONE_AT_A_TIME = ("나머지 곳은 먼저 말하지 마세요. 사용자가 '다른 곳', '또 있어?'처럼 물으면 도구를 다시 부르지 말고 "
                  "이 목록의 다음 항목 하나만 같은 방식으로 말하세요. 목록을 다 말했으면 더 넓게 찾아볼지 물으세요. "
                  "다음 곳도 한두 문장으로만 말하고 '더 안내해 드릴까요?'처럼 되묻지 마세요 — 원하면 사용자가 먼저 묻습니다. "
                  "화면 카드의 '여기로 안내'는 사용자가 가는 길을 물을 때만 말하세요. ")

# 시각을 오전·오후로 (v2.29.4) — "08:00~23:00" 을 그대로 주면 "팔시부터 이십삼시까지"로 읽는다
_CLOCK_RE = re.compile(r"(?<!\d)([01]?\d|2[0-4])\s*:\s*([0-5]\d)(?!\d)")
_ALLDAY_RE = re.compile(r"^\s*0?0\s*:\s*00\s*[~\-–]\s*(24\s*:\s*00|23\s*:\s*59)\s*$")


def ko_clock(h: int, mi: int = 0) -> str:
    if h in (0, 24):
        lab = "밤 12시"
    elif h == 12:
        lab = "낮 12시"
    elif h < 12:
        lab = "오전 %d시" % h
    else:
        lab = "오후 %d시" % (h - 12)
    return lab + (" %d분" % mi if mi else "")


def ko_clock_text(s) -> Optional[str]:
    """운영·개방 시간 문자열의 HH:MM 을 말하기 좋은 오전·오후 표현으로. 시각이 없으면 원문 그대로."""
    if not isinstance(s, str) or not s.strip():
        return s if isinstance(s, str) else None
    if _ALLDAY_RE.match(s):
        return "24시간"
    out = _CLOCK_RE.sub(lambda m: ko_clock(int(m.group(1)), int(m.group(2))), s)
    # "오전 8시~오후 11시" → "오전 8시부터 오후 11시까지"
    out = re.sub(r"((?:오전|오후|낮|밤) \d+시(?: \d+분)?)\s*[~\-–]\s*((?:오전|오후|낮|밤) \d+시(?: \d+분)?)",
                 r"\1부터 \2까지", out)
    return out


async def tool_find_bf_tour_spots(disabilities=None, sigungu: str = "안양",
                                  topk: int = 10,
                                  origin_lat: float = None, origin_lng: float = None,
                                  offset: int = 0, indoor: bool = False) -> dict:
    """장애 유형별 무장애 관광지 추천.

    origin_lat/lng 를 주면 02 route-api 가 거리 오름차순으로 정렬하고
    offset 페이징(total/has_more)을 지원한다 — 프런트 무한스크롤용.
    indoor=True 이면 실내 시설만 고른다(비·추위·더위 — v2.29.0). 이때는 한 번에 받아 거르고 페이징하지 않는다.
    """
    indoor = indoor is True or str(indoor).lower() in ("true", "1", "yes")
    try:
        topk = max(1, min(int(topk or 10), 50))
    except (TypeError, ValueError):
        topk = 10
    data = await route_client.tour_recommend(
        normalize_disabilities(disabilities), sigungu=sigungu, topk=50 if indoor else topk,
        origin_lat=origin_lat, origin_lng=origin_lng, offset=0 if indoor else offset,
    )
    if data.get("status") == "error":
        return data
    if indoor:
        data = dict(data)
        picked = [it for it in (data.get("items") or []) if is_indoor_name(it.get("name"))][:topk]
        data.update({"items": picked, "total": len(picked), "has_more": False})
        offset = 0

    items = []
    for it in data.get("items", []):
        items.append({
            "poi_id": it.get("poi_id"),
            "name": it.get("name"),
            "addr": it.get("addr"),
            # 지도 태그(핀) 표시용 좌표 — 목록 응답에 반드시 포함한다
            "lat": it.get("lat"),
            "lng": it.get("lng"),
            "distance_m": it.get("distance_m"),
            "facilities": _fac_labels(it.get("facilities")),
            "score": it.get("score"),
            "category": it.get("category_label") or it.get("category"),
            # 1 = 무장애 충족도 상위 등급(먼저 나열), 2 = 그 밖 — 등급 안에서 거리순 (02 v1.27.0)
            "tier": it.get("tier"),
        })
    total = data.get("total", len(items))
    return {
        "status": "success",
        "tool_name": "find_bf_tour_spots",
        "count": len(items),
        "total": total,
        "offset": offset,
        "has_more": data.get("has_more", offset + len(items) < total),
        "results": items,
        "indoor_only": indoor,
        "ui_action": {"action": "show_tour_spots", "items": items},
        "ai_instruction": (
            ("실내 시설만 시설 이름으로 골랐습니다. " if indoor else "")
            + "맨 앞의 한 곳만 이름과 대표 편의시설 위주로 짧게 안내하세요. " + _ONE_AT_A_TIME + "목록은 무장애 편의시설을 "
            "많이 갖춘 곳(tier 1)을 먼저, 같은 등급 안에서는 가까운 순으로 정렬돼 있습니다. "
            "화면에 지도와 목록이 함께 표시되므로 전부 나열하지 마세요. "
            + ("결과가 없으면 실내 관광지를 찾지 못했다고 말하고, 도서관·체육관은 find_culture_sports 로 "
               "찾을 수 있다고 제안하세요." if indoor else
               "결과가 없으면 데이터가 아직 준비되지 않았다고 솔직히 말하세요.")
        ),
    }


# 안양 소재 지하철역 7곳 — {역명: (호선, 위도, 경도)}
# 경로 안내가 가능한 지역 — 안내문이 "장애"가 아니라 "범위"를 말하도록 한다
SERVICE_AREA = route_client.SERVICE_AREA

_ANYANG_STATIONS = {
    "안양":   ("1호선", 37.4016302, 126.9228826),
    "명학":   ("1호선", 37.3843939, 126.9356089),
    "석수":   ("1호선", 37.4351332, 126.9023059),
    "관악":   ("1호선", 37.4187236, 126.9091539),
    "범계":   ("4호선", 37.3899129, 126.95091),
    "평촌":   ("4호선", 37.394288,  126.9638795),
    "인덕원": ("4호선", 37.4016323, 126.9769656),
}


# 역 이름 뒤에 붙는 '역 안' 낱말 (v2.32.0) — 출구 번호("1번 출구")는 넣지 않는다. 출구를 말하면 그 출구 자체가 목적지다.
_STATION_PLACE_RE = re.compile(
    r"^(?P<name>.+?)(?:지하철)?역(?:맞이방|대합실|역사|역안|안쪽|안|내부|개찰구|승강장|타는곳|엘리베이터|승강기)?$")


# checked 는 "범위를 받아 캐시했다"는 뜻이다 — 조회에 성공했을 때만 True 가 된다.
# retry_at 은 조회 실패 뒤 다음 조회를 허용하는 시각(time.monotonic 기준)이다.
_SERVICE_BBOX = {"value": None, "checked": False, "retry_at": 0.0}

# 범위 조회 실패 뒤 다시 조회하기까지의 간격(초).
# 근거: 경로 클라이언트의 서킷이 연속 실패 뒤 30초 동안 호출을 막으므로, 그보다 짧게
# 재시도해도 같은 실패만 돌아온다. 반대로 더 길게 잡으면 경로 서비스가 복구된 뒤에도
# 범위 판정이 꺼진 채로 남는 시간이 길어진다.
_SERVICE_BBOX_RETRY_SEC = 30.0


async def _service_bbox() -> Optional[dict]:
    """경로 서비스의 실제 공간 범위(보행망 bbox). 조회에 성공한 값만 캐시한다.

    "지역 밖"이라는 안내는 이 범위로만 판정한다 — 이름을 못 찾은 것과 범위를
    벗어난 것은 다른 사유이고, 이용자에게 다르게 들려야 한다.

    조회 실패(경로 서비스 미기동·타임아웃·오류 응답)를 캐시하면 프로세스가 다시 뜰
    때까지 범위 판정이 꺼지고, 범위 밖 장소가 경로 API 까지 넘어가 다른 사유로
    안내된다. 그래서 실패는 캐시하지 않고 _SERVICE_BBOX_RETRY_SEC 뒤에 다시 조회한다.
    그 사이의 호출은 경로 서비스를 다시 부르지 않고 None 을 돌려준다(요청마다 지연이
    쌓이지 않게).

    반환: {"min_lat","max_lat","min_lng","max_lng"} 또는 None(아직 범위를 모름 —
    호출부는 None 이면 '밖'이라고 단정하지 않는다).
    """
    if _SERVICE_BBOX["checked"]:
        return _SERVICE_BBOX["value"]
    now = time.monotonic()
    if now < _SERVICE_BBOX.get("retry_at", 0.0):
        return None
    try:
        meta = await route_client.meta_network()
        bb = (meta or {}).get("bbox") or {}
        if bb.get("min_lat") is not None:
            _SERVICE_BBOX["value"] = bb
            _SERVICE_BBOX["checked"] = True
            return bb
        # 예외 없이 돌아왔지만 범위가 없다 — 경로 클라이언트는 실패를 오류 값으로 돌려준다
        logger.warning("서비스 범위를 받지 못함 — %.0f초 뒤 다시 조회한다", _SERVICE_BBOX_RETRY_SEC)
    except Exception:
        logger.exception("서비스 범위 조회 실패 — %.0f초 뒤 다시 조회한다", _SERVICE_BBOX_RETRY_SEC)
    _SERVICE_BBOX["retry_at"] = now + _SERVICE_BBOX_RETRY_SEC
    return None


async def _outside_place(hit: dict) -> bool:
    """해석된 장소가 서비스 범위 밖인지 — 검색이 알려준 판정을 우선한다."""
    if hit.get("in_service_area") is False:
        return True
    return await _outside_service_area(hit["lat"], hit["lng"])


async def _outside_service_area(lat: float, lng: float) -> bool:
    """좌표가 서비스 범위 밖인지. 범위를 모르면 '밖'이라고 단정하지 않는다."""
    bb = await _service_bbox()
    if not bb:
        return False
    return not (bb["min_lat"] <= lat <= bb["max_lat"]
                and bb["min_lng"] <= lng <= bb["max_lng"])


def _search_hit(found: dict, q: str) -> Optional[dict]:
    """`/poi/search` 응답의 첫 유효 항목을 해석 결과로 바꾼다.

    ``in_service_area`` 는 그대로 실어 보낸다 — 호출부가 "찾지 못함"과 "범위 밖"을
    구분해 답하는 근거다.
    """
    for it in ((found or {}).get("items") or []):
        if it.get("lat") is None or it.get("lng") is None:
            continue
        kind = it.get("type") or "building"
        out = {"lat": float(it["lat"]), "lng": float(it["lng"]),
               "label": it.get("name") or q,
               "kind": "tour" if kind == "tour" else (
                   "station" if kind == "transit_station" else "building"),
               "in_service_area": it.get("in_service_area", True)}
        if kind == "tour" and it.get("poi_id"):
            out["poi_id"] = str(it["poi_id"])
        return out
    return None


def _kakao_hit(it: dict) -> dict:
    """카카오 로컬 항목 → 해석 결과. 주소 검색 결과는 건물명이 없으면 주소가 이름이 된다."""
    return {"lat": float(it["lat"]), "lng": float(it["lng"]),
            "label": it.get("name") or it.get("addr") or "",
            "kind": "building", "addr": it.get("addr") or "",
            "in_service_area": bool(it.get("in_service_area", True)),
            "source": it.get("source")}


async def _resolve_place(place: str) -> Optional[dict]:
    """말로 지정한 장소 이름을 좌표로 해석한다.

    (1) 안양 지하철역 정적 매핑 (2) 02 `/poi/search`(관광지·역·건물) (2') 카카오 로컬
    (기관명·상호·도로명주소) (3) 무장애 관광지 이름

    (2)가 없던 동안 해석 가능한 장소는 지하철역 7곳과 무장애 관광지뿐이었다. 그래서
    안양시청·복지관·도서관처럼 서비스 지역 한복판에 있는 시설조차 좌표를 얻지 못해
    "지역 밖"으로 잘못 안내됐다. 02 v1.18.0 의 건물 이름 인덱스가 그 공백을 메웠지만,
    그 인덱스는 OSM 건물 이름이라 "국민건강보험공단 안양지사" 같은 기관명·상호나
    "관평로 182" 같은 도로명주소는 여전히 못 찾았다(2026-09-02 미답변 로그 7건). 화면의
    장소 검색창에는 v1.38.0 부터 카카오 장소검색(JS SDK)이 폴백으로 붙어 있었으므로,
    같은 출처(카카오 로컬 REST)를 음성 도구 경로에도 붙인다 — 키가 없으면 건너뛴다.

    반환: {"lat","lng","label","kind"(station|tour|building), "poi_id"?, "addr"?}
    """
    q = (place or "").strip()
    if not q:
        return None
    # (1) 지하철역 — 역명은 '역' 접미사를 떼고 비교.
    #     역 접근성 테이블(poi_station_access_status)은 이동편의 DB(iitp_db) 소속이라
    #     이 백엔드의 정책 DB 세션으로는 조회할 수 없어, 변동 없는 안양 소재 7역을
    #     정적 매핑으로 둔다 (좌표 출처: iitp_db poi_station_access_status, 2026-07-14).
    #     "명학역 맞이방"·"명학역 안"처럼 역 안을 가리키는 낱말이 붙어도 그 역이다(v2.32.0) — 전에는 이 매핑을
    #     지나쳐 이름 검색으로 넘어갔고, "명학역 맞이방"이 안양역 스마트도서관(2.9km)으로 잡혔다(2026-11-13 확인).
    stn = re.sub(r"\s+", "", q)
    m = _STATION_PLACE_RE.match(stn)
    key = m.group("name") if m else stn
    hit = _ANYANG_STATIONS.get(key)
    if hit:
        return {"lat": hit[1], "lng": hit[2], "kind": "station", "station": key,
                "label": "%s역(%s)" % (key, hit[0])}

    # (2) 장소 이름 검색 — 관광지·역·건물을 한 번에 본다
    try:
        found = await route_client.poi_search(q, sigungu="안양", limit=5)
        hit = _search_hit(found, q)
        if hit is not None:
            return hit
    except Exception:
        logger.exception("장소 검색 실패: %s", q)

    # (2') 카카오 로컬 — 기관명·상호·도로명주소. 서비스 지역 안의 결과만 여기서 쓴다.
    kakao_outside = None
    try:
        khits = await kakao_local.search(q, bbox=await _service_bbox(), limit=5)
        for it in khits:
            if it.get("in_service_area"):
                return _kakao_hit(it)
        if khits:
            kakao_outside = khits[0]
    except Exception:
        logger.exception("카카오 로컬 검색 실패: %s", q)

    try:
        # 범위 안에서 못 찾았다 — 범위를 넓혀 한 번 더 본다. 찾히면 "밖이라서 안 된다"고
        # 정확히 말할 수 있고, 그래도 없으면 "이름을 못 찾았다"가 사실 그대로가 된다.
        wide = await route_client.poi_search(q, sigungu="", limit=5, include_outside=True)
        hit = _search_hit(wide, q)
        if hit is not None:
            return hit
    except Exception:
        logger.exception("장소 검색 실패: %s", q)
    if kakao_outside is not None:
        # 카카오는 찾았지만 서비스 지역 밖 — "범위 밖" 안내의 근거로 돌려준다
        return _kakao_hit(kakao_outside)

    # (3) 폴백 — 02 가 구버전이라 /poi/search 가 없을 때도 기존 동작은 유지한다
    try:
        data = await route_client.tour_spots(sigungu="안양", limit=60)
        for it in (data.get("items") or []):
            nm = (it.get("name") or "").strip()
            if nm and (q in nm or nm in q) and it.get("lat") is not None:
                return {"lat": float(it["lat"]), "lng": float(it["lng"]),
                        "label": nm, "kind": "tour", "poi_id": it.get("poi_id")}
    except Exception:
        logger.exception("장소 POI 해석 실패: %s", q)
    return None


def _route_unavailable_ui(reason: str, kind: str, place: str) -> dict:
    """화면에도 같은 사실을 알린다.

    실패는 말로만 전해지고 화면은 그대로였다 — 이전 경로가 지도와 시트에 남아 있는
    채로 "안내할 수 없다"고 말하니, 이용자에게는 말과 화면이 어긋나 보였다.
    """
    return {"action": "route_unavailable", "reason": reason,
            "kind": kind, "place": place, "service_area": SERVICE_AREA}


_ROUTE_TOOL = "plan_accessible_route"


def _place_not_found(kind: str, place: str, tool_name: str = _ROUTE_TOOL) -> dict:
    """이름으로 장소를 찾지 못함 — 서비스 범위와는 무관한 사유다.

    tool_name 이 경로 도구(기본값)면 종전 그대로 화면에 route_unavailable 을 알린다.
    그 밖의 도구(화장실·긴급지원·식당·주변 정류장·버스 도착)는 기준 장소 이름을 못
    찾았을 뿐 경로와 무관하므로 ui_action 을 싣지 않는다 — route_unavailable 은 화면에
    그려진 경로를 지우는 신호라, 안내 중에 "○○ 근처 화장실"을 물었다가 이름을 못
    찾으면 진행 중이던 경로가 화면에서 사라진다.
    """
    if tool_name != _ROUTE_TOOL:
        return {
            "status": "place_not_found",
            "tool_name": tool_name,
            "service_area": SERVICE_AREA,
            "kind": kind,
            "place": place,
            "message": "%s '%s'의 위치를 찾지 못했습니다" % (kind, place),
            "ai_instruction": (
                "말씀하신 %s '%s'의 위치를 찾지 못했다고 안내하세요. %s 밖이라고 말하지 "
                "마세요 — 범위 문제가 아니라 그 이름을 찾지 못한 것입니다. 조금 더 정확한 "
                "이름(예: '안양역', '안양시청')을 말씀해 주시거나, 현재 위치 기준으로 찾아볼지 "
                "여쭤 보세요. 서비스 장애나 일시적인 오류라고 말하지 말고, 위치나 결과를 "
                "추측하지 마세요. 진행 중인 길안내가 있다면 그 안내는 그대로 계속됩니다."
                % (kind, place, SERVICE_AREA)
            ),
        }
    return {
        "status": "place_not_found",
        "tool_name": "plan_accessible_route",
        "service_area": SERVICE_AREA,
        "kind": kind,
        "place": place,
        "message": "%s '%s'의 위치를 찾지 못했습니다" % (kind, place),
        "ui_action": _route_unavailable_ui("place_not_found", kind, place),
        "ai_instruction": (
            "말씀하신 %s '%s'의 위치를 찾지 못했다고 안내하세요. %s 밖이라고 말하지 "
            "마세요 — 범위 문제가 아니라 그 이름을 찾지 못한 것입니다. 조금 더 정확한 "
            "이름(예: '안양시청', '안양시노인종합복지관')을 말씀해 주시거나, 이동·관광 "
            "화면 지도에서 그 지점을 직접 눌러 지정해 달라고 요청하세요. 다만 이용자가 말한 곳이 "
            "다른 시·도(예: 서울)임이 발화 자체로 분명하다면, 아직 %s 안에서만 안내할 수 있다는 "
            "점을 함께 알려도 됩니다 — 도구가 못 찾았다는 이유만으로 범위 밖이라고 단정하지는 "
            "마세요. 서비스 장애나 일시적인 오류라고 말하지 말고, 좌표나 경로를 추측하지 마세요."
            % (kind, place, SERVICE_AREA, SERVICE_AREA)
        ),
    }


def _out_of_service_area(kind: str, place: str, tool_name: str = _ROUTE_TOOL) -> dict:
    """좌표는 찾았지만 경로를 만들 수 있는 범위 밖 — 기능 범위임을 분명히 한다.

    tool_name 이 경로 도구가 아니면(_place_not_found 와 같은 이유로) ui_action 없이
    "주변 조회는 서비스 지역 안에서만 된다"는 안내만 돌려준다.
    """
    if tool_name != _ROUTE_TOOL:
        return {
            "status": "out_of_service_area",
            "tool_name": tool_name,
            "service_area": SERVICE_AREA,
            "kind": kind,
            "place": place,
            "message": "%s '%s'는 안내가 가능한 지역(%s) 밖입니다"
                       % (kind, place, SERVICE_AREA),
            "ai_instruction": (
                "말씀하신 %s '%s'는 찾았지만 안내가 가능한 지역(%s) 밖이라 그 주변은 "
                "조회할 수 없다고 정확히 안내하세요. 현재 주변 시설·정류장 안내는 %s 안에서만 "
                "가능하다는 점을 밝히고, %s 안의 장소를 말씀해 달라고 요청하세요. 서비스 "
                "장애나 일시적인 오류라고 말하지 말고, 결과를 추측하지 마세요. 진행 중인 "
                "길안내가 있다면 그 안내는 그대로 계속됩니다."
                % (kind, place, SERVICE_AREA, SERVICE_AREA, SERVICE_AREA)
            ),
        }
    return {
        "status": "out_of_service_area",
        "tool_name": "plan_accessible_route",
        "service_area": SERVICE_AREA,
        "kind": kind,
        "place": place,
        "message": "%s '%s'는 경로 안내가 가능한 지역(%s) 밖입니다"
                   % (kind, place, SERVICE_AREA),
        "ui_action": _route_unavailable_ui("out_of_service_area", kind, place),
        "ai_instruction": (
            "말씀하신 %s '%s'는 찾았지만 경로 안내가 가능한 지역(%s) 밖이라 길을 안내할 수 "
            "없다고 정확히 안내하세요. 현재 경로 안내는 %s 안에서만 가능하다는 점을 분명히 "
            "밝히고, %s 안의 장소를 말씀해 달라고 요청하세요. 서비스 장애나 일시적인 "
            "오류라고 말하지 말고, 경로를 추측하지 마세요."
            % (kind, place, SERVICE_AREA, SERVICE_AREA, SERVICE_AREA)
        ),
    }


AUTO_TRANSIT_MIN_M = 700     # 도보 경로가 이 거리 미만이면 자동 모드는 대중교통을 찾지 않고 도보를 쓴다

# ── 자동 추천 비교 (v2.20.0) ─────────────────────────────────────────────
# 종전(v1.32.0~v2.19.1): 도보 경로가 700m 이상이면 버스+지하철 경로로 '무조건' 바꿨다(리프트 승강장 예외만).
# 2026-10-22 실증 1-A 에서 도보 1.3km 대신 마을버스 순환 노선 58정거장·총 20km 경로가 기본으로 나왔다
# (02 쪽 계산 결함은 02 v1.43.0 에서 따로 고침). 이제 도보와 대중교통 후보를 모두 만들어 비교한다.
#
#   1) 후보: 도보(항상) + AUTO_TRANSIT_MODES 의 대중교통 방식(도보가 AUTO_TRANSIT_MIN_M 이상일 때 동시에 요청).
#      v2.36.0 부터 기본은 도보+지하철 하나 — 아래 AUTO_TRANSIT_MODES 참조. 같은 실제 방식(legs 기준)이 겹치면 하나만 쓴다.
#   2) 제외: ① 오류·경로 없음 ② 총거리가 도보 거리의 AUTO_TRANSIT_MAX_DIST_RATIO 배 초과(상식 밖 우회)
#      ③ 리프트만 있는 승강장을 거치면서 덜 걷는 이득이 감점 이하(_lift_only_keeps_walk, 종전 규칙)
#   3) 점수 = (예상 소요시간 + 대중교통 구간당 AUTO_TRANSIT_LEG_OVERHEAD_SEC) × 방식 가중치. 가장 낮은 후보 채택.
#      방식 가중치는 사용자 지정 우선순위(2026-10-23): 도보 > 도보+지하철 > 도보+버스 > 도보+버스+지하철.
#      휠체어 이용자에게 탈것이 하나 늘 때마다 승하차·대기·환승 부담이 커지므로 같은 시간이면 앞 순위를 고른다.
#      예) 도보 24분 vs 버스 경로 15분+3분 → 도보 24 vs 버스 18×1.30=23.4 → 버스(시간 차가 충분할 때만 넘어간다)
#   4) 동점이면 우선순위가 앞선 방식.
AUTO_MODE_WEIGHT = {
    "walk": 1.00,             # 1순위 도보
    "walk_subway": 1.15,      # 2순위 도보+지하철
    "walk_bus": 1.30,         # 3순위 도보+버스
    "walk_bus_subway": 1.45,  # 4순위 도보+버스+지하철
}
AUTO_MODE_ORDER = ("walk", "walk_subway", "walk_bus", "walk_bus_subway")

# 자동 추천이 도보와 함께 계산해 비교할 대중교통 방식 (v2.36.0)
# 버스가 들어간 방식(walk_bus·walk_bus_subway)은 경로 서비스가 후보 정류장마다 버스 실시간 도착정보를
# 외부 API 로 조회하므로 계산이 길다. 세 방식을 동시에 요청하면 경로 서비스가 차례로 처리해
# 자동 추천 응답이 3~4초까지 늘었다(2026-11-26 실증, 같은 요청을 하나씩 보내면 각 1초 안팎).
# 그래서 자동 추천은 도보+지하철만 함께 계산하고, 버스 경로는 이용자가 이동 방식 카드(도보+버스·버스+지하철)를
# 고르거나 말로 "버스로" 요청할 때 그 방식으로 따로 계산한다. 비교 규칙(점수·가중치·제외 조건)은 그대로다.
# 운영 설정 AUTO_TRANSIT_MODES(쉼표 구분)로 바꿀 수 있다 — 예: "walk_subway,walk_bus,walk_bus_subway" 면 종전 동작.
AUTO_TRANSIT_ALLOWED = ("walk_subway", "walk_bus", "walk_bus_subway")
AUTO_TRANSIT_DEFAULT = ("walk_subway",)


def _parse_auto_transit_modes(raw) -> tuple:
    """AUTO_TRANSIT_MODES 설정값을 방식 목록으로. 알 수 없는 값은 버리고, 남는 것이 없으면 기본값."""
    out = []
    for tok in (raw or "").split(","):
        m = tok.strip().lower()
        if m in AUTO_TRANSIT_ALLOWED and m not in out:
            out.append(m)
    return tuple(out) or AUTO_TRANSIT_DEFAULT


AUTO_TRANSIT_MODES = _parse_auto_transit_modes(os.environ.get("AUTO_TRANSIT_MODES", ""))
# 대중교통 구간당 더하는 시간(초) — 02 의 예상 소요시간은 정거장 수 기반이라 휠체어 승하차(리프트·경사판)·
# 정류장/승강장 이동 시간이 빠져 있다. 저상버스 대기(실시간)는 02 가 이미 더하므로 여기서는 승하차만 본다.
AUTO_TRANSIT_LEG_OVERHEAD_SEC = 180
# 대중교통 총거리가 도보 거리의 이 배수를 넘으면 후보에서 뺀다(02 이상치 점검과 별개인 12 쪽 안전장치)
AUTO_TRANSIT_MAX_DIST_RATIO = 3.0


def _route_summary(data: dict) -> dict:
    return ((data.get("routes") or [{}])[0] or {}).get("summary") or {}


def _auto_score(data: dict, mode: str):
    """자동 추천 점수(초 단위, 낮을수록 좋음)와 계산 근거. 소요시간을 모르면 (None, ...)."""
    summ = _route_summary(data)
    dur = summ.get("duration_sec")
    if not isinstance(dur, (int, float)) or dur <= 0:
        return None, {}
    legs = ((data.get("routes") or [{}])[0] or {}).get("legs") or []
    n_transit = sum(1 for l in legs if isinstance(l, dict) and l.get("kind") in ("bus", "subway"))
    eff = float(dur) + AUTO_TRANSIT_LEG_OVERHEAD_SEC * n_transit
    w = AUTO_MODE_WEIGHT.get(mode, 1.5)
    return eff * w, {"duration_sec": round(float(dur)), "overhead_sec": AUTO_TRANSIT_LEG_OVERHEAD_SEC * n_transit,
                     "weight": w}


async def _auto_pick(origin_pt, dest, profile, low_floor, walk_data, dest_station=None):
    """자동 추천 — 도보와 대중교통 후보를 비교해 하나를 고른다(v2.20.0, 위 설명 참조).

    반환: (선택된 경로 응답, 실제 방식, 리프트 때문에 버린 후보의 경고 문장들 또는 None, 비교 기록 목록)
    """
    walk_m = _route_summary(walk_data).get("total_distance_m") or 0
    compare = []
    ws, wbasis = _auto_score(walk_data, "walk")
    cands = [("walk", walk_data, ws if ws is not None else 0.0)]
    compare.append(dict({"mode": "walk", "distance_m": walk_m, "score": round(ws or 0), "status": "후보"}, **wbasis))
    if walk_m < AUTO_TRANSIT_MIN_M:
        return walk_data, "walk", None, compare
    req_modes = tuple(AUTO_TRANSIT_MODES)      # v2.36.0 — 기본은 도보+지하철만(버스 경로는 고를 때 계산)
    # 목적지가 역이면 대중교통 후보도 그 역 출구에서 끝나게 한다(v2.34.0) — 역 대표점까지 걷는 후보와 비교하지 않는다
    st_kw = {"dest_station": dest_station} if dest_station else {}
    results = await asyncio.gather(*[
        route_client.plan_route(origin_pt, dest, profile=profile, mode=m, realtime=True, low_floor=low_floor, **st_kw)
        for m in req_modes], return_exceptions=True)
    lift_cautions = None
    seen = set()
    for req, res in zip(req_modes, results):
        if isinstance(res, Exception) or not isinstance(res, dict) or res.get("status") == "error" \
                or not (res.get("routes") or []):
            compare.append({"mode": req, "status": "경로 없음"})
            continue
        legs = (res["routes"][0] or {}).get("legs") or []
        actual = _mode_from_legs(legs, req)
        if actual == "walk" or actual in seen:
            continue                     # 대중교통 구간이 없거나 이미 본 방식 — 중복 비교하지 않는다
        seen.add(actual)
        dist = _route_summary(res).get("total_distance_m") or 0
        if walk_m and dist > AUTO_TRANSIT_MAX_DIST_RATIO * walk_m:
            compare.append({"mode": actual, "distance_m": dist, "status": "제외(우회 과다)"})
            continue
        if _lift_only_keeps_walk(walk_data, res):
            # 리프트만 있는 승강장을 거치고 덜 걷는 이득도 작다(종전 규칙) — 이 후보는 쓰지 않는다
            lift_cautions = lift_cautions or _platform_cautions(res)
            compare.append({"mode": actual, "distance_m": dist, "status": "제외(리프트 승강장)"})
            continue
        sc, basis = _auto_score(res, actual)
        if sc is None:
            compare.append({"mode": actual, "distance_m": dist, "status": "제외(소요시간 없음)"})
            continue
        cands.append((actual, res, sc))
        compare.append(dict({"mode": actual, "distance_m": dist, "score": round(sc), "status": "후보"}, **basis))
    best = min(cands, key=lambda c: (c[2], AUTO_MODE_ORDER.index(c[0]) if c[0] in AUTO_MODE_ORDER else 9))
    for c in compare:
        if c.get("mode") == best[0] and c.get("status") == "후보":
            c["status"] = "선택"
    kept = lift_cautions if best[0] == "walk" else None
    return best[1], best[0], kept, compare

# 리프트만 있는 승강장 감점의 기본값(m) — 경로 서비스 v1.35.0 의 LIFT_ONLY_PLATFORM_PENALTY_M 과 같다.
# 경로 응답에 summary.platform_access_penalty_m 이 있으면 그 값을 쓴다(감점 기준을 두 곳에서 따로 정하지
# 않기 위해). 이 상수는 값이 없고 경고만 있는 응답을 위한 대비다.
LIFT_ONLY_PENALTY_DEFAULT_M = 1500


def _platform_cautions(data: dict) -> list:
    """경로 응답에서 '리프트만 있는 승강장' 경고 문장을 모은다(경로 서비스 v1.35.0).

    출처는 두 곳이다 — 지하철 경로의 summary.platform_access(승차·하차 승강장),
    역 안 출발 경로의 station_start 스텝(내린 승강장). 같은 문장은 한 번만 넣는다.
    구버전 경로 서비스는 이 키들이 없으므로 빈 목록이 된다.
    """
    out = []
    if not isinstance(data, dict):
        return out
    primary = (data.get("routes") or [{}])[0] or {}
    summ = primary.get("summary") or {}
    for pa in summ.get("platform_access") or []:
        w = pa.get("warning") if isinstance(pa, dict) else None
        if w and w not in out:
            out.append(w)
    for st in (primary.get("steps") or [])[:1]:
        if isinstance(st, dict) and st.get("maneuver") == "station_start":
            for pa in st.get("platform_access") or []:
                w = pa.get("warning") if isinstance(pa, dict) else None
                if w and w not in out:
                    out.append(w)
    return out


def _lift_only_keeps_walk(walk_data: dict, transit_data: dict) -> bool:
    """자동 추천에서 대중교통 경로가 리프트만 있는 승강장을 거치면 도보를 유지할지 판정한다.

    대중교통으로 바꾸는 이득은 "덜 걷는 거리"다. 리프트만 있는 승강장은 그 이득을 깎는 부담
    (역무원 호출·대기, 리프트에 휠체어가 올라가지 못할 위험)이고, 경로 서비스는 이를 도보 m 로
    환산한 감점(summary.platform_access_penalty_m)으로 알려 준다. 덜 걷는 거리가 감점 이하이면
    도보가 더 낫다고 보고 도보를 유지한다.
      예) 도보 2,500m vs 지하철 경로 도보 1,310m + 감점 1,500m → 아끼는 1,190m < 1,500m → 도보 유지
    리프트 경고가 없는 대중교통 경로에는 영향이 없다(종전처럼 700m 이상이면 승격).
    """
    tsum = ((transit_data.get("routes") or [{}])[0] or {}).get("summary") or {}
    flags = [pa for pa in (tsum.get("platform_access") or []) if isinstance(pa, dict) and pa.get("warning")]
    if not flags:
        return False
    pen = tsum.get("platform_access_penalty_m")
    if not isinstance(pen, (int, float)) or pen <= 0:
        pen = LIFT_ONLY_PENALTY_DEFAULT_M * len(flags)
    wsum = ((walk_data.get("routes") or [{}])[0] or {}).get("summary") or {}
    walk_m = wsum.get("total_distance_m")
    if not isinstance(walk_m, (int, float)) or walk_m <= 0:
        return False          # 도보 거리를 모르면 비교할 수 없다 — 종전대로 승격(도보를 고집하지 않는다)
    transit_walk_m = tsum.get("walk_distance_m")
    if not isinstance(transit_walk_m, (int, float)):
        # 요약에 도보 합계가 없는 응답 — 도보 구간(legs)의 거리를 더해 쓴다
        legs = ((transit_data.get("routes") or [{}])[0] or {}).get("legs") or []
        dists = [((l.get("summary") or {}).get("total_distance_m")) for l in legs
                 if isinstance(l, dict) and l.get("kind") == "walk"]
        if not dists or not all(isinstance(d, (int, float)) for d in dists):
            return False      # 도보 구간 거리도 모르면 판정하지 않는다(승격 유지)
        transit_walk_m = sum(dists)
    return (walk_m - transit_walk_m) <= pen

# 기본 경로 프로필 (#294, 02 v1.25.0) — 전동 휠체어. 3차년도 실증 기준이며 02 서버 기본값과 같다.
DEFAULT_PROFILE = "wheelchair_electric"
# 지원 이동 방식 — walk_subway 는 버스 없이 지하철만 쓴다(02 v1.25.0, #294)
ROUTE_MODES = ("walk", "walk_subway", "walk_bus", "walk_bus_subway")
# 넘기기 주소에 실을 수 있는 프로필 (v2.0.0) — 화면의 HANDOFF_PROFILES 와 같다
HANDOFF_PROFILES = ("wheelchair_electric", "wheelchair_manual", "crutch", "visual", "walk")


def _mode_label(mode: str) -> str:
    return {"walk": "도보", "walk_subway": "도보+지하철", "walk_bus": "도보+버스",
            "walk_bus_subway": "도보+버스+지하철"}.get(mode, mode)


def _mode_from_legs(legs: list, requested: str) -> str:
    """실제로 만들어진 구간으로 이동 방식을 정한다 — 요청한 방식이 아니라.

    walk_bus_subway 로 요청해도 플래너는 지하철 없이 버스 직결만 고를 수 있다. 그때
    요청 방식을 그대로 말하면 "버스+지하철"이라고 안내하고 모델은 있지도 않은 환승을
    말한다(2026-09-02 안양시청→안양문화원). 라벨은 legs 가 진실이다.
    """
    kinds = {l.get("kind") for l in (legs or []) if isinstance(l, dict)}
    if "subway" in kinds:
        # 버스가 섞이지 않은 지하철 조합은 walk_subway 다(#294) — "버스+지하철"이라 말하면 안 된다
        return "walk_bus_subway" if "bus" in kinds else "walk_subway"
    if "bus" in kinds:
        return "walk_bus"
    return "walk" if legs else (requested or "walk")


def _brief_station_nearby(v) -> Optional[dict]:
    """02 station_nearby — 모델에 넘길 최소 필드(역·질문·방향 선택지)."""
    if not isinstance(v, dict) or not v.get("station"):
        return None
    return {"station": v.get("station"), "distance_m": v.get("distance_m"),
            "question": v.get("question"), "travel_question": v.get("travel_question"),
            "choices": [{"travel": c.get("travel"), "label": c.get("label")}
                        for c in (v.get("choices") or []) if isinstance(c, dict)][:2]}


def _brief_station_start(v) -> Optional[dict]:
    if not isinstance(v, dict) or not v.get("station"):
        return None
    eg = v.get("egress") or {}
    return {"station": v.get("station"), "travel": v.get("travel"),
            "exit_no": (v.get("exit") or {}).get("exit_no"),
            "inside": list(eg.get("inside") or [])[:4]}


def _station_ai_note(data: dict) -> str:
    ss = data.get("station_start")
    if isinstance(ss, dict) and ss.get("station"):
        return ("역 안(승강장)에서 출발하는 경로입니다 — station_start.inside 의 첫 문장(승강장 승강기)과 "
                "출구 번호를 한 문장으로 먼저 말하고, 출구로 나오면 걸어서 안내한다고 덧붙이세요. ")
    sn = data.get("station_nearby")
    if isinstance(sn, dict) and sn.get("station") and data.get("mode") in (None, "", "walk"):
        labels = " / ".join(c.get("label") for c in (sn.get("choices") or []) if c.get("label"))
        return ("출발점이 %s역 가까이입니다. 안내를 시작하면 화면이 역 안/밖을 묻습니다. 사용자가 말로 "
                "'역 안', '승강장이야'처럼 답하면 어느 쪽에서 타고 왔는지(%s) 물은 뒤 같은 목적지로 "
                "plan_accessible_route 를 다시 호출하되 origin_station='%s', origin_travel 에 "
                "고른 방향(north/south, 모르면 비움)을 담으세요. ") % (sn["station"], labels, sn["station"])
    return ""


# 경로를 찾은 뒤 하는 말 (v2.34.2) — 거리·최대 경사·계단 수·첫 이동 문장을 한꺼번에 말하면 한 번에 20~35초가
# 걸렸고, 같은 내용은 화면 경로 카드에 모두 나온다. 말은 걸리는 시간·주의할 곳·안내 시작 질문만 하고 나머지는
# 물을 때 답한다(값은 결과에 그대로 있다). 리프트만 있는 승강장 같은 안전 경고는 그대로 먼저 말한다.
_ROUTE_SPEECH_RULE = (
    "말은 짧게 하세요. ① 걸리는 시간은 say_time 을 그대로 말하세요(직접 계산하거나 바꾸지 않습니다. 지하철·버스 "
    "구간이 있으면 노선·정거장 수와 함께) ② speak_cautions 가 있으면 어디쯤 무엇이 있는지 한 문장 ③ 안내를 시작할지 묻기. "
    "총 거리 숫자, 최대 경사 숫자, 계단 수, 첫 이동 문장, '○○년 기준'은 말하지 마세요 — 화면 경로 카드에 나옵니다. "
    "사용자가 거리·계단을 물으면 summary 값으로 답하세요. 경사를 물으면 summary.max_slope_deg 는 지도 높이 자료로 계산한 "
    "값이라고 밝히고, speak_cautions 에 경사가 심한 곳이 있으면 '그런데 ○○ 경사가 심하다는 이용자 제보가 있습니다'처럼 "
    "그 위치를 함께 말하세요 — 숫자만 말하면 실제보다 완만하게 들립니다. ")


def _say_time(sec) -> str:
    """말로 할 걸리는 시간 (v2.34.3) — 10분 미만은 분 그대로, 그 이상은 5분 단위로 반올림. 모델이 예시 숫자를 쓰지 않게 서버가 만든다."""
    try:
        m = max(1, round(float(sec or 0) / 60.0))
    except (TypeError, ValueError):
        return ""
    if m < 10:
        return "약 %d분" % m
    return "약 %d분" % (int(5 * round(m / 5.0)))
ROUTE_CAUTION_NEAR_M = 150      # 출발점·도착점에서 이 안이면 "출발하자마자"·"도착 바로 앞"
ROUTE_CAUTION_SLOPE_DEG = 6.0   # 경사 구간 경고는 권장 기준(6°) 이상만 말한다
_CAUTION_WHAT = (("경사", "경사가 심한 곳"), ("턱", "턱이 있는 곳"), ("공사", "공사 중인 곳"),
                 ("보도", "보도가 없는 곳"), ("통행", "지나가기 어려운 곳"), ("계단", "계단이 있는 곳"))


def _route_speak_cautions(primary: dict) -> list:
    """경로 스텝 경고 중 말로 알릴 것 — 이용자 제보와 권장 기준 이상 경사만, 가까운 곳은 하나로 묶는다(최대 2곳).

    '턱낮춤 미상'은 자료가 없다는 뜻이라 말하지 않는다(화면 스텝에는 남는다).
    """
    steps = [s for s in ((primary or {}).get("steps") or []) if isinstance(s, dict)]
    total = sum(float(s.get("distance_m") or 0) for s in steps)
    out, acc, last_at = [], 0.0, None
    for s in steps:
        at = acc
        acc += float(s.get("distance_m") or 0)
        for w in s.get("warnings") or []:
            w = str(w)
            if "이용자 제보" in w:
                pass
            else:
                m = re.search(r"경사\s*([0-9.]+)\s*도", w)
                if not (m and float(m.group(1)) >= ROUTE_CAUTION_SLOPE_DEG):
                    continue
            what = next((label for key, label in _CAUTION_WHAT if key in w), "주의할 곳")
            if last_at is not None and at - last_at <= ROUTE_CAUTION_NEAR_M and out and out[-1]["what"] == what:
                break                       # 바로 앞 경고와 같은 곳 — 하나로 본다
            if at <= ROUTE_CAUTION_NEAR_M:
                where = "출발하자마자"
            elif total - at <= ROUTE_CAUTION_NEAR_M:
                where = "도착 바로 앞"
            else:
                where = ("약 %.1fkm 지나서" % (at / 1000.0)) if at >= 1000 else ("약 %dm 지나서" % (round(at / 100.0) * 100))
                if s.get("link_name"):
                    where += " %s에서" % s["link_name"]
            out.append({"where": where, "what": what, "reported": "이용자 제보" in w})
            last_at = at
            break
        if len(out) >= 2:
            break
    return out


def _speak_cautions_note(cautions: list) -> str:
    if not cautions:
        return "주의할 곳이 없으면 그 말은 하지 마세요. "
    return ("주의할 곳: " + " / ".join("%s %s" % (c["where"], c["what"]) for c in cautions)
            + " — 이것을 '출발하자마자 경사가 심한 곳이 있으니 천천히 가세요'처럼 한 문장으로 말하세요. ")


def _platform_ai_note(cautions: list, kept_walk) -> str:
    """리프트만 있는 승강장 경고를 모델이 출발 전에 말하도록 하는 지시문(02 v1.35.0).

    휠체어 이용자는 열차에서 내린 뒤에야 "리프트만 있다"는 사실을 알면 되돌아갈 방법이 없다.
    그래서 경로를 소개하는 첫 응답에서, 요약보다 먼저 경고를 전하게 한다.
    """
    note = ""
    if cautions:
        note += ("platform_cautions 가 있으면 경로 요약보다 먼저, 그 문장을 빠짐없이 그대로 전하세요"
                 "(예: '관악역에서 내리시는 승강장은 승강기가 없고 휠체어리프트만 있습니다'). "
                 "리프트 크기(폭·길이)가 있으면 함께 말하고, 리프트 이용이 어려우면 다른 이동 방식"
                 "(도보·버스)을 고를 수 있다고 덧붙이세요. ")
    if kept_walk:
        note += ("자동 추천이 도보를 고른 이유를 한 문장으로 밝히세요 — 대중교통 경로가 휠체어리프트만 있는 "
                 "승강장을 거쳐 도보가 더 낫다고 판단했습니다(auto_kept_walk 의 역 이름을 말하세요). ")
    return note


async def tool_plan_accessible_route(destination_poi_id: str = "",
                                     destination_type: str = "tour",
                                     profile: str = DEFAULT_PROFILE,
                                     origin_lat: float = None,
                                     origin_lng: float = None,
                                     origin_place: str = "",
                                     destination_place: str = "",
                                     destination_lat: float = None,
                                     destination_lng: float = None,
                                     mode: str = "",
                                     low_floor: Optional[bool] = None,
                                     origin_station: str = "",
                                     origin_travel: str = "",
                                     log_ctx: Optional[dict] = None,
                                     handoff: bool = False) -> dict:
    """현재 위치(또는 말로 지정한 출발지)에서 목적지까지 무장애 경로.

    handoff(v2.0.0): 정책상담 세션이 보낸 요청이다. 길안내는 이동경로 안내가 맡으므로 경로를
    만들지 않고, 목적지만 확정해 화면이 넘기기 버튼을 띄우게 한다. 세션이 주입하는 값이라
    모델이 고를 수 없다(도구 선언에 없다).

    origin_station/origin_travel(02 v1.28.0, #300): 이용자가 역 안(승강장)에 있다고 답했을 때
    역 이름과 타고 온 열차의 진행 방향(north|south|빈값=모름). 이 경우 도보로만 계획한다 —
    출구까지의 역 안 이동을 먼저 안내해야 하기 때문이다.

    log_ctx 는 계측 로그(#294)에만 쓰는 문맥(요청 사유·직전 route_id)이다 — 응답에 영향 없음.

    origin_lat/lng 은 프런트가 보낸 현위치가 주입되고,
    사용자가 출발지를 말로 밝히면 origin_place 가 우선한다.
    목적지는 poi_id > 지도에서 찍은 좌표(destination_lat/lng) > 이름(destination_place)
    순으로 정한다. 이름을 좌표로 바꾸지 못하면 경로 API 를 부르지 않고 즉시 답하되,
    "이름을 못 찾음"과 "서비스 범위 밖"을 구분해서 답한다 — 두 사유를 한 문장으로
    묶으면 안양시 한복판 시설도 "안양시 밖"으로 안내되어 범위를 오해하게 된다.
    """
    dest_label = None
    dest_coord = None
    dest_station = None
    if not destination_poi_id and destination_lat is not None and destination_lng is not None:
        # 지도에서 직접 지정한 지점 — 이용자가 콕 집은 좌표이므로 그대로 쓴다
        dest_coord = {"lat": float(destination_lat), "lng": float(destination_lng)}
        if (destination_type or "").strip() != "building":
            destination_type = "coord"
        dest_label = (destination_place or "").strip() or "지도에서 지정한 지점"
        if await _outside_service_area(dest_coord["lat"], dest_coord["lng"]):
            return _out_of_service_area("목적지", dest_label)
    elif not destination_poi_id and destination_place:
        dhit = await _resolve_place(destination_place)
        if dhit is None:
            return _place_not_found("목적지", destination_place)
        dest_label = dhit["label"]
        if dhit.get("kind") == "station" and dhit.get("station"):
            # 도보로 역에 가면 휠체어 출구까지 안내하고 맞이방 가는 법을 말한다(02 v1.46.0)
            dest_station = dhit["station"]
        if await _outside_place(dhit):
            # 범위 밖 안내에는 이용자가 말한 이름을 그대로 쓴다. 넓힌 재검색은 전국을
            # 대상으로 하므로 느슨하게 매칭된 상호명("○○ 서울시청점")이 잡힐 수 있고,
            # 그 이름을 되읽으면 이용자는 자기가 말한 곳 이야기가 아니라고 느낀다.
            return _out_of_service_area("목적지", destination_place.strip() or dest_label)
        if dhit.get("poi_id"):
            destination_poi_id, destination_type = dhit["poi_id"], "tour"
        else:
            # 건물·역은 시설 대표점이다 — 02 가 출입구 접근점을 다시 잡도록 building 으로 넘긴다
            destination_poi_id = ""
            destination_type = "building"
            dest_coord = {"lat": dhit["lat"], "lng": dhit["lng"]}
    if not destination_poi_id and dest_coord is None:
        return {
            "status": "need_destination",
            "tool_name": "plan_accessible_route",
            "service_area": SERVICE_AREA,
            "ui_action": _route_unavailable_ui("need_destination", "목적지", ""),
            "ai_instruction": (
                "어디로 가시는지 목적지를 알 수 없다고 짧게 되묻고, 경로 안내는 %s 안에서만 "
                "가능하다는 점을 함께 알리세요. 경로를 추측하지 마세요." % SERVICE_AREA
            ),
        }

    if handoff:
        hd = {"name": (dest_label or destination_place or "").strip() or "목적지",
              "kind": destination_type or ("tour" if destination_poi_id else "building")}
        if destination_poi_id:
            hd["poi_id"] = destination_poi_id
        if dest_coord is not None:
            hd["lat"], hd["lng"] = dest_coord["lat"], dest_coord["lng"]
        return {
            "status": "handoff",
            "tool_name": "plan_accessible_route",
            "destination": hd,
            "ui_action": {"action": "handoff_navi", "dest": hd,
                          "profile": profile if profile in HANDOFF_PROFILES else ""},
            "ai_instruction": (
                "길안내는 이동경로 안내에서 이어진다고 한 문장으로 알리고, 화면에 나온 "
                "'이동경로 안내에서 안내 받기' 버튼을 눌러 달라고 하세요. 거리·시간·경로를 "
                "말하지 마세요(여기서는 계산하지 않았습니다)."
            ),
        }

    origin_label = None
    if origin_place:
        hit = await _resolve_place(origin_place)
        if hit is None:
            return _place_not_found("출발지", origin_place)
        if await _outside_place(hit):
            return _out_of_service_area("출발지", origin_place.strip() or hit["label"])
        origin_lat, origin_lng = hit["lat"], hit["lng"]
        origin_label = hit["label"]

    if origin_lat is None or origin_lng is None:
        return {
            "status": "need_location",
            "tool_name": "plan_accessible_route",
            "ui_action": _route_unavailable_ui("need_location", "출발지", ""),
            "ai_instruction": (
                "현재 위치를 알 수 없다고 안내하고, 화면의 위치 권한을 허용하거나 "
                "출발지 이름(예: 안양역)을 말씀해 주시거나, 이동·관광 화면 지도에서 출발지를 "
                "지정해 달라고 짧게 요청하세요. 경로를 추측하지 마세요."
            ),
        }

    dest = ({"type": destination_type or "coord",
             "lat": dest_coord["lat"], "lng": dest_coord["lng"]}
            if dest_coord is not None
            else {"type": destination_type, "poi_id": destination_poi_id})

    # ── 모드 결정 (#251) ──
    # ""/auto = 자동 추천: 도보 경로를 먼저 만들고, 도보가 멀면(기준 이상)
    # 대중교통 후보(AUTO_TRANSIT_MODES, 기본 도보+지하철)와 비교한다(_auto_pick). 후보가 없으면 도보 유지.
    req_mode = (mode or "").strip().lower()
    auto = req_mode in ("", "auto", "recommend")
    if not auto and req_mode not in ROUTE_MODES:
        return {"status": "error",
                "message": "지원하지 않는 이동 방식입니다: %s" % mode,
                "ai_instruction": "이동 방식은 도보/도보+지하철/도보+버스/도보+버스+지하철 중에서만 "
                                  "고를 수 있다고 짧게 안내하세요."}
    # 화면의 이동 방식 카드에 표시할 '사용자가 고른 방식' — 자동 추천이면 None('추천' 카드).
    # 역 안 출발로 도보가 강제되는 경우(아래)는 사용자가 고른 것이 아니므로 이 값을 바꾸지 않는다.
    user_mode = None if auto else req_mode

    origin_pt = {"lat": origin_lat, "lng": origin_lng}
    st_in = None
    if (origin_station or "").strip():
        tv = (origin_travel or "").strip().lower()
        st_in = {"name": origin_station.strip(), "travel": tv if tv in ("north", "south") else None}
        auto, req_mode = False, "walk"          # 역 안 출발은 도보 경로 + 출구 안내
    _set_ctx = getattr(route_client, "set_log_ctx", None)   # 테스트 스텁은 이 함수가 없다
    if _set_ctx:
        _set_ctx(log_ctx)
    # 목적지가 역일 때만 싣는다 — 역이 아닌 요청의 호출 형태는 종전 그대로 둔다(v2.32.0)
    st_kw = {"dest_station": dest_station} if dest_station else {}
    auto_kept_walk = None     # 자동 추천이 리프트 승강장 때문에 도보를 유지했을 때의 사유 문장들
    auto_compare = None       # 자동 추천 비교 기록(v2.20.0) — 방식별 거리·점수·채택 여부
    if auto:
        data = await route_client.plan_route(origin_pt, dest, profile=profile, mode="walk", **st_kw)
        if data.get("status") == "error":
            return data
        # 도보·대중교통 후보 비교 후 선택(v2.20.0) — 상세 규칙은 AUTO_MODE_WEIGHT 위 설명
        data, mode_used, auto_kept_walk, auto_compare = await _auto_pick(
            origin_pt, dest, profile, low_floor, data, dest_station=dest_station)
        logger.info("자동 추천 비교: %s", auto_compare)
    elif st_in is not None:
        data = await route_client.plan_route(origin_pt, dest, profile=profile, mode="walk",
                                             origin_station=st_in)
        if data.get("status") == "error":
            return data
        mode_used = "walk"
    else:
        data = await route_client.plan_route(origin_pt, dest, profile=profile, mode=req_mode,
                                             realtime=True, low_floor=low_floor, **st_kw)
        if data.get("status") == "error":
            return data
        mode_used = req_mode

    routes = data.get("routes") or []
    if not routes:
        return {"status": "error", "message": "경로를 찾지 못했습니다"}

    primary = routes[0]
    summary = primary.get("summary", {})
    legs = primary.get("legs") or []
    mode_requested = mode_used
    mode_used = _mode_from_legs(legs, mode_used)
    transit_brief = []
    low_floor_note = None
    # 02 v1.22.0 저상버스 우선 모드(#291) — 판정 계층·대기·유효시간. 구버전 02 는 이 키가 없다
    lf = data.get("low_floor") if isinstance(data.get("low_floor"), dict) else {"mode": False}
    for leg in legs:
        if leg.get("kind") == "bus":
            r = leg.get("route") or {}
            live = leg.get("realtime") or {}
            nlf = live.get("next_low_floor") if isinstance(live, dict) else None
            lj = leg.get("low_floor") if isinstance(leg.get("low_floor"), dict) else None
            item = {
                "kind": "bus", "route_name": r.get("name"), "route_type": r.get("type"),
                "end_station": r.get("end_station"),
                "board": (leg.get("board") or {}).get("name"),
                "board_seq": (leg.get("board") or {}).get("station_seq"),
                "board_station_id": (leg.get("board") or {}).get("poi_id"),
                "route_id": r.get("route_id"),
                "alight": (leg.get("alight") or {}).get("name"),
                "stop_cnt": leg.get("stop_cnt"),
                # 실시간(02 v1.19.0): success 면 확인된 사실, unavailable 이면 미확인
                "realtime_status": live.get("status") if isinstance(live, dict) else None,
                "next_low_floor": _brief_low_floor(nlf) if nlf else None,
                "low_floor_tier": lj.get("tier") if lj else None,
            }
            if lj and low_floor_note is None:
                # 저상 우선 모드가 고른 구간 — 판정 문구(버스 leg 경고 첫 줄)를 그대로 쓴다
                low_floor_note = (leg.get("warnings") or [None])[0] or _low_floor_tier_note(lj, r.get("name"))
            elif item["realtime_status"] == "success" and low_floor_note is None:
                low_floor_note = (_next_low_floor_note(nlf, r.get("name"))
                                  if nlf else
                                  "지금 승차 정류장에 오는 차량은 저상버스가 아닙니다")
            transit_brief.append(item)
        elif leg.get("kind") == "subway":
            pam = leg.get("platform_access") if isinstance(leg.get("platform_access"), dict) else {}
            transit_brief.append({
                "kind": "subway", "line": leg.get("line"),
                "board": (leg.get("board") or {}).get("name"),
                "alight": (leg.get("alight") or {}).get("name"),
                "station_cnt": leg.get("station_cnt"),
                # 역 설비 요약(02 v1.19.0): 승차 역 승강기 출입구·장애인화장실 3상태
                "board_facilities": _brief_station((leg.get("board") or {}).get("facilities")),
                "alight_facilities": _brief_station((leg.get("alight") or {}).get("facilities")),
                # 리프트만 있는 승강장 경고(02 v1.35.0) — 이 구간의 승차·하차 쪽
                "platform_cautions": [pa["warning"] for pa in (pam.get("board"), pam.get("alight"))
                                      if isinstance(pa, dict) and pa.get("warning")],
            })
    platform_cautions = _platform_cautions(data)
    speak_cautions = _route_speak_cautions(primary)
    station_end = _brief_station_end(data.get("station_end"))
    if station_end and station_end.get("label"):
        dest_label = station_end["label"]
    return {
        "status": "success",
        "tool_name": "plan_accessible_route",
        "mode_used": mode_used,
        "mode_requested": mode_requested,
        "mode_label": _mode_label(mode_used),
        "auto_mode": auto,
        "transit": transit_brief,
        "low_floor_note": low_floor_note,
        "low_floor": lf,
        "eta_note": summary.get("eta_note"),
        "origin_label": origin_label,
        "destination_label": dest_label,
        "route_id": data.get("route_id"),
        "summary": {
            "distance_m": summary.get("total_distance_m"),
            "duration_min": round((summary.get("duration_sec") or 0) / 60),
            "walk_distance_m": summary.get("walk_distance_m"),
            "max_slope_deg": summary.get("max_slope_deg"),
            "stairs_cnt": summary.get("stairs_cnt"),
            "crossing_cnt": summary.get("crossing_cnt"),
        },
        "warnings": summary.get("warnings", []),
        # 리프트만 있는 승강장(02 v1.35.0) — 출발 전에 반드시 말해야 하는 경고. 없으면 빈 목록
        "platform_cautions": platform_cautions,
        # 자동 추천이 리프트 승강장 때문에 대중교통 대신 도보를 고른 경우의 사유(없으면 None)
        "auto_kept_walk": auto_kept_walk,
        # 자동 추천이 비교한 후보(v2.20.0) — 방식·거리·점수·선택/제외 사유. 자동 추천이 아니면 None
        "auto_compare": auto_compare,
        "fallback": data.get("fallback", {}),
        "first_steps": [s.get("instruction") for s in (primary.get("steps") or [])[:2]],
        # 말로 알릴 주의할 곳(v2.34.2) — 위치(출발하자마자·○m 지나서·도착 바로 앞)와 무엇. 최대 2곳
        "speak_cautions": speak_cautions,
        "say_time": _say_time(summary.get("duration_sec")),   # 말로 할 걸리는 시간 (v2.34.3)
        # 02 v1.28.0(#79) — 출발점이 역 가까이면 역 안/밖 질문, 역 안 출발이면 승강장→출구 안내
        "station_nearby": _brief_station_nearby(data.get("station_nearby")),
        "station_start": _brief_station_start(data.get("station_start")),
        # 02 v1.46.0 — 도보 목적지가 역이면 휠체어 출구까지, 도착 후 맞이방 가는 법
        "station_end": station_end,
        # 프런트가 지도·경로·턴바이턴을 그리도록 원본 경로를 그대로 전달
        # mode_requested: 사용자가 고른 이동 방식(자동 추천이면 None) — 화면이 이동 방식 카드 선택을 맞춘다.
        # 경로 원본만으로는 '자동 추천이 도보를 골랐다'와 '도보로 요청했다'를 구분할 수 없다(v2.11.0).
        "ui_action": {"action": "show_route", "route": data, "mode_requested": user_mode},
        "ai_instruction": (
            ("출발지는 %s 기준임을 먼저 밝히세요. " % origin_label if origin_label else "")
            + ("목적지는 %s 입니다. " % dest_label if dest_label else "")
            + ("이동 방식은 %s 입니다%s. " % (_mode_label(mode_used),
               " (자동 추천)" if auto else "") if mode_used else "")
            + ("지하철 구간은 없으니 환승·지하철을 언급하지 마세요. "
               if mode_used != "walk_bus_subway" and "subway" in (mode_requested or "") else "")
            + ("대중교통 구간이 있으면 노선(버스 번호·지하철 호선)과 정거장 수를 한 마디로 말하세요"
               "(방면·승강기 위치는 묻거나 안내가 시작되면 말합니다). "
               + (("저상버스 우선으로 고른 경로입니다 — 가장 가까운 정류장이 아니라 저상버스가 오는 "
                   "정류장·노선을 골랐다는 점을 짧게 밝히고, " if lf.get("mode") else "")
                  + "저상버스 실시간 확인 결과(low_floor_note)를 그대로 한 문장으로 전하고, "
                  "실시간 정보라 변동될 수 있다고 덧붙이세요. "
                  if low_floor_note else
                  "저상버스 정차는 보장되지 않으니 실시간 도착정보 확인이 필요하다고 알리고, "
                  "'저상버스 언제 와' 라고 물으면 확인해 드릴 수 있다고 안내하세요. ")
               + ("소요시간은 저상버스 대기를 더한 추정임을 밝히세요. "
                  if lf.get("tier") in (1, 2) else "소요시간이 차량 대기를 뺀 추정이라는 것은 물을 때만 말하세요. ")
               if transit_brief else "")
            + _station_ai_note(data)
            + _station_end_ai_note(station_end)
            + _platform_ai_note(platform_cautions, auto_kept_walk)
            + _ROUTE_SPEECH_RULE
            + (_speak_cautions_note(speak_cautions))
            + ("평소 기준으로는 길이 없어 경사 조건을 낮춰 찾은 경로라는 것을 한 문장으로 알리세요. "
               if (data.get("fallback") or {}).get("used") else "")
            + "전체 경로를 단계별로 읽지 마세요 — 화면과 안내 음성이 따로 진행합니다. "
            "다른 이동 방식은 사용자가 바꾸고 싶다고 할 때만 화면의 이동 방식 카드를 알려 주고, 먼저 꺼내지 마세요."
        ),
    }


def _brief_station_end(se) -> Optional[dict]:
    """02 station_end(v1.46.0)를 도구 결과용으로 줄인다 — 역·출구·도착 뒤 할 일."""
    if not isinstance(se, dict) or not se.get("station"):
        return None
    ex = se.get("exit") if isinstance(se.get("exit"), dict) else None
    enter = se.get("enter") if isinstance(se.get("enter"), dict) else {}
    st = str(se["station"])
    return {"station": st, "exit_no": (ex or {}).get("exit_no"), "via": enter.get("via"),
            "label": ("%s역 %s번 출구" % (st, ex["exit_no"])) if ex and ex.get("exit_no") else "%s역" % st,
            "enter": list(enter.get("inside") or [])}


def _station_end_ai_note(se) -> str:
    if not se:
        return ""
    if se.get("enter"):
        return ("목적지는 %s(휠체어로 들어가는 출구)입니다. 도착하면 '%s'라고 한 마디 덧붙이세요. "
                % (se["label"], se["enter"][0]))
    return "목적지는 %s 입니다. " % se["label"]


async def tool_explain_route_segment(route_id: str = "", step_idx: int = None) -> dict:
    """직전 경로의 특정 구간(또는 전체)이 왜 그렇게 안내되었는지 설명.

    route_id 는 모델이 만들지 않는다 — 세션이 아는 경로가 있으면 서버가 채운다
    (nav_context.inject_nav_defaults). 그래서 선언에서도 필수가 아니고 기본값은 "" 이다.
    세션에도 경로가 없어 빈 값으로 오면 경로 API 를 부르지 않고 "안내한 경로가 없다"는
    상태(no_route)를 돌려준다 — 필수 인자로 두면 이 경우 TypeError 가 나서 모델이
    사유를 설명할 수 없다.
    """
    route_id = str(route_id or "").strip()
    if not route_id:
        return {
            "status": "no_route",
            "tool_name": "explain_route_segment",
            "ai_instruction": (
                "아직 안내한 경로가 없어 구간을 설명할 수 없다고 짧게 알리고, 목적지를 말씀해 "
                "주시면 경로를 안내해 드리겠다고 하세요. 경로나 사유를 추측하지 마세요."
            ),
        }
    data = await route_client.get_route(route_id)
    if data.get("status") == "error":
        return data

    routes = data.get("routes") or []
    if not routes:
        return {"status": "error", "message": "경로를 찾을 수 없습니다"}

    primary = routes[0]
    steps = primary.get("steps") or []
    if step_idx is not None and 0 <= step_idx < len(steps):
        target = [steps[step_idx]]
    else:
        target = [s for s in steps if s.get("warnings")][:3] or steps[:1]

    return {
        "status": "success",
        "tool_name": "explain_route_segment",
        "profile": data.get("profile"),
        "fallback": data.get("fallback", {}),
        "data_quality": data.get("data_quality", {}),
        "segments": [
            {
                "idx": s.get("idx"),
                "instruction": s.get("instruction"),
                "link_type": s.get("link_type"),
                "warnings": s.get("warnings", []),
            }
            for s in target
        ],
        "ai_instruction": (
            "해당 구간이 선택된(또는 우회한) 이유를 경사·계단·턱낮춤 관점에서 설명하세요. "
            "fallback.used 가 true 면 권장 경사를 만족하는 경로가 없어 완화했다는 사실을 반드시 알리고, "
            "data_quality.slope_coverage 가 낮으면 경사 데이터가 부족할 수 있다고 덧붙이세요."
        ),
    }


# ─────────────────────────────────────────────────────────────
# 도구 #13·#14 — 긴급대응 지원시설·화장실 (#296, 02 v1.26.0)
# ─────────────────────────────────────────────────────────────
SUPPORT_TYPE_LABEL = {"charge": "충전소", "repair": "수리센터", "calltaxi": "장애인콜택시"}


def _support_types_from_situation(types: str, situation: str) -> str:
    """상황 문구로 유형을 고른다 — 배터리·방전·충전 → charge, 고장·바퀴·수리 → repair,
    택시·못 가겠 → calltaxi. 명시 types 가 있으면 그대로. 아무것도 없으면 전부."""
    t = (types or "").strip().lower()
    if t:
        picked = [x.strip() for x in t.split(",") if x.strip() in SUPPORT_TYPE_LABEL]
        if picked:
            return ",".join(picked)
    st = situation or ""
    picked = []
    if any(k in st for k in ("배터리", "방전", "충전", "전기")):
        picked.append("charge")
    if any(k in st for k in ("고장", "바퀴", "수리", "고쳐", "펑크", "브레이크", "안 움직")):
        picked.append("repair")
    if any(k in st for k in ("택시", "콜택시", "못 가", "데리러", "실어")):
        picked.append("calltaxi")
    return ",".join(picked) if picked else "charge,repair,calltaxi"


async def _resolve_base(place: str, lat, lng, tool_name: str):
    """기준 위치 — 말한 장소 > 주입된 현재 위치. (lat, lng, label) 또는 오류 dict.

    말한 장소를 쓸 때는 두 실패 사유를 구분해 돌려준다(둘 다 tool_name 을 담고
    ui_action 은 없다 — _place_not_found 설명 참조).
      - 이름을 좌표로 바꾸지 못함 → place_not_found ("안양시 밖"이라고 말하면 안 된다.
        안양시 안의 시설도 이름이 조금 다르면 여기에 해당한다)
      - 좌표는 얻었지만 서비스 범위 밖 → out_of_service_area
    """
    if place:
        hit = await _resolve_place(place)
        if hit is None:
            return _place_not_found("기준 위치", place, tool_name)
        if await _outside_place(hit):
            # 범위 밖 안내에는 이용자가 말한 이름을 그대로 쓴다(경로 도구와 같은 규칙)
            return _out_of_service_area("기준 위치", str(place).strip() or hit["label"], tool_name)
        return hit["lat"], hit["lng"], hit["label"]
    if lat is None or lng is None:
        return {
            "status": "need_location",
            "tool_name": tool_name,
            "ai_instruction": (
                "현재 위치를 알 수 없다고 안내하고, 화면의 위치 권한을 허용하거나 "
                "기준 장소 이름(예: 안양역 근처)을 말씀해 달라고 짧게 요청하세요."
            ),
        }
    return lat, lng, None


# 장애인콜택시 (v2.34.0) — 자료는 시·군 교통약자이동지원센터(접수센터) 목록이다. 차량 위치가 아니라 센터 사무실
# 좌표라서, 반경으로 찾으면 '근처에 없다'는 답이 사무실까지의 거리로 갈린다(안양문화원에서 안양시 센터 2.5km →
# 반경 2km 밖 → "바로 이용할 수 있는 콜택시가 없다"). 서비스 지역(시) 센터를 거리와 무관하게 하나 골라 번호를 안내한다.
# 경로 서비스 /support/nearby 의 반경 상한(20km) 안에서 — 넘기면 요청 자체가 거절된다
CALLTAXI_SEARCH_M = 20000
_CALLTAXI_AI = ("장애인콜택시(support_type calltaxi)는 근처 차량을 찾는 것이 아니라 지역 접수센터에 전화해 부르는 "
                "방식입니다. 거리나 '근처에 없다'는 말하지 마세요. 센터 이름과 첫 번째 전화번호를 말하고, 운영시간이 "
                "있으면 '24시간 접수'처럼 짧게 덧붙인 뒤 '지금 전화를 걸까요?'라고 한 번 물으세요. 그렇다고 하면 "
                "dial_phone 을 그 번호로 호출합니다. 콜택시를 대신 부르거나 예약해 준다고 말하지 마세요. ")


async def _calltaxi_center(lat: float, lng: float) -> Optional[dict]:
    """서비스 지역(시)의 장애인콜택시 접수센터 하나 — 이름에 지역명이 든 곳 우선, 없으면 가장 가까운 곳. 거리는 싣지 않는다."""
    try:
        data = await route_client.support_nearby(lat, lng, types="calltaxi", radius_m=CALLTAXI_SEARCH_M, limit=10)
    except Exception:
        logger.exception("장애인콜택시 센터 조회 실패")
        return None
    rows = [it for it in ((data or {}).get("items") or [])
            if isinstance(it, dict) and it.get("tel") and it.get("support_type", "calltaxi") == "calltaxi"] \
        if isinstance(data, dict) and data.get("status") != "error" else []
    if not rows:
        return None
    city = re.sub(r"(특례시|시|군)$", "", SERVICE_AREA or "")
    local = [it for it in rows if city and city in (it.get("name") or "") + " " + (it.get("addr") or "")]
    pick = dict((local or rows)[0])
    pick["dist_m"] = None
    return pick


async def tool_find_emergency_support(lat: float = None, lng: float = None, place: str = "",
                                      types: str = "", situation: str = "",
                                      radius_m: int = 2000) -> dict:
    """전동 보장구 충전기·보장구 수리센터·장애인콜택시 근접 조회.

    "배터리가 다 됐어요", "바퀴가 이상해요", "택시 불러줘" 같은 긴급 질의에 답한다.
    운영시간이 없는 곳은 지어내지 않고 '확인 필요(전화 권장)'로 전한다. 화면에는
    show_support 액션으로 카드 시트를 띄우고 '여기로 안내' 로 경로 연계가 된다.
    """
    base = await _resolve_base(place, lat, lng, "find_emergency_support")
    if isinstance(base, dict):
        return base
    lat, lng, base_label = base
    tsel = _support_types_from_situation(types, situation)
    try:
        radius_m = max(300, min(int(radius_m or 2000), 10000))
    except (TypeError, ValueError):
        radius_m = 2000
    want_taxi = "calltaxi" in tsel.split(",")
    near_types = ",".join(t for t in tsel.split(",") if t != "calltaxi")
    if near_types:
        data = await route_client.support_nearby(lat, lng, types=near_types, radius_m=radius_m, limit=3)
        if isinstance(data, dict) and data.get("status") == "error":
            return data
    else:
        data = {"items": []}
    raw = [it for it in (data.get("items") or []) if isinstance(it, dict) and it.get("support_type") != "calltaxi"]
    taxi = await _calltaxi_center(lat, lng) if want_taxi else None
    if taxi is not None:
        raw.append(taxi)
    items = []
    for it in raw:
        items.append({
            "support_type": it.get("support_type"),
            "type_label": SUPPORT_TYPE_LABEL.get(it.get("support_type"), it.get("type_label")),
            "name": it.get("name"), "install_desc": it.get("install_desc"),
            "addr": it.get("addr"), "dist_m": it.get("dist_m"),
            "tel": it.get("tel"),
            # 충전기 표준데이터의 번호는 관리기관 번호다 (02 v1.27.0, #298)
            "tel_owner": it.get("tel_owner") or "site",
            "tel_owner_name": it.get("tel_owner_name"),
            "open_hours": it.get("open_hours"),
            "open_hours_ko": ko_clock_text(it.get("open_hours")),   # 말하기용 오전·오후 (v2.29.4)
            "open_hours_status": it.get("open_hours_status") or ("known" if it.get("open_hours") else "unknown"),
            "source_label": it.get("source_label"), "confidence": it.get("confidence"),
            "coord_suspect": bool(it.get("coord_suspect")),
            "lat": it.get("lat"), "lng": it.get("lng"),
        })
    by_type = {}
    for it in items:
        by_type[it["support_type"]] = by_type.get(it["support_type"], 0) + 1
    # 콜택시는 위치 반경으로 찾는 대상이 아니다 — '반경 안에 없다'고 말하지 않는다(아래 별도 지시)
    missing = [SUPPORT_TYPE_LABEL[t] for t in tsel.split(",") if t not in by_type and t != "calltaxi"]
    ai = (("기준 위치는 %s 입니다. " % base_label if base_label else "")
          + "가장 가까운 한 곳만 이름·거리·전화번호로 말하세요(충전·수리·콜택시처럼 여러 유형을 함께 찾았으면 유형마다 한 곳). "
          + _ONE_AT_A_TIME +
          "운영시간은 open_hours_ko 를 그대로 읽고(24시간제로 읽지 않습니다), open_hours_status 가 unknown 이면 운영시간을 "
          "지어내지 말고 '운영시간은 확인이 필요하니 전화해 보시라'고 하세요. "
          "coord_suspect 가 true 인 곳은 '위치가 정확하지 않을 수 있다'고 덧붙이세요. "
          "tel_owner 가 manager 인 번호는 설치장소가 아니라 관리기관(tel_owner_name) 번호이니 "
          "'관리기관 번호'라고 밝히고 전하세요. "
          )
    if missing:
        ai += "%s 은(는) 반경 %dm 안에 없다고 분명히 말하세요. " % ("·".join(missing), radius_m)
    if want_taxi:
        ai += (_CALLTAXI_AI if taxi is not None else
               "이 지역 장애인콜택시 접수센터 자료를 찾지 못했다고 짧게 말하세요. 번호를 지어내지 마세요. ")
    if "charge" in tsel:
        ai += ("배터리 상황이면 가장 가까운 충전소를 먼저 말하고, 멀다고 하면 장애인콜택시 접수센터 번호를 알려 드릴 수 "
               "있다고 하세요. 콜택시를 대신 부르거나 예약해 준다고 하지 마세요. ")
    return {
        "status": "success",
        "tool_name": "find_emergency_support",
        "base_label": base_label,
        "types": tsel,
        "radius_m": radius_m,
        "count": len(items),
        "count_by_type": by_type,
        "items": items,
        "ui_action": {
            "action": "show_support",
            "payload": {"items": items, "types": tsel, "base_label": base_label,
                        "base": {"lat": lat, "lng": lng}, "radius_m": radius_m},
        },
        "ai_instruction": ai,
    }


async def tool_find_toilet(lat: float = None, lng: float = None, place: str = "",
                           radius_m: int = 800) -> dict:
    """휠체어로 갈 수 있는 화장실 — 장애인 대·소변기 보유 공중화장실(거리순).

    "화장실 어디예요" 질의. 역사 화장실은 get_station_facilities 가 맡는다.
    """
    base = await _resolve_base(place, lat, lng, "find_toilet")
    if isinstance(base, dict):
        return base
    lat, lng, base_label = base
    try:
        radius_m = max(100, min(int(radius_m or 800), 3000))
    except (TypeError, ValueError):
        radius_m = 800
    data = await route_client.toilet_nearby(lat, lng, radius_m=radius_m, limit=5, accessible_only=True)
    if isinstance(data, dict) and data.get("status") == "error":
        return data
    items = []
    for it in (data.get("items") or []):
        if not isinstance(it, dict):
            continue
        items.append({
            "name": it.get("name"), "type": it.get("type"), "addr": it.get("addr"),
            "dist_m": it.get("dist_m"), "accessible": bool(it.get("accessible")),
            "dis_male_cnt": it.get("dis_male_cnt"), "dis_female_cnt": it.get("dis_female_cnt"),
            "unisex": bool(it.get("unisex")),
            "open_time": it.get("open_time"), "open_time_detail": it.get("open_time_detail"),
            "open_time_ko": ko_clock_text(it.get("open_time")),   # 말하기용 오전·오후 (v2.29.4)
            "emg_bell": bool(it.get("emg_bell")), "tel": it.get("tel"),
            # 시설 내 장애인화장실(관광시설, 02 v1.27.0) — 시설 운영시간에만 이용 가능 (#298)
            "facility_toilet": bool(it.get("facility_toilet")),
            # 공공건물(청사·도서관·병원 등) 안 장애인화장실 (02 v1.31.0)
            "building_toilet": bool(it.get("building_toilet")),
            "facility_type": it.get("type") if it.get("building_toilet") else None,
            "lat": it.get("lat"), "lng": it.get("lng"),
        })
    ai = (("기준 위치는 %s 입니다. " % base_label if base_label else "")
          + ("가장 가까운 한 곳(items 의 첫 항목)만 말하세요 — 첫 문장에 이름과 거리, 둘째 문장에 개방시간. "
             "개방시간은 open_time_ko 를 그대로 읽고(24시간제로 읽지 않습니다), open_time 이 없으면 '개방시간은 확인이 필요하다'고 하세요. facility_toilet 이 true 인 곳은 그 시설 안의 "
             "화장실이라 시설 운영시간에만 쓸 수 있고, building_toilet 이 true 인 곳은 공공건물 안이라 건물이 문을 연 "
             "시간(대개 평일 낮)에 쓸 수 있다고 개방시간 문장에 함께 말하세요. 나머지 곳은 먼저 말하지 마세요. "
             "사용자가 '다른 곳', '또 있어?', '더 가까운 데'처럼 물으면 도구를 다시 부르지 말고 이 목록의 다음 항목 "
             "하나만 같은 방식으로 말하세요. 목록을 다 말했으면 더 넓게 찾아볼지 물으세요(radius_m 을 늘려 다시 호출). " if items else
             "반경 %dm 안에 장애인 화장실이 등록된 공중화장실이 없다고 분명히 말하고, 가까운 "
             "지하철역 화장실은 get_station_facilities 로 확인할 수 있다고 안내하세요. " % radius_m))
    return {
        "status": "success",
        "tool_name": "find_toilet",
        "base_label": base_label,
        "radius_m": radius_m,
        "count": len(items),
        "items": items,
        "ui_action": {
            "action": "show_toilets",
            "payload": {"items": items, "base_label": base_label,
                        "base": {"lat": lat, "lng": lng}, "radius_m": radius_m},
        },
        "ai_instruction": ai,
    }


# ─────────────────────────────────────────────────────────────
# 음식점·건물 편의시설·명부 (02 v1.31.0) — 통합DB 에 있던 데이터를 상담에 연결
# ─────────────────────────────────────────────────────────────
ENTRY_LABEL = {"yes": "접근로·경사로 확인", "no": "출입구 턱 있음", "unknown": "휠체어 정보 없음"}


def _toilet_brief(t):
    """02 v1.33.0 의 toilet 블록을 화면·상담용으로 줄인다. 없으면 None."""
    if not isinstance(t, dict):
        return None
    nb = t.get("nearby") if isinstance(t.get("nearby"), dict) else None
    return {"status": t.get("status") or "none",
            "nearby": ({"name": nb.get("name"), "dist_m": nb.get("dist_m"), "open_time": nb.get("open_time"),
                        "open_time_ko": ko_clock_text(nb.get("open_time"))}
                       if nb else None)}


def _toilet_instruction(items: list) -> str:
    """식당 자체 장애인 화장실 자료는 거의 없다 — 이름을 말하는 1~2곳에만 화장실 한 마디를 덧붙이게 한다.

    toilet 이 None(경로 서비스가 안 준 경우)이면 아무 말도 시키지 않는다 — '정보 없음'을 '화장실 없음'으로
    말하면 안 된다.
    """
    if not any(isinstance(i.get("toilet"), dict) for i in items):
        return ""
    return ("이름을 말하는 식당에만 toilet 을 보고 화장실 한 마디를 덧붙이세요(목록 전체를 읽지 마세요): "
            "status 가 own 이면 '장애인 화장실이 등록된 곳', nearby 면 toilet.nearby 의 dist_m 와 name 값을 넣어 "
            "'가게 화장실 정보는 없지만 (dist_m)m 에 (name)이 있다'. none·unknown 이면 화장실은 먼저 말하지 마세요"
            "(물으면 none 은 '근처 200m 안에 확인된 화장실은 없다'). ")


async def tool_find_accessible_restaurants(lat: float = None, lng: float = None, place: str = "",
                                           radius_m: int = 2000, accessible_only: bool = False) -> dict:
    """휠체어로 갈 수 있는 음식점 — 통합DB(관광 음식점 + 편의시설 실태조사 음식점 건물).

    휠체어 출입은 3상태다. unknown(정보 없음)은 '못 간다'가 아니다. 종전에는 이 질의를
    외부 검색으로만 답했다 — 근거 없는 추천이 되기 쉬웠다.
    """
    base_label = None
    if place:
        base = await _resolve_base(place, lat, lng, "find_accessible_restaurants")
        if isinstance(base, dict):
            return base
        lat, lng, base_label = base
    try:
        radius_m = max(300, min(int(radius_m or 2000), 10000))
    except (TypeError, ValueError):
        radius_m = 2000
    data = await route_client.food_nearby(lat, lng, radius_m=radius_m, limit=5,
                                          accessible_only=bool(accessible_only))
    if isinstance(data, dict) and data.get("status") == "error":
        return data
    items = []
    for it in (data.get("items") or []):
        if not isinstance(it, dict):
            continue
        items.append({
            "name": it.get("name"), "addr": it.get("addr"), "dist_m": it.get("dist_m"),
            "cuisine": it.get("cuisine"),
            "entry_status": it.get("entry_status") or "unknown",
            "entry_label": ENTRY_LABEL.get(it.get("entry_status") or "unknown"),
            "facilities": it.get("facilities") or [],
            "record_type": it.get("record_type"),
            "survey_note": it.get("survey_note"),
            "source_label": it.get("source_label"),
            "lat": it.get("lat"), "lng": it.get("lng"),
            # v1.56.0 — 식당 자체 장애인 화장실(own) / 200m 안 접근 가능 화장실(nearby) / none (02 v1.33.0)
            "toilet": _toilet_brief(it.get("toilet")),
        })
    total, confirmed = data.get("total", len(items)), data.get("confirmed", 0)

    where = ("기준 위치는 %s 입니다. " % base_label) if base_label else ""
    if lat is None:
        where += "현재 위치를 몰라 안양시 전체에서 찾았습니다 — 거리는 말하지 마세요. "
    if confirmed:
        ai = (where + "entry_status 가 yes 인 곳 중 가장 가까운 한 곳만 이름·거리로 말하세요. " + _ONE_AT_A_TIME + "근거는 '접근로나 경사로가 "
              "있다고 등록된 곳'이라고 표현하고, 문턱이 전혀 없다고 단정하지 마세요. record_type 이 "
              "building_survey 인 곳은 건물 실태조사 기록이라 지금 같은 가게가 영업 중인지 확인이 필요하다고 "
              "덧붙이세요. 휠체어 정보가 확인된 곳이 몇 곳인지(반경 안 %d곳 중 %d곳)는 사용자가 물을 때만 말하고, "
              "방문 전 전화로 출입구·좌석을 확인하시라고 짧게 권하세요. " % (total, confirmed)
              + _toilet_instruction(items))
    elif items:
        ai = (where + "반경 안에 휠체어 출입이 확인된 음식점은 없다고 분명히 말하세요. 목록의 곳들은 "
              "'휠체어 정보가 없는 곳'이지 못 가는 곳이 아닙니다 — 가장 가까운 한 곳만 이름을 말하고 방문 전 전화 확인을 "
              "권하세요. " + _ONE_AT_A_TIME + "필요하면 google_search 로 경사로·문턱 정보를 찾아볼 수 있다고 제안하세요. "
              + _toilet_instruction(items))
    else:
        ai = (where + "반경 %dm 안에 등록된 음식점이 없다고 말하고, 범위를 넓히거나 다른 장소를 기준으로 "
              "찾아볼지 물어보세요. " % radius_m)
    return {
        "status": "success",
        "tool_name": "find_accessible_restaurants",
        "base_label": base_label,
        "radius_m": radius_m if lat is not None else None,
        "total": total, "confirmed": confirmed,
        "count": len(items),
        "items": items,
        "ui_action": {
            "action": "show_restaurants",
            "payload": {"items": items, "base_label": base_label,
                        "base": {"lat": lat, "lng": lng} if lat is not None else None,
                        "total": total, "confirmed": confirmed},
        },
        "ai_instruction": ai,
    }


# ── 장애인 문화·체육 시설 (02 v1.36.0 /culture/nearby) ──
CULTURE_TYPE_LABEL = {
    "braille_lib": "점자도서관",
    "booknarae_lib": "책나래 신청 도서관",
    "sports_fac": "장애인체육시설",
    "sports_org": "장애인체육회",
}
CULTURE_TYPES = tuple(CULTURE_TYPE_LABEL)
# 사용자 말 → 종류. 하나도 걸리지 않으면 4종 전부를 찾는다.
#   · '도서관'·'책' 만으로는 점자도서관을 고르지 않는다 — 점자·시각장애 표현이 있을 때만(휠체어 이용자의
#     "근처 도서관" 에 점자도서관 15km 를 앞세우지 않기 위해서다).
_CULTURE_KEYWORDS = (
    ("braille_lib", ("점자", "시각장애", "녹음도서", "음성도서", "오디오북", "큰글자")),
    ("booknarae_lib", ("책나래", "도서관", "책 빌", "책을 빌", "택배", "대출")),
    ("sports_fac", ("체육시설", "체육관", "체육센터", "반다비", "운동", "수영", "헬스", "스포츠")),
    ("sports_org", ("체육회", "생활체육", "동호회", "대회", "운동 프로그램", "스포츠 강좌")),
)


def _culture_types_from_query(types: str = "", query: str = "") -> str:
    """도구 인자 types(명시) > 사용자 말(query) 키워드 > 4종 전부 — 콤마 문자열로."""
    picked = [t.strip() for t in str(types or "").split(",") if t.strip() in CULTURE_TYPES]
    if not picked:
        q = str(query or "")
        for t, words in _CULTURE_KEYWORDS:
            if any(w in q for w in words) and t not in picked:
                picked.append(t)
        # '점자도서관' 에는 '도서관' 이 들어 있다 — 점자도서관을 물었으면 책나래 도서관은 '책나래' 를 말했을 때만 더한다
        if "braille_lib" in picked and "booknarae_lib" in picked and "책나래" not in q:
            picked.remove("booknarae_lib")
        # '운동 프로그램'·'스포츠 강좌' 는 체육회(프로그램 문의처) 질문이다 — 그 안의 '운동'·'스포츠' 로
        # 체육시설까지 끌어오지 않는다. 체육시설 고유 낱말(체육관·수영 등)이 따로 있으면 둘 다 둔다.
        if "sports_org" in picked and "sports_fac" in picked:
            fac_specific = ("체육시설", "체육관", "체육센터", "반다비", "수영", "헬스")
            if not any(w in q for w in fac_specific):
                picked.remove("sports_fac")
    return ",".join(picked or CULTURE_TYPES)


def _km_text(dist_m) -> str:
    try:
        d = float(dist_m)
    except (TypeError, ValueError):
        return ""
    if d < 1000:
        return "%dm" % round(d)
    km = ("%.1f" % (d / 1000.0)).rstrip("0").rstrip(".")   # 5000 → '5', 14800 → '14.8'
    return "약 %skm" % km


# ─────────────────────────────────────────────────────────────
# 지역 통계 조회 (과제 공개 데이터 OPEN API, v2.7.0)
#   모든 수치에 기준 시점·원천·지역 단위를 붙이게 하고, 뜻이 오해되기 쉬운 통계(의료이용 적용인구,
#   의무고용 사업체 고용률, 저상버스 운행 노선 비율)는 고정 설명 문구와 함께만 내보낸다.
# ─────────────────────────────────────────────────────────────
import openapi_client  # noqa: E402

LOCAL_STATS_TOPICS = ("registered", "welfare_facility", "medical_usage", "employment", "low_floor_bus")
_ANYANG_GU = ("만안구", "동안구")
_FIXED_NOTES = {
    "medical_usage": "이 값은 건강보험 장애인 '적용인구'(의료이용 통계)입니다. 등록장애인 수가 아닙니다.",
    "employment": "이 값은 의무고용 대상 사업체(상시 50인 이상)의 장애인 고용 현황입니다. 지역 장애인 전체의 고용률(조사 고용률)이 아닙니다.",
    "low_floor_bus": "이 값은 저상버스를 한 대라도 운행하는 노선의 비율입니다. 저상버스 차량 도입률이 아닙니다.",
}


def _split_city_gu(r: str):
    """'수원시팔달구' → ('수원시', '팔달구'). 앞에서 처음 나오는 시·군 뒤에 두 글자 이상이 남고 '구' 로 끝나야 한다.

    정규식 ^(.+?[시군])(.+구)$ 과 같은 결과를 낸다. 정규식은 시·군 글자가 여러 번 나오는 긴 입력에서
    되짚기가 입력 길이의 제곱으로 늘어 글자 위치를 한 번 훑는 방식으로 바꿨다.
    """
    if not r.endswith("구"):
        return None
    for i in range(1, len(r) - 2):
        if r[i] in "시군":
            return r[:i + 1], r[i + 1:]
    return None


def _local_region(region: str):
    """(시군명, 구명 또는 None, 지명 줄기). '안양'·'안양시' → 안양시, '만안구' → 안양시+만안구."""
    r = re.sub(r"\s+", "", region or "") or "안양시"
    for gu in _ANYANG_GU:
        if gu in r:
            return "안양시", gu, "안양"
    sg = _split_city_gu(r)                             # '수원시팔달구' → 수원시 + 팔달구
    if sg:
        return sg[0], sg[1], sg[0][:-1]
    if r.endswith(("시", "군")):
        return r, None, r[:-1]
    if r.endswith("구"):
        return r, r, r[:-1]
    return r + "시", None, r


def _topic_from_query(topic: str, query: str) -> str:
    t = (topic or "").strip().lower()
    if t in LOCAL_STATS_TOPICS:
        return t
    q = query or ""
    if any(k in q for k in ("시설", "거주", "보호작업장", "자립생활", "센터", "정원")):
        return "welfare_facility"
    if any(k in q for k in ("의료", "진료", "병원")):
        return "medical_usage"
    if any(k in q for k in ("고용", "취업", "일자리", "의무고용")):
        return "employment"
    if any(k in q for k in ("저상", "버스")):
        return "low_floor_bus"
    return "registered"


def _num(v):
    try:
        return int(round(float(v)))
    except (TypeError, ValueError):
        return None


async def _stats_registered(sigun, gu):
    data = await openapi_client.get("/basic/housing/reg/local/summary", {"sigunName": sigun})
    if not isinstance(data, dict) or data.get("status") in ("error", "not_found"):
        return data if isinstance(data, dict) else openapi_client._err("응답 형식 오류")
    out = {"sigun": sigun, "sources": []}
    for key, label in (("gg_emd", "경기도 읍면동 집계"), ("kosis", "KOSIS 장애인현황")):
        src = data.get(key)
        if not src:
            continue
        when = ("%s 기준" % src["base_dt"]) if src.get("base_dt") else ("%s년 말 기준" % src.get("year"))
        item = {"source": src.get("source_name") or label, "when": when,
                "total": src.get("total_cnt"), "severe": src.get("sev_cnt"), "mild": src.get("nsev_cnt"),
                "by_gu": [{"gu": g.get("name"), "total": g.get("total_cnt"), "severe": g.get("sev_cnt")}
                          for g in (src.get("by_gu") or [])]}
        if gu:
            item["gu_value"] = next((g for g in item["by_gu"] if g["gu"] == gu), None)
        if src.get("by_type"):
            item["top_types"] = [{"type": t.get("name"), "total": t.get("total_cnt")} for t in src["by_type"][:5]]
        out["sources"].append(item)
    out["notes"] = data.get("notes") or []
    return out


async def _stats_welfare(sigun, stem):
    data = await openapi_client.get("/poi/welfare-facility/search/paging",
                                    {"page": 0, "size": 1000, "sigunName": stem})
    if not isinstance(data, dict) or data.get("status") in ("error", "not_found"):
        return data if isinstance(data, dict) else openapi_client._err("응답 형식 오류")
    rows = [r for r in (data.get("content") or []) if (r.get("sigun_name") or "").startswith(stem)]
    groups = {}
    for r in rows:
        g = groups.setdefault(r.get("facility_type"), {"type": r.get("facility_type_name"), "count": 0,
                                                       "capacity": 0, "current": 0, "names": []})
        g["count"] += 1
        g["capacity"] += r.get("capacity_cnt") or 0
        g["current"] += r.get("current_cnt") or 0
        if len(g["names"]) < 5:
            g["names"].append(r.get("name"))
    checked = max((r.get("checked_dt") or "" for r in rows), default="")
    return {"sigun": sigun, "source": "경기도 장애인복지시설 현황(경기데이터드림)",
            "when": ("%s 확인" % checked) if checked else None, "total_facilities": len(rows),
            "by_type": list(groups.values())}


async def _stats_medical(sigun, gu, stem):
    data = await openapi_client.get("/basic/health/medicalUsg/latest")
    if not isinstance(data, dict) or data.get("status") in ("error", "not_found"):
        return data if isinstance(data, dict) else openapi_client._err("응답 형식 오류")
    items = [x for x in (data.get("items") or []) if (x.get("c1Nm") or "").strip().startswith(sigun)
             and x.get("c2Nm") in ("적용인구", "진료실인원")]
    if gu:
        items = [x for x in items if gu in (x.get("c1Nm") or "")]
    if not items:
        return {"status": "not_found", "message": "%s 의료이용 자료가 없습니다." % (gu or sigun)}
    year = max(int(x["prdDe"]) for x in items)
    rows = {}
    for x in items:
        if int(x["prdDe"]) != year:
            continue
        name = (x.get("c1Nm") or "").strip()
        rows.setdefault(name, {})[x["c2Nm"]] = _num(x.get("data"))
    if not gu and sigun in rows and len(rows) > 1:         # 시 합계 행이 있으면 그것만(구 값과 겹쳐 더하지 않는다)
        rows = {sigun: rows[sigun]}
    parts = [{"area": k, "covered_population": v.get("적용인구"), "patients": v.get("진료실인원")}
             for k, v in sorted(rows.items())]
    out = {"sigun": sigun, "source": "장애인건강보건통계(보건복지부) — 장애인 의료이용 현황", "when": "%d년" % year,
           "areas": parts, "fixed_note": _FIXED_NOTES["medical_usage"]}
    if len(parts) > 1:
        out["sum_covered_population"] = sum(p["covered_population"] or 0 for p in parts)
        out["sum_note"] = "구 값을 더한 값입니다."
    return out


async def _stats_employment(sigun, stem):
    data = await openapi_client.get("/emp/emp/region")
    if isinstance(data, dict):
        return data
    # 지역 이름은 '경기 안양시' 형식 — 끝이 시군명과 같아야 한다(경기 광주시 ≠ 광주광역시 자치구)
    rows = [r for r in (data or []) if re.sub(r"\s+", "", r.get("region") or "").endswith(sigun)]
    if not rows:
        return {"status": "not_found", "message": "%s 고용 자료가 없습니다." % sigun}
    r = max(rows, key=lambda x: x.get("year") or 0)
    return {"sigun": sigun, "source": "한국장애인고용공단 지역별 장애인 고용 현황", "when": "%s년" % r.get("year"),
            "region": r.get("region"), "companies": r.get("companyCount"), "workers": r.get("workerCount"),
            "disabled_workers_weighted": r.get("severe2xCount"), "rate_percent": r.get("severe2xRate"),
            "fixed_note": _FIXED_NOTES["employment"]}


async def _stats_low_floor(sigun, stem):
    allr = await openapi_client.get("/transit/bus/routes/search/paging", {"page": 0, "size": 2, "regionName": stem})
    low = await openapi_client.get("/transit/bus/routes/search/paging",
                                   {"page": 0, "size": 2, "regionName": stem, "lowBusYn": "Y"})
    for d in (allr, low):
        if not isinstance(d, dict) or d.get("status") in ("error", "not_found"):
            return d if isinstance(d, dict) else openapi_client._err("응답 형식 오류")
    total, lowc = allr.get("total") or 0, low.get("total") or 0
    base = next((c.get("low_bus_base_dt") for d in (low, allr) for c in (d.get("content") or [])
                 if isinstance(c, dict) and c.get("low_bus_base_dt")), None)
    return {"sigun": sigun, "source": "경기도 버스노선·저상버스 운행 노선(경기버스정보)",
            "when": ("%s 기준" % base) if base else None, "routes": total, "low_floor_routes": lowc,
            "ratio_percent": round(lowc * 100.0 / total, 1) if total else None,
            "fixed_note": _FIXED_NOTES["low_floor_bus"]}


async def tool_lookup_local_stats(topic: str = "", region: str = "안양시", query: str = "") -> dict:
    """지역 장애인 통계 조회 — 등록장애인 수, 장애인복지시설 수·정원, 의료이용, 의무고용, 저상버스 노선.

    과제 공개 데이터 OPEN API(09)를 부른다. 응답의 각 수치에 원천·기준 시점·지역 단위를 붙인다.
    """
    if not openapi_client.enabled():
        return openapi_client._err("통계 조회 서비스가 설정되지 않았습니다.")
    sigun, gu, stem = _local_region(region)
    t = _topic_from_query(topic, query)
    if t == "registered":
        result = await _stats_registered(sigun, gu)
    elif t == "welfare_facility":
        result = await _stats_welfare(sigun, stem)
    elif t == "medical_usage":
        result = await _stats_medical(sigun, gu, stem)
    elif t == "employment":
        result = await _stats_employment(sigun, stem)
    else:
        result = await _stats_low_floor(sigun, stem)
    if isinstance(result, dict) and result.get("status") in ("error", "not_found"):
        if result.get("status") == "not_found":
            result["ai_instruction"] = ("%s 자료가 없다고 분명히 말하세요. 다른 지역 값이나 추정값을 대신 말하지 마세요. "
                                        "필요하면 시청 장애인복지과에 문의하시라고 안내하세요." % (gu or sigun))
        result["tool_name"] = "lookup_local_stats"
        return result
    ai = ("숫자를 말할 때마다 원천(source)과 기준 시점(when)과 지역 단위를 함께 말하세요. 예: '경기도 읍면동 집계로 "
          "2025년 8월 7일 기준 안양시 등록장애인은 이만 천칠백사십사 명입니다'. 숫자는 한국어 발화체로 읽으세요. "
          "결과에 없는 숫자를 만들지 마세요. ")
    if t == "registered":
        ai += ("원천이 둘이면 두 값을 각각 원천·기준 시점과 함께 말하고, 기준 시점이 달라 값이 다르다고 덧붙이세요. "
               "안양시는 만안구와 동안구로 나뉘며 시 값은 두 구를 더한 값이라고 밝히세요. ")
        if gu:
            ai += "사용자가 %s 를 물었으니 gu_value 를 먼저 말하세요. " % gu
    if result.get("fixed_note"):
        ai += "반드시 이 설명을 함께 말하세요: '%s' " % result["fixed_note"]
    if t == "welfare_facility":
        ai += ("종류별 시설 수를 말하고, 거주·보호작업장은 정원·현원을 함께 말하세요. 이 자료는 경기도 자료이며 "
               "확인일(when)을 덧붙이세요. 시설 이름은 사용자가 원할 때만 2~3곳 말하세요. ")
    return {"status": "success", "tool_name": "lookup_local_stats", "topic": t, "region": gu or sigun,
            "result": result, "ai_instruction": ai}


async def tool_find_culture_sports(lat: float = None, lng: float = None, place: str = "",
                                   types: str = "", query: str = "", radius_m: int = 5000) -> dict:
    """점자도서관 · 책나래 신청 도서관 · 장애인체육시설 · 장애인체육회 근접 조회(경기도 자료).

    종류별로 반경 안 가까운 곳, 반경 안에 없으면 가장 가까운 곳을 '반경 밖'(beyond_radius)으로 받는다
    (점자도서관은 경기도 5곳뿐이라 안양에서 가장 가까운 곳도 수원·성남이다). 경로 안내 지역 밖
    (in_service_area=false)인 곳은 화면이 '여기로 안내' 를 숨기고 상담은 전화 문의를 권한다.
    """
    base = await _resolve_base(place, lat, lng, "find_culture_sports")
    if isinstance(base, dict):
        return base
    lat, lng, base_label = base
    tsel = _culture_types_from_query(types, query)
    try:
        radius_m = max(500, min(int(radius_m or 5000), 20000))
    except (TypeError, ValueError):
        radius_m = 5000
    data = await route_client.culture_nearby(lat, lng, types=tsel, radius_m=radius_m,
                                             limit=3, fallback=True, fallback_limit=2)
    if isinstance(data, dict) and data.get("status") == "error":
        return data
    items = []
    for it in (data.get("items") or []):
        if not isinstance(it, dict) or it.get("facility_type") not in CULTURE_TYPES:
            continue
        items.append({
            "facility_type": it.get("facility_type"),
            "type_label": CULTURE_TYPE_LABEL.get(it.get("facility_type")),
            "type_desc": it.get("type_desc"),
            "name": it.get("name"), "addr": it.get("addr"),
            "dist_m": it.get("dist_m"), "dist_text": _km_text(it.get("dist_m")),
            "beyond_radius": bool(it.get("beyond_radius")),
            # 길안내 지역 안이라고 확인된 곳(true)만 화면이 '여기로 안내' 를 보인다. 값이 없으면(None) 숨긴다
            "in_service_area": it.get("in_service_area"),
            "tel": it.get("tel"), "homepage": it.get("homepage"),
            "source_label": it.get("source_label"),
            "lat": it.get("lat"), "lng": it.get("lng"),
        })
    by_type = {}
    for it in items:
        by_type[it["facility_type"]] = by_type.get(it["facility_type"], 0) + 1
    radius_text = _km_text(radius_m).replace("약 ", "")
    ai = (("기준 위치는 %s 입니다. " % base_label if base_label else "")
          + "가장 가까운 한 곳만 이름·거리(dist_text)·전화번호로 말하세요(여러 종류를 함께 물었으면 종류마다 한 곳). "
          + _ONE_AT_A_TIME +
          "beyond_radius 가 true 인 곳은 '반경 %s 안에는 없고, 경기도 자료 중 가장 가까운 곳은 ○○(dist_text)'라고 "
          "가까운 곳과 분명히 구분해 말하세요. 이 자료는 경기도 자료라 서울 등 인접 지역의 더 가까운 시설이 "
          "빠져 있을 수 있으니 '가장 가까운 곳'이라고 단정하지 마세요. "
          "운영시간과 이용 대상(회원 등록 여부 등)은 자료에 없으니 방문 전에 전화로 확인하시라고 하세요. " % radius_text)
    if "booknarae_lib" in by_type:
        ai += ("책나래 신청 도서관은 '장애인이 책을 무료 택배로 빌려 볼 수 있는 책나래 서비스를 신청할 수 있는 "
               "도서관'이라고 한 번 풀어 설명하세요. 책나래는 도서관에 가지 않고 택배로 받는 서비스이니, "
               "신청 방법은 그 도서관에 전화로 물어보시라고 하세요. ")
    if "braille_lib" in by_type:
        ai += "점자도서관은 점자·녹음(음성) 도서를 빌려 주는 시각장애인 도서관이라고 설명하세요. "
    if "sports_org" in by_type:
        ai += "장애인체육회는 시설이 아니라 생활체육 프로그램·대회를 문의하는 단체 사무국이라고 말하세요. "
    if any(it["in_service_area"] is not True for it in items):
        ai += ("in_service_area 가 true 가 아닌 곳은 길안내 지역 밖이라 경로 안내는 할 수 없으니 전화로 문의하거나 "
               "대중교통을 이용하시라고 하세요. ")
    if items:
        ai += "길안내 지역 안이면 화면 카드의 '여기로 안내'로 경로를 받을 수 있습니다 — 이 말은 사용자가 가는 길을 물을 때만 하세요. "
    else:
        ai += ("찾는 시설이 없다고 분명히 말하세요. 이 자료는 경기도 자료라 경기도 밖 시설은 알 수 없다고 "
               "덧붙이세요. 시설을 지어내지 마세요. ")
    return {
        "status": "success",
        "tool_name": "find_culture_sports",
        "base_label": base_label,
        "types": tsel,
        "radius_m": radius_m,
        "count": len(items),
        "count_by_type": by_type,
        "region_note": data.get("region_note"),
        "items": items,
        "ui_action": {
            "action": "show_culture",
            "payload": {"items": items, "types": tsel, "base_label": base_label,
                        "base": {"lat": lat, "lng": lng}, "radius_m": radius_m},
        },
        "ai_instruction": ai,
    }


async def tool_check_building_accessibility(name: str = "", lat: float = None, lng: float = None,
                                            place: str = "") -> dict:
    """건물 편의시설 — "○○ 휠체어로 들어갈 수 있어?", "보건소에 장애인 화장실 있어?".

    장애인편의시설 실태조사(한국사회보장정보원) 기준. 항목은 3상태이며 unknown 은 '자료 없음'이다.
    """
    name = (name or place or "").strip()
    data = await route_client.facility_accessibility(q=name, lat=lat, lng=lng, limit=3)
    if isinstance(data, dict) and data.get("status") == "error":
        if not name and lat is None:
            return {"status": "need_location", "tool_name": "check_building_accessibility",
                    "ai_instruction": "어느 건물인지 이름을 말씀해 달라고 짧게 요청하세요."}
        return data
    label = {"entrance_ramp": "주출입구 턱 없음(경사로)", "entrance_door": "주출입구 문",
             "approach_road": "주출입구 접근로", "elevator": "승강기", "dis_toilet": "장애인 화장실",
             "dis_parking": "장애인 주차구역", "guide_facility": "안내설비"}
    items = []
    for it in (data.get("items") or []):
        st = it.get("status") or {}
        items.append({
            "name": it.get("name"), "facility_type": it.get("facl_type"), "addr": it.get("addr"),
            "dist_m": it.get("dist_m"),
            "entry_status": it.get("entry_status") or "unknown",
            "has": it.get("has") or [], "lacks": it.get("lacks") or [],
            "no_data": [label[k] for k, v in st.items() if v == "unknown" and k in label],
            "from_text": [label[k] for k, v in (it.get("basis") or {}).items() if v == "text" and k in label],
            "survey_date": it.get("base_dt"),
            "source_label": it.get("source_label"),
        })
    if items:
        ai = ("첫 결과가 사용자가 말한 건물이 맞는지 이름으로 확인하고, 다르면 '비슷한 이름의 ○○ 자료만 있다'고 "
              "말하세요. has(있음)·lacks(없음)를 나눠 짧게 말하고, no_data 항목은 '자료가 없다'고 하되 '없다'고 "
              "하지 마세요. entry_status 가 yes 면 주출입구에 턱이 없다고 조사된 곳입니다. 장애인편의시설 "
              "실태조사 기준이며 현장이 바뀌었을 수 있으니 방문 전 건물에 확인을 권하세요. "
              "가는 길이 필요하면 plan_accessible_route 로 안내할 수 있다고 제안하세요. ")
    else:
        ai = ("이 건물은 장애인편의시설 실태조사 자료에 없다고 정직하게 말하세요. 없는 정보를 지어내지 말고, "
              "건물 관리사무소나 대표번호로 확인을 권하세요. 필요하면 google_search 로 찾아볼 수 있습니다. ")
    return {"status": "success", "tool_name": "check_building_accessibility", "query": name or None,
            "count": len(items), "items": items, "ai_instruction": ai}


async def tool_find_service_providers(service: str = "", district: str = "", name: str = "") -> dict:
    """장애인 서비스 제공기관 — 주간활동·방과후·발달재활 바우처 사용처·거주시설·활동지원 등(안양 명부)."""
    data = await route_client.service_providers(service=service, district=district, q=name, limit=5)
    if isinstance(data, dict) and data.get("status") == "error":
        return data
    items = [{"name": it.get("name"), "services": it.get("services") or [], "addr": it.get("addr"),
              "tel": it.get("tel")} for it in (data.get("items") or []) if isinstance(it, dict)]
    base = data.get("base_date")
    if items:
        ai = ("한 곳만 이름·제공 서비스·전화번호로 말하세요. " + _ONE_AT_A_TIME + "%s 기준 명부라 운영 여부와 빈자리는 기관에 전화로 "
              "확인하시라고 권하세요. 바우처·주간활동 같은 서비스는 먼저 행정복지센터에 신청해 자격을 받아야 "
              "이용할 수 있으니, 신청 방법을 물으면 정책 도구(search_by_keyword)로 안내하세요. "
              "전체 %d곳이 있습니다. " % (base or "적재 시점", data.get("total", len(items))))
    else:
        ai = ("조건에 맞는 제공기관이 명부에 없다고 말하고, 서비스 종류나 구를 바꿔 다시 찾아볼지 물어보세요. "
              "안양시 장애인복지 담당 부서나 보건복지상담센터 129 로도 안내받을 수 있습니다. ")
    return {"status": "success", "tool_name": "find_service_providers", "base_date": base,
            "total": data.get("total", len(items)), "count": len(items), "items": items,
            "ai_instruction": ai}


async def tool_find_standard_workplaces(district: str = "", keyword: str = "", sigungu: str = "안양") -> dict:
    """장애인 표준사업장(한국장애인고용공단 인증) — 업종·구로 좁힌다. 채용공고는 다루지 않는다."""
    data = await route_client.std_workplaces(sigungu=sigungu or "안양", q=keyword, district=district, limit=5)
    if isinstance(data, dict) and data.get("status") == "error":
        return data
    items = [{"name": it.get("name"), "business": it.get("business"), "addr": it.get("addr"),
              "tel": it.get("tel"), "cert_date": it.get("cert_date")}
             for it in (data.get("items") or []) if isinstance(it, dict)]
    base = data.get("base_date")
    ai = (("한 곳만 이름·업종·전화번호로 말하세요. " + _ONE_AT_A_TIME + "표준사업장은 장애인 고용 요건을 갖춰 인증받은 사업장이며, "
           "지금 채용 중인지는 알 수 없으니 회사나 한국장애인고용공단(1588-1519)에 문의하시라고 권하세요. "
           "%s 기준 인증 현황입니다. " % (base or "적재 시점")) if items else
          "조건에 맞는 표준사업장이 없다고 말하고, 업종이나 지역을 바꿔 찾아볼지 물어보세요. ")
    return {"status": "success", "tool_name": "find_standard_workplaces", "base_date": base,
            "total": data.get("total", len(items)), "count": len(items), "items": items,
            "ai_instruction": ai}


# ─────────────────────────────────────────────────────────────
# 도구 #10 — 주변 정류장·역 (#248, 02 v1.11.1 /transit/access-points)
# ─────────────────────────────────────────────────────────────
async def tool_find_nearby_transit(lat: float = None, lng: float = None,
                                   place: str = "", radius_m: int = 500,
                                   profile: str = DEFAULT_PROFILE) -> dict:
    """현재 위치(또는 말한 기준 장소) 주변의 버스 정류장·지하철역.

    lat/lng 은 live_bridge 가 프런트의 현재 위치를 주입한다(place 미지정 시).
    ⚠️ 정류장의 accessible 은 None(미판정)일 수 있다 — 저상버스 정차 여부가
    정적 데이터에 없어 판정하지 않은 것이지 "이용 불가"가 아니다.
    소비 측은 accessible_status(yes/no/unknown) 로만 판단해야 한다.
    """
    base_label = None
    if place:
        # 이름을 못 찾음 / 범위 밖을 구분한다 — _resolve_base 와 같은 규칙
        hit = await _resolve_place(place)
        if hit is None:
            return _place_not_found("기준 위치", place, "find_nearby_transit")
        if await _outside_place(hit):
            return _out_of_service_area("기준 위치", str(place).strip() or hit["label"],
                                        "find_nearby_transit")
        lat, lng, base_label = hit["lat"], hit["lng"], hit["label"]
    if lat is None or lng is None:
        return {
            "status": "need_location",
            "tool_name": "find_nearby_transit",
            "ai_instruction": (
                "현재 위치를 알 수 없다고 안내하고, 화면의 위치 권한을 허용하거나 "
                "기준 장소 이름(예: 안양역 근처)을 말씀해 달라고 짧게 요청하세요."
            ),
        }
    try:
        radius_m = max(100, min(int(radius_m or 500), 2000))
    except (TypeError, ValueError):
        radius_m = 500

    data = await route_client.transit_access(lat, lng, radius_m=radius_m, profile=profile)
    if isinstance(data, dict) and data.get("status") == "error":
        return data
    items = (data.get("items") if isinstance(data, dict) else data) or []

    out = []
    for it in items[:8]:
        if not isinstance(it, dict):
            continue
        routes = []
        for r in (it.get("routes") or [])[:12]:
            if isinstance(r, dict):
                routes.append({
                    "name": r.get("name"),
                    "type": r.get("type"),
                    "end_station": r.get("end_station"),
                    "station_seq": r.get("station_seq"),
                })
            else:
                routes.append({"name": r})
        item = {
            "type": it.get("type"),
            "name": it.get("name"),
            "poi_id": it.get("poi_id"),
            "dist_m": it.get("dist_m"),
            "mobile_no": it.get("mobile_no"),
            "center_yn": it.get("center_yn"),
            "accessible": it.get("accessible"),
            "accessible_status": it.get("accessible_status")
                                 or ("unknown" if it.get("accessible") is None
                                     else ("yes" if it.get("accessible") else "no")),
            "warnings": it.get("warnings") or [],
            "routes": routes,
        }
        if it.get("type") == "transit_station":
            # 02 가 주는 역 설비 요약을 버리지 않는다 — 개수·리프트·장애인화장실(3상태)
            item.update({
                "line": it.get("line"),
                "elevator_cnt": it.get("elevator_cnt"),
                "wheelchair_lift_cnt": it.get("wheelchair_lift_cnt"),
                "dis_toilet_status": it.get("dis_toilet_status")
                                     or ("yes" if it.get("dis_toilet_yn") else "unknown"),
            })
        out.append(item)

    return {
        "status": "success",
        "tool_name": "find_nearby_transit",
        "base_label": base_label,
        "radius_m": radius_m,
        "count": len(out),
        "items": out,
        "ai_instruction": (
            ("기준 위치는 %s 입니다. " % base_label if base_label else "")
            + "가장 가까운 한 곳만 이름·거리와 함께 말하세요. " + _ONE_AT_A_TIME +
            "accessible_status 가 unknown 인 정류장은 '이용 불가'가 아니라 "
            "'저상버스 정차 여부는 실시간 도착정보로 확인이 필요하다'고 말하세요. "
            "버스 방면은 end_station(종점명)으로 안내하되, 양방향 종점명이 같은 순환 "
            "노선은 station_seq(경유 순번) 차이로 구분됨을 알리고 정류장 이름·위치로 "
            "확인을 권하세요. 같은 번호라도 유형(마을버스/일반형시내버스)이 다르면 "
            "다른 노선이므로 유형을 함께 말하세요. warnings 가 있으면 반드시 알리세요. "
            "지하철역은 elevator_cnt(승강기 수)와 dis_toilet_status 를 짧게 덧붙이되, "
            "dis_toilet_status 가 unknown 이면 '자료 없음'이지 '없음'이 아닙니다. "
            "정류장의 실시간 도착·저상 여부는 get_bus_arrivals 로 확인할 수 있다고 안내하세요."
        ),
    }


# ─────────────────────────────────────────────────────────────
# 도구 #12 — 정류장 실시간 도착·저상버스 (v1.39.0, 02 v1.19.0 /transit/bus/arrivals)
# ─────────────────────────────────────────────────────────────
def _low_floor_tier_note(lj: dict, route_name) -> str:
    t = lj.get("tier")
    name = lj.get("route_name") or route_name or ""
    if t == 1:
        return "저상버스 %s번이 약 %d분 뒤 도착 예정" % (name, int(lj.get("predict_min") or 0))
    if t == 2:
        return "저상버스 %s번이 운행 중(약 %s 정거장 전)" % (name, lj.get("stops_away"))
    if t == 3:
        return "현재 운행 중인 저상버스가 없어 일반 버스 기준으로 안내"
    return "실시간 저상버스 정보를 확인하지 못함"


def _next_low_floor_note(nlf: dict, route_name) -> str:
    """승차 정류장에 오는 저상버스 한 문장 — 도착 예정(분)을 모르면 분을 말하지 않는다.

    실시간 응답의 predict_min 은 None 일 수 있다(차량 위치는 잡혔지만 도착 예정 시간이
    아직 계산되지 않은 경우). "%d" 서식에 None 이 들어가면 TypeError 로 경로 안내 전체가
    실패하므로, 숫자로 바꿀 수 있을 때만 분을 넣는다.
    """
    name = nlf.get("route_name") or route_name or ""
    try:
        minutes = int(nlf.get("predict_min"))
    except (TypeError, ValueError):
        return "승차 정류장에 저상버스 %s번이 오고 있습니다(도착 예정 시간은 확인되지 않음)" % name
    return "승차 정류장에 저상버스 %s번이 약 %d분 뒤 도착 예정" % (name, minutes)


def _brief_low_floor(nlf: dict) -> dict:
    return {"route_name": nlf.get("route_name"), "route_type": nlf.get("route_type"),
            "end_station": nlf.get("end_station"), "predict_min": nlf.get("predict_min"),
            "stops_away": nlf.get("stops_away"), "plate_no": nlf.get("plate_no")}


def _brief_station(fac) -> Optional[dict]:
    """02 지하철 leg 의 역 설비 요약을 모델이 읽기 좋게 줄인다."""
    if not isinstance(fac, dict) or not fac:
        return None
    return {
        "elevators": [_loc_text(e) for e in (fac.get("elevators") or [])[:3]],
        "lifts": [_loc_text(l) for l in (fac.get("lifts") or [])[:2]],
        "dis_toilet": fac.get("dis_toilet") or "unknown",
        "safety_plate": fac.get("safety_plate") or "unknown",
        "elevator_cnt": fac.get("elevator_cnt"),
        "wheelchair_lift_cnt": fac.get("wheelchair_lift_cnt"),
    }


def _loc_text(u: dict) -> str:
    ex = (u.get("exit_no") or "").strip()
    loc = (u.get("detail_loc") or "").strip()
    if ex and ex != "내부":
        head = "%s번 출입구" % ex if ex.replace("~", "").replace(" ", "").isdigit() else "출입구 " + ex
    else:
        head = "역사 내부"
    return ("%s — %s" % (head, loc)) if loc else head


async def _nearest_stop(lat: float, lng: float, profile: str) -> Optional[dict]:
    data = await route_client.transit_access(lat, lng, radius_m=400, profile=profile)
    if isinstance(data, dict) and data.get("status") == "error":
        return None
    items = (data.get("items") if isinstance(data, dict) else data) or []
    for it in items:
        if isinstance(it, dict) and it.get("type") == "transit_stop" and it.get("poi_id"):
            return it
    return None


def _arrival_line(it: dict) -> dict:
    vs = it.get("vehicles") or []
    return {
        "route_name": it.get("route_name"), "route_type": it.get("route_type"),
        "end_station": it.get("end_station"),
        "vehicles": [{"predict_min": v.get("predict_min"), "stops_away": v.get("stops_away"),
                      "low_floor": v.get("low_floor")} for v in vs[:2]],
        "low_floor_soon": any(v.get("low_floor") for v in vs),
    }


def _bus_no(text) -> str:
    """버스 번호 비교용 정규화 — 번호 부분만 남기고 대문자로 ('51번 버스' → '51').

    인자: text — 이용자가 말한 번호 표현 또는 도착정보의 노선 이름(None 허용).
    반환: 공백과 "마을버스"·"버스"·"번"·노선 유형어(일반·광역·좌석·직행·시내·저상)를 뗀 대문자 문자열. 남는 것이 없으면 "".

    뗄 말을 끝에서만 찾으면 말의 순서에 따라 번호가 남지 않는다:
      "5번 마을버스" → "5번마을",  "마을버스 5" → "마을버스5"
    둘 다 도착정보의 노선 이름 "5" 와 일치하지 않아, 정류장에 있는 노선을 없다고 답하게 된다.
    그래서 위치와 무관하게 뗀다. 긴 말("마을버스")을 먼저 떼야 "마을"이 남지 않는다.
    번호 자체는 건드리지 않는다 — "5-1"·"M5333" 의 '-' 와 영문자는 노선을 가르는 부분이고,
    비교는 호출부에서 완전 일치로만 하므로 "5" 가 "51"·"5-1" 에 걸리지 않는다.
    """
    s = re.sub(r"\s+", "", str(text or ""))
    s = re.sub(r"마을버스|버스|번", "", s)
    # 노선 유형을 붙여 말한 경우("일반 51번", "광역버스 3330") — 유형어는 번호가 아니므로 뗀다.
    # 도착정보의 노선 이름에는 유형어가 없어(숫자·영문자·'-' 뿐) 이 치환이 번호를 깎지 않는다.
    s = re.sub(r"마을|일반|광역|좌석|직행|시내|저상", "", s)
    return s.upper()


def _filter_arrivals_by_route_name(items: list, route_name: str):
    """도착 항목을 이용자가 물은 노선 번호로 거른다.

    인자: items — _arrival_line 결과 목록, route_name — 이용자가 말한 번호("51", "51번").
    반환: (목록, matched)
      - route_name 이 비어 있으면 (items, None) — 거르지 않았다는 뜻
      - 일치하는 노선이 있으면 (그 노선들만, True)
      - 일치하는 노선이 없으면 (items 전체, False) — 빈 목록을 주면 모델이 "버스가 없다"고
        단정하므로 전체를 돌려주고, 호출부가 그 사실을 응답에 표시한다
    번호는 완전 일치로만 본다 — '5' 가 '51'·'5-1' 에 걸리면 다른 노선을 안내하게 된다.
    """
    want = _bus_no(route_name)
    if not want:
        return items, None
    hit = [it for it in items if _bus_no(it.get("route_name")) == want]
    if hit:
        return hit, True
    return items, False


def _low_floor_from_lines(lines: list) -> Optional[dict]:
    """거른 노선들 안에서 가장 먼저 오는 저상 차량 — next_low_floor 와 같은 모양.

    경로 서비스가 주는 next_low_floor 는 정류장 전체 기준이라, 노선 번호로 거른 뒤에는
    그 노선의 차량이 아닐 수 있다. 거른 목록의 차량(노선당 최대 2대)에서 다시 고른다.
    도착 예정(분)을 모르는 차량은 뒤로 보낸다. 없으면 None.
    """
    best = None
    for ln in lines:
        for v in (ln.get("vehicles") or []):
            if not v.get("low_floor"):
                continue
            pm = v.get("predict_min")
            key = pm if isinstance(pm, (int, float)) else float("inf")
            if best is None or key < best[0]:
                best = (key, {"route_name": ln.get("route_name"), "route_type": ln.get("route_type"),
                              "end_station": ln.get("end_station"), "predict_min": pm,
                              "stops_away": v.get("stops_away"), "plate_no": None})
    return best[1] if best else None


async def tool_get_bus_arrivals(station_id: str = "", route_id: str = "", place: str = "",
                                station_name: str = "", lat: float = None, lng: float = None,
                                profile: str = DEFAULT_PROFILE, route_name: str = "") -> dict:
    """정류장의 실시간 도착정보 — "저상버스 언제 와", "다음 버스 저상이야?".

    route_name 은 이용자가 물은 버스 번호다("51번 몇 분 남았어" → "51"). 도구 선언에 있는
    인자라 모델이 보내며, 값이 있으면 도착 항목을 그 번호로 걸러 돌려준다. 일치하는 노선이
    없으면 전체를 돌려주고 route_name_matched=False 로 표시한다.

    정류장은 (1) station_id (2) 안내 중 버스 구간의 승차 정류장(세션 주입)
    (3) place 로 말한 장소 근처 (4) 현재 위치 근처 순으로 정한다.
    저상버스가 잡히지 않은 것은 "없다"가 아니라 "도착정보의 두 대 안에 없다"이다 —
    그 구분을 ai_instruction 에 그대로 싣는다.
    """
    base_label = station_name or None
    if not station_id:
        if place:
            # 이름을 못 찾음 / 범위 밖을 구분한다 — _resolve_base 와 같은 규칙.
            # 도구 이름을 담고 ui_action 은 싣지 않는다(화면의 경로를 지우지 않는다).
            hit = await _resolve_place(place)
            if hit is None:
                return _place_not_found("기준 위치", place, "get_bus_arrivals")
            if await _outside_place(hit):
                return _out_of_service_area("기준 위치", str(place).strip() or hit["label"],
                                            "get_bus_arrivals")
            lat, lng = hit["lat"], hit["lng"]
            base_label = hit["label"]
        if lat is None or lng is None:
            return {
                "status": "need_location",
                "tool_name": "get_bus_arrivals",
                "ai_instruction": (
                    "어느 정류장인지 알 수 없다고 짧게 안내하고, 위치 권한을 허용하거나 "
                    "정류장·장소 이름을 말씀해 달라고 요청하세요."
                ),
            }
        stop = await _nearest_stop(lat, lng, profile)
        if stop is None:
            return {
                "status": "no_stop_nearby",
                "tool_name": "get_bus_arrivals",
                "base_label": base_label,
                "ai_instruction": "주변 400m 안에 버스 정류장을 찾지 못했다고 짧게 안내하세요.",
            }
        station_id = str(stop["poi_id"])
        base_label = "%s 정류장%s" % (stop.get("name"),
                                   "(%s)" % stop["mobile_no"] if stop.get("mobile_no") else "")

    def _unavailable(d: dict) -> dict:
        # 경로 서비스가 도착정보를 주지 못한 경우의 응답(첫 조회·정류장 전체 재조회 공통)
        return {
            "status": "unavailable",
            "tool_name": "get_bus_arrivals",
            "station_id": station_id,
            "base_label": base_label,
            "reason": d.get("reason"),
            "ai_instruction": (
                "지금은 실시간 도착정보를 받아오지 못했다고 짧게 알리고, 정류장 안내판이나 "
                "잠시 뒤 다시 물어봐 달라고 안내하세요. 저상 여부를 추측하지 마세요."
            ),
        }

    data = await route_client.bus_arrivals(station_id, route_id=route_id or "")
    if isinstance(data, dict) and data.get("status") == "error":
        return data
    if data.get("status") != "success":
        return _unavailable(data)
    items = [_arrival_line(it) for it in (data.get("items") or [])]
    nlf = data.get("next_low_floor")
    nlf_brief = _brief_low_floor(nlf) if nlf else None
    # 이용자가 물은 노선 번호로 거른다(없으면 그대로). matched: None=거르지 않음
    route_name = str(route_name or "").strip()
    items, matched = _filter_arrivals_by_route_name(items, route_name)
    if matched is False and route_id:
        # route_id 로 좁힌 조회에서 물은 번호가 나오지 않은 경우 — 정류장 전체를 다시 조회한다.
        #   상황: 버스 구간 안내 중에는 세션이 승차 정류장(station_id)과 안내 노선(route_id)을
        #         함께 넣는다. 이때 이용자가 다른 번호를 물으면(9-3번 승차 안내 중 "51번 언제 와?")
        #         경로 서비스는 route_id 노선만 돌려주므로 이름 필터가 항상 "일치 없음"이 되고,
        #         곧 도착하는 51번을 "이 정류장 도착정보에 없다"고 답하게 된다.
        #   처리: route_id 없이 같은 정류장을 한 번 더 조회해 이름으로 거른다. route_id 와
        #         route_name 이 같은 노선이면 첫 조회에서 일치하므로 이 분기에 오지 않는다
        #         (조회 횟수·결과 모두 종전과 같다).
        #   재조회가 실패하면 "없다"고 말할 근거가 없다 — 물은 노선이 있는지 확인하지 못한
        #   것이므로 조회 실패 응답을 돌려준다(첫 조회 결과로 "없다"고 답하지 않는다).
        data = await route_client.bus_arrivals(station_id, route_id="")
        if isinstance(data, dict) and data.get("status") == "error":
            return data
        if data.get("status") != "success":
            return _unavailable(data)
        # 이 뒤의 결과는 정류장 전체 기준이다 — 응답의 route_id 와 "특정 노선만 조회" 문구를 뺀다
        route_id = ""
        items = [_arrival_line(it) for it in (data.get("items") or [])]
        nlf = data.get("next_low_floor")
        nlf_brief = _brief_low_floor(nlf) if nlf else None
        items, matched = _filter_arrivals_by_route_name(items, route_name)
    if matched:
        # 거른 뒤의 저상 차량은 그 노선 안에서 다시 고른다(전체 기준 값은 다른 노선일 수 있다)
        nlf_brief = _low_floor_from_lines(items)
        nlf = nlf_brief
    return {
        "status": "success",
        "tool_name": "get_bus_arrivals",
        "station_id": station_id,
        "route_id": route_id or None,
        "route_name": route_name or None,
        "route_name_matched": matched,
        "base_label": base_label,
        "count": len(items),
        "items": items[:6],
        "next_low_floor": nlf_brief,
        "ai_instruction": (
            ("%s 기준입니다. " % base_label if base_label else "")
            + (("물으신 %s번만 추린 결과입니다. " % _bus_no(route_name)) if matched else
               ("물으신 %s번은 지금 이 정류장 도착정보에 없습니다 — 그 사실을 먼저 말하고, "
                "아래는 이 정류장의 다른 노선이라고 밝히세요. " % _bus_no(route_name))
               if matched is False else "")
            + ("가장 빨리 오는 저상버스를 먼저 말하세요: next_low_floor 의 노선 번호·유형·"
               "방면(end_station)·도착 예정(분)·몇 정거장 전. "
               if nlf else
               "지금 도착정보에 잡힌 차량(노선당 최대 2대) 중에는 저상버스가 없다고 말하되, "
               "'저상버스가 없다'가 아니라 '지금 오는 차량은 저상이 아니다'로 표현하고 "
               "잠시 뒤 다시 확인해 드릴 수 있다고 안내하세요. ")
            + ("특정 노선(route_id)만 조회한 결과입니다. " if route_id else
               "다른 노선은 필요할 때만 1~2개 덧붙이세요. ")
            + "실시간 정보라 변동될 수 있음을 한 마디로 알리고, 2~3문장 안에서 끝내세요."
        ),
    }


# ─────────────────────────────────────────────────────────────
# 도구 #13 — 역 편의시설 (v1.39.0, 02 v1.19.0 /transit/station/facilities)
# ─────────────────────────────────────────────────────────────
def _station_query_name(text: str) -> str:
    q = re.sub(r"\s+", "", (text or "").strip())
    q = re.sub(r"(지하철)?역$", "", q) or q
    return q


async def tool_get_station_facilities(station: str = "", route_elevator: dict = None) -> dict:
    """역의 교통약자 편의시설 — "범계역 엘리베이터 어디 있어", "안양역 장애인 화장실 있어?".

    승강기·리프트는 출입구별 위치를, 화장실은 게이트 안/밖·출구를, 승강장은 안전발판·
    열차 이격거리를 답한다. 유무는 3상태다 — unknown 을 "없음"으로 말하면 틀린다.
    실시간 가동 여부는 제공기관 자료가 없어 답하지 않는다.
    """
    name = _station_query_name(station)
    if not name:
        return {
            "status": "need_station",
            "tool_name": "get_station_facilities",
            "ai_instruction": "어느 역인지 되물어 주세요. 안내 가능한 역은 %s 소재 지하철역입니다." % SERVICE_AREA,
        }
    data = await route_client.station_facilities(name=name)
    if isinstance(data, dict) and data.get("status") == "error":
        if "찾을 수 없" in (data.get("message") or ""):
            return {
                "status": "station_not_found",
                "tool_name": "get_station_facilities",
                "station": station,
                "ai_instruction": ("'%s' 역의 편의시설 자료를 찾지 못했다고 짧게 알리고, 안내 가능한 역은 "
                                   "%s 소재 지하철역(석수·관악·안양·명학·인덕원·평촌·범계)이라고 "
                                   "덧붙이세요." % (station, SERVICE_AREA)),
            }
        return data
    counts = data.get("counts") or {}
    status = data.get("status") if isinstance(data.get("status"), dict) else {}
    elevators = [_loc_text(e) for e in (data.get("elevators") or [])]
    lifts = [_loc_text(l) for l in (data.get("lifts") or [])]
    # 남·여 칸이 같은 위치로 두 줄 오므로 위치 문장 기준으로 합친다
    dis_toilets = list(dict.fromkeys(
        _loc_text({"exit_no": t.get("exit_no"),
                   "detail_loc": "%s%s" % ("게이트 %s " % ("안" if t.get("gate_inout") == "내" else "밖")
                                           if t.get("gate_inout") else "",
                                           t.get("detail_loc") or "")})
        for t in (data.get("toilets") or []) if t.get("disabled")))
    platforms = [{"platform_no": p.get("platform_no"), "updown": p.get("updown"),
                  "safety_plate": p.get("safety_plate"), "screen_door": p.get("screen_door"),
                  "gap_min_cm": p.get("gap_min_cm"), "gap_max_cm": p.get("gap_max_cm")}
                 for p in (data.get("platforms") or [])]
    gaps = [p["gap_max_cm"] for p in platforms if p.get("gap_max_cm") is not None]
    # 이 경로에서 탈(내릴) 승강장 (v2.34.0) — 틈은 승강장(방향)마다 다르다. 역 전체 최댓값을 말하면 탈 승강장보다
    # 훨씬 큰 값이 들릴 수 있다(관악역: 상행 최대 15.3cm, 안양 방면 하행 최대 10.8cm).
    ud = route_elevator.get("updown") if isinstance(route_elevator, dict) else None
    route_platform = next((p for p in platforms if ud and p.get("updown") == ud), None)
    re_ok = isinstance(route_elevator, dict) and route_elevator.get("text")
    car = route_elevator.get("car") if re_ok else None
    return {
        "status": "success",
        "tool_name": "get_station_facilities",
        "station": data.get("name"),
        "line": data.get("line"),
        "elevator_cnt": counts.get("elevator"),
        "escalator_cnt": counts.get("escalator"),
        "wheelchair_lift_cnt": counts.get("wheelchair_lift"),
        "elevators": elevators,
        "lifts": lifts,
        "dis_toilet_status": status.get("dis_toilet", "unknown"),
        "dis_toilets": dis_toilets,
        "dis_slope_status": status.get("dis_slope", "unknown"),
        "safety_plate_status": status.get("safety_plate", "unknown"),
        "platform_gap_max_cm": max(gaps) if gaps else None,
        "platforms": platforms,
        "route_platform": route_platform,
        "base_dt": data.get("base_dt"),
        "route_elevator": route_elevator if isinstance(route_elevator, dict) else None,
        "ai_instruction": (
            ("안내 중인 경로에서 이용할 승강기는 route_elevator.text 입니다. 엘리베이터를 물으면 이 승강기 하나만 "
             "말하세요(타는 역이면 탈 승강장 쪽 승강기, 내리는 역이면 내린 승강장의 승강기). "
             "다른 승강기 위치는 사용자가 물을 때만 elevators 에서 하나씩 말하세요. "
             + ("몇 번 칸에 타는지 물으면 route_elevator.car 를 그대로 말하세요 — 승강기 바로 앞 칸이 아니라 "
                "내릴 역 승강기에 맞춘 칸입니다. " if car else
                "몇 번 칸에 타는지 물으면 칸 번호를 지어내지 말고 탈 승강장 승강기 위치만 말하세요. ")
             if re_ok else
             "엘리베이터를 물으면 하나만 말하세요. 사용자가 탈 방향(○○ 방면)이나 출구를 말했으면 elevators 에서 그에 맞는 "
             "승강장 승강기 하나만 말합니다. 방향을 모르면 위치를 늘어놓지 말고 '어느 방면으로 타세요?'라고 "
             "elevators 에 나온 방면 이름 둘로 한 번만 물은 뒤, 답한 방향의 승강기 하나만 말하세요. 출구 쪽 승강기는 출구를 물을 때만. "
             "다른 위치는 물을 때만 하나씩 말하세요. "
             "경로 없이 몇 번 칸에 타는지 물으면 탈 승강장 승강기 위치만 말하고, 목적지를 알려 주시면 내릴 역 승강기에 "
             "맞춘 칸을 알려 드릴 수 있다고 덧붙이세요. ")
            + "역 이름과 노선은 처음 한 번만 말하고, 사용자가 물은 항목만 답하세요. 화장실을 물으면 dis_toilets 의 "
            "게이트 안/밖·출구를 말하세요. 리프트만 있는 역은 도움이 필요할 수 있다고 알리세요. "
            "상태 값이 unknown 이면 '없다'가 아니라 '자료가 없다'고 말하세요. "
            + ("승강장 틈(열차와 승강장 사이)을 물으면 route_platform(이 경로에서 이용할 승강장) 값만 '약 "
               "gap_min_cm~gap_max_cm cm'로 말하고, safety_plate 가 yes 일 때만 안전발판이 있다고 하세요. "
               "다른 승강장 값과 platform_gap_max_cm 은 말하지 마세요. "
               if route_platform else
               "승강장 틈(열차와 승강장 사이)은 승강장(방향)마다 다릅니다. platform_gap_max_cm 은 역 전체에서 가장 큰 "
               "값이라 그대로 말하지 마세요. 탈 방향을 알면 platforms 에서 그 방향(updown — 상행은 서울 방면, 하행은 "
               "수원·오이도 방면) 하나의 값을 '약 gap_min_cm~gap_max_cm cm'로 말하고, 모르면 어느 방면으로 타는지 먼저 "
               "물으세요. 안전발판은 그 승강장의 safety_plate 가 yes 일 때만 있다고 하세요. ")
            + "실시간 고장·운행 여부는 알 수 없다고 하세요."
        ),
    }


# ─────────────────────────────────────────────────────────────
# 도구 #9 — 화면 이동 (#215)
# ─────────────────────────────────────────────────────────────
async def tool_open_navi_screen(handoff: bool = False) -> dict:
    """이동·관광(지도) 화면으로 전환한다.

    사용자가 '지도로 이동해줘', '지도 화면 보여줘' 처럼 화면 이동 자체를
    명시적으로 요청한 경우에만 호출된다 — 이때는 사용자가 원한 전환이므로
    (#213 의 자동전환 금지와 달리) 프런트가 즉시 화면을 바꾼다.
    """
    if handoff:
        # 정책상담 세션(v2.0.0) — 화면을 바꾸지 않고 이동경로 안내를 여는 버튼을 띄운다
        return {
            "status": "success",
            "tool_name": "open_navi_screen",
            "ui_action": {"action": "open_navi"},
            "ai_instruction": "화면에 나온 '이동경로 안내 열기' 버튼을 누르면 지도와 길안내가 열린다고 한 문장으로만 알리세요.",
        }
    return {
        "status": "success",
        "tool_name": "open_navi_screen",
        "ui_action": {"action": "open_navi"},
        "ai_instruction": "지도 화면으로 이동했다고 한 문장으로만 짧게 알리세요.",
    }


# ─────────────────────────────────────────────────────────────
# 도구 #10 — 역 안/밖·출구 확인을 말로 (v1.52.0)
# ─────────────────────────────────────────────────────────────
_STATION_WHERE = ("inside", "outside", "exiting")


async def tool_report_station_position(where: str = "", travel: str = "",
                                       station_wait: dict = None) -> dict:
    """"역 안이야", "나왔어", "나가는 중이야" 같은 말로 화면의 역 안/밖 질문·출구 확인에 답한다.

    손을 쓰기 어려운 이용자도 버튼 없이 진행할 수 있게 한다. 화면이 지금 무엇을 기다리는지
    (station_wait)는 세션이 주입한다 — 기다리는 것이 없으면 화면을 건드리지 않는다.
    나가는 중(exiting)이면 화면은 그대로 두고, 재촉하지 않는다.
    """
    w = (where or "").strip().lower()
    if w not in _STATION_WHERE:
        w = "exiting" if w in ("not_yet", "moving", "wait") else ""
    tv = (travel or "").strip().lower()
    tv = tv if tv in ("north", "south", "unknown") else ""
    wait = station_wait if isinstance(station_wait, dict) else None
    if not wait:
        return {
            "status": "idle", "tool_name": "report_station_position",
            "ai_instruction": ("지금 화면은 역 안/밖이나 출구 확인을 기다리고 있지 않습니다. "
                               "한 문장으로 짧게 답하고, 안내 내용을 물으면 get_current_guidance 로 확인하세요."),
        }
    kind = wait.get("kind")
    if not w:
        return {"status": "idle", "tool_name": "report_station_position",
                "ai_instruction": "역 안인지, 이미 역 밖으로 나왔는지 한 문장으로 여쭤 보세요."}
    if kind == "undo" and w in ("inside", "exiting"):
        # 위치로 역 밖이라고 판단한 직후 — 아직 역 안·나가는 중이면 화면이 역 안 안내로 되돌아간다
        instr = ("역 안 안내로 되돌렸습니다. '네, 역 안 안내로 돌아갈게요. 천천히 오세요' 정도로 한 문장만 답하세요.")
    elif w == "exiting":
        instr = ("화면은 그대로 둡니다. '천천히 오셔도 돼요. 출구로 나오시면 말씀해 주세요'처럼 "
                 "한 문장으로만 답하고 재촉하지 마세요.")
    elif w == "outside":
        instr = ("역 밖에서 걸어서 가는 안내로 넘어갔습니다. 첫 안내는 화면 음성이 말하니 "
                 "'네, 걸어서 안내를 이어갈게요' 정도로 한 문장만 답하세요.")
    elif kind == "ask_station" and not tv:
        labels = [c.get("label") for c in (wait.get("choices") or []) if c.get("label")]
        instr = ("역 안으로 받았습니다. 이어서 어느 쪽에서 열차를 타고 오셨는지 여쭤 보세요"
                 + ((" — 선택지: " + " / ".join(labels) + " / 잘 모르겠어요") if labels else "")
                 + ". 답을 들으면 report_station_position 을 where=inside, travel 과 함께 다시 호출하세요.")
    elif kind in ("ask_station", "alight_ask"):
        instr = ("역 안에서 출발하는 안내로 넘어갑니다. 승강기·출구 안내는 화면 음성이 말하니 "
                 "'네, 역 안에서부터 안내할게요' 정도로 한 문장만 답하세요.")
    else:   # exit 대기 중 inside — 아직 역 안
        instr = ("화면은 그대로 둡니다. '천천히 오셔도 돼요. 출구로 나오시면 말씀해 주세요'처럼 "
                 "한 문장으로만 답하세요.")
    return {
        "status": "success", "tool_name": "report_station_position",
        "where": w, "travel": tv or None, "wait_kind": kind,
        "ui_action": {"action": "station_position", "where": w, "travel": tv or None},
        "ai_instruction": instr,
    }


_REPORT_REASONS = ("curb", "no_sidewalk", "no_crossing", "steep", "blocked", "etc")


_REPORT_LABELS = {"curb": "턱 있음", "no_sidewalk": "보도 없음·끊김", "no_crossing": "횡단보도 없음",
                  "steep": "경사 심함", "blocked": "통행 불가(공사 등)", "etc": "기타"}


async def tool_report_accessibility(reason: str = "etc", detail: str = "",
                                    lat: float = None, lng: float = None,
                                    route_id: str = "", step: str = "propose") -> dict:
    """접근성 문제 음성 제보 (v1.35.0, 확인 후 접수 v2.31.0) — 화면의 '신고' 버튼과 같은 02 수집 API 로 접수.

    사용자가 "여기 턱이 있어", "길이 끊겼어, 신고해줘" 처럼 말하면 호출된다.
    좌표는 모델이 지어내지 못하도록 서버가 현재 위치를 주입한다
    (inject_nav_defaults). 접수 즉시 해당 지점 경로 안내에
    '이용자 제보(미확인)' 경고가 붙는다.

    v2.31.0 — 말로 한 신고는 바로 접수하지 않는다(실증 개선 목록 8). 잘못 알아들은 말이나 혼잣말이
    신고로 들어가 경로 안내에 경고가 붙는 것을 막는다.
      step=propose : 요약해 되묻기만 한다(접수 안 함). 세션이 처음 말한 위치를 기억한다(inject_nav_defaults)
      step=confirm : 이용자가 '네'라고 한 뒤 — 기억한 위치로 접수한다
      step=cancel  : 이용자가 '아니'라고 함 — 기억한 신고를 버린다
    """
    if step == "cancel":
        return {"status": "cancelled",
                "ai_instruction": "신고하지 않았다고 한 문장으로만 말하세요."}
    if lat is None or lng is None:
        return {
            "status": "need_location",
            "ai_instruction": (
                "현재 위치를 알 수 없어 제보를 접수할 수 없다고 안내하고, "
                "위치 권한을 허용하거나 이동·관광 화면을 열어 달라고 요청하세요."
            ),
        }
    if reason not in _REPORT_REASONS:
        reason = "etc"
    label = _REPORT_LABELS[reason]
    summary = label + (" — " + str(detail)[:80] if (detail and reason == "etc") else "")
    if step != "confirm":
        return {
            "status": "confirm_needed",
            "summary": summary,
            "ai_instruction": (
                "아직 접수하지 않았습니다. 접수됐다고 말하지 마세요. "
                "'여기를 %s(으)로 신고할까요?'처럼 지금 위치를 이 내용으로 신고할지 한 문장으로만 물으세요. "
                "사용자가 네·응·그래·해줘 하면 step='confirm' 으로 다시 호출하고, 아니·됐어·취소 하면 step='cancel' 로 호출하세요. "
                "사용자가 내용을 고쳐 말하면 고친 내용으로 step='propose' 를 다시 호출하세요." % summary
            ),
        }
    payload = {"lat": float(lat), "lng": float(lng), "reason": reason,
               "detail": (str(detail)[:500] if detail else None),
               "route_id": (str(route_id)[:20] if route_id else None)}
    r = await route_client.report_accessibility(payload)
    if isinstance(r, dict) and r.get("status") == "error":
        return r          # route_client 가 만든 안내문(ai_instruction) 그대로 전달
    return {
        "status": "success",
        "report_id": (r or {}).get("report_id"),
        "ai_instruction": (
            "제보가 접수되었고, 확인 후 경로 안내에 반영된다고 짧게 감사 인사와 함께 "
            "알리세요. 접수 번호 등 세부 정보는 말하지 마세요."
        ),
    }


# ─────────────────────────────────────────────────────────────
# 날씨 (v2.29.0) — 휠체어 바깥 이동에 직접 영향을 주는 비·눈·기온·바람·미세먼지
# ─────────────────────────────────────────────────────────────
import weather_client  # noqa: E402

_WEATHER_AI = (
    "질문에 맞춰 한두 문장으로만 답하세요. 먼저 물은 것(비가 오는지, 기온 등) 하나를 말하고, "
    "cautions 가 있으면 가장 앞의 것 하나만 덧붙이세요. 나머지 수치(습도·풍속·미세먼지 등)는 묻지 않았으면 말하지 마세요. "
    "기온은 정수로 '15도'처럼 말하고, 앞으로의 날씨는 '예보로는'이라고 말하세요. "
    "춥다·덥다는 feels_word(아침·밤은 feels_word_low, 낮은 feels_word_high)를 그대로 쓰고 더 세게 말하지 마세요"
    "(예: '선선함'이면 '많이 춥다'고 하지 않습니다). "
    "outdoor 가 '어려움'이거나 사용자가 실내 활동을 원할 때만 실내 장소를 찾아 드릴지 한 번 물으세요 — outdoor 가 '좋음'이면 묻지 않습니다"
    "(찾을 때는 find_bf_tour_spots 를 indoor=true 로, 도서관·체육관은 find_culture_sports). "
    "자료 출처는 사용자가 물을 때만 source(예: 기상청 단기예보)로 말하세요. observed 가 true 면 지금 날씨는 관측값입니다."
)


async def tool_get_weather(lat: float = None, lng: float = None, place: str = "",
                           day: str = "today") -> dict:
    """지금 날씨·오늘/내일 예보·미세먼지와 휠체어 이동 주의. 위치: 말한 장소 > 현재 위치 > 안양시."""
    day = "tomorrow" if str(day or "").strip().lower() in ("tomorrow", "내일") else "today"
    label = None
    if place:
        hit = await _resolve_place(place)
        if hit is None:
            return {"status": "place_not_found", "tool_name": "get_weather", "place": place,
                    "ai_instruction": ("말씀하신 곳(%s)을 찾지 못했다고 짧게 말하고, 시·구 이름으로 다시 말씀해 "
                                       "달라고 하세요." % place)}
        lat, lng, label = hit["lat"], hit["lng"], (hit.get("label") or place)
    elif lat is not None and lng is not None:
        label = "현재 위치"
    else:
        lat, lng, label = weather_client.DEFAULT_POINT
    raw = await weather_client.fetch(lat, lng)
    if raw.get("error"):
        return {"status": "error", "tool_name": "get_weather", "error": raw["error"],
                "ai_instruction": "지금은 날씨 정보를 가져오지 못했다고 한 문장으로만 말하세요. 날씨를 짐작해 말하지 마세요."}
    out = weather_client.summarize(raw["fc"], raw.get("air"), day=day)
    out.update({"status": "success", "tool_name": "get_weather", "place_label": label,
                "ai_instruction": ("기준 위치는 %s 입니다. " % label) + _WEATHER_AI})
    return out


# ─────────────────────────────────────────────────────────────
# 도구 디스패처 (Gemini 함수명 → 실제 핸들러)
# ─────────────────────────────────────────────────────────────
def get_tool_dispatcher(embed_fn):
    """embed_fn 을 주입한 디스패처 dict 를 반환."""
    def _with_embed(handler):
        # embed_fn 을 묶은 래퍼. __wrapped__ 로 원래 핸들러를 가리켜 두면
        # inspect.signature 가 원래 시그니처를 읽는다 — 인자 대조(tool_accepted_params)의 근거.
        def _call(**kw):
            return handler(embed_fn=embed_fn, **kw)
        _call.__wrapped__ = handler
        return _call

    return {
        "search_policies_by_metadata": tool_search_policies_by_metadata,
        "search_by_keyword": _with_embed(tool_search_by_keyword),
        "get_policy_details": tool_get_policy_details,
        "check_eligibility_criteria": tool_check_eligibility_criteria,
        "find_operating_agencies": _with_embed(tool_find_operating_agencies),
        # 이동경로·관광 (02-Route 연동) — 기능 플래그가 꺼져 있으면 선언 자체를 하지 않는다
        "find_bf_tour_spots": tool_find_bf_tour_spots,
        "plan_accessible_route": tool_plan_accessible_route,
        "explain_route_segment": tool_explain_route_segment,
        "find_nearby_transit": tool_find_nearby_transit,
        "find_emergency_support": tool_find_emergency_support,
        "find_toilet": tool_find_toilet,
        "find_accessible_restaurants": tool_find_accessible_restaurants,
        "find_culture_sports": tool_find_culture_sports,
        "lookup_local_stats": tool_lookup_local_stats,
        "check_building_accessibility": tool_check_building_accessibility,
        "find_service_providers": tool_find_service_providers,
        "find_standard_workplaces": tool_find_standard_workplaces,
        "get_bus_arrivals": tool_get_bus_arrivals,
        "get_station_facilities": tool_get_station_facilities,
        "open_navi_screen": tool_open_navi_screen,
        "report_accessibility_issue": tool_report_accessibility,
        "report_station_position": tool_report_station_position,
        "get_weather": tool_get_weather,                     # v2.29.0
    }


# ─────────────────────────────────────────────────────────────
# 도구 실행 공통부 — Live(live_bridge)·온프레미스 폴백(local_pipeline)이 같이 쓴다
#   1) 핸들러가 받지 않는 인자 걸러내기  2) 실행 상한 시간  3) 실패를 값으로 돌려주기
#   4) 로그에 남길 요약(원문 대신 이름·키·상태만)
# ─────────────────────────────────────────────────────────────
# 서버가 묶어 넣는 인자 — 모델이 보내면 래퍼의 embed_fn 과 겹쳐 TypeError 가 난다
_SERVER_BOUND_PARAMS = frozenset({"embed_fn"})

# 정책·조회 도구(DB 조회 + 임베딩)의 실행 상한(초).
# 근거: 평소 1초 안팎이고, 가장 느린 경로는 질의 확장(EXPAND_TIMEOUT_S 기본 3초) +
# 임베딩 + 벡터 검색이다. 그 몇 배의 여유를 두되, 음성 대화에서 20초를 넘는 침묵은
# 고장으로 느껴지므로 그 전에 "잠시 후 다시"를 말하게 한다.
TOOL_TIMEOUT_POLICY_SEC = 20.0
# 경로·관광·주변 조회 도구(경로 서비스 호출)의 실행 상한(초).
# 근거: 경로 클라이언트는 호출 1건에 타임아웃 6초(ROUTE_API_TIMEOUT 기본값) × 2회 시도
# = 최대 12초를 쓰고, 연속 3건이 실패해야 서킷이 열려 이후 호출이 즉시 실패한다. 도구
# 하나가 호출을 여러 번 잇는 경우(장소 이름 해석 → 경로 계획) 서킷이 열리기까지 최악
# 36초가 걸리므로 그보다 여유 있게 45초로 둔다. 이보다 짧으면 경로 클라이언트가 스스로
# 돌려줄 사유별 안내문(연결 실패·범위 밖 등)을 받기 전에 잘라 버리게 된다.
TOOL_TIMEOUT_ROUTE_SEC = 45.0
# 정책·조회 도구 이름 — 여기에 없는 도구는 경로 서비스 호출 도구로 본다(긴 상한)
POLICY_TOOL_NAMES = frozenset({
    "search_policies_by_metadata", "search_by_keyword", "get_policy_details",
    "check_eligibility_criteria", "find_operating_agencies",
})


def tool_timeout_sec(name: str) -> float:
    """도구 이름에 맞는 실행 상한(초). 값은 호출 시점의 모듈 상수를 읽는다."""
    return TOOL_TIMEOUT_POLICY_SEC if name in POLICY_TOOL_NAMES else TOOL_TIMEOUT_ROUTE_SEC


def tool_accepted_params(handler) -> Optional[set]:
    """핸들러가 키워드로 받을 수 있는 인자 이름 집합.

    반환: 이름 집합. 핸들러가 **kwargs 를 받거나 시그니처를 읽을 수 없으면 None
    (= 무엇이든 받으므로 거르지 않는다). 서버가 묶어 넣는 인자(embed_fn)는 뺀다.
    """
    try:
        sig = inspect.signature(handler)
    except (TypeError, ValueError):
        return None
    names = set()
    for p in sig.parameters.values():
        if p.kind is inspect.Parameter.VAR_KEYWORD:
            return None
        if p.kind in (inspect.Parameter.POSITIONAL_OR_KEYWORD, inspect.Parameter.KEYWORD_ONLY):
            names.add(p.name)
    return names - _SERVER_BOUND_PARAMS


def filter_tool_args(handler, fargs: dict):
    """핸들러 시그니처에 없는 인자를 걸러낸다.

    모델은 도구 선언에 없는 인자를 만들어 보내기도 한다(예: 다른 도구의 인자 이름을
    섞음). 그대로 넘기면 TypeError 로 도구가 실패하고 모델에는 파이썬 오류 문구만
    돌아간다. 받는 인자만 남기고 나머지는 버린다.
    세션이 주입하는 인자(좌표·route_id·station_wait·handoff 등)는 전부 핸들러
    시그니처에 있으므로 걸러지지 않는다(test_tool_contract 가 대조한다).

    반환: (남긴 인자 dict, 버린 인자 이름 목록 — 정렬됨)
    """
    if not isinstance(fargs, dict):
        return {}, []
    accepted = tool_accepted_params(handler)
    if accepted is None:
        return dict(fargs), []
    kept = {k: v for k, v in fargs.items() if k in accepted}
    dropped = sorted(str(k) for k in fargs if k not in accepted)
    return kept, dropped


def _tool_timeout_result(name: str, sec: float) -> dict:
    """실행 상한을 넘긴 도구의 응답 — 모델이 "잠시 후 다시"를 말할 수 있게 값으로 돌려준다."""
    return {
        "status": "error",
        "error": "timeout",
        "tool_name": name,
        "message": "조회가 %d초 안에 끝나지 않았습니다" % int(sec),
        "ai_instruction": (
            "지금은 조회가 오래 걸려 답을 가져오지 못했다고 짧게 알리고, 잠시 후 다시 "
            "말씀해 달라고 안내하세요. 결과를 추측해서 말하지 마세요."
        ),
    }


async def run_tool(dispatcher: dict, name: str, fargs: dict, log_prefix: str = "") -> dict:
    """디스패처의 도구를 실행한다 — 예외를 올리지 않고 항상 값을 돌려준다.

    인자: dispatcher — get_tool_dispatcher 결과, name — 도구 이름, fargs — 세션 주입까지
          끝난 인자, log_prefix — 로그 구분용 머리말(예: "[로컬] ").
    동작:
      - 등록되지 않은 도구 → {"error": "unknown tool: ..."}
      - 핸들러가 받지 않는 인자는 버리고, 버린 이름을 경고 로그에 남긴다(값은 남기지 않는다)
      - tool_timeout_sec(name) 안에 끝나지 않으면 취소하고 status="error" 응답을 돌려준다.
        상한이 없으면 외부 호출이 멈췄을 때 모델·이용자가 끝없이 기다린다
      - 그 밖의 예외 → {"error": 예외 문구}. 핸들러 안에서 난 TimeoutError(외부 호출의
        자체 시간 초과 등)도 여기에 든다 — 실행 상한 초과와 구분해 기록한다
    """
    handler = dispatcher.get(name) if isinstance(dispatcher, dict) else None
    if handler is None:
        return {"error": f"unknown tool: {name}"}
    kwargs, dropped = filter_tool_args(handler, fargs)
    if dropped:
        logger.warning("%s도구 %s — 핸들러가 받지 않는 인자를 버림: %s", log_prefix, name, dropped)
    sec = tool_timeout_sec(name)
    # 실행 상한은 asyncio.timeout 컨텍스트로 건다(wait_for 와 같이 상한에서 핸들러를 취소한다).
    # asyncio.TimeoutError 는 내장 TimeoutError 와 같은 클래스라, except 절만으로는
    # "상한을 넘겨 취소됨"과 "핸들러 안에서 TimeoutError 가 올라옴"을 가를 수 없다.
    # 둘을 한데 묶으면 0.1초 만에 실패한 호출도 "N초를 넘겨 중단"으로 기록되어 로그가 사실과
    # 다르다. 컨텍스트의 expired() 는 상한이 실제로 지나 취소했을 때만 True 다.
    deadline = asyncio.timeout(sec)
    try:
        async with deadline:
            return await handler(**kwargs)
    except TimeoutError as e:
        if deadline.expired():
            logger.warning("%s도구 %s 실행이 %g초를 넘겨 중단", log_prefix, name, sec)
            return _tool_timeout_result(name, sec)
        # 상한 안에 핸들러가 스스로 올린 TimeoutError — 다른 예외와 같은 형식으로 돌려준다.
        # TimeoutError 는 문구 없이 올라오는 일이 많아, 빈 문자열이면 예외 이름을 싣는다
        # (error 값이 비면 호출부가 실패로 읽지 못한다).
        logger.exception("%s도구 실행 실패 %s (핸들러 내부 시간 초과, 실행 상한 %g초 이전): %s",
                         log_prefix, name, sec, e)
        return {"error": str(e) or type(e).__name__}
    except Exception as e:
        logger.exception("%s도구 실행 실패 %s: %s", log_prefix, name, e)
        return {"error": str(e)}


def summarize_tool_result(result) -> str:
    """도구 결과의 로그용 요약 — 상태 키만 남긴다.

    결과 본문에는 이용자가 말한 장소 이름·좌표·정책 본문이 들어 있어 그대로 남기면
    운영 로그에 대화 내용이 쌓인다. 상태(status)·오류 여부·건수와 최상위 키 이름만 적는다.
    """
    if not isinstance(result, dict):
        return "type=%s" % type(result).__name__
    parts = []
    if "status" in result:
        parts.append("status=%s" % result.get("status"))
    if result.get("error"):
        parts.append("error=yes")
    for k in ("count", "matched_count", "total"):
        if isinstance(result.get(k), int):
            parts.append("%s=%d" % (k, result[k]))
    parts.append("keys=%s" % sorted(str(k) for k in result.keys()))
    return " ".join(parts)
