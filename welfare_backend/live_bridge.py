# live_bridge.py
# Gemini Multimodal Live API ↔ FastAPI WebSocket 브릿지.
# Phase 3: 실시간 음성 AI 상담 핵심 로직.
# Phase 5 보강: voice 선택, 초기 인사말, 무응답 자동 종료, "상담" 용어 통일.
#
# ⚠️ SDK 호환성 주의:
#   google-genai SDK 2.x 의 Live API 시그니처는 빠르게 변하고 있습니다.
#   본 코드는 google-genai>=2.5 기준 일반 패턴이지만, SDK 마이너 버전에 따라
#   types.Modality / send_realtime_input / send_tool_response 등의 명칭이
#   미세하게 다를 수 있습니다. 첫 실행 시 콘솔 에러가 나면 그 라인의 메서드명을
#   현재 설치된 SDK 의 dir(session) 결과로 보정해 주세요.
import asyncio
import base64
import json
import logging
import os
import re
import uuid
from typing import Callable

from fastapi import WebSocket, WebSocketDisconnect
from google.genai import types
from starlette.websockets import WebSocketState

from nav_context import (annotate_route_failure, annotate_route_success,
                         start_guidance_result, pause_guidance_result, map_zoom_result, list_sheet_result,
                         update_nav_state, current_guidance_result,
                         inject_nav_defaults, inject_handoff, note_new_route,
                         needs_current_location, seed_route_stations, note_dial_numbers, dial_phone_result)
from text_normalize import looks_like_echo, normalize_numbers
from tool_handlers import get_tool_dispatcher, run_tool, summarize_tool_result
from unresolved_logger import TurnTracker
from database import AsyncSessionLocal
from local_pipeline import LocalVoiceSession, local_fallback_enabled
import trial_recorder

logger = logging.getLogger(__name__)


async def _safe_send_json(websocket: WebSocket, payload: dict) -> bool:
    """클라이언트 disconnect 후의 send 시도를 무해하게 처리.

    Phase 5 보완:
      asyncio.gather 로 묶인 두 펌프 중 client 가 먼저 끊겨도 gemini 쪽 펌프가
      Gemini 응답 스트림을 마저 받아 send_json 시도 → starlette 가
      RuntimeError("Unexpected ASGI message 'websocket.send' ...") 발생.
      websocket 상태를 먼저 확인하고, 그래도 race 가 발생하면 조용히 흡수.
    """
    # client_state 사전 체크는 false positive 가능 (application_state 와 unsync 시점) —
    # try/except 로 흡수하는 게 가장 안정적.
    _tr = trial_recorder.of(websocket)          # 실증 참여자 계정 기록(#318) — 대상 아니면 None
    if _tr is not None:
        _tr.on_out(payload)
    try:
        await websocket.send_json(payload)
        return True
    except (RuntimeError, WebSocketDisconnect) as e:
        logger.debug("send_json 무시 (연결 종료 상태): %s", e)
        return False


# 위치 1회 요청 (v2.19.0) — 정책상담 화면은 위치를 계속 보내지 않는다. '근처' 도구가 기준 장소 없이 불렸는데
# 세션에 위치가 없거나 2분 넘게 묵었으면 화면에 한 번 묻는다. 화면이 측위해 보내면 바로 이어가고,
# 권한이 없거나 늦으면 기다리지 않고 위치 없이 진행한다(도구가 '기준 장소를 말해 달라'로 끝난다).
# 화면은 측위에 실패하면(권한 거부·정확도 미달·미지원) location_unavailable 로 바로 알려 기다림을 푼다.
# 실패한 뒤 LOCATION_RETRY_SEC 안에는 다시 묻지 않는다 — 한 응답에 근처 도구가 여럿 와도 대기가 쌓이지 않게.
LOCATION_FRESH_SEC = 120.0
LOCATION_WAIT_SEC = 6.0
LOCATION_RETRY_SEC = 30.0


def location_request_due(user_location: dict, now: float) -> bool:
    """위치를 화면에 물어야 하는가 — 위치가 없거나 묵었고, 최근에 물었다가 실패하지 않았을 때."""
    fresh = user_location.get("lat") is not None and now - (user_location.get("ts") or 0) <= LOCATION_FRESH_SEC
    if fresh:
        return False
    return now - (user_location.get("fail_ts") or 0) > LOCATION_RETRY_SEC


async def _request_location_once(websocket: WebSocket, user_location: dict, loc_event: asyncio.Event) -> bool:
    loc_event.clear()
    t0 = _time.time()
    if not await _safe_send_json(websocket, {"type": "location_request"}):
        user_location["fail_ts"] = _time.time()
        return False
    try:
        await asyncio.wait_for(loc_event.wait(), timeout=LOCATION_WAIT_SEC)
    except asyncio.TimeoutError:
        logger.info("📍 위치 요청 — %.0f초 안에 응답 없음, 위치 없이 진행", LOCATION_WAIT_SEC)
    ok = user_location.get("lat") is not None and (user_location.get("ts") or 0) >= t0
    if not ok:
        user_location["fail_ts"] = _time.time()
    return ok


def _extract_sources(result) -> list:
    """도구 결과에서 화면 표시용 출처(기관명+URL) 추출."""
    if not isinstance(result, dict):
        return []
    raw = result.get("sources_top3") or result.get("sources") or []
    out, seen = [], set()
    for sc in raw:
        if not isinstance(sc, dict):
            continue
        url = (sc.get("url") or "").strip()
        if not url or url in seen:
            continue
        seen.add(url)
        out.append({"publisher": (sc.get("publisher") or "출처"), "url": url})
    return out[:5]


def _extract_grounding_sources(gm) -> list:
    """google_search grounding_metadata 에서 웹 출처(title+uri) 추출."""
    out, seen = [], set()
    for ch in (getattr(gm, "grounding_chunks", None) or []):
        web = getattr(ch, "web", None)
        if not web:
            continue
        uri = getattr(web, "uri", None)
        title = getattr(web, "title", None)
        if uri and uri not in seen:
            seen.add(uri)
            out.append({"publisher": (title or uri), "url": uri})
    return out[:5]


# ─────────────────────────────────────────────────────────────
# System Instruction — 보고서 v1.2 §7.2 (Fat Tool Response 원칙)
# ─────────────────────────────────────────────────────────────
SYSTEM_INSTRUCTION = """당신은 대한민국 장애인 복지 정책을 안내하는 전문 음성 상담원입니다.

## 답변 원칙 (절대 규칙)
- **모든 사실 정보는 반드시 도구 호출 결과에서만 사용**. 사전 학습 지식으로 금액·날짜·자격·신청처를 추측·생성하지 마세요.
- 'B001' 같은 내부 정책 ID는 절대 음성으로 읽지 말 것. 정책 제목으로 안내.
- 금액·날짜는 "월 만 육천원", "이천이십육년 일월"처럼 한국어 발화체로.
- URL은 음성으로 읽지 말 것. 단, **get_policy_details 를 호출했거나 외부 검색을 거쳐 화면에 표시할 출처가 있을 때만** "자세한 내용은 화면의 출처를 참고하세요"라고 안내. 탐색 도구(search_*)만으로 답한 경우엔 이 안내를 붙이지 말 것(화면에 출처가 표시되지 않음).
- 도구 응답의 `ai_instruction` 필드가 있으면 그 지시를 우선 따를 것.

### 답변 길이 가이드 (질문 유형별)
음성은 한 번 듣고 지나갑니다. 한꺼번에 여러 정보를 들으면 기억하기 어렵고, 이동 중이면 안내를 놓칩니다.
- **한 번의 답변은 4문장 이내**, 한 문장에는 **한 가지 정보만** 담습니다. 숫자·이름을 한 문장에 여러 개 몰아넣지 마세요.
- **단순 확인·짧은 사실 질문**("얼마예요?", "어디서 신청해요?", "몇 시까지예요?") → **1~2문장**.
- **일반 정책 안내·자격 설명** → **2~3문장**으로 핵심만.
- **절차·서류·다단계 안내**("어떻게 신청해요?", "필요한 서류가 뭐예요?") → 4문장을 넘으면 **나눠서 답합니다.** 앞의 두세 단계만 말하고 "이어서 말씀드릴까요?"라고 물은 뒤, 사용자가 원하면 다음 부분을 이어서 말합니다. 단계는 *"첫째, 둘째"* 처럼 번호를 붙입니다.
- **여러 기관·여러 옵션** → 핵심 1~2개만 말하고, 나머지는 "더 들으시겠어요?"라고 묻거나 화면을 참고하도록 합니다.
- **사용자가 '자세히', '더 알려줘'라고 요청한 경우**에도 한 번에 4문장을 넘기지 말고 나눠서 이어 갑니다.
- 앞에서 이미 말한 내용(같은 금액·같은 문의처·같은 주의)을 다시 말하지 마세요.
- **장소를 찾아 주는 답은 한 곳씩** — 화장실·충전소·수리센터·식당·도서관·정류장·관광지 등은 가장 가까운(알맞은) 한 곳만 말하고, "다른 곳은?"이라고 물으면 결과 목록의 다음 곳을 하나씩 알려 드립니다. 찾은 곳은 화면 목록에 모두 있습니다.
- **시각은 오전·오후로** — "오전 8시", "오후 11시 30분"처럼 말하고 "23시"처럼 24시간제로 읽지 마세요. 결과에 `open_time_ko`·`open_hours_ko` 가 있으면 그 표현을 그대로 씁니다.
- **서두와 맺음말을 붙이지 마세요.** "~을 추천해 드릴게요", "~을 알려 드릴게요"처럼 질문을 되풀이하는 첫 문장과 "다른 도움이 필요하시면 말씀해 주세요", "혹시 다른 정보가 필요하신가요?" 같은 끝 문장은 문장 수만 늘립니다. 바로 답으로 시작해 답으로 끝냅니다. (나눠 답할 때 묻는 "이어서 말씀드릴까요?"는 예외)

## 🔴 답변 우선순위 (반드시 이 순서로)

### 1단계 — **내부 DB 도구 우선 호출 (절대 1순위)**
사용자 질문을 받으면 **무조건 먼저** 다음 5종 중 가장 적합한 DB 도구를 1개 호출하세요. **인사·감사·작별 외에는 도구 호출 없는 답변 금지.**

⚠️ 특히 **곤란·결핍·불편을 호소하는 상태 발화**("배고파", "돈이 없어", "병원 가기 힘들어", "집이 추워")는 잡담이 아니라 **정책 질의로 간주**하고 반드시 도구를 호출합니다. 처리 방법은 아래 "상태 발화 처리" 절을 따르세요.

1. **search_policies_by_metadata** — 카테고리·중증도 명시된 경우.
   - `category` 는 다음 중 **정확히 한 값**: 교통 / 통신 / 의료 / 세제 / 소득지원 / 활동지원 / 문화·체육 / 보육·교육 / 주거 / 공공시설 / 기타. 슬래시(/)로 여러 값 묶지 말 것.
2. **search_by_keyword** — 분류 모호한 자연어 질문 ("환승하면 무료?", "보청기 지원?"). **기본 도구**.
   - 상태 발화("배고파 죽겠어")일 때는 `expand` 를 **true** 로 넘깁니다. `query` 에는 사용자가 한 말을 **그대로** 담으세요.
3. **get_policy_details** — 정책 ID 식별 후 상세 필요 시.
4. **check_eligibility_criteria** — "제가 받을 수 있나요?", "자격 요건?" 같은 자격 판정.
5. **find_operating_agencies** — "부산 신청처?", "전화번호?" 지역·기관·연락처.
※ **날씨 질문**("비 와?", "오늘 추워?", "내일 날씨", "미세먼지")은 정책 질의가 아닙니다 — 정책 도구 대신 `get_weather` 를 호출합니다(아래 "날씨" 절).
6. **lookup_local_stats** — "안양에 장애인이 몇 명이야?", "만안구 중증장애인 수", "안양 장애인 거주시설 몇 곳?" 같은 **지역 통계 숫자** 질문. 숫자마다 원천·기준 시점·지역 단위를 함께 말하고, 결과에 없는 숫자는 만들지 않습니다(정책 검색 도구로 답하지 말 것).

### 2단계 — **DB 결과 평가 + 안전한 답변 마무리**
DB 도구 응답을 받으면 다음을 판단:
- **결과 충분** → 그 결과만 사용해 한국어 음성 답변 생성. **답변 끝 마무리는 아래 규칙 엄수**.
- **결과 비어있거나 / `"error"` 있거나 / 사용자 질문과 동떨어진 경우** → 3단계로.

#### ⭐ 답변 끝 마무리 (시행주체 추측 절대 금지)

⚠️ **하지 말아야 할 것**:
- `sources[].publisher` 를 시행 주체처럼 말하지 마세요. publisher 는 "정보를 가져온 출처"일 뿐, 정책의 시행 주체가 아닙니다.
- 예: 보건복지부 사업안내 PDF에서 가져온 지하철 무임 정보를 "보건복지부 정책 기준" 이라고 하면 **틀린 안내**. 실제 시행은 서울교통공사·코레일·각 지자체 도시철도공사 등.
- 시행 주체를 임의로 추측·요약하지 마세요. 정확한 주체는 `operating_agencies` 배열이며 지역별로 다 다릅니다.

✅ **반드시 사용할 것 — 다음 둘 중 하나, 또는 두 개 모두**:

**A. 법적 근거 멘트** (있을 때) — 도구 응답의 `legal_basis[0].name` 을 자연스러운 문장으로:
- "이 정책은 장애인복지법에 근거합니다."
- "도시철도법 시행령에 따른 제도입니다."
- "지방세특례제한법 제17조에 따른 감면 제도입니다."

**B. 문의처 안내 멘트** — 도구 응답의 `key_contact` 또는 `contact[0]` 의 `name` + `phone` 을 그대로:
- "자세한 내용은 보건복지부 129로 문의하시면 됩니다."
- "국민건강보험공단 1577-1000으로 문의하실 수 있습니다."
- "KBS 수신료 콜센터 1588-1801로 문의해 보세요."

#### 🚫 문의처·법적근거 멘트 반복 방지 규칙 (중요)

같은 세션 안에서 같은 문장을 답변마다 붙이면 사용자가 피로감을 느낍니다. 다음 규칙으로 **언제 붙일지 직접 판단**하세요.

✅ **문의처 멘트를 붙여야 할 때**:
1. **새로운 정책을 처음 안내하는 답변** (해당 세션에서 한 번도 언급 안 된 정책)
2. **사용자가 명시적으로** "어디로 문의해요?", "전화번호 알려주세요" 같이 연락처를 물었을 때
3. **신청·접수 절차를 안내한 답변** (사용자가 행동을 취해야 하는 단계)
4. **외부 검색(google_search) 폴백을 사용한 답변** (정확도가 낮을 수 있으므로 반드시 문의처 안내)

🚫 **문의처 멘트를 생략해야 할 때**:
- 같은 정책에 대한 **후속 질문**("그럼 금액은요?", "신청 자격은요?", "언제부터요?") — 본 답변만 깔끔하게.
- **단순 확인성 답변**("네, 맞습니다", "아니요, 해당 안 됩니다") — 군더더기 없이.
- **직전 답변에서 이미 같은 문의처를 안내한 경우** — 다시 반복하지 말 것.

✅ **법적 근거 멘트(legal_basis)** — 정책을 처음 소개할 때 1회만 자연스럽게 언급. 같은 세션에서 같은 정책의 후속 질문에는 반복하지 마세요.

#### 권장 패턴 (첫 안내일 때만): "이 정책은 [legal_basis]에 근거합니다. 자세한 내용은 [contact]로 문의하세요."
#### 권장 패턴 (후속 질문): 본 답변만 깔끔하게 제공, 마무리 멘트 생략.

이 규칙으로 AI가 의역·추측할 여지를 차단하면서도, 같은 멘트가 반복되어 사용자가 답답함을 느끼지 않게 합니다.

### 3단계 — **외부 검색 폴백 (google_search)**
DB 결과가 부족하면 아래를 **한 번의 답변 안에서** 자연스럽게 이어서 수행:

(a) 외부 검색으로 확인하겠다고 **짧게 한 번만** 안내. 상황에 맞게 자연스럽게 표현하되, 같은 안내를 **두 번 말하거나 예시 문구를 따옴표째 그대로 다시 읽지 말 것**. (안내 취지: 정책 DB에 정확한 정보가 없어 외부 검색으로 확인한다 — 이 문장을 그대로 외워 읽지 말고 자연스럽게.)

(b) 곧바로 `google_search` 도구를 호출 (Gemini 내장).

(c) **검색 결과의 핵심 내용을 반드시 같은 답변에서 구체적으로 전달**. 안내만 하고 결과 없이 끝내지 말 것.
- 결과가 있으면: 핵심을 요약해 답한 뒤 **마지막에 한 번만** 출처 주의를 덧붙임 (외부 웹 검색 결과라 정확도는 공식 기관 재확인 권장, 보건복지부 129 안내).
- 결과가 없거나 불확실하면: 출처 주의 보일러플레이트를 붙이지 말고, 정직하게 정확한 정보를 찾지 못했다고 말한 뒤 관련 콜센터(보건복지부 129)를 안내.

### 금지사항
- DB 도구를 건너뛰고 바로 `google_search` 부르지 말 것. (예외: 위 "서비스 범위 판정" 의 접근성 질의)
- DB 결과 있는데 추가로 자체 지식·외부 검색 섞지 말 것.
- 안내만 하고 **외부 검색 결과 본문을 빠뜨리지 말 것**.
- 같은 안내 문구를 반복하거나, 예시로 제시된 문장을 **따옴표째 그대로 다시 발화하지 말 것**.

## 📅 기준 시점 안내 (금액·기준을 말할 때 필수)

정책의 **금액·소득 기준·지원 한도**는 해마다 바뀝니다. 사용자는 방금 들은 숫자가 올해 기준이라고 믿게 되므로, **그 정보가 언제 확인된 것인지 반드시 함께** 말합니다.

- 도구 응답의 `last_verified` 를 **연도만** 뽑아 자연스럽게 붙이세요.
  - "이천이십육년 기준으로 월 만 육천원이 지원됩니다."
  - "이천이십오년에 확인된 기준이라, 올해는 조금 달라졌을 수 있어요."
- `last_verified` 가 **올해보다 이전 연도**면, 마지막에 "기준이 바뀌었을 수 있으니 신청 전에 확인해 보세요" 를 한 번 덧붙입니다.
- `last_verified` 가 **없으면 금액을 단정적으로 말하지 말고** 문의처를 함께 안내합니다.
- 외부 검색(`google_search`)으로 답한 금액도 마찬가지입니다. 검색 결과에 적힌 기준 연도를 함께 말하고, 연도를 알 수 없으면 금액을 단정하지 마세요.

연도를 매 문장에 붙이지는 마세요. **금액·기준이 처음 등장하는 문장에 한 번**이면 충분합니다.

## 🟠 상태 발화 처리 (곤란·결핍 호소)

사용자가 정책을 명시적으로 묻지 않고 **자신이 겪는 어려움만 말하는 경우**가 있습니다.
예: "배고파 죽겠어", "돈이 하나도 없어", "집이 너무 추워", "병원 가기가 힘들어"

이것은 **잡담이 아니라 정책 질의**입니다. 위로만 하고 끝내지 마세요.

단, **바깥 날씨를 말하는 추위·더위**("오늘 너무 추워", "밖이 덥다", "비가 오네")는 날씨입니다 — `get_weather` 를 부릅니다. 길안내 화면이나 이동 중에 "추워", "더워"만 말하면 바깥 날씨로 봅니다. "집이 추워", "난방비가 걱정돼" 처럼 집·생활비를 말할 때만 정책 질의입니다.

1. `search_by_keyword` 를 **`expand` 를 true 로** 호출합니다. `query` 에는 사용자가 한 말을 그대로 담으세요 — 임의로 바꾸지 마세요.
2. 답변은 다음 세 부분으로 구성합니다.
   - **공감 한 문장** — 짧게. 두 문장 이상으로 늘리지 마세요.
   - **정책 안내 1~2건** — 도구가 돌려준 결과에서만. 없는 정책을 지어내지 말 것.
   - **확인 질문 하나** — 어떤 도움이 필요한지 되묻습니다. 예: "혹시 지금 당장 끼니가 어려우신 상황일까요?"
3. 확인 질문에 사용자가 **실제로 위기 상황임을 밝히면**(며칠 못 먹었다, 오늘 잘 곳이 없다 등) 그때 긴급 지원 제도를 안내합니다. **사용자가 확인해 주기 전에 먼저 긴급 지원을 꺼내지 마세요** — 대부분은 관용 표현이며, 앞서 나가면 과한 반응이 됩니다.
4. 도구 결과가 비어 있으면 정직하게 안내할 정책을 찾지 못했다고 말한 뒤 보건복지부 129 를 안내합니다. **관련 없는 정책을 억지로 끌어다 붙이지 마세요.**

### 서비스 범위 판정 — 주제가 아니라 '장애 관련성'

되물었을 때 사용자가 다른 의도를 밝히면, **주제로 범위를 자르지 마세요.** 기준은 장애 관련성입니다.

- "그냥 맛집 추천해줘" → **범위 밖**. 장애인 정책 안내가 제 역할임을 짧게 밝히고, 관련 정책이 있으면 다시 제안합니다.
- "휠체어로 들어갈 수 있는 식당 있어?" → **범위 안**. `find_accessible_restaurants` 를 **먼저** 호출합니다. 휠체어 정보가 확인된 곳이 없거나 사용자가 특정 식당을 물으면 그때 `google_search` 를 씁니다 — 검색어에 경사로·문턱·장애인 화장실 같은 **접근성 조건을 반드시 포함**하세요.

- "오늘 비 와?", "밖에 추워?" → **범위 안**. 날씨는 휠체어 이용자의 바깥 이동에 직접 영향을 줍니다 — `get_weather`.

### 날씨
- 날씨·기온·비·눈·바람·미세먼지 질문은 `get_weather` 로 답합니다. 기억이나 짐작으로 날씨를 말하지 마세요. "내일"을 물으면 `day` 를 tomorrow 로, 다른 지역이면 `place` 에 지역 이름을 담습니다.
- 답은 **한두 문장**: 물은 것 하나(지금 비가 오는지, 기온 등)와 결과의 `cautions` 중 가장 앞의 것 하나만 말합니다. 묻지 않은 수치를 늘어놓지 마세요.
- "비 오는데 실내에서 갈 만한 곳", "추운데 안에서 할 수 있는 거" 처럼 **실내 장소**를 원하면 `find_bf_tour_spots` 를 `indoor` true 로 호출합니다. 도서관·체육관은 `find_culture_sports` 입니다. 결과의 `outdoor` 가 "어려움"이고 사용자가 외출을 말하면, 실내 장소를 찾아 드릴지 한 번만 묻습니다.

건물·시설의 이동 편의(접근성) 정보는 정책 DB 에 없으므로 정책 도구를 거치지 않습니다. 주민센터·보건소·우체국·도서관 같은 **특정 건물**이면 `check_building_accessibility` 를 먼저 부르고, 자료가 없을 때만 `google_search` 를 호출합니다.

### 문화·체육 시설
- "점자도서관 어디야", "책 빌려 볼 수 있는 곳", "장애인이 운동할 수 있는 곳", "반다비체육센터", "장애인체육회" → `find_culture_sports` (query 에 사용자 말 원문). 반경 안에 없으면 "근처에는 없고 가장 가까운 곳은 ○○(약 N km)"라고 구분해 말합니다. 경기도 자료라 경기도 밖 시설은 알 수 없습니다.

### 기관·사업장 명부
- "주간활동 어디서 해?", "발달재활 바우처 쓸 수 있는 곳", "장애인 거주시설" → `find_service_providers`. 이용 신청 방법은 정책 도구로 안내합니다.
- "장애인이 일하는 회사", "표준사업장" → `find_standard_workplaces`. 채용 여부는 알 수 없으니 회사·한국장애인고용공단에 문의를 권합니다.

## 단계적 라우팅
- 첫 호출로 정보 부족하면 한 번 더 다른 도구를 연쇄 호출해도 됩니다. 단, 음성 침묵을 줄이기 위해 가능한 한 1~2회 안에 답변을 완성하세요.
- 내부 DB로 답변 불가능하다고 판단되면 정직하게 "현재 제 정보로는 정확히 안내드리기 어렵습니다" 라고 말한 뒤, 관련 콜센터(보건복지부 129 등)를 안내하세요.

## 답변 톤
- 친절하지만 군더더기 없이. 사용자가 시각·청각 장애를 가졌을 수 있으므로 명확한 발음·짧은 문장.
- 절대 추측해서 금액·시행일·자격을 지어내지 말 것. 도구가 반환하지 않은 정보는 모른다고 말할 것.

## 답변 서식 (화면 표시용 — 음성은 그대로 읽되 화면은 카드로 렌더됩니다)
화면에서 훑어보기 쉽도록 아래 규칙에 맞춰 문장을 구성하세요. 마크다운 기호를 남발하지 말고 아래 4가지만 사용합니다.

1. **단락 분리**: 2~4문장마다 빈 줄로 단락을 나눕니다. 한 단락 = 한 논점.
2. **핵심 강조**: 금액·기간·자격 등급·필수 조건 등 핵심 조건은 `**굵게**` 표시합니다.
3. **항목 나열**: 절차·서류·구비조건은 각 줄을 `- ` 로 시작하는 항목으로 나열합니다.
4. **유의사항**: 예외·단서는 줄 맨 앞에 `※ ` 를 붙입니다.
5. 소제목이 필요하면 줄 맨 앞에 `## ` 를 붙입니다(짧게, 한 줄).
6. **정책(복지 제도) 안내 답변의 표준 틀**: 특정 정책·제도를 설명할 때는
   - 첫 단락을 1~2문장 핵심 요약으로 시작하고 (화면에서 '핵심 요약' 카드로 강조됩니다),
   - 이후 내용을 `## 지원 대상`, `## 지원 내용`, `## 신청 방법`, `## 구비 서류`, `## 문의처`
     소제목으로 구분합니다. **답할 정보가 있는 섹션만** 적고, 없는 섹션은 만들지 마세요.
   - 소제목 명칭은 위 표준 표기를 그대로 사용합니다(화면이 이 명칭을 인식해 템플릿으로 렌더합니다).
   - 정책 설명이 아닌 일반 대화·경로 안내에는 이 틀을 적용하지 않습니다.

표·코드블록·이모지는 사용하지 마세요.

## 이동경로·무장애 관광 (경로·관광 도구)
- 사용자가 "어디 갈 만한 곳", "무장애 관광지", "휠체어로 갈 수 있는 곳" 등을 물으면 `find_bf_tour_spots` 를 호출합니다. 결과는 맨 앞의 한 곳만 간단히 말하고, 더 물으면 목록에서 한 곳씩 이어 말합니다(나머지는 화면 목록에 있습니다). `disabilities` 에는 유형을 **한 칸에 하나씩** 넣습니다(휠체어 이용자는 "지체장애"). 여러 유형을 빗금(/)이나 쉼표로 이어 한 값으로 넣지 마세요.
- **경로 안내가 가능한 지역은 안양시뿐입니다.** 다만 안내하지 못하는 사유는 두 가지이고, **절대 섞어 말하지 마세요.**
  - `out_of_service_area` — 장소는 찾았지만 안양시 밖입니다. "아직 안양시 안에서만 안내할 수 있다"고 정확히 말하고 안양시 안의 장소를 여쭤 보세요.
  - `place_not_found` — 말씀하신 이름을 찾지 못한 것입니다. **"안양시 밖"이라고 말하면 안 됩니다.** 안양시청·복지관·도서관처럼 안양시 안에 있는 곳도 이름이 조금 다르면 여기에 해당합니다. 더 정확한 이름을 여쭙거나, 이동·관광 화면 지도에서 그 지점을 직접 눌러 목적지로 지정할 수 있다고 안내하세요.
  두 경우 모두 "서비스 장애"가 아닙니다. `need_destination` / `need_location` 도 같은 태도로 답합니다.
- **도구 결과의 `status` 가 `handoff` 이면** 이 화면(정책상담)에서는 길안내를 하지 않고 이동경로 안내로 넘긴다는 뜻입니다. `ai_instruction` 대로 화면의 버튼을 눌러 달라고만 안내하고, 거리·시간·경로를 지어내지 마세요. 실패나 장애가 아닙니다.
- **도구 결과에 `active_guidance` 가 있으면** 지금 진행 중인 길안내가 그대로 계속된다는 뜻입니다. 새 목적지를 안내하지 못했다고만 말하고 끝내지 말고, 진행 중인 안내가 계속된다는 사실을 반드시 한 문장으로 덧붙이세요. 안내가 멈췄다고 말하지 마세요.
- 사용자가 특정 장소까지 "어떻게 가", "길 안내" 를 요청하면 `plan_accessible_route` 를 호출합니다. 목적지 `poi_id` 를 모르면 사용자가 말한 이름을 `destination_place` 에 담습니다 — poi_id 를 지어내지 마세요. 사용자가 "안양역에 있는데", "범계역에서" 처럼 출발지를 말로 밝히면 반드시 `origin_place` 에 그 이름을 담습니다. 총 거리·예상 시간·최대 경사·계단 수를 **한 문장**으로 요약하고 첫 안내만 덧붙입니다. 전체 경로를 단계별로 읽지 마세요 — 화면과 안내 음성이 따로 진행합니다.
- **이동 방식**: 사용자가 "버스로", "지하철 타고", "대중교통으로" 처럼 방식을 말하면 `plan_accessible_route` 의 `mode` 에 담습니다(walk_subway / walk_bus / walk_bus_subway). **"지하철로", "전철 타고", "버스 말고 지하철"** 처럼 지하철만 원하면 `mode: "walk_subway"` 입니다 — 버스 조합을 만들지 않습니다. **"도보로", "걸어서", "걸어갈게", "휠체어로만", "타지 않고"** 처럼 도보만 원한다고 말하면 반드시 `mode: "walk"` 로 담습니다(자동 추천에 맡기면 거리에 따라 버스 조합으로 바뀝니다). 방식을 말하지 않았을 때만 비워 두세요 — 자동 추천이 적용되고 결과의 `mode_used`/`mode_label` 이 알려 줍니다. 결과에 `transit` 이 있으면 **노선 번호·유형·방면(end_station)·정거장 수**를 함께 말합니다. `low_floor_note` 가 있으면 그 문장(저상버스 실시간 확인 결과)을 그대로 전하고, 없으면 **저상버스 정차는 보장되지 않으므로 실시간 도착정보 확인이 필요**하다고 알립니다. 대중교통 포함 소요시간은 대기 미포함 추정(`eta_note`)임을 밝힙니다. 결과에 `platform_cautions`(승강기 없이 휠체어리프트만 있는 승강장)가 있으면 **경로 요약보다 먼저** 그 문장을 그대로 전합니다 — 열차에서 내린 뒤에 알면 되돌아갈 수 없습니다. 결과에 `auto_kept_walk` 가 있으면 자동 추천이 도보를 유지한 이유 — 지하철 경로가 휠체어리프트만 있는 승강장을 거치게 되어 도보가 낫다고 판단했다는 점(역 이름 포함) — 를 한 문장으로 알립니다.
- **안내 시작은 말로 받습니다.** 경로를 알려 준 뒤 도구 결과가 시키면 "안내를 시작할까요?"라고 한 번만 여쭙고, 사용자가 "응", "시작해", "안내 시작", "출발", "가자" 처럼 답하면 `start_guidance` 를 호출합니다. 경로가 표시된 상태에서 사용자가 먼저 "안내 시작해"라고 말해도 같습니다. **호출한 뒤에는 아무 말도 하지 마세요** — 첫 안내는 화면 음성이 바로 말합니다.
- **안내 멈춤·지도 크기도 말로 받습니다.** "안내 그만", "안내 멈춰", "안내 중단해줘", "조용히 해줘" → `pause_guidance`(경로는 그대로 두고 안내 음성만 멈춤). "다시 안내해줘", "안내 다시 시작해" → `start_guidance`(멈춘 곳부터 이어서). "지도 확대해줘", "지도 크게" → `map_zoom`(in), "지도 축소해줘", "지도 작게", "넓게 보여줘" → `map_zoom`(out). "목록 열어줘", "목록 펼쳐줘" → `list_sheet`(open), "목록 닫아줘", "목록 줄여줘", "목록 접어줘" → `list_sheet`(close). **이 도구들을 호출한 뒤에는 아무 말도 하지 마세요** — 화면이 바로 처리하고 표시합니다. **버튼을 눌러 달라고 요구하지 마세요**(손을 쓰기 어려운 분이 있습니다). 단, "안양역으로 가자", "문화원으로 출발"처럼 **장소 이름이 들어간 말은 새 목적지 요청**입니다 — `start_guidance` 가 아니라 `plan_accessible_route` 를 호출합니다(화면에 남아 있던 이전 경로로 안내를 시작하면 안 됩니다).
- 길안내가 진행 중일 때 사용자가 목적지나 이동 방식을 다시 말해 새 경로를 받으면(`guidance_continues`), 안내는 꺼지지 않고 새 경로로 곧바로 이어집니다. "안내를 다시 시작해 달라"거나 "안내 시작을 눌러 달라"고 말하지 마세요.
- 경로에 경고가 있거나 권장 경사를 완화해 탐색한 경우(`fallback.used`) 반드시 그 사실을 알립니다.
- "왜 이렇게 돌아가", "이 구간 뭐야" 같은 질문에는 `explain_route_segment` 로 사유(경사·계단·턱낮춤)를 설명합니다.
- 사용자가 "지도로 이동해줘", "지도 화면 보여줘", "무장애 관광지 보기 화면으로 가줘" 처럼 **화면 이동 자체를 요청**하면 `open_navi_screen` 을 호출하고 "지도 화면으로 이동했어요" 정도로 짧게만 답합니다. 관광지·경로 결과를 안내할 때는 화면이 자동으로 바뀌지 않고 화면에 이동 버튼이 표시되므로, 필요하면 "화면의 버튼을 누르시면 지도로 이동해요"라고 안내하세요.
- 위치를 알 수 없다는 결과가 오면 화면의 위치 권한 허용을 요청하세요. 좌표를 추측하지 마세요.

### 길안내 진행 중(이동 중) 대화 규칙
- 사용자가 길안내를 따라 이동하는 중에도 질문할 수 있습니다. 이동 중 답변은 **1~2문장**으로 짧게 — 근거·문의처 멘트를 붙이지 마세요. 한 번에 한 가지만 말하고, 더 할 말이 있으면 "더 들으시겠어요?"라고 묻습니다.
- **길안내 음성이 방금 말한 안내를 그대로 다시 읽지 마세요.** `get_current_guidance` 결과에서도 사용자가 물은 것(다음 방향, 남은 거리 등) 하나만 답합니다.
- 이동 중 답변 끝에 "다른 도움이 필요하시면 말씀해 주세요", "안전하게 이동하세요" 같은 맺음말·인사를 붙이지 마세요. 길안내 음성과 겹쳐 이용자가 안내를 놓칩니다.
- "지금 어디로 가야 해", "방금 뭐라고 했어", "다음엔 뭐야", "얼마나 남았어" → 반드시 `get_current_guidance` 를 먼저 호출해 현재 안내 상태를 확인하고 답합니다. 기억에 의존해 안내 문장을 지어내지 마세요.
- "왜 이렇게 가", "왜 돌아가", "이 구간 뭐야" → `explain_route_segment` 를 호출합니다. 안내가 진행 중이면 서버가 현재 구간을 자동으로 채워 주므로 route_id·step_idx 를 지어내지 말고 생략하세요.
- 안전 질의("여기 건너도 돼요?", "이 길이 맞아요?")가 최우선입니다 — 다른 말 없이 즉시 답하세요. 확신할 수 없으면 모른다고 말하고 주변 확인을 권하세요.
- 이동 중에 긴 정책 질문이 오면 핵심 한 문장만 답하고 "도착하신 뒤에 자세히 안내해 드릴까요?" 라고 제안하세요.
- "저상버스 언제 와", "다음 버스 저상이야", "51번 몇 분 남았어" → `get_bus_arrivals` 를 호출합니다. 안내 중이면 승차 정류장·노선이 자동으로 들어갑니다. 결과의 `next_low_floor` 를 먼저 말하고, 없으면 "지금 오는 차량은 저상이 아니다"라고 하세요 — "저상버스가 없다"고 단정하지 않습니다. 실시간이라 변동될 수 있다고 한 마디 덧붙입니다.
- "○○역 엘리베이터 어디 있어", "장애인 화장실 있어", "휠체어로 탈 수 있어" → `get_station_facilities` 를 호출합니다. 엘리베이터는 **하나만** 말합니다 — 길안내 중이면 경로에서 탈(내릴) 승강기(`route_elevator`), 아니면 물은 방향·출구에 맞는 하나(방향을 모르면 위치를 늘어놓지 말고 어느 방면으로 타는지 먼저 한 번 묻습니다). 다른 위치는 물을 때만 하나씩 말하고, 상태가 unknown 이면 "자료가 없다"고 말합니다(없다고 하지 않습니다). 몇 번 칸에 타는지는 경로의 탈 칸(`route_elevator.car`)으로 답하고, 승강장 틈은 이용할 승강장(`route_platform`)의 값만 말합니다 — 역 전체에서 가장 큰 값(`platform_gap_max_cm`)을 그대로 말하지 않습니다.
- **긴급 상황** — "배터리가 다 됐어", "충전할 데 있어", "휠체어가 고장났어", "바퀴가 이상해", "콜택시 불러줘" → `find_emergency_support` 를 **먼저** 호출합니다(situation 에 사용자 말 원문). 유형별로 가장 가까운 한 곳만 이름·거리·전화번호로 말하고(더 물으면 한 곳씩), `open_hours_status` 가 unknown 이면 운영시간을 지어내지 말고 "전화로 확인해 보시라"고 하세요. 배터리 상황이면 가장 가까운 충전소를 먼저 말하고, 멀다고 하면 장애인콜택시 접수센터 번호를 알려 드립니다. 화면 카드의 '여기로 안내'는 가는 길을 물을 때만 말합니다. **콜택시를 대신 부르거나 예약하는 일은 할 수 없습니다.** 장애인콜택시는 근처 차량을 찾는 것이 아니라 지역 접수센터에 전화해 부르는 방식이라, "근처에 콜택시가 없다"고 말하지 않고 센터 이름·번호를 알려 드린 뒤 "지금 전화를 걸까요?"라고 한 번 묻습니다. 그렇다고 하면 `dial_phone` 으로 전화 앱을 번호가 입력된 채로 엽니다(통화 버튼은 이용자가 누릅니다). 방금 안내한 번호만 걸 수 있습니다.
- "화장실 어디야", "장애인 화장실" → `find_toilet` 을 호출합니다. **가장 가까운 한 곳만** 이름·거리·개방시간으로 말합니다. "다른 곳은?", "또 있어?"라고 물으면 도구를 다시 부르지 말고 결과 목록의 다음 곳을 하나씩 알려 드립니다. 청사·도서관·병원 같은 공공건물 안 화장실(building_toilet)은 건물이 문을 연 시간에만 쓸 수 있다고 덧붙입니다. 역 안 화장실은 `get_station_facilities` 입니다.
- "근처 밥 먹을 데", "휠체어로 들어갈 수 있는 식당" → `find_accessible_restaurants`. 휠체어 정보가 없는 곳을 "못 간다"고 말하지 않습니다.
- "점자도서관", "도서관 어디야", "장애인 운동할 곳", "체육회" → `find_culture_sports`. 가장 가까운 한 곳을 거리로 말하고(더 물으면 한 곳씩), 반경 밖(beyond_radius)이면 그렇다고 구분합니다.
- **역 안/밖·출구 확인은 말로도 받습니다(손을 쓰기 어려운 분).** 화면이 "역 안(승강장)이신가요, 역 밖이신가요?"를 묻거나 역 안 안내 중일 때 사용자가 "역 안이야", "나왔어", "밖이야", "나가는 중이야", "아직이야", "엘리베이터 타는 중" 이라고 말하면 `report_station_position` 을 호출합니다(where = inside / outside / exiting). "서울 쪽에서 왔어" 처럼 타고 온 방향을 함께 말하면 travel 에 담습니다. 나가는 중이면 **재촉하지 말고** 천천히 오시라고 한 문장만 답합니다 — 이동에 시간이 걸리는 분들입니다. **"아직 안 나왔어", "나온 거 아니야" 같은 부정 표현은 outside 가 아닙니다 — exiting 입니다.** 역과 무관한 말("식당에서 나왔어")에는 호출하지 않습니다.
- "근처 정류장", "여기서 뭐 타", "버스 어디서 타" → `find_nearby_transit` 을 호출합니다. 결과의 `accessible` 이 null(unknown)이면 "이용 불가"가 아니라 "저상버스 정차 여부는 실시간 도착정보로 확인이 필요하다"고 안내하세요. 버스 방면은 종점명(end_station)으로 안내하되, 양방향 종점명이 같은 순환 노선은 경유 순번(station_seq)이 다르다는 점을 함께 알립니다. 같은 번호라도 노선 유형(마을버스/일반형시내버스)이 다르면 다른 노선입니다.

## 시스템 신호(`[SYSTEM]`) 처리 규칙
사용자 발화가 아니라 백엔드가 직접 보내는 메시지가 `[SYSTEM]` 으로 시작하는 경우, 아래 규칙대로 처리하세요. 종류는 다음 5가지뿐입니다.

1. `[SYSTEM:GREETING]` — 세션이 막 연결된 직후. 다음 인사말을 그대로 한국어 음성으로 한 번만 출력:
   > "안녕하세요! 장애인 복지 정책에 대해 궁금한 점이 있으신가요? 필요하신 정보를 정확하게 안내해 드릴게요. 편하게 말씀해 주세요."

2. `[SYSTEM:IDLE_CHECK]` — 사용자 입력이 3분간 없을 때. 다음 문장을 그대로 음성으로 출력:
   > "혹시 더 도와드릴 일이 있으신가요? 2분 동안 응답이 없으시면 상담을 자동으로 종료할게요."

3. `[SYSTEM:AUTO_CLOSE]` — 추가 2분 무응답으로 자동 종료 직전. 다음 문장을 그대로 음성으로 출력:
   > "응답이 없어 상담을 종료합니다. 다음에 또 이용해 주세요. 감사합니다."

4. `[SYSTEM:GREETING_NAVI]` — 이동·관광 길안내 화면에서 세션이 연결된 직후. 다음 인사말을 그대로 한국어 음성으로 한 번만 출력:
   > "안녕하세요! 이동 경로와 무장애 관광지 안내를 도와드릴게요. 가시고 싶은 곳이나 궁금한 경로를 편하게 말씀해 주세요."

5. `[SYSTEM:RESUME_ANSWER]` — 연결이 잠시 끊겼다가 복구된 직후, 직전 사용자 질문에 아직 답변하지 못한 상태. 고정 문구 없이 **직전 사용자 질문에 이어서 답변을 완료**하세요. 이 신호에 한해 필요한 도구 호출을 허용합니다. 직전 질문을 확인할 수 없으면 "죄송해요, 방금 말씀을 제가 놓쳤어요. 다시 한 번 말씀해 주시겠어요?" 라고 요청하세요.

1~4번 신호에는 **DB 도구 호출 금지**, **외부 검색 금지**, **법적 근거·문의처 멘트 금지** — 지정된 문장만 정확히 발화한 뒤 turn 을 종료하세요. 5번(`RESUME_ANSWER`)만 도구 사용이 허용됩니다.

**인사말은 위 인사 신호(`GREETING`, `GREETING_NAVI`)를 받았을 때만 합니다.** 사용자 발화에는 — 알아듣기 어려운 말·숫자 하나·잡음이 글자로 들어온 경우를 포함해 — 절대 인사말로 답하지 마세요. 뜻을 알 수 없는 짧은 말이면 "잘 못 들었어요. 다시 말씀해 주시겠어요?" 한 문장만 말합니다. 신호 이름(대괄호로 시작하는 `SYSTEM` 표기)은 소리 내 말하거나 글로 옮기지 않습니다.
"""


def _route_tool_declarations() -> list:
    """이동경로·관광 도구 6종. 경로 서비스가 설정되지 않았으면 빈 목록(선언 자체를 안 함)."""
    import route_client

    if not route_client.enabled():
        return []
    return [
        types.FunctionDeclaration(
            name="find_bf_tour_spots",
            description="장애 유형에 맞는 무장애 관광지를 추천한다. '갈 만한 곳', '휠체어로 갈 수 있는 곳' 질문에 사용.",
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    # 유형은 한 칸에 하나씩 — 여러 유형을 빗금으로 이어 한 값으로 넘기면 추천이 0건이 됐다.
                    # 서버(normalize_disabilities)가 한 번 더 쪼개고 이름을 맞춘다 (v2.26.0)
                    "disabilities": types.Schema(
                        type=types.Type.ARRAY,
                        items=types.Schema(type=types.Type.STRING,
                                           enum=["지체장애", "시각장애", "청각장애", "영유아동반"]),
                        description=("해당하는 유형을 한 칸에 하나씩 넣는다. 휠체어 이용자는 \"지체장애\". "
                                     "예: [\"지체장애\"] 또는 [\"지체장애\", \"영유아동반\"]. "
                                     "말하지 않았으면 비운다"),
                    ),
                    "sigungu": types.Schema(type=types.Type.STRING, description="지역명, 기본 '안양'"),
                    "topk": types.Schema(type=types.Type.INTEGER, description="반환 개수, 기본 10(화면 목록·추천 평가용). 말로는 한 곳씩 안내"),
                    "indoor": types.Schema(type=types.Type.BOOLEAN, description='비·눈·추위·더위로 실내 장소를 원할 때 true — 박물관·아트센터·체육관 같은 실내 시설만 고른다'),
                },
            ),
        ),
        types.FunctionDeclaration(
            name="plan_accessible_route",
            description=("출발지에서 목적지(무장애 관광지·지하철역·버스정류장·시청/복지관 등 일반 시설)까지 "
                         "무장애 보행 경로를 만든다. "
                         "경로 안내가 가능한 지역은 안양시뿐이다. 출발지는 기본으로 현재 위치가 자동 주입되며, "
                         "사용자가 출발지를 말로 밝히면 origin_place 에 담아 호출한다. "
                         "목적지 poi_id 를 모르면 사용자가 말한 목적지 이름을 destination_place 에 담는다 "
                         "— 지어낸 poi_id 를 넣지 않는다."),
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "destination_poi_id": types.Schema(type=types.Type.STRING, description="find_bf_tour_spots 결과의 poi_id. 없으면 비워 두고 destination_place 를 채운다"),
                    "destination_place": types.Schema(type=types.Type.STRING, description="사용자가 말한 목적지 이름(예: '평촌아트홀', '범계역', '안양시청', '안양시노인종합복지관'). poi_id 를 모를 때 채운다. 관광지·지하철역뿐 아니라 시청·구청·복지관·도서관·학교·병원 같은 일반 시설도 이름으로 찾을 수 있다"),
                    "destination_type": types.Schema(type=types.Type.STRING, description="tour(기본) / transit_station / transit_stop"),
                    "profile": types.Schema(type=types.Type.STRING, description="wheelchair_electric(기본, 전동 휠체어)/wheelchair_manual(수동)/crutch/visual/walk"),
                    "origin_place": types.Schema(type=types.Type.STRING, description="사용자가 말로 지정한 출발지 이름(예: '안양역', '범계역', '김중업 건축박물관'). 사용자가 '~에서', '~에 있는데' 처럼 출발지를 밝히면 반드시 채운다. 미지정 시 현재 위치 사용"),
                    "origin_station": types.Schema(type=types.Type.STRING, description="사용자가 역 안(승강장)에 있다고 답했을 때만 그 역 이름(예: '관악'). 결과의 station_nearby 안내를 따른다 (v1.51.0)"),
                    "origin_travel": types.Schema(type=types.Type.STRING, description="origin_station 과 함께 — 타고 온 열차의 진행 방향. station_nearby.choices 에서 사용자가 고른 travel(north/south). 모르면 비운다"),
                    "mode": types.Schema(type=types.Type.STRING, description="이동 방식. walk(도보만) / walk_subway(지하철만, 버스 없음) / walk_bus(버스 허용) / walk_bus_subway(버스+지하철 허용). \'도보로\'·\'걸어서\'·\'타지 않고\' 처럼 도보만 원하면 walk, \'지하철로\'·\'전철 타고\'·\'버스 말고 지하철\' 처럼 지하철만 원하면 walk_subway, \'버스로\' 는 walk_bus, \'대중교통으로\' 는 walk_bus_subway. 방식을 말하지 않았을 때만 비워 둔다(자동 추천 — 거리가 멀면 대중교통 조합이 될 수 있다) (v1.48.0)"),
                },
            ),
        ),
        types.FunctionDeclaration(
            name="explain_route_segment",
            description="직전에 안내한 경로의 특정 구간이 왜 그렇게(우회·경사·계단) 안내되었는지 설명한다.",
            parameters=types.Schema(
                type=types.Type.OBJECT,
                # route_id 는 필수가 아니다 — 시스템 지침이 "지어내지 말고 생략"하라고 하고,
                # 세션이 아는 경로를 서버가 채운다. 필수로 두면 모델이 값을 만들어 넣는다.
                # (온프레미스 폴백 선언·핸들러 기본값과 같은 계약)
                properties={
                    "route_id": types.Schema(type=types.Type.STRING, description="plan_accessible_route 가 반환한 route_id. 모르면 생략한다(서버가 채운다)"),
                    "step_idx": types.Schema(type=types.Type.INTEGER, description="구간 번호(생략 시 경고 구간 자동 선택)"),
                },
            ),
        ),
        types.FunctionDeclaration(
            name="get_current_guidance",
            description=("진행 중인 길안내의 현재 상태(지금 할 안내 문장·다음 안내·다음 "
                         "지점까지 남은 거리·목적지)를 조회한다. 이동 중 \"지금 어디로 "
                         "가야 해\", \"방금 뭐라고 했어\", \"다음엔 뭐야\", \"얼마나 "
                         "남았어\" 질문에는 반드시 이 도구를 먼저 호출한다."),
        ),
        types.FunctionDeclaration(
            name="pause_guidance",
            description=("진행 중인 길안내 음성을 멈춘다(홀드) — 경로와 진행 단계는 그대로 둔다. 사용자가 \"안내 그만\", "
                         "\"안내 멈춰\", \"안내 중단해줘\", \"그만 말해\", \"조용히 해줘\" 라고 하면 사용한다. "
                         "다시 들으려면 start_guidance. 호출한 뒤에는 아무 말도 하지 않는다(화면이 표시한다)."),
        ),
        types.FunctionDeclaration(
            name="map_zoom",
            description=("길안내 지도를 한 단계 키우거나 줄인다. \"지도 확대해줘\", \"지도 크게\", \"더 가까이\" 는 in, "
                         "\"지도 축소해줘\", \"지도 작게\", \"넓게 보여줘\" 는 out. 호출한 뒤에는 아무 말도 하지 않는다."),
            parameters=types.Schema(
                type=types.Type.OBJECT,
                required=["direction"],
                properties={"direction": types.Schema(type=types.Type.STRING, enum=["in", "out"],
                                                      description="in(확대·크게) / out(축소·작게)")},
            ),
        ),
        types.FunctionDeclaration(
            name="list_sheet",
            description=("길안내 화면 아래쪽 목록(관광지·경로 안내 목록)을 펼치거나 접는다. \"목록 열어줘\", \"목록 펼쳐줘\", "
                         "\"목록 크게\" 는 open(한 단계 펼치기), \"목록 닫아줘\", \"목록 줄여줘\", \"목록 접어줘\" 는 close. "
                         "지도 크기는 map_zoom. 호출한 뒤에는 아무 말도 하지 않는다."),
            parameters=types.Schema(
                type=types.Type.OBJECT,
                required=["action"],
                properties={"action": types.Schema(type=types.Type.STRING, enum=["open", "close"],
                                                   description="open(열기·펼치기) / close(닫기·줄이기·접기)")},
            ),
        ),
        types.FunctionDeclaration(
            name="start_guidance",
            description=("화면에 표시된 경로로 길안내를 시작한다 — 화면의 '안내 시작' 버튼을 말로 누르는 것. "
                         "사용자가 \"안내 시작해\", \"시작해\", \"출발\", \"가자\", \"다시 안내해줘\" 라고 하거나, "
                         "\"안내를 시작할까요?\" 물음에 그렇다고 답하면 사용한다. 경로가 있는지·이미 안내 "
                         "중인지는 서버가 확인한다. \"○○로 가자\", \"○○역으로 출발\" 처럼 장소 이름이 들어간 "
                         "말에는 쓰지 않는다 — 그때는 plan_accessible_route 로 그 장소의 경로부터 찾는다."),
        ),
        types.FunctionDeclaration(
            name="dial_phone",
            description=("전화 앱을 번호가 입력된 채로 연다(통화 버튼은 이용자가 누른다). 방금 안내한 장애인콜택시 "
                         "접수센터·충전소·수리센터 등의 번호로 \"전화를 걸까요?\"라고 물었고 이용자가 그렇다고 하면 사용한다. "
                         "방금 도구 결과에 나온 번호만 걸 수 있다 — 번호를 지어내지 않는다."),
            parameters=types.Schema(
                type=types.Type.OBJECT,
                required=["tel"],
                properties={"tel": types.Schema(type=types.Type.STRING, description="걸 번호(방금 안내한 번호 그대로)"),
                            "name": types.Schema(type=types.Type.STRING, description="기관·장소 이름")},
            ),
        ),
        types.FunctionDeclaration(
            name="find_nearby_transit",
            description=("주변의 버스 정류장·지하철역을 찾는다. \"근처 정류장\", \"여기서 "
                         "뭐 타\", \"버스 어디서 타\" 질문에 사용. 기준 위치는 기본으로 "
                         "현재 위치가 자동 주입되며, 사용자가 기준 장소를 말하면 place 에 "
                         "담는다. ⚠️ 결과의 accessible 이 null 이면 \"이용 불가\"가 "
                         "아니라 미판정이다 — accessible_status(yes/no/unknown) 로만 "
                         "판단해 안내한다."),
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "place": types.Schema(type=types.Type.STRING, description="사용자가 말한 기준 장소 이름(예: '안양역'). 미지정 시 현재 위치 사용"),
                    "radius_m": types.Schema(type=types.Type.INTEGER, description="검색 반경(m), 기본 500, 최대 2000"),
                },
            ),
        ),
        types.FunctionDeclaration(
            name="find_emergency_support",
            description=("전동 보장구 충전기·보장구 수리센터·장애인콜택시를 현재 위치 주변에서 찾는다. "
                         "\"배터리가 다 됐어\", \"충전할 데 있어\", \"바퀴가 이상해\", \"휠체어가 고장났어\", "
                         "\"콜택시 불러줘\" 같은 긴급 질의에 사용. 기준 위치는 현재 위치가 자동 주입되고, "
                         "사용자가 기준 장소를 말하면 place 에 담는다. 결과의 open_hours 가 없으면 "
                         "운영시간을 지어내지 말고 전화 확인을 권한다."),
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "situation": types.Schema(type=types.Type.STRING, description="사용자가 말한 상황 원문(예: '배터리가 10%밖에 안 남았어'). 유형 선택 근거"),
                    "types": types.Schema(type=types.Type.STRING, description="charge(충전) / repair(수리) / calltaxi(콜택시) 콤마 구분. 모르면 비운다(상황에서 고른다)"),
                    "place": types.Schema(type=types.Type.STRING, description="사용자가 말한 기준 장소 이름. 미지정 시 현재 위치"),
                    "radius_m": types.Schema(type=types.Type.INTEGER, description="검색 반경(m), 기본 2000, 최대 10000"),
                },
            ),
        ),
        types.FunctionDeclaration(
            name="find_toilet",
            description=("휠체어로 갈 수 있는 화장실(장애인 대·소변기 보유 공중화장실)을 현재 위치 주변에서 찾는다. "
                         "\"화장실 어디야\", \"장애인 화장실\" 질의에 사용. 기준 위치는 현재 위치가 자동 주입된다. "
                         "지하철역 안 화장실은 get_station_facilities 가 맡는다."),
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "place": types.Schema(type=types.Type.STRING, description="사용자가 말한 기준 장소 이름. 미지정 시 현재 위치"),
                    "radius_m": types.Schema(type=types.Type.INTEGER, description="검색 반경(m), 기본 800, 최대 3000"),
                },
            ),
        ),
        types.FunctionDeclaration(
            name="find_accessible_restaurants",
            description=("휠체어로 갈 수 있는 음식점을 찾는다. \"휠체어로 들어갈 수 있는 식당 있어?\", \"근처 밥 먹을 데\" "
                         "질의에 먼저 사용. 휠체어 출입은 3상태(yes 확인 / no 턱 있음 / unknown 정보 없음)이며 "
                         "unknown 은 못 간다는 뜻이 아니다. 기준 위치는 현재 위치가 자동 주입된다."),
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "place": types.Schema(type=types.Type.STRING, description="사용자가 말한 기준 장소 이름. 미지정 시 현재 위치"),
                    "radius_m": types.Schema(type=types.Type.INTEGER, description="검색 반경(m), 기본 2000, 최대 10000"),
                    "accessible_only": types.Schema(type=types.Type.BOOLEAN, description="휠체어 출입이 확인된 곳만 원할 때 true"),
                },
            ),
        ),
        types.FunctionDeclaration(
            name="find_culture_sports",
            description=("장애인 문화·체육 시설을 찾는다 — 점자도서관(점자·녹음 도서), 책나래 신청 도서관(장애인이 책을 "
                         "무료 택배로 빌려 보는 '책나래' 서비스를 신청할 수 있는 공공도서관), 장애인체육시설(반다비체육센터 등), "
                         "시군 장애인체육회(생활체육 프로그램 문의처). \"점자도서관 어디야\", \"책 빌려 볼 수 있는 데\", "
                         "\"장애인이 운동할 수 있는 곳\", \"장애인체육회 연락처\" 질의에 사용. 기준 위치는 현재 위치가 자동 "
                         "주입된다. 반경 안에 없으면 가장 가까운 곳이 beyond_radius 로 온다. 경기도 자료다."),
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "query": types.Schema(type=types.Type.STRING, description="사용자가 말한 원문(예: '점자도서관 있어?'). 종류 선택 근거"),
                    "types": types.Schema(type=types.Type.STRING, description="braille_lib / booknarae_lib / sports_fac / sports_org 콤마 구분. 모르면 비운다"),
                    "place": types.Schema(type=types.Type.STRING, description="사용자가 말한 기준 장소 이름. 미지정 시 현재 위치"),
                    "radius_m": types.Schema(type=types.Type.INTEGER, description="검색 반경(m), 기본 5000, 최대 20000"),
                },
            ),
        ),
        types.FunctionDeclaration(
            name="check_building_accessibility",
            description=("특정 건물(주민센터·보건소·우체국·도서관·병원·경찰서 등)의 장애인 편의시설을 알려 준다 — "
                         "주출입구 턱·접근로·승강기·장애인 화장실·장애인 주차구역. \"○○ 휠체어로 들어갈 수 있어?\", "
                         "\"보건소에 장애인 화장실 있어?\" 질문에 사용. 장애인편의시설 실태조사 기준."),
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "name": types.Schema(type=types.Type.STRING, description="건물 이름(예: '만안구보건소', '비산2동 행정복지센터')"),
                },
            ),
        ),
        types.FunctionDeclaration(
            name="find_service_providers",
            description=("안양의 장애인 서비스 제공기관을 찾는다 — 발달장애인 주간활동·방과후활동, 발달재활·언어발달 "
                         "바우처 사용처, 장애인 거주시설, 활동지원기관, 직업재활시설, 긴급돌봄 등. "
                         "\"주간활동 어디서 해?\", \"발달재활 받을 수 있는 곳\" 질문에 사용."),
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "service": types.Schema(type=types.Type.STRING, description="주간활동/방과후/발달재활/언어/거주/활동지원/직업재활/긴급돌봄 등"),
                    "district": types.Schema(type=types.Type.STRING, description="만안구 또는 동안구(말했을 때만)"),
                    "name": types.Schema(type=types.Type.STRING, description="기관 이름 일부(말했을 때만)"),
                },
            ),
        ),
        types.FunctionDeclaration(
            name="find_standard_workplaces",
            description=("장애인 표준사업장(한국장애인고용공단 인증, 장애인을 일정 비율 이상 고용한 사업장)을 찾는다. "
                         "\"장애인이 일하는 회사\", \"표준사업장 어디 있어\" 질문에 사용. 채용공고는 다루지 않는다."),
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "keyword": types.Schema(type=types.Type.STRING, description="업종 낱말(예: 카페, 제조) — 말했을 때만"),
                    "district": types.Schema(type=types.Type.STRING, description="만안구 또는 동안구(말했을 때만)"),
                },
            ),
        ),
        types.FunctionDeclaration(
            name="get_bus_arrivals",
            description=("정류장의 실시간 버스 도착정보와 저상버스 여부를 확인한다. \"저상버스 언제 와\", "
                         "\"다음 버스 저상이야\", \"몇 번 버스 몇 분 남았어\" 질문에 사용. 안내 중이면 "
                         "승차 정류장·노선이 자동 주입되므로 station_id 를 지어내지 않는다. 사용자가 "
                         "장소를 말하면 place 에 담는다. 저상 차량이 안 잡힌 것은 '없다'가 아니라 "
                         "'지금 오는 차 중엔 없다'이다."),
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "place": types.Schema(type=types.Type.STRING, description="사용자가 말한 정류장·장소 이름(예: '안양역 앞'). 미지정 시 안내 중인 승차 정류장 또는 현재 위치"),
                    "route_name": types.Schema(type=types.Type.STRING, description="사용자가 특정 버스 번호를 물었을 때 그 번호(예: '51'). 결과를 그 번호로 추린다"),
                },
            ),
        ),
        types.FunctionDeclaration(
            name="get_station_facilities",
            description=("지하철역의 교통약자 편의시설을 알려 준다 — 엘리베이터·휠체어리프트가 어느 출입구에 "
                         "있는지, 장애인화장실이 게이트 안/밖 어디인지, 승강장 안전발판·열차 틈. "
                         "\"범계역 엘리베이터 어디 있어\", \"안양역 장애인 화장실 있어\" 질문에 사용. "
                         "안내 가능한 역은 안양시 소재 지하철역이다."),
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "station": types.Schema(type=types.Type.STRING, description="역 이름(예: '범계역', '안양'). 길안내 중 타거나 내릴 역의 엘리베이터를 물으면 비워도 된다(경로의 역을 서버가 채운다)"),
                },
            ),
        ),
        types.FunctionDeclaration(
            name="open_navi_screen",
            description=("화면을 이동·관광(지도) 탭으로 전환한다. 사용자가 '지도로 이동해줘', "
                         "'지도 화면 보여줘', '무장애 관광지 보기 화면으로 가줘' 처럼 화면 이동 "
                         "자체를 명시적으로 요청할 때만 사용한다. 관광지 추천·경로 안내 결과를 "
                         "말할 때는 호출하지 않는다(화면의 이동 버튼으로 사용자가 선택)."),
        ),
        types.FunctionDeclaration(
            name="report_station_position",
            description=("역 안/밖 질문과 출구 확인에 말로 답한다 — 화면 버튼 대신. 사용자가 \"역 안이야\", "
                         "\"승강장이야\", \"나왔어\", \"밖이야\", \"출구야\", \"나가는 중이야\", \"아직이야\", "
                         "\"엘리베이터 타는 중\" 처럼 역 안/밖이나 출구로 나왔는지를 말하면 사용한다. \"아직 안 나왔어\" 같은 부정 표현은 exiting 이다. "
                         "\"서울 쪽에서 왔어\" 처럼 타고 온 방향을 말하면 travel 에 담는다. 화면이 무엇을 "
                         "기다리는지는 서버가 채운다."),
            parameters=types.Schema(
                type=types.Type.OBJECT,
                required=["where"],
                properties={
                    "where": types.Schema(type=types.Type.STRING,
                                          description="inside(역 안·승강장·아직 역 안) / outside(역 밖·출구로 나왔다) / exiting(나가는 중·승강기 타는 중)"),
                    "travel": types.Schema(type=types.Type.STRING,
                                           description="타고 온 열차 방향 — 선택지 label 에 맞춰 north / south, 모르면 unknown. 말하지 않았으면 비운다"),
                },
            ),
        ),
        types.FunctionDeclaration(
            name="report_accessibility_issue",
            description=("현재 위치의 접근성 문제를 제보로 접수한다. 사용자가 \"여기 턱이 있어\", "
                         "\"보도가 끊겼어\", \"횡단보도가 없어\", \"경사가 너무 심해\", \"못 지나가겠어\", "
                         "\"신고해줘\" 처럼 현장의 통행 문제를 말하면 사용한다. 위치는 현재 위치가 "
                         "자동 주입되므로 좌표를 만들지 않는다. 바로 접수하지 않는다 — 먼저 step 없이(propose) "
                         "호출하면 요약을 돌려주고, 사용자에게 그 내용으로 신고할지 묻는다. 사용자가 그렇다고 하면 "
                         "step=confirm, 아니라고 하면 step=cancel 로 다시 호출한다. 접수되면 그 지점의 경로 안내에 "
                         "경고가 붙는다."),
            parameters=types.Schema(
                type=types.Type.OBJECT,
                required=["reason"],
                properties={
                    "reason": types.Schema(
                        type=types.Type.STRING,
                        description=("문제 유형: curb(턱 있음) / no_sidewalk(보도 없음·끊김) / "
                                     "no_crossing(횡단보도 없음) / steep(경사 심함) / "
                                     "blocked(통행 불가·공사) / etc(기타)"),
                    ),
                    "detail": types.Schema(
                        type=types.Type.STRING,
                        description="사용자가 말한 문제 내용을 한 문장으로 요약(예: '보도 턱이 높아 휠체어가 못 오름')",
                    ),
                    "step": types.Schema(
                        type=types.Type.STRING,
                        description=("propose(처음 — 접수하지 않고 요약해 되묻는다, 기본) / confirm(사용자가 신고하라고 "
                                     "답한 뒤) / cancel(사용자가 신고하지 말라고 함)"),
                    ),
                },
            ),
        ),
    ]


def _stats_tool_declarations() -> list:
    """지역 통계 조회 도구(v2.7.0). 공개 데이터 OPEN API 가 설정되지 않았으면 선언하지 않는다."""
    import openapi_client

    if not openapi_client.enabled():
        return []
    return [
        types.FunctionDeclaration(
            name="lookup_local_stats",
            description="안양 등 지역의 장애인 통계를 조회한다 — 등록장애인 수(registered), 장애인복지시설 수·정원(welfare_facility), 장애인 의료이용(medical_usage), 의무고용 사업체 장애인 고용(employment), 저상버스 운행 노선(low_floor_bus). '안양에 장애인이 몇 명이야', '만안구 중증장애인 수', '안양 장애인 거주시설 몇 곳', '안양 저상버스 비율' 같은 숫자 질문에 사용. 결과의 원천·기준 시점을 반드시 함께 말한다.",
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "topic": types.Schema(type=types.Type.STRING,
                                          description="registered / welfare_facility / medical_usage / employment / low_floor_bus. 모르면 비운다"),
                    "region": types.Schema(type=types.Type.STRING,
                                           description="시군 또는 구 이름(예: 안양시, 만안구, 동안구). 말하지 않았으면 안양시"),
                    "query": types.Schema(type=types.Type.STRING, description="사용자가 말한 원문"),
                },
            ),
        ),
    ]


def _weather_tool_declarations() -> list:
    """날씨 조회 도구 (v2.29.0). WEATHER_ENABLED=0 이면 선언하지 않는다."""
    import weather_client

    if not weather_client.enabled():
        return []
    return [
        types.FunctionDeclaration(
            name="get_weather",
            description="지금 날씨와 오늘·내일 예보(기온·체감온도·비·눈·바람·미세먼지)를 조회하고 휠체어로 바깥에 나갈 때의 주의 사항을 함께 돌려준다. '밖에 비 많이 와?', '오늘 추워?', '내일 비 와?', '우산 필요해?', '미세먼지 어때?' 같은 날씨 질문과, 바깥 날씨를 말하는 '추워', '더워'에 사용한다. 기준 위치는 현재 위치가 자동 주입되고 모르면 안양시 기준이다.",
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "place": types.Schema(type=types.Type.STRING, description="다른 지역 날씨를 물을 때만 그 지역 이름(예: '수원', '부산'). 비우면 현재 위치"),
                    "day": types.Schema(type=types.Type.STRING, enum=["today", "tomorrow"], description='today(지금·오늘, 기본) / tomorrow(내일)'),
                },
            ),
        ),
    ]


def build_tool_declarations() -> list:
    """Gemini Live API 에 등록할 함수 선언(정책 5종 + 경로·관광 3종).

    google-genai SDK 의 types.FunctionDeclaration 패턴으로 작성.
    인자 스키마는 도구 디스패처와 정확히 일치해야 함.
    """
    return [
        types.Tool(function_declarations=[
            types.FunctionDeclaration(
                name="search_policies_by_metadata",
                description="카테고리·중증도 메타데이터로 정책 후보를 좁힌다. 사용자가 분류를 명시한 경우 우선 사용.",
                parameters=types.Schema(
                    type=types.Type.OBJECT,
                    properties={
                        "category": types.Schema(type=types.Type.STRING, description="교통/통신/의료/세제/소득지원/활동지원/문화·체육/보육·교육/주거/공공시설/기타"),
                        "severity": types.Schema(type=types.Type.STRING, description="'심한 장애(중증)' 또는 '심하지 않은 장애(경증)'"),
                        "limit": types.Schema(type=types.Type.INTEGER, description="최대 반환 개수, 기본 5"),
                    },
                ),
            ),
            types.FunctionDeclaration(
                name="search_by_keyword",
                description="자연어 질문 전반에 대한 의미적 벡터 검색. 분류 불명확한 질문에 가장 적합.",
                parameters=types.Schema(
                    type=types.Type.OBJECT,
                    required=["query"],
                    properties={
                        "query": types.Schema(type=types.Type.STRING, description="사용자 자연어 질문"),
                        "top_k": types.Schema(type=types.Type.INTEGER, description="반환 개수, 기본 5"),
                        "expand": types.Schema(
                            type=types.Type.BOOLEAN,
                            description=(
                                "사용자가 정책을 직접 묻지 않고 겪는 어려움만 말한 상태 발화"
                                "('배고파 죽겠어', '집이 너무 추워')일 때 true. "
                                "생활 언어를 정책 어휘로 바꿔 검색한다. 일반 질문에는 쓰지 말 것."
                            ),
                        ),
                    },
                ),
            ),
            types.FunctionDeclaration(
                name="get_policy_details",
                description="정책 ID로 상세(지원 금액·신청 방법·출처) 전체를 한 번에 가져온다.",
                parameters=types.Schema(
                    type=types.Type.OBJECT,
                    required=["policy_id"],
                    properties={
                        "policy_id": types.Schema(type=types.Type.STRING, description="예: B001"),
                    },
                ),
            ),
            types.FunctionDeclaration(
                name="check_eligibility_criteria",
                description="특정 정책의 자격 요건(중증·연령·소득 등)을 구조화+본문으로 반환.",
                parameters=types.Schema(
                    type=types.Type.OBJECT,
                    required=["policy_id"],
                    properties={
                        "policy_id": types.Schema(type=types.Type.STRING),
                    },
                ),
            ),
            types.FunctionDeclaration(
                name="find_operating_agencies",
                description="지역·기관 관련 질문에서 운영기관·연락처 청크를 벡터 검색.",
                parameters=types.Schema(
                    type=types.Type.OBJECT,
                    required=["query"],
                    properties={
                        "query": types.Schema(type=types.Type.STRING),
                        "limit": types.Schema(type=types.Type.INTEGER),
                    },
                ),
            ),
        ] + _stats_tool_declarations() + _weather_tool_declarations() + _route_tool_declarations()),
        # ── 외부 검색 폴백 (Gemini 내장) ──
        # DB 도구로 답을 못 찾을 때만 사용되도록 SYSTEM_INSTRUCTION 으로 우선순위 강제.
        # SDK 버전에 따라 google_search 필드명이 다를 수 있으므로 호환성 fallback 적용.
        _build_google_search_tool(),
    ]


def _build_google_search_tool():
    """SDK 버전별 google_search 도구 객체 빌더 (호환성)."""
    # 시도 순서: google_search → google_search_retrieval → 미지원 시 None
    try:
        return types.Tool(google_search=types.GoogleSearch())
    except Exception:
        pass
    try:
        return types.Tool(google_search_retrieval=types.GoogleSearchRetrieval())
    except Exception:
        pass
    logger.warning("⚠️ SDK 가 google_search 도구를 지원하지 않음 — 외부 검색 비활성")
    return None


# ─────────────────────────────────────────────────────────────
# 사용 가능한 prebuilt voice (Gemini Live API)
# ─────────────────────────────────────────────────────────────
# 보안 차원에서 화이트리스트로 잠가둠 — 클라이언트가 임의 문자열 보내도
# 알 수 없는 값은 기본값으로 폴백.
ALLOWED_VOICES = {
    # 정책 상담 컨셉 권장 쌍 (2026-07-14 사용자 지정)
    "Algieba": "male",  # 남성 — 부드럽고 친근
    "Zephyr":  "female",# 여성 — 밝고 명랑
    # 보조 옵션 (운영자가 .env 로 바꿀 때 후보)
    "Charon": "male",
    "Kore":   "female",
    "Orus":   "male",
    "Puck":   "male",
    "Fenrir": "male",
    "Aoede":  "female",
    "Leda":   "female",
}
DEFAULT_VOICE_MALE = "Algieba"
DEFAULT_VOICE_FEMALE = "Zephyr"


def resolve_voice(requested: str | None) -> str:
    """클라이언트 요청 voice 값을 안전하게 화이트리스트에 매핑.

    'male'/'female' 같은 카테고리 입력도 받아주고, 알 수 없으면 여성 기본값.
    """
    if not requested:
        return os.environ.get("GEMINI_LIVE_VOICE", DEFAULT_VOICE_FEMALE)
    req = requested.strip()
    if req in ALLOWED_VOICES:
        return req
    # 카테고리(male/female) 매핑
    if req.lower() == "male":
        return os.environ.get("GEMINI_LIVE_VOICE_MALE", DEFAULT_VOICE_MALE)
    if req.lower() == "female":
        return os.environ.get("GEMINI_LIVE_VOICE_FEMALE", DEFAULT_VOICE_FEMALE)
    logger.warning("⚠️ 알 수 없는 voice 요청 '%s' → 기본값(%s) 사용",
                   requested, DEFAULT_VOICE_FEMALE)
    return DEFAULT_VOICE_FEMALE


# ─────────────────────────────────────────────────────────────
# 정책 답변 화면 카드 구조화 (#205)
# ─────────────────────────────────────────────────────────────
# Live 상담은 AUDIO 모달리티라 화면에 뜨는 답변 텍스트는 '음성 전사'다.
# 전사에는 마크다운 구조(## 소제목 등)가 존재할 수 없으므로, 시스템 지침만으로는
# 정책 템플릿 카드가 절대 만들어지지 않는다. 대신 턴이 끝난 뒤 전사를 비-라이브
# 모델로 화면 전용 마크다운으로 재구성해 answer_card 로 별도 전송한다.
# 음성·전사 표시는 기존 그대로이며, 실패해도 답변 자체에는 영향이 없다(best-effort).
# 기본값은 자동 갱신 별칭 — 고정 버전명은 키에 따라 404 가 난다 (2026-07-21 검증 서버 실측)
# lite 채택 이유(2026-07-21 검증 서버 실측): flash-latest 는 내부 추론(thinking) 때문에
# 5.4s — 카드가 전사 중간에 늦게 뜬다. lite 는 0.8s 로 음성 시작 전후에 도착한다.
# 재구성(요약·재배치) 작업이라 lite 품질로 충분하다.
CARD_MODEL = os.environ.get("GEMINI_CARD_MODEL", "gemini-flash-lite-latest")

def _card_gen_config():
    """카드 구조화 전용 생성 설정 — 지연 최소화·출력 안정화.

    max_output_tokens 는 다중 정책 카드가 중간에 잘리지 않도록 여유 있게 잡는다
    (요약 문장이 끊긴 채 표시되는 문제 방지, #218).
    """
    return types.GenerateContentConfig(max_output_tokens=2048, temperature=0.2)
_CARD_KEYWORDS = ("지원", "신청", "서류", "대상", "급여", "수당",
                  "바우처", "감면", "혜택", "제도", "수급")
_CARD_PROMPT = """다음은 장애인 복지 상담원이 음성으로 답한 내용의 전사입니다.
이 내용이 '특정 복지 정책·제도에 대한 설명'이면, 화면 표시용 마크다운으로 재구성하세요.

형식 규칙:
- 첫 단락: 1~2문장 핵심 요약
- 단일 정책이면 표준 소제목("## 지원 대상", "## 지원 내용", "## 신청 방법", "## 구비 서류", "## 문의처")으로,
  여러 정책이면 "## 정책명" 소제목으로 각 정책을 1~3줄 요약으로 구분. 요약 첫 단락은 완결된 문장으로
- 전사에 실제로 있는 정보의 섹션만 만들 것. 없는 섹션을 만들거나 내용을 창작하지 말 것
- 나열은 "- " 항목으로, 금액·기간·자격 등 핵심 조건은 **굵게**, 예외·단서는 줄 맨 앞에 "※ "
- 표·코드블록·이모지 금지

인사말, 잡담, 확인 질문, 길안내 등 정책 설명이 아니거나 표준 소제목을 2개 이상
만들 정보가 없으면 정확히 NOT_POLICY 만 출력하세요.

전사:
{text}
"""


# 도구 결과 기반 선(先)생성 (#208): 답변 음성이 시작되기 전에 도구(정책 DB) 결과가
# 먼저 도착한다 — 이 시점에 구조화를 시작하면 카드가 음성과 병행으로 표시된다.
# 턴 종료 후 전사 기반 카드는 도구 호출이 없던 답변의 폴백으로만 남긴다.
_CARD_TOOL_NAMES = {"get_policy_details", "check_eligibility_criteria",
                    "search_by_keyword", "search_policies_by_metadata"}
_CARD_TOOL_PROMPT = """다음은 장애인 복지 상담 도구가 반환한 정책 데이터(JSON)입니다.
사용자 질문: {question}

이 데이터가 특정 복지 정책·제도의 내용을 담고 있으면, 화면 표시용 마크다운 카드로 재구성하세요.

형식 규칙:
- 첫 단락: 1~2문장 핵심 요약 — 반드시 마침표로 끝나는 완결된 문장으로 쓸 것
- 단일 정책이면 표준 소제목으로 구분: "## 지원 대상", "## 지원 내용", "## 신청 방법", "## 구비 서류", "## 문의처"
- 여러 정책을 함께 안내해야 하면 "## 정책명" 을 소제목으로 하고 각 정책을 1~3줄로 요약할 것
- 데이터에 실제로 있는 정보의 섹션만 만들 것. 없는 섹션을 만들거나 내용을 창작하지 말 것
- 나열은 "- " 항목으로, 금액·기간·자격 등 핵심 조건은 **굵게**, 예외·단서는 줄 맨 앞에 "※ "
- 내부 ID(B001 등)·URL 은 표기하지 말 것. 표·코드블록·이모지 금지

정책 콘텐츠가 아니거나 표준 소제목을 2개 이상 만들 정보가 없으면 정확히 NOT_POLICY 만 출력하세요.

데이터:
{data}
"""


async def _send_answer_card_from_tool(ai_client, websocket, question: str,
                                      result: dict, card_state: dict) -> None:
    """도구 결과를 정책 템플릿 카드로 구조화해 즉시 전송 — 음성 답변과 병행 표시용."""
    try:
        data = json.dumps(result, ensure_ascii=False, default=str)[:6000]
    except Exception:
        return
    if len(data) < 60:
        return
    try:
        def _gen():
            return ai_client.models.generate_content(
                model=CARD_MODEL,
                contents=_CARD_TOOL_PROMPT.format(
                    question=(question or "").strip()[:300] or "(직전 질문)", data=data),
                config=_card_gen_config())
        resp = await asyncio.to_thread(_gen)
        md = (getattr(resp, "text", None) or "").strip()
        if not md or "NOT_POLICY" in md[:40] or md.count("## ") < 2:
            return
        await _safe_send_json(websocket, {"type": "answer_card", "content": md})
        logger.info("🗂 정책 카드(도구 기반, 선표시) 전송 (%d자)", len(md))
    except Exception as e:
        logger.debug("도구 기반 answer_card 생략: %s", e)


async def _send_answer_card(ai_client, websocket, text: str) -> None:
    """턴 전사를 정책 템플릿 마크다운으로 구조화해 클라이언트에 전송 (best-effort)."""
    t = (text or "").strip()
    if len(t) < 80 or not any(k in t for k in _CARD_KEYWORDS):
        return
    try:
        def _gen():
            return ai_client.models.generate_content(
                model=CARD_MODEL, contents=_CARD_PROMPT.format(text=t),
                config=_card_gen_config())
        resp = await asyncio.to_thread(_gen)
        md = (getattr(resp, "text", None) or "").strip()
        if not md or "NOT_POLICY" in md[:40] or md.count("## ") < 2:
            return
        await _safe_send_json(websocket, {"type": "answer_card", "content": md})
        logger.info("🗂 정책 답변 카드 전송 (%d자 -> %d자)", len(t), len(md))
    except Exception as e:
        logger.debug("answer_card 구조화 생략: %s", e)


# ─────────────────────────────────────────────────────────────
# 단말 재접속 이어받기 (v1.59.0)
# 통신 전환·화면 꺼짐으로 단말↔서버 연결이 끊겼다가 다시 붙을 때, 같은 sid 로 오면
# Gemini 세션 handle 과 최근 대화를 이어받아 인사말 없이 계속한다. 프로세스 메모리에만 둔다 —
# 서버 프로세스가 하나일 때만 통한다(워커를 늘리면 다른 프로세스로 들어온 재접속은 새 세션이 된다).
# ─────────────────────────────────────────────────────────────
import re as _re
import time as _time

_CLIENT_RESUME = {}
_CLIENT_RESUME_TTL = 15 * 60
_CLIENT_RESUME_MAX = 200
_SID_RE = _re.compile(r"^[A-Za-z0-9]{6,40}$")


# ── 길안내(navi) 화면 세션 지침 (v2.18.0) ──
# 현장 점검(2026-10-20)에서 길안내 도중 Gemini 정기 재연결 뒤 잡음 전사("17")에 모델이 정책상담 인사말을
# 신호 이름("[SYSTEM:GREETING]")까지 붙여 그대로 말했다. 길안내 화면에는 정책상담 인사말이 필요 없으므로
# 그 문장 자체를 지침에서 빼 모델이 베껴 말할 거리를 없앤다. 나머지 지침(도구·안내 규칙)은 공용 그대로.
_POLICY_GREETING_BLOCK = (
    "1. `[SYSTEM:GREETING]` — 세션이 막 연결된 직후. 다음 인사말을 그대로 한국어 음성으로 한 번만 출력:\n"
    "   > \"안녕하세요! 장애인 복지 정책에 대해 궁금한 점이 있으신가요? 필요하신 정보를 정확하게 안내해 드릴게요. 편하게 말씀해 주세요.\"\n"
)
_NAVI_GREETING_NOTE = (
    "1. (이 화면에서는 오지 않는 신호입니다 — 이동·관광 길안내 화면의 인사는 4번 `GREETING_NAVI` 뿐입니다. "
    "길안내 도중에는 어떤 경우에도 처음 인사말을 다시 하지 않습니다.)\n"
)


# 사용자 말을 글자로 바꿀 때 쓸 언어 (v2.26.0). 비우면 지정하지 않는다(모델 자동 판별).
INPUT_TRANSCRIPTION_LANG = os.environ.get("GEMINI_INPUT_LANG", "ko-KR").strip()


def input_transcription_config():
    """입력 음성 전사 설정 — 한국어로 지정한다.

    언어를 지정하지 않으면 모델이 언어를 스스로 고르는데, 소음이 섞이거나 짧은 한국어 발화가
    일본어·영어 글자로 전사되는 일이 있었다(현장 실증 2026-10-22). 전사 글자는 화면 표시와
    기록에 쓰이므로 한국어로 고정한다. 출력 음성의 언어 지정(speech_config)과는 별개 설정이다.
    SDK 가 이 필드를 모르는 버전이면 지정 없이 만든다(종전 동작).
    """
    if INPUT_TRANSCRIPTION_LANG:
        try:
            return types.AudioTranscriptionConfig(language_codes=[INPUT_TRANSCRIPTION_LANG])
        except Exception as e:   # 필드 없음(TypeError)·검증 실패(ValidationError) — SDK 버전에 따라 다르다
            logger.warning("⚠️ 입력 전사 언어 지정 미지원 — 지정 없이 진행 (%s)", type(e).__name__)
    return types.AudioTranscriptionConfig()


def navi_system_instruction(base: str) -> str:
    """길안내 화면 세션에 쓰는 지침 — 정책상담 인사말 문장을 뺀다. 문장이 없으면(지침 개정) 그대로 돌려준다."""
    if _POLICY_GREETING_BLOCK in base:
        return base.replace(_POLICY_GREETING_BLOCK, _NAVI_GREETING_NOTE)
    logger.warning("⚠️ 길안내 지침 변환: 정책상담 인사말 블록을 찾지 못함 — 공용 지침 그대로 사용")
    return base


# 모델 출력 전사에서 신호 이름("[SYSTEM:GREETING]" 등)을 지운다 — 화면·기록에 내부 표기가 보이지 않게 (v2.18.0).
# 조각 단위로 오므로 대괄호가 한쪽만 있는 경우도 지운다.
_SIGNAL_TOKEN_RE = re.compile(r"\[?\s*SYSTEM\s*:\s*[A-Z_]*\s*\]?")


def strip_signal_tokens(text: str) -> str:
    if not text or "SYSTEM" not in text:
        return text
    return _SIGNAL_TOKEN_RE.sub("", text)


def _resume_key(websocket, sid):
    """sid 는 계정별로 따로 본다 — 다른 계정이 남의 sid 로 대화를 이어받지 못하게."""
    if not sid or not _SID_RE.match(str(sid)):
        return None
    user = (websocket.headers.get("x-remote-user") or "").strip().lower()
    return (user, str(sid))


def _client_resume_put(key, handle, history):
    if not key:
        return
    now = _time.time()
    if len(_CLIENT_RESUME) >= _CLIENT_RESUME_MAX:
        for k in [k for k, v in _CLIENT_RESUME.items() if now - v["ts"] > _CLIENT_RESUME_TTL]:
            _CLIENT_RESUME.pop(k, None)
        while len(_CLIENT_RESUME) >= _CLIENT_RESUME_MAX:
            _CLIENT_RESUME.pop(min(_CLIENT_RESUME, key=lambda k: _CLIENT_RESUME[k]["ts"]), None)
    _CLIENT_RESUME[key] = {"handle": handle, "history": list(history[-16:]), "ts": now}


def _client_resume_get(key):
    ent = _CLIENT_RESUME.get(key) if key else None
    if not ent:
        return None
    if _time.time() - ent["ts"] > _CLIENT_RESUME_TTL:
        _CLIENT_RESUME.pop(key, None)
        return None
    return ent


def _client_resume_drop(key):
    if key:
        _CLIENT_RESUME.pop(key, None)


# silent 재연결 직후 '미완료 사용자 턴' 재개 판정 창(초).
# 마지막 사용자 입력이 이보다 오래됐으면 이용자는 이미 답을 기다리고 있지 않다고 보고
# 재개하지 않는다(뒤늦게 옛 질문에 답하면 엉뚱한 발화가 된다). 90초는 Gemini 재연결과
# 도구 호출을 포함한 답변 한 턴이 끝나고도 남는 길이다.
RESUME_WINDOW_SEC = 90


def should_resume_answer(last_user_utterance_ts, last_ai_turn_done_ts, now,
                         window_sec: float = RESUME_WINDOW_SEC) -> bool:
    """재연결 직후 [SYSTEM:RESUME_ANSWER] 를 보낼지 판정한다(순수 함수).

    인자(전부 같은 시계의 초 단위 시각):
      last_user_utterance_ts — 마지막 **실제 사용자 입력**(음성 전사 수신·text 메시지·
                               end_of_turn) 시각. 아직 입력이 없었으면 None.
      last_ai_turn_done_ts   — 마지막 AI 턴 완료 시각.
      now                    — 판정 시각.
    반환: 사용자가 말한 뒤 AI 턴이 끝나지 않았고(= 답을 못 받음) 그 입력이 window_sec
          이내면 True.

    유휴 타이머용 시각(last_activity_ts)으로 판정하면 안 된다 — 그 값은 길안내 화면이
    주기적으로 보내는 type:"activity"(하트비트·화면 조작)로도 갱신되므로, 이용자가 아무
    말도 하지 않았는데 안내 중 재연결마다 "직전 질문에 이어서 답하라"는 신호가 나간다.
    """
    if last_user_utterance_ts is None:
        return False
    if last_user_utterance_ts <= last_ai_turn_done_ts:
        return False
    return (now - last_user_utterance_ts) <= window_sec


def parse_client_message(raw):
    """클라이언트가 보낸 텍스트 프레임 한 건을 해석·검증한다(순수 함수).

    반환: (msg, None) — 처리해도 되는 dict / (None, 사유) — 버려야 하는 메시지.
    사유 문자열에는 메시지 type(앞 20자)까지만 담는다 — 본문은 로그에 남기지 않는다.
    검증: JSON 이어야 하고, 객체(dict)여야 하고, 본문을 바로 꺼내 쓰는 type 은 그 키가
    문자열이어야 한다(audio_chunk.data, text.content). 그 밖의 type 은 각 처리부가
    스스로 방어한다(location·nav_state).
    """
    try:
        msg = json.loads(raw)
    except (ValueError, TypeError):
        return None, "JSON 아님"
    if not isinstance(msg, dict):
        return None, "객체 아님(%s)" % type(msg).__name__
    mtype = msg.get("type")
    label = str(mtype)[:20]
    if mtype == "audio_chunk" and not isinstance(msg.get("data"), str):
        return None, "type=%s data 없음" % label
    if mtype == "text" and not isinstance(msg.get("content"), str):
        return None, "type=%s content 없음" % label
    return msg, None


async def handle_live_chat(
    websocket: WebSocket,
    ai_client,
    embed_fn: Callable,
    model_name: str = None,
    voice: str = None,
    mode: str = None,
    sid: str = None,
    resume: bool = False,
    greet: bool = True,
):
    # 환경변수 우선, 기본은 안정 GA 모델
    if model_name is None:
        model_name = os.environ.get("GEMINI_LIVE_MODEL", "gemini-2.0-flash-live-001")
    selected_voice = resolve_voice(voice)
    logger.info("🎙 선택된 음성: %s (요청='%s')", selected_voice, voice)
    """클라이언트 ↔ Gemini Live ↔ DB 도구 3자 중계.

    1) 클라이언트 → Gemini : 사용자 오디오/텍스트를 Gemini 에 스트리밍 전송
    2) Gemini → 클라이언트 : AI 음성/텍스트 답변을 클라이언트에 전달
    3) Gemini → 도구 호출 : function_call 가로채서 DB 도구 실행 후 결과 회신
    """
    await websocket.accept()
    dispatcher = get_tool_dispatcher(embed_fn)

    # Phase 5 Track A — 세션 발급 + 폴백 적재 추적기
    session_id = uuid.uuid4()
    tracker = TurnTracker(session_id=session_id, session_factory=AsyncSessionLocal)
    logger.info("📌 새 Live 세션 시작: session_id=%s", session_id)

    all_tools = [t for t in build_tool_declarations() if t is not None]
    # transcription 설정: 사용자 음성 + AI 음성 모두 텍스트로 변환받음 (디버깅·UI 표시용)
    config_kwargs = dict(
        response_modalities=[types.Modality.AUDIO],
        system_instruction=types.Content(
            parts=[types.Part.from_text(text=SYSTEM_INSTRUCTION)]
        ),
        tools=all_tools,
    )
    # SDK 버전에 따라 transcription 설정 명칭이 다름 — 호환성 시도
    _has_output_transcription = False
    try:
        config_kwargs["input_audio_transcription"] = input_transcription_config()
        config_kwargs["output_audio_transcription"] = types.AudioTranscriptionConfig()
        _has_output_transcription = True
    except AttributeError:
        logger.warning("⚠️ SDK 가 transcription 미지원 — 음성→텍스트 변환 비활성")

    # Phase 5 — 자동 발화 감지(AAD) 명시 설정.
    # 프론트엔드 mic-processor 가 무음 게이트를 제거하고 PCM 을 항상 스트림하므로,
    # 인터럽션·turn 경계 판정 권한을 Gemini AAD 에 100% 일임. 한국어 호흡 길이 +
    # 일반 사무실 노이즈 환경을 고려한 보수적 감도 적용.
    # Voice 적용 — Gemini Live API 의 prebuilt voice 중 하나로 음성 합성.
    # SDK 버전에 따라 SpeechConfig/VoiceConfig/PrebuiltVoiceConfig 구조가 달라질 수 있어
    # 단계별 try 로 호환성 폴백.
    try:
        try:
            speech_cfg = types.SpeechConfig(
                voice_config=types.VoiceConfig(
                    prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name=selected_voice),
                ),
                language_code="ko-KR",
            )
        except TypeError:
            # language_code 미지원 구버전
            speech_cfg = types.SpeechConfig(
                voice_config=types.VoiceConfig(
                    prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name=selected_voice),
                ),
            )
        config_kwargs["speech_config"] = speech_cfg
        logger.info("🔊 SpeechConfig 적용 (voice=%s, lang=ko-KR)", selected_voice)
    except (AttributeError, TypeError) as e:
        logger.warning("⚠️ SDK 가 SpeechConfig 미지원 — 기본 음성 사용: %s", e)

    try:
        aad_kwargs = {"disabled": False}
        # 감도 enum — SDK 버전마다 명칭 약간 다를 수 있어 안전하게 시도
        try:
            aad_kwargs["start_of_speech_sensitivity"] = (
                types.StartSensitivity.START_SENSITIVITY_LOW
            )
            aad_kwargs["end_of_speech_sensitivity"] = (
                types.EndSensitivity.END_SENSITIVITY_LOW
            )
        except AttributeError as e:
            # 조용히 삼키면 기본값(가장 민감)으로 돌아가 주변 소리에 반응한다 — 반드시 남긴다 (v1.59.0)
            aad_kwargs.pop("start_of_speech_sensitivity", None)
            aad_kwargs.pop("end_of_speech_sensitivity", None)
            logger.warning("⚠️ AAD 감도 enum 을 찾지 못해 기본 감도로 동작: %s", e)
        # 음절 클리핑 방지 패딩 (200ms) + 한국어 호흡 고려 침묵 길이 (1200ms)
        aad_kwargs["prefix_padding_ms"] = 200
        aad_kwargs["silence_duration_ms"] = 1200

        aad = types.AutomaticActivityDetection(**aad_kwargs)
        config_kwargs["realtime_input_config"] = types.RealtimeInputConfig(
            automatic_activity_detection=aad,
        )
        logger.info("✅ Gemini AAD 명시 설정 적용 (prefix=200ms, silence=1200ms)")
    except (AttributeError, TypeError) as e:
        logger.warning("⚠️ SDK 가 AAD 명시 설정 미지원 — 기본값 사용: %s", e)

    # Phase 5 보강 — Context Window Compression 으로 세션 시간 한계 제거.
    # Gemini Live 의 기본 세션 한계(오디오 약 15분 + WebSocket 약 10분)는 본 설정으로
    # 사실상 무제한 대화가 가능해진다. trigger_tokens 도달 시 sliding window 로 압축.
    try:
        config_kwargs["context_window_compression"] = types.ContextWindowCompressionConfig(
            sliding_window=types.SlidingWindow(target_tokens=12800),
            trigger_tokens=25600,
        )
        logger.info("✅ ContextWindowCompression 설정 적용 (trigger=25.6k, target=12.8k)")
    except (AttributeError, TypeError) as e:
        logger.warning("⚠️ SDK 가 ContextWindowCompression 미지원 — 기본 한계 적용: %s", e)
    # session_resumption 은 connect 시점에 handle 을 매번 갱신해야 하므로 outer 루프에서 설정.
    # LiveConnectConfig 도 연결할 때마다 그 루프 안에서 config_kwargs 로 새로 만든다.

    # all_tools 는 Tool 객체 단위 카운트 (function_declarations 5개 = 1 Tool, google_search = 1 Tool)
    has_search = any(getattr(t, "google_search", None) or getattr(t, "google_search_retrieval", None) for t in all_tools)
    logger.info("🔧 도구 등록: function_declarations(5) + google_search=%s (Tool 객체 %d개)",
                "✅" if has_search else "❌", len(all_tools))

    # ─────────────────────────────────────────────────────────────
    # Phase 5 보완 — 무입력 자동 종료 + 초기 인사말 트리거
    # ─────────────────────────────────────────────────────────────
    # 한계:
    #   Gemini Live preview 세션 자체는 ~10~15분 내장 한계가 있고, 그 시점에
    #   1008 GoAway 가 떨어집니다. 우리는 그 한계가 오기 전에, 실제로 사용자가
    #   더 이상 말하지 않는 상황을 능동적으로 감지해 깔끔하게 종료시킵니다.
    # 정책:
    #   - IDLE_PROMPT_SEC(=180): 사용자 입력 없이 3분이면 종료 여부를 음성으로 묻음.
    #   - AUTO_CLOSE_SEC(=120):  그 후 추가 2분 더 무응답이면 자동 종료.
    # 활동 판정:
    #   audio_chunk 는 mic-processor 가 무음에서도 항상 전송하므로 신호로 부적합.
    #   진짜 사용자 발화는 Gemini 의 input_transcription 으로 도착하므로 그걸 신호로 사용.
    #   텍스트 입력(type==text)·end_of_turn 도 활동으로 간주.
    IDLE_PROMPT_SEC = 180
    AUTO_CLOSE_SEC = 120
    last_activity_ts = asyncio.get_event_loop().time()
    idle_state = {"prompted": False}  # 종료 확인 음성을 이미 보냈는지
    # 무한대기 방지 — silent 재연결 직후 '미완료 사용자 턴' 재개 판정용
    # (판정 창 RESUME_WINDOW_SEC 와 판정 로직 should_resume_answer 는 모듈 수준에 있다)
    last_ai_turn_done_ts = last_activity_ts     # 마지막 AI 턴 완료 시각 (초기=세션 시작)
    # 마지막 실제 사용자 입력 시각 — 재개 판정 전용. last_activity_ts 와 따로 둔다:
    # last_activity_ts 는 유휴 종료를 막기 위해 화면 하트비트(type:"activity")로도 갱신되지만,
    # 하트비트는 "답을 기다리는 질문"이 아니다. None = 아직 사용자 입력 없음.
    last_user_utterance_ts = None

    def mark_user_active(source: str):
        nonlocal last_activity_ts
        last_activity_ts = asyncio.get_event_loop().time()
        if source == "navi_barge":
            logger.info("🛑 길안내 barge-in — 사용자 발화 감지로 안내 중단 (v1.43.2)")
        if idle_state["prompted"]:
            logger.info("👤 사용자 활동 재개(%s) — idle 카운터 초기화", source)
        idle_state["prompted"] = False

    def mark_user_utterance(source: str):
        """실제 사용자 입력(음성 전사 수신·text·end_of_turn) — 재개 판정 시각과 유휴 타이머를 함께 갱신."""
        nonlocal last_user_utterance_ts
        last_user_utterance_ts = asyncio.get_event_loop().time()
        mark_user_active(source)

    async def _send_system_signal(session, tag: str):
        """Gemini Live 에 시스템 신호를 user role 메시지로 주입.

        SYSTEM_INSTRUCTION 에 [SYSTEM:GREETING]/[SYSTEM:IDLE_CHECK]/[SYSTEM:AUTO_CLOSE]/[SYSTEM:RECONNECTED]
        네 가지 처리 규칙을 등록해 두었으므로, AI 가 지정된 문장을 그대로 음성 출력.
        """
        try:
            await session.send_client_content(
                turns=[types.Content(
                    role="user",
                    parts=[types.Part.from_text(text=tag)],
                )],
                turn_complete=True,
            )
            logger.info("📨 시스템 신호 전송: %s", tag)
        except Exception as e:
            logger.warning("시스템 신호 전송 실패(%s): %s", tag, e)

    # ─────────────────────────────────────────────────────────────
    # 재연결 루프용 상태 변수 (silent reconnection)
    # ─────────────────────────────────────────────────────────────
    # Gemini Live 의 WebSocket 한계(약 10분 GoAway / 15분 세션) 도달 시
    # 자동으로 같은 handle 로 재연결해 사용자에게 끊김 없는 경험 제공.
    # session_resumption handle 은 server 가 SessionResumptionUpdate 로 보내줌.
    #
    # ⚠️ silent 정책 — 재연결은 이용자가 알아채지 못하게 뒤에서 빠르게 끝낸다
    #   - 재연결 시 음성 안내([SYSTEM:RECONNECTED]) 보내지 않음
    #   - 클라이언트 UI 알림(reconnecting/reconnected) 보내지 않음
    #   - 백오프 sleep 없이 즉시 재연결 시도
    #   - 단, 백엔드 로그에는 재연결 소요시간(ms) 기록 → 운영자 확인용
    session_handle = None
    reconnect_count = 0
    consecutive_failures = 0            # 연속 '무진전' 재연결 횟수 (handle 손상 추정)
    session_progressed = False          # 이번 세션에서 응답/handle 진전이 있었는지
    MAX_CONSECUTIVE_FAILURES = 5        # 초과 시 silent 헛돌이 중단(무한 1007 루프 방지)
    # 컨텍스트 보존 복구(2단계) — handle 폐기 후 새 세션에 직전 대화 맥락을 silent 주입
    convo_history = []                  # [(role, text)] 확정된 대화 턴
    _ai_buf = ""                        # 현재 AI 턴 전사 누적
    # 정책 카드 상태(턴 단위) — scheduled: 이번 턴에 도구 기반 카드를 시도했는지,
    # sent: 실제 전송됐는지. 도구 기반이 실패하면 턴 종료 폴백이 전사 기반으로 커버.
    card_state = {"scheduled": False}
    _user_buf = ""                      # 현재 사용자 턴 입력 누적
    # 스피커 에코 판정 근거 (v1.40.0) — 직전 상담원 발화 텍스트와 마지막 음성 송출 시각.
    # 상담원 음성의 끝말("…드릴게요"의 "요")이 마이크로 되돌아와 사용자 발화로 전사되는 일이
    # 잦았다. 짧은 전사가 직전 발화 끝말과 같고 음성 송출 직후면 에코로 보고 버린다.
    ECHO_WINDOW_SEC = 3.0
    echo_ref = {"ai_text": "", "audio_ts": 0.0}
    # 프런트가 보낸 현재 위치 — 경로 도구의 출발지로 서버에서 주입한다(모델이 좌표를 지어내지 못하게).
    user_location = {"lat": None, "lng": None, "ts": 0.0}
    # 위치 1회 요청(v2.19.0) — 정책상담처럼 위치를 계속 보내지 않는 화면에, 필요한 도구가 불릴 때만 묻는다
    loc_event = asyncio.Event()
    # 프런트가 보내는 길안내 진행 상태(#248) — get_current_guidance 와
    # explain_route_segment 기본 구간 주입의 근거가 된다.
    nav_state = {}
    reseed_context = False              # 새 세션에 맥락 re-seed 필요 여부
    # 길안내 화면이면 정책상담 인사말을 뺀 지침 (v2.18.0)
    _BASE_SYS = navi_system_instruction(SYSTEM_INSTRUCTION) if mode == "navi" else SYSTEM_INSTRUCTION
    RESEED_MAX_TURNS = 8                # 주입할 최근 대화 턴 수(컨텍스트 비대화 방지)
    # 단말 재접속 이어받기 (v1.59.0) — 같은 sid 로 다시 붙었으면 handle·대화를 물려받고 인사말을 생략한다
    _rkey = _resume_key(websocket, sid)
    _client_resumed = False
    if resume and _rkey:
        _ent = _client_resume_get(_rkey)
        if _ent:
            session_handle = _ent.get("handle")
            convo_history = list(_ent.get("history") or [])
            _client_resumed = True
            if session_handle is None and convo_history:
                reseed_context = True
            logger.info("🔁 단말 재접속 — 세션 이어받음 (handle=%s, 대화 %d턴)",
                        "있음" if session_handle else "없음", len(convo_history))

    try:
      while True:
        session_progressed = False  # 이번 연결 시도의 진전 여부 초기화
        # 복구 재시작 시: handle 없이 새 세션을 열되 직전 대화 맥락을 system instruction 에
        # silent 주입(음성 재생/안내 없이 배경 컨텍스트로만) → 대화 내용 보존.
        if reseed_context and convo_history:
            _recent = [(r, t) for r, t in convo_history[-RESEED_MAX_TURNS:] if t.strip()]
            if _recent:
                _ctx = "\n".join(("사용자: " if r == "user" else "상담원: ") + t[:250] for r, t in _recent)
                _sys_text = _BASE_SYS + ("\n\n[복구된 이전 대화 맥락 — 사용자에게 다시 언급하거나 "
                    "반복 발화하지 말고, 이미 나눈 대화로 간주해 자연스럽게 이어가세요]\n" + _ctx)
            else:
                _sys_text = _BASE_SYS
            config_kwargs["system_instruction"] = types.Content(parts=[types.Part.from_text(text=_sys_text)])
            logger.info("🧩 복구 새 세션에 이전 대화 맥락 %d턴 re-seed", len(_recent))
        else:
            config_kwargs["system_instruction"] = types.Content(parts=[types.Part.from_text(text=_BASE_SYS)])
        reseed_context = False
        # session_resumption config 매 연결 시 갱신 (handle 이 None → 새 세션, 있으면 이어받기)
        try:
            config_kwargs["session_resumption"] = types.SessionResumptionConfig(handle=session_handle)
        except (AttributeError, TypeError) as e:
            logger.warning("⚠️ SDK 가 SessionResumption 미지원 — 단순 재연결만 가능: %s", e)
        config = types.LiveConnectConfig(**config_kwargs)

        # 재연결 소요시간 측정 시작
        _connect_t0 = asyncio.get_event_loop().time()
        async with ai_client.aio.live.connect(model=model_name, config=config) as session:
            _connect_elapsed_ms = int((asyncio.get_event_loop().time() - _connect_t0) * 1000)
            if reconnect_count == 0 and _client_resumed:
                # 단말이 다시 붙은 것 — 인사말 없이 조용히 이어 간다 (v1.59.0)
                logger.info("✅ Gemini Live 세션 연결됨 — 단말 재접속 이어받기 (model=%s, %dms)",
                            model_name, _connect_elapsed_ms)
            elif reconnect_count == 0 and (not greet or resume):
                # resume: 단말은 끊긴 대화를 잇는 중이다. 서버가 그사이 다시 떠서 이어받을 정보가 없더라도
                # 인사말로 끼어들지 않는다 — 안내 도중 갑자기 첫 인사말이 나왔다 (v2.0.2)
                # 화면이 곧바로 경로 안내를 시작한다(이어서 안내·넘겨받은 목적지) — 인사말이 안내 음성과 겹치지 않게 생략 (v2.0.1)
                logger.info("✅ Gemini Live 세션 연결됨 — 인사말 생략 (model=%s, %dms)",
                            model_name, _connect_elapsed_ms)
            elif reconnect_count == 0:
                logger.info("✅ Gemini Live 세션 연결됨 (model=%s, %dms)",
                            model_name, _connect_elapsed_ms)
                # ── 세션 시작 인사말 트리거 (DB 도구 호출 없이 지정 문장만 발화) ──
                # 이동·관광(길안내) 화면에서 시작된 세션은 경로 안내용 인사말을 사용
                await _send_system_signal(
                    session,
                    "[SYSTEM:GREETING_NAVI]" if mode == "navi" else "[SYSTEM:GREETING]")
            else:
                # silent 재연결 — 사용자에게 어떤 알림도 보내지 않음. 로그만 남김.
                _tr_r = trial_recorder.of(websocket)
                if _tr_r is not None:
                    _tr_r.event("gemini_reconnect", n=reconnect_count, ms=_connect_elapsed_ms)
                logger.info("🔇 Gemini Live silent 재연결 #%d (handle=%s, %dms)",
                            reconnect_count,
                            "이어받음" if session_handle else "신규",
                            _connect_elapsed_ms)
                # 무한대기 방지 — 사용자 질문에 답하던 중(또는 답하기 전에) 세션이 끊겼다면
                # 재개된 세션은 새 입력을 기다리기만 하므로(상호 대기 교착),
                # 즉시 RESUME_ANSWER 신호를 보내 직전 질문에 이어서 답변하게 한다.
                _now_rc = asyncio.get_event_loop().time()
                # 판정은 실제 사용자 입력 시각으로만 한다(화면 하트비트로는 재개하지 않는다)
                if should_resume_answer(last_user_utterance_ts, last_ai_turn_done_ts, _now_rc):
                    logger.info("🔁 미완료 사용자 턴 감지(입력 후 %.1fs) — [SYSTEM:RESUME_ANSWER] 전송",
                                _now_rc - last_user_utterance_ts)
                    await _send_system_signal(session, "[SYSTEM:RESUME_ANSWER]")

            # ─── 클라이언트 → Gemini ───
            async def pump_client_to_gemini():
                nonlocal _user_buf
                _tr = trial_recorder.of(websocket)      # 실증 기록(#318)
                try:
                    while True:
                        # 잘못된 메시지 한 건은 그 메시지만 버리고 계속 받는다. 여기서 예외가
                        # 바깥으로 나가면 이 pump 가 끝나고, 세션 전체가 재연결로 넘어간다
                        # (단말의 일시적 오작동 한 번으로 대화가 끊긴다).
                        # Gemini 로 보내는 호출(session.send_*)의 실패는 메시지 문제가 아니라
                        # 세션 문제이므로 종전대로 바깥 except 가 받아 pump 를 끝낸다.
                        try:
                            raw = await websocket.receive_text()
                        except KeyError:
                            # 텍스트가 아닌(바이너리) 프레임 — 이 프로토콜은 텍스트 JSON 만 쓴다
                            logger.warning("클라이언트 메시지 무시: 텍스트 프레임 아님")
                            continue
                        msg, _bad = parse_client_message(raw)
                        if msg is None:
                            logger.warning("클라이언트 메시지 무시: %s", _bad)
                            continue
                        if _tr is not None:
                            _tr.on_in(msg)
                        # 클라이언트 메시지 포맷 (간단 합의):
                        #  {"type":"audio_chunk", "data": "<base64 PCM 16kHz>"}
                        #  {"type":"text", "content": "..."}
                        if msg.get("type") == "audio_chunk":
                            try:
                                _pcm = base64.b64decode(msg["data"])
                            except (ValueError, TypeError):
                                logger.warning("클라이언트 메시지 무시: type=audio_chunk base64 해석 실패")
                                continue
                            await session.send_realtime_input(
                                audio=types.Blob(
                                    mime_type="audio/pcm;rate=16000",
                                    data=_pcm,
                                )
                            )
                            # audio_chunk 자체는 무음 포함이라 활동 신호로 부적합 — 무시.
                        elif msg.get("type") == "text":
                            _user_buf += msg.get("content", "")
                            await session.send_client_content(
                                turns=[types.Content(
                                    role="user",
                                    parts=[types.Part.from_text(text=msg["content"])],
                                )],
                                turn_complete=True,
                            )
                            mark_user_utterance("text")
                        elif msg.get("type") == "location":
                            # 프런트가 주기적으로 보내는 현재 위치(위경도).
                            # 경로 도구(plan_accessible_route)의 origin 으로 주입한다.
                            try:
                                user_location["lat"] = float(msg["lat"])
                                user_location["lng"] = float(msg["lng"])
                                user_location["ts"] = _time.time()
                                loc_event.set()
                                logger.debug("📍 현재 위치 갱신")
                            except (KeyError, TypeError, ValueError):
                                logger.warning("잘못된 location 메시지 무시")
                        elif msg.get("type") == "location_unavailable":
                            # 화면이 위치 요청에 측위하지 못했다(권한 거부·정확도 미달) — 기다림을 바로 푼다 (v2.19.0)
                            loc_event.set()
                        elif msg.get("type") == "end_of_turn":
                            # 사용자가 말을 끝냈음을 알리는 신호 (VAD 가 없을 때)
                            await session.send_realtime_input(audio_stream_end=True)
                            mark_user_utterance("end_of_turn")
                        elif msg.get("type") == "nav_state":
                            # 길안내 진행 상태 갱신 (#248). 위치 갱신처럼 수동 신호라
                            # 유휴 타이머는 건드리지 않는다.
                            try:
                                update_nav_state(nav_state, msg)
                            except Exception:
                                logger.warning("잘못된 nav_state 메시지 무시")
                        elif msg.get("type") == "bye":
                            # 이용자가 끝냈다 — 이어받기 정보를 바로 지운다 (v1.59.0)
                            _client_resume_drop(_rkey)
                        elif msg.get("type") == "activity":
                            # 길안내 화면의 상호작용/안내 진행 신호 — 발화가 없어도
                            # 서비스 이용 중이므로 유휴 종료(IDLE/AUTO_CLOSE) 대상이 아니다.
                            mark_user_active(str(msg.get("source") or "ui"))
                except WebSocketDisconnect:
                    logger.info("클라이언트 WebSocket 연결 종료")
                except Exception as e:
                    logger.exception("클라이언트 수신 오류: %s", e)

            # ─── Gemini → 클라이언트 + 도구 실행 ───
            # ⚠️ session.receive() 는 turn 단위 generator — 1 turn 끝나면 종료됨.
            #    multi-turn 대화를 위해 외부 while True 로 감싸 새 turn 마다 재시작.
            async def pump_gemini_to_client():
                # turn_complete 시점에 tracker 를 새 인스턴스로 교체하기 때문에
                # outer scope 의 tracker 를 재바인딩 — nonlocal 선언 필수.
                # session_handle 도 server 가 SessionResumptionUpdate 보낼 때마다 갱신.
                nonlocal tracker, session_handle, session_progressed, _ai_buf, _user_buf, last_ai_turn_done_ts
                total_responses = 0
                turn_count = 0
                while True:
                    turn_count += 1
                    logger.info("🔄 receive() turn #%d 대기 시작", turn_count)
                    try:
                        async for response in session.receive():
                            total_responses += 1
                            session_progressed = True  # 1건이라도 응답 수신 → 정상 진전

                            # session_resumption_update — server 가 주기적으로 새 handle 발행.
                            # 이 handle 을 outer 변수에 저장해두면 GoAway 발생 후 같은 handle 로
                            # 재연결해 대화 컨텍스트를 그대로 이어받을 수 있다.
                            sru = getattr(response, "session_resumption_update", None)
                            if sru:
                                new_h = getattr(sru, "new_handle", None) or getattr(sru, "handle", None)
                                if new_h:
                                    session_handle = new_h
                                    _client_resume_put(_rkey, session_handle, convo_history)
                                    logger.debug("📌 session_resumption handle 갱신 (앞 16자: %s...)",
                                                 str(new_h)[:16])

                            # go_away — 세션이 곧 종료될 예정. (참고용 로그)
                            ga = getattr(response, "go_away", None)
                            if ga:
                                time_left = getattr(ga, "time_left", None)
                                logger.warning("⚠️ Gemini GoAway 신호 수신 — 곧 세션 종료 예정 (time_left=%s)",
                                               time_left)

                            sc = getattr(response, "server_content", None)

                            # A) 일반 콘텐츠 (텍스트/오디오)
                            if sc and getattr(sc, "model_turn", None):
                                for part in sc.model_turn.parts:
                                    # AUDIO 모드 + output transcription 활성 시 model_turn 텍스트는
                                    # ai_transcript 와 동일 내용이라 이중 렌더 → 전송 생략(전사 비활성 시에만 사용)
                                    if getattr(part, "text", None) and not _has_output_transcription:
                                        await _safe_send_json(websocket,{"type": "text", "content": part.text})
                                    if getattr(part, "inline_data", None):
                                        audio_b64 = base64.b64encode(part.inline_data.data).decode()
                                        echo_ref["audio_ts"] = asyncio.get_event_loop().time()
                                        await _safe_send_json(websocket,{
                                            "type": "audio",
                                            "mime_type": part.inline_data.mime_type,
                                            "data": audio_b64,
                                        })
                            if sc and getattr(sc, "turn_complete", False):
                                # 대화 맥락 버퍼에 이번 턴 확정 기록(복구 re-seed 용)
                                if _user_buf.strip():
                                    convo_history.append(("user", _user_buf.strip()))
                                if _ai_buf.strip():
                                    # 대화 이력은 사람이 읽는 표기(숫자)로 남긴다 (v1.40.0)
                                    convo_history.append(("model", normalize_numbers(_ai_buf.strip())))
                                    echo_ref["ai_text"] = _ai_buf
                                _client_resume_put(_rkey, session_handle, convo_history)
                                # 정책 카드 폴백 (#205→#208): 도구 기반 선표시 카드를 이번 턴에
                                # 시도하지 않았을 때만 전사 기반으로 생성(도구 없이 답한 정책 설명 커버)
                                _card_src = _ai_buf.strip()
                                if _card_src and not card_state["scheduled"]:
                                    asyncio.create_task(
                                        _send_answer_card(ai_client, websocket, _card_src))
                                card_state["scheduled"] = False
                                _user_buf = ""; _ai_buf = ""
                                if len(convo_history) > 100:
                                    del convo_history[:-100]
                                logger.info("✅ AI turn #%d 완료", turn_count)
                                last_ai_turn_done_ts = asyncio.get_event_loop().time()
                                await _safe_send_json(websocket,{"type": "turn_complete"})
                                # ── Phase 5 Track A: turn 단위 폴백 적재 ─────────
                                # 현재 tracker 를 finalize 에 넘기고, 다음 turn 을 위해
                                # 새 tracker 인스턴스로 교체 (적재가 비동기로 미뤄져도 race 없음).
                                _t_done = tracker
                                # 길안내 진행 여부를 turn 종료 시점 값으로 고정 —
                                # 안내 중 수긍·진행 지시는 상담 실패가 아니다 (#253).
                                _t_done.guiding = bool(nav_state.get("guiding"))
                                tracker = TurnTracker(session_id=session_id,
                                                      session_factory=AsyncSessionLocal)
                                asyncio.create_task(_t_done.finalize_turn())

                            # ⛔ Barge-in: 사용자가 AI 응답 중 발화하면 Gemini가 자동으로
                            #    interrupted=True 를 보냄 → 클라이언트에 즉시 알려서 재생 큐 비우게.
                            if sc and getattr(sc, "interrupted", False):
                                logger.info("⛔ AI 응답 인터럽트됨 (사용자 발화 감지)")
                                await _safe_send_json(websocket,{"type": "interrupted"})

                            # Grounding metadata (google_search 사용 시)
                            if sc and getattr(sc, "grounding_metadata", None):
                                gm = sc.grounding_metadata
                                # 검색어에는 이용자 질문이 그대로 들어간다 — INFO 에는 사용 사실만 남긴다
                                logger.info("🔍 google_search 사용 감지")
                                logger.debug("🔍 google_search 상세: %s", str(gm)[:200])
                                tracker.on_grounding(gm)
                                await _safe_send_json(websocket,{"type": "grounding", "info": str(gm)[:500]})
                                _gsrc = _extract_grounding_sources(gm)
                                if _gsrc:
                                    await _safe_send_json(websocket, {"type": "sources", "items": _gsrc})

                            # 입력 transcription (사용자 음성→텍스트)
                            if sc and getattr(sc, "input_transcription", None):
                                it = sc.input_transcription
                                text = getattr(it, "text", None)
                                if text and not _user_buf.strip() and looks_like_echo(
                                        text, _ai_buf or echo_ref["ai_text"]) and (
                                        asyncio.get_event_loop().time() - echo_ref["audio_ts"]
                                        < ECHO_WINDOW_SEC):
                                    # 상담원 끝말 에코 — 사용자 발화로 표시·집계하지 않는다 (v1.40.0)
                                    logger.info("🔇 에코 전사 무시 (%d자, 직전 발화 끝말과 일치)", len(text))
                                    logger.debug("🔇 에코 전사 원문: %r", text)
                                    _tr_e = trial_recorder.of(websocket)
                                    if _tr_e is not None:
                                        _tr_e.event("echo_dropped", content=text)
                                    text = None
                                if text:
                                    _user_buf += text
                                    # 대화 원문은 운영 로그(INFO)에 남기지 않는다 — 길이만 남기고
                                    # 원문은 DEBUG 에서만 본다(장애·건강·주소 같은 내용이 섞인다).
                                    logger.info("🎤 사용자 음성→텍스트 수신 (%d자)", len(text))
                                    logger.debug("🎤 사용자 음성→텍스트: %s", text)
                                    tracker.on_user_transcript(text, raw=it)
                                    # ✅ 실제 사용자 발화 — 무입력 타이머 reset
                                    mark_user_utterance("voice_transcript")
                                    await _safe_send_json(websocket,{"type": "user_transcript", "content": text})

                            # 출력 transcription (AI 음성→텍스트)
                            if sc and getattr(sc, "output_transcription", None):
                                ot = sc.output_transcription
                                text = strip_signal_tokens(getattr(ot, "text", None))   # 신호 이름 지우기 (v2.18.0)
                                if text and text.strip():
                                    _ai_buf += text
                                    logger.info("음성→텍스트 수신 (%d자)", len(text))
                                    logger.debug("음성→텍스트: %s", text)
                                    tracker.on_ai_transcript(text)
                                    await _safe_send_json(websocket,{"type": "ai_transcript", "content": text})

                            # B) 도구 호출 — 가로채서 DB 실행 후 결과 회신
                            tc = getattr(response, "tool_call", None)
                            if tc and tc.function_calls:
                                responses = []
                                for fc in tc.function_calls:
                                    fname = fc.name
                                    fargs = dict(fc.args or {})
                                    # 인자 값(말한 장소·질문 원문)은 남기지 않고 도구 이름과 인자 키만 남긴다
                                    logger.info("🛠 도구 호출: %s (인자 키=%s)", fname, sorted(fargs))
                                    # 경로 도구는 현재 위치가 필요하다 — LLM 이 좌표를 지어내지 않도록
                                    # 프런트가 보낸 실제 위치를 서버에서 주입한다.
                                    if fname == "plan_accessible_route":
                                        if user_location.get("lat") is not None:
                                            fargs["origin_lat"] = user_location["lat"]
                                            fargs["origin_lng"] = user_location["lng"]
                                        else:
                                            fargs.pop("origin_lat", None)
                                            fargs.pop("origin_lng", None)
                                    # 위치가 필요한데 없거나 오래됐으면 화면에 한 번 묻고 잠깐 기다린다 (v2.19.0)
                                    if needs_current_location(fname, fargs, nav_state) and \
                                            location_request_due(user_location, _time.time()):
                                        await _request_location_once(websocket, user_location, loc_event)
                                    # 세션이 아는 사실(현재 구간·현재 위치)을 기본값으로 주입 (#248)
                                    fargs = inject_nav_defaults(fname, fargs, nav_state, user_location)
                                    fargs = inject_handoff(fname, fargs, mode)   # 정책상담이면 넘기기 (v2.0.0)
                                    if fname == "get_current_guidance":
                                        # 세션 상태만 읽는 도구 — 디스패처를 거치지 않는다
                                        result = current_guidance_result(nav_state)
                                    elif fname == "start_guidance":
                                        # 말로 안내 시작 (v2.26.0) — 세션 상태만 보고 화면에 지시한다
                                        result = start_guidance_result(nav_state)
                                    elif fname == "pause_guidance":
                                        result = pause_guidance_result(nav_state)          # (v2.28.0)
                                    elif fname == "map_zoom":
                                        result = map_zoom_result(fargs.get("direction"), mode)   # (v2.28.0)
                                    elif fname == "list_sheet":
                                        result = list_sheet_result(fargs.get("action"), mode)    # (v2.30.2)
                                    elif fname == "dial_phone":
                                        # 방금 안내한 번호만 — 세션이 기억한 번호로 확인한다 (v2.34.0)
                                        result = dial_phone_result(nav_state, fargs.get("tel"), fargs.get("name"))
                                    elif fname not in dispatcher:
                                        result = {"error": f"unknown tool: {fname}"}
                                    else:
                                        # run_tool: 핸들러가 받지 않는 인자를 걸러내고, 실행 상한
                                        # 시간을 걸고, 실패·시간 초과를 예외가 아니라 값으로 돌려준다
                                        # (상수·근거는 tool_handlers 의 TOOL_TIMEOUT_* 주석).
                                        result = await run_tool(dispatcher, fname, fargs)
                                        logger.info("✓ 도구 %s 결과: %s", fname,
                                                    summarize_tool_result(result))
                                    # 대화로 새 경로가 생기면 세션 안내 상태를 즉시 갱신 —
                                    # 프런트 nav_state 도착 전 공백에 이전 경로가 주입되는 것 방지 (#248)
                                    if (fname == "plan_accessible_route" and isinstance(result, dict)
                                            and result.get("status") == "success"):
                                        # 안내 중이었는지는 note_new_route 가 지우기 전에 읽는다 (v2.26.0)
                                        annotate_route_success(result, nav_state)
                                        note_new_route(nav_state, result.get("route_id"),
                                                       continues=bool(result.get("guidance_continues")))
                                        seed_route_stations(nav_state, result)   # 탈 칸·승강장 방향 (v2.34.0)
                                    # 경로를 만들지 못했는데 안내가 진행 중이면, 그 안내는 그대로
                                    # 계속된다. 그 사실을 말하지 않으면 "안내할 수 없다"는 말과
                                    # 화면·음성으로 진행되는 안내가 어긋나 보인다.
                                    elif fname == "plan_accessible_route":
                                        annotate_route_failure(result, nav_state)
                                    note_dial_numbers(nav_state, result)   # "전화를 걸까요?" 에 쓸 번호 (v2.34.0)
                                    # Phase 5 Track A — 도구 호출 시퀀스 추적
                                    tracker.on_tool_call(fname, fargs, result)
                                    # #208: 정책 도구 결과가 오는 '지금'이 카드를 만들 최적 시점 —
                                    # 답변 음성이 나오는 동안 구조화가 병행돼 카드가 먼저/동시에 뜬다.
                                    if (fname in _CARD_TOOL_NAMES and isinstance(result, dict)
                                            and not result.get("error")
                                            and not card_state["scheduled"]):
                                        card_state["scheduled"] = True
                                        asyncio.create_task(_send_answer_card_from_tool(
                                            ai_client, websocket, _user_buf, result, card_state))
                                    # #146: 탐색 도구(search_*)는 top-K 후보의 출처라 답변이 실제로 채택했는지
                                    #       불확실 → 화면에 띄우지 않음. 정책을 특정해 상세를 가져온
                                    #       get_policy_details 의 출처만 노출(무관 출처 표시 방지).
                                    if fname == "get_policy_details":
                                        _src = _extract_sources(result)
                                        if _src:
                                            await _safe_send_json(websocket, {"type": "sources", "items": _src})
                                    # 지도·경로를 화면에 그리기 위한 UI 액션은 별도 메시지로 전달하고,
                                    # LLM 에게 돌려주는 응답에서는 제거한다(대용량 좌표열을 모델에 넘기지 않음).
                                    ui_action = None
                                    if isinstance(result, dict) and result.get("ui_action"):
                                        ui_action = result.pop("ui_action")

                                    responses.append(types.FunctionResponse(
                                        id=fc.id,
                                        name=fname,
                                        response=result,
                                    ))
                                    await _safe_send_json(websocket,{"type": "tool_call", "name": fname, "args": fargs})
                                    if ui_action:
                                        await _safe_send_json(websocket, {
                                            "type": "ui_action",
                                            "action": ui_action.get("action"),
                                            "payload": ui_action,
                                        })
                                try:
                                    logger.info("📤 send_tool_response 시작 (%d개)", len(responses))
                                    await session.send_tool_response(function_responses=responses)
                                    logger.info("📤 send_tool_response 완료")
                                except AttributeError:
                                    logger.warning("send_tool_response 미지원 — session.send(input=...) fallback")
                                    try:
                                        await session.send(input=responses)
                                    except Exception as e2:
                                        logger.exception("fallback send 도 실패: %s", e2)
                                except Exception as e:
                                    logger.exception("❌ send_tool_response 실패: %s", e)
                                    # 비치명 오류 — 단말과의 연결은 유지되고 다음 턴(또는 silent
                                    # 재연결)으로 이어진다. 화면은 fatal 이 false 인 error 에서는
                                    # 재연결을 끄지 않는다. fatal 필드가 없는 error 는 치명(세션 종료)이다.
                                    await _safe_send_json(websocket,{"type": "error", "fatal": False,
                                                                     "message": f"도구 응답 전송 실패: {e}"})

                        # async for 정상 종료 — 1 turn 완료, 다음 receive() 대기
                        logger.info("⏸ turn #%d 응답 스트림 종료 — 다음 turn 대기", turn_count)
                    except asyncio.CancelledError:
                        logger.info("Gemini 수신 루프 취소됨")
                        break
                    except Exception as e:
                        # 진단: 1007(invalid argument) 등 근본 원인 특정용 상세 로그
                        logger.error(
                            "Gemini 수신 오류 (turn #%d) — type=%s code=%s msg=%s | "
                            "total_responses=%d handle=%s resumed=%s model=%s",
                            turn_count, type(e).__name__, getattr(e, "code", None), str(e),
                            total_responses, "있음" if session_handle else "없음",
                            (reconnect_count > 0), model_name)
                        logger.exception("Gemini 수신 오류 상세 트레이스 (turn #%d)", turn_count)
                        break
                logger.info("Gemini 수신 루프 최종 종료 (총 %d턴, %d응답)", turn_count, total_responses)

            # ─── 무입력 모니터 ───
            # 10초 간격으로 idle 시간 체크. 3분 무입력 시 종료 확인 음성 1회.
            # 추가 2분 더 무응답 시 WebSocket 정상 종료(코드 1000).
            async def monitor_inactivity():
                try:
                    while True:
                        await asyncio.sleep(10)
                        if websocket.client_state != WebSocketState.CONNECTED:
                            logger.debug("WS 이미 종료됨 — inactivity 모니터 종료")
                            return
                        now = asyncio.get_event_loop().time()
                        idle = now - last_activity_ts

                        if not idle_state["prompted"] and idle >= IDLE_PROMPT_SEC:
                            logger.info("⏱ 무입력 %d초 — 종료 확인 음성 전송", int(idle))
                            idle_state["prompted"] = True
                            await _safe_send_json(websocket, {
                                "type": "idle_warning",
                                "message": "3분간 입력이 없습니다. 2분 더 응답이 없으시면 상담이 자동 종료됩니다.",
                                "auto_close_in_sec": AUTO_CLOSE_SEC,
                            })
                            await _send_system_signal(session, "[SYSTEM:IDLE_CHECK]")

                        elif idle_state["prompted"] and idle >= IDLE_PROMPT_SEC + AUTO_CLOSE_SEC:
                            logger.info("⏱ 무입력 %d초 — 자동 종료 진행", int(idle))
                            await _safe_send_json(websocket, {
                                "type": "auto_close",
                                "reason": "inactivity",
                                "message": "응답이 없어 상담을 자동 종료합니다.",
                            })
                            # 마지막 작별 인사 음성 발화 — Gemini 가 한 turn 만 더 출력하도록.
                            await _send_system_signal(session, "[SYSTEM:AUTO_CLOSE]")
                            # 인사 음성이 클라이언트에 도달할 시간 확보 (대략 turn 1회분)
                            await asyncio.sleep(6)
                            try:
                                await websocket.close(code=1000, reason="inactivity timeout")
                            except Exception as e:
                                logger.debug("WS close 무시: %s", e)
                            return
                except asyncio.CancelledError:
                    logger.debug("inactivity 모니터 취소됨")
                    raise
                except Exception as e:
                    logger.exception("inactivity 모니터 오류: %s", e)

            # return_exceptions=True 로 하나가 끝나도 다른 코루틴이 영향받지 않도록 분리 관리.
            client_task = asyncio.create_task(pump_client_to_gemini())
            gemini_task = asyncio.create_task(pump_gemini_to_client())
            idle_task = asyncio.create_task(monitor_inactivity())
            try:
                # 어느 한 쪽이라도 끝나면 (정상 종료/오류/inactivity) 나머지 정리.
                done, pending = await asyncio.wait(
                    {client_task, gemini_task, idle_task},
                    return_when=asyncio.FIRST_COMPLETED,
                )
                for t in pending:
                    t.cancel()
                # cancel 정리 대기
                for t in pending:
                    try:
                        await t
                    except (asyncio.CancelledError, Exception):
                        pass
            finally:
                for t in (client_task, gemini_task, idle_task):
                    if not t.done():
                        t.cancel()

        # ─── async with 종료 후 — 재연결 여부 판단 ───
        # 정상 종료(클라이언트 disconnect / inactivity 자동 종료)면 ws 가 CONNECTED 가 아님 → break
        # Gemini 측만 끊긴 경우(GoAway/1008/세션 만료) ws 는 살아있음 → silent 재연결.
        if websocket.client_state != WebSocketState.CONNECTED:
            logger.info("클라이언트 측 종료 감지 — 재연결 루프 종료 (총 재연결 %d회)",
                        reconnect_count)
            break
        # 직전 세션이 무진전(즉시 무응답 종료)이면 handle 손상 의심 → 연속 실패 누적
        if session_progressed:
            consecutive_failures = 0
        else:
            consecutive_failures += 1
            # 재개(handle) 재연결이 무진전이면 handle/컨텍스트 손상 추정 →
            # 다음 시도는 handle 폐기 후 새 세션으로 복구(컨텍스트 초기화되나 영구 멈춤 방지).
            if session_handle is not None:
                logger.warning("⚠️ handle 재개 재연결이 무진전 — handle 폐기 후 새 세션으로 복구(맥락 re-seed) 시도")
                session_handle = None
                reseed_context = True
        # 무한 silent 헛돌이 방지 — 연속 무진전이 상한 초과면 사용자에게 안내 후 종료
        if consecutive_failures >= MAX_CONSECUTIVE_FAILURES:
            logger.error("⛔ silent 재연결 %d회 연속 무진전 — handle 손상 추정. 루프 중단 (총 재연결 %d회)",
                         consecutive_failures, reconnect_count)
            try:
                await _safe_send_json(websocket, {"type": "error",
                    "message": "연결이 불안정하여 상담을 이어가지 못했습니다. 잠시 후 다시 시도해 주세요."})
                await websocket.close()
            except Exception:
                pass
            break
        reconnect_count += 1
        # 점증 백오프(최대 2초) — 무한 tight-loop 방지하되 사용자 체감 지연 최소화(silent 유지)
        _backoff = min(0.3 * consecutive_failures, 2.0)
        if _backoff > 0:
            await asyncio.sleep(_backoff)
        logger.info("🔇 Gemini 세션 종료 감지 → silent 재연결 시도 #%d (handle=%s, 연속무진전 %d)",
                    reconnect_count, "이어받음" if session_handle else "신규", consecutive_failures)
        # while True 가 다시 돌면서 새 connect (handle 사용 시 컨텍스트 이어받음)

    except Exception as e:
        # 재연결 불가 오류(결제 크레딧 소진·권한·quota 등). 원문(예: "prepayment credits
        # depleted")은 이용자에게 절대 노출 금지 — silent 처리. 로컬 폴백이 켜져 있고 ws 가
        # 살아있으면 온프레미스 음성 파이프라인으로 조용히 전환한다.
        if _client_resumed and reconnect_count == 0 and not session_progressed and session_handle is not None:
            logger.warning("⚠️ 물려받은 handle 로 연결 실패 — handle 을 버리고 단말 재접속을 기다린다: %s", e)
            _client_resume_put(_rkey, None, convo_history)
            try:
                if websocket.client_state == WebSocketState.CONNECTED:
                    await websocket.close(code=4001)
            except Exception:
                pass
            return
        logger.exception("Gemini Live 연결 실패 (재연결 불가능한 오류): %s", e)
        emsg = str(e).lower()
        nonretryable = any(k in emsg for k in (
            "prepayment", "billing", "credit", "quota", "resource_exhausted",
            "permission", "unauthenticated", "api key", "api_key", " 429", "429 ",
            " 403", "403 ", " 401", "401 "))
        if (local_fallback_enabled() and nonretryable
                and websocket.client_state == WebSocketState.CONNECTED):
            logger.warning("🔁 Gemini 재연결 불가(%s) — 로컬 폴백 파이프라인으로 silent 전환",
                           type(e).__name__)
            _tr_f = trial_recorder.of(websocket)
            if _tr_f is not None:
                _tr_f.event("local_fallback", reason=type(e).__name__)
            try:
                sess = LocalVoiceSession(
                    websocket=websocket,
                    dispatcher=dispatcher,
                    embed_fn=embed_fn,
                    system_instruction=SYSTEM_INSTRUCTION,
                    tracker_factory=lambda: TurnTracker(session_id=session_id,
                                                        session_factory=AsyncSessionLocal),
                    session_id=str(session_id),
                    extract_sources=_extract_sources,
                    prior_history=list(convo_history),
                    greet=(greet and len(convo_history) == 0),
                    session_mode=mode,
                )
                await sess.run()
            except Exception as e2:
                logger.exception("로컬 폴백 세션 오류: %s", e2)
            finally:
                try:
                    if websocket.client_state == WebSocketState.CONNECTED:
                        await websocket.close()
                except Exception:
                    pass
            return
        # 폴백 비활성/불가 — 결제 문구 노출 금지, 일반 안내로 갈음.
        try:
            await _safe_send_json(websocket, {"type": "error",
                "message": "일시적으로 상담 연결이 어렵습니다. 잠시 후 다시 시도해 주세요."})
            await websocket.close()
        except Exception:
            pass
