# discovery_core.py — Phase 5 신규 정책 발굴(Track B)
# 미답변 질의 → 군집화 → 분류(정책관련/신규) → 외부검색+초안 → 후보 저장(검토 전용).
# 동기 실행(스케줄러 백그라운드 잡). psycopg2 + requests(Gemini generateContent).
# 안전: 새 정책을 자동 생성하지 않음. "후보 초안"만 저장하고 관리자 승인 시에만 items 반영.
import glob
import json
import logging
import math
import os
import re
import sys
from datetime import date, datetime
from pathlib import Path

import psycopg2
import requests

logger = logging.getLogger("discovery")

_APP = Path(__file__).resolve().parent
_DATA = Path(os.environ.get("POLICY_DATA_DIR") or str(_APP / "policy_db"))
_ITEMS = _DATA / "items"
_CAND_DIR = _DATA / "discovery" / "candidates"
_STAGING_DIR = _DATA / "crawler" / "staging"  # 기존 검토 큐(staging) 재사용 — 보강(gap) 업데이트 적재
_REPORT_DIR = _DATA / "discovery" / "reports"

GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY")
GEMINI_MODEL = os.environ.get("GEMINI_LLM_MODEL", "gemini-3.1-pro-preview")
_GEN_BASE = "https://generativelanguage.googleapis.com/v1beta/models"


def _gen_url(model):
    return f"{_GEN_BASE}/{(model or GEMINI_MODEL).strip()}:generateContent"


def _model_for(role):
    """호출 항목별 모델 선택(비용 분리). 환경변수 GEMINI_MODEL_<ROLE> 미설정 시 기본 모델.
    예) 분류(classify)는 저렴·빠른 모델로: GEMINI_MODEL_CLASSIFY=gemini-3.1-flash-preview
    draft/enrich/gap 은 품질이 필요하면 기본(pro) 유지."""
    return (os.environ.get(f"GEMINI_MODEL_{role.upper()}") or GEMINI_MODEL).strip()
SIM_THRESHOLD = 0.82

# 직전 _gemini 호출 실패 사유(429/한도초과 등) — 호출부가 사용자에게 원인 표시용
_LAST_GEMINI_ERR = ""


def _db():
    return psycopg2.connect(dbname=os.environ["DB_NAME"], user=os.environ["DB_USER"],
                            password=os.environ["DB_PASS"], host=os.environ["DB_HOST"],
                            port=os.environ["DB_PORT"])


def _cosine(a, b):
    s = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a)); nb = math.sqrt(sum(y * y for y in b))
    return s / (na * nb) if na and nb else 0.0


# 정책 발굴 대상이 아닌 폴백 사유 — 서비스 범위·이용 안내 이슈라 정책 공백이 아니다.
# 커버리지 지표로는 테이블에 남기되 군집·분류에서는 제외한다.
_NON_DISCOVERY_REASONS = ("needs_input", "out_of_service_area")


def _load_unresolved(limit=500):
    con = _db(); cur = con.cursor()
    # deleted_at: 운영자가 콘솔에서 걷어낸 질의는 발굴에서도 빠져야 한다
    #             (admin_router 의 소프트 삭제 주석과 동작을 일치시킴)
    cur.execute("SELECT id, user_query, embedding FROM unresolved_queries "
                "WHERE embedding IS NOT NULL AND discovery_processed_at IS NULL "
                "AND deleted_at IS NULL "
                "AND fallback_reason::text <> ALL(%s) "
                "ORDER BY created_at DESC LIMIT %s",
                (list(_NON_DISCOVERY_REASONS), limit))
    rows = cur.fetchall(); con.close()
    out = []
    for rid, q, emb in rows:
        if isinstance(emb, str):
            try:
                emb = [float(x) for x in emb.strip("[]").split(",") if x.strip()]
            except Exception:
                emb = None
        if emb:
            out.append({"id": rid, "q": q, "emb": list(emb)})
    return out


def _cluster(rows):
    clusters = []
    for r in rows:
        for c in clusters:
            if _cosine(r["emb"], c["centroid"]) >= SIM_THRESHOLD:
                c["members"].append(r)
                break
        else:
            clusters.append({"centroid": r["emb"], "members": [r]})
    return clusters


def _gemini(prompt, grounding=False, max_tokens=24000, retries=3, model=None):
    """Gemini generateContent. thinking 모델의 간헐적 빈 응답에 대비해 재시도."""
    import time as _t
    payload = {"contents": [{"role": "user", "parts": [{"text": prompt}]}],
               "generationConfig": {"temperature": 0, "maxOutputTokens": max_tokens}}
    if grounding:
        payload["tools"] = [{"google_search": {}}]
    else:
        payload["generationConfig"]["responseMimeType"] = "application/json"
    global _LAST_GEMINI_ERR
    url = _gen_url(model)
    last_err = None
    for attempt in range(retries):
        try:
            r = requests.post(url, headers={"x-goog-api-key": GEMINI_API_KEY,
                              "Content-Type": "application/json"}, json=payload, timeout=(10, 120))
            # 사용량/과금 한도(429)는 재시도 무의미 — 사유를 명확히 잡아 즉시 종료
            if r.status_code == 429:
                detail = ""
                try:
                    detail = ((r.json() or {}).get("error") or {}).get("message", "") or ""
                except Exception:
                    pass
                last_err = "API 사용량 한도 초과(429)"
                if "spend" in detail.lower() or "지출" in detail or "spending cap" in detail.lower():
                    last_err = "API 월 지출 상한 초과(429) — Gemini spend cap 확인 필요"
                break
            r.raise_for_status()
            cands = r.json().get("candidates") or []
            if cands:
                parts = (cands[0].get("content") or {}).get("parts") or []
                txt = "".join(p.get("text", "") for p in parts if p.get("text") and not p.get("thought"))
                if txt.strip():
                    _LAST_GEMINI_ERR = ""
                    return txt
                fr = (cands[0].get("finishReason") or "")
                last_err = f"빈 응답(finishReason={fr})" if fr else "빈 응답"
            else:
                last_err = "빈 응답(candidates 없음)"
        except Exception as e:
            last_err = str(e)
        if attempt < retries - 1:
            _t.sleep(2 * (attempt + 1))
    _LAST_GEMINI_ERR = last_err or "알 수 없는 오류"
    logger.warning("Gemini 응답 실패(%d회): %s", retries, last_err)
    # 차선책 가드: Gemini 실패(429 한도/장애/타임아웃) 시 온프레미스 Gemma 로 폴백.
    # LLM_FALLBACK=gemma 일 때만 동작(미설정 시 기존과 동일). grounding 은 폴백에서 불가(지식기반 답).
    if (os.environ.get("LLM_FALLBACK") or "").lower() == "gemma":
        logger.info("→ Gemma(온프레미스) 차선책 폴백 시도 (사유: %s)", last_err)
        fb = _gemma_generate(prompt, max_tokens=min(max_tokens, 8000))
        if fb.strip():
            _LAST_GEMINI_ERR = f"{last_err} (Gemma 폴백 사용)"
            return fb
    return ""


def _classify_generate(prompt):
    """군집 분류 호출. 운영 콘솔에서 이 용도의 모델을 정했으면 그 설정(기본 → 차선)으로,
    아니면 종전 경로(Gemini + LLM_FALLBACK)로 부른다. 분류는 외부검색이 필요 없어 모델을 바꿀 수 있다."""
    global _LAST_GEMINI_ERR
    try:
        import model_router as _mr
    except ImportError:
        _mr = None
    if _mr is not None and _mr.explicit_route("discovery_classify"):
        try:
            res = _mr.generate("discovery_classify", prompt=prompt, json_mode="array", max_tokens=24000)
            _LAST_GEMINI_ERR = ""
            return res["text"]
        except Exception as e:
            _LAST_GEMINI_ERR = str(e)[:200]
            logger.warning("분류 모델 호출 실패: %s", e)
            return ""
    return _gemini(prompt, model=_model_for("classify"))


def _gemma_generate(prompt, max_tokens=8000):
    """온프레미스 Gemma(Ollama 기본 / OpenAI 호환) 동기 호출 — Gemini 차선책.
    환경변수(llm_backends.py 와 동일 체계):
      GEMMA_API_URL  (기본 http://ollama:11434 — compose 내부 서비스명)
      GEMMA_MODEL    (예: gemma4)
      GEMMA_API_STYLE ollama|openai (기본 ollama)
      GEMMA_API_KEY  (선택)
    grounding 미지원 → 모델 지식 기반 답변(검토 필수)."""
    base = (os.environ.get("GEMMA_API_URL") or "http://ollama:11434").rstrip("/")
    model = os.environ.get("GEMMA_MODEL", "gemma4")
    style = (os.environ.get("GEMMA_API_STYLE") or "ollama").lower()
    key = os.environ.get("GEMMA_API_KEY")
    headers = {"Content-Type": "application/json"}
    if key:
        headers["Authorization"] = f"Bearer {key}"
    try:
        if style == "openai":
            url = f"{base}/v1/chat/completions"
            payload = {"model": model, "messages": [{"role": "user", "content": prompt}],
                       "temperature": 0, "max_tokens": max_tokens}
            r = requests.post(url, headers=headers, json=payload, timeout=(10, 180))
            r.raise_for_status()
            return (r.json()["choices"][0]["message"].get("content") or "")
        url = f"{base}/api/chat"
        # think=False: gemma4 등 thinking 모델이 답을 thinking 에 넣고 content 를 비우는 문제 방지
        import model_router as _mr
        payload = {"model": model, "messages": [{"role": "user", "content": prompt}],
                   "options": _mr.ollama_options(temperature=0, num_predict=max_tokens), "stream": False,
                   "think": False, "keep_alive": -1, "format": "json"}
        r = requests.post(url, headers=headers, json=payload, timeout=(10, 180))
        r.raise_for_status()
        m = r.json().get("message") or {}
        return (m.get("content") or m.get("thinking") or "")
    except Exception as e:
        logger.warning("Gemma 폴백 실패: %s", e)
        return ""


def _salvage_json(span):
    """잘리거나 중간이 깨진 JSON에서 최대한 유효한 접두부를 복구.
    grounding 응답이 인용마커·미이스케이프 따옴표·토큰절단으로 깨질 때 사용.
    값이 완결되는 지점(문자열/객체/배열 끝, 콤마 직전)마다 후보를 두고,
    뒤에서부터 열린 브래킷을 닫아 파싱 성공하는 최대 접두부를 채택."""
    stack = []
    in_str = False
    esc = False
    cuts = []  # (자를 길이, 그 시점의 열린 브래킷 스택)
    for i, ch in enumerate(span):
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
                cuts.append((i + 1, tuple(stack)))   # 문자열 값 끝
            continue
        if ch == '"':
            in_str = True
        elif ch in "{[":
            stack.append("}" if ch == "{" else "]")
        elif ch in "}]":
            if stack:
                stack.pop()
            cuts.append((i + 1, tuple(stack)))       # 객체/배열 끝
        elif ch == ",":
            cuts.append((i, tuple(stack)))           # 콤마 직전까지 완결
    for end, st in reversed(cuts):
        cand = span[:end].rstrip().rstrip(",") + "".join(reversed(list(st)))
        try:
            return json.loads(cand)
        except Exception:
            continue
    raise ValueError("JSON 복구 실패")


def _parse_json(raw):
    raw = (raw or "").strip()
    if raw.startswith("```"):
        raw = raw.strip("`")
        raw = raw[4:].strip() if raw[:4].lower() == "json" else raw
    try:
        return json.loads(raw)
    except Exception:
        pass
    # grounding 응답은 앞뒤 텍스트가 섞일 수 있어 첫 { ~ 마지막 } (또는 [ ~ ]) 스팬 추출
    i, j = raw.find("{"), raw.rfind("}")
    k, l = raw.find("["), raw.rfind("]")
    if k != -1 and (i == -1 or k < i):
        start, span = k, (raw[k:l + 1] if l > k else raw[k:])
    else:
        start, span = i, (raw[i:j + 1] if (i != -1 and j > i) else raw[i:] if i != -1 else raw)
    try:
        return json.loads(span)
    except Exception:
        # 중간 손상/토큰 절단 → 유효 접두부 복구
        return _salvage_json(raw[start:] if start != -1 else raw)


def _existing_titles():
    out = []
    # 'B + 숫자' 로 시작하는 항목 전체 — "B0*" 로 두면 B100 이상이 기존 정책 목록에서 빠져
    # 이미 있는 주제가 '신규'로 분류된다.
    for f in glob.glob(str(_ITEMS / "B[0-9]*.json")):
        try:
            d = json.loads(open(f, encoding="utf-8").read())
            out.append((d.get("id"), d.get("title"), d.get("category")))
        except Exception:
            pass
    return out


def _schema_enums():
    """schema.json 에서 enum 제약을 읽어 초안 프롬프트에 주입(스키마와 동기화)."""
    try:
        sc = json.loads((_APP / "policy_db" / "schema.json").read_text(encoding="utf-8"))
        P = sc.get("properties", {})
        def en(k):
            return P.get(k, {}).get("enum") or []
        return {"leaflet_section": en("leaflet_section"), "category": en("category"),
                "benefit_type": en("benefit_type")}
    except Exception:
        return {"leaflet_section": [], "category": [], "benefit_type": []}


def _ensure_processed_col():
    con = _db(); cur = con.cursor()
    cur.execute("ALTER TABLE unresolved_queries ADD COLUMN IF NOT EXISTS discovery_processed_at TIMESTAMPTZ")
    cur.execute("ALTER TABLE unresolved_queries ADD COLUMN IF NOT EXISTS discovery_excluded BOOLEAN")
    cur.execute("ALTER TABLE unresolved_queries ADD COLUMN IF NOT EXISTS deleted_at TIMESTAMPTZ")
    con.commit(); con.close()


def _mark_processed(ids, excluded=False):
    """발굴 처리 표시. excluded=True 면 '정책 무관으로 걸러짐' 으로 구분 기록한다.

    구분이 필요한 이유: 처리 시각만 찍으면 콘솔에서 '검토되어 후보가 된 질의' 와
    '정책과 무관해 버려진 질의' 가 똑같이 보여, 운영자가 목록을 신뢰할 수 없다.
    """
    if not ids:
        return
    con = _db(); cur = con.cursor()
    cur.execute("UPDATE unresolved_queries SET discovery_processed_at = NOW(), "
                "discovery_excluded = %s WHERE id = ANY(%s)", (bool(excluded), list(ids)))
    con.commit(); con.close()


def _cluster_idx(c, n):
    """분류 응답 항목 c 의 idx 를 군집 번호(0 ≤ idx < n)로 해석한다. 해석 불가면 None.

    LLM 응답이라 idx 가 문자열("3")로 오거나 범위를 벗어날 수 있다. 음수는 파이썬
    인덱싱에서 뒤에서부터 세어 엉뚱한 군집을 가리키므로 받지 않는다.
    """
    v = c.get("idx") if isinstance(c, dict) else None
    if isinstance(v, bool):
        return None
    if isinstance(v, str) and v.strip().isdigit():
        v = int(v.strip())
    if isinstance(v, int) and 0 <= v < n:
        return v
    return None


def run_discovery():
    """미답변 질의 → 군집 → 분류 → 신규 후보 초안 저장. 반환: 요약.

    '발굴 처리됨' 표시는 결과가 확정된 군집의 질의에만 한다:
      - 정책 무관으로 판정              → 제외됨(excluded)
      - 기존 정책이 이미 답함(covered)  → 처리됨
      - 신규(new) 이고 후보 파일 저장됨 → 처리됨
      - 보강(gap) 이고 staging 적재됨   → 처리됨
    그 밖(초안 생성 실패, 보강 실패·추가 내용 없음, 분류 응답에서 빠진 군집, 해석할 수
    없는 분류)은 표시하지 않아 다음 회차에 다시 대상이 된다. 실패한 군집까지 표시하면
    그 질의는 후보도 보강 제안도 없이 발굴 대상에서 영구히 빠진다.
    """
    if not GEMINI_API_KEY:
        return {"error": "GEMINI_API_KEY 없음"}
    try:
        _ensure_processed_col()
    except Exception as e:
        return {"error": f"마이그레이션 실패: {e}"}
    rows = _load_unresolved()
    if not rows:
        return {"clusters": 0, "candidates": 0, "note": "임베딩된 미답변 질의 없음"}
    clusters = _cluster(rows)
    titles = _existing_titles()
    titles_txt = "\n".join(f"- {i}: {t} ({c})" for i, t, c in titles)
    reps = [{"idx": k, "query": c["members"][0]["q"], "count": len(c["members"])}
            for k, c in enumerate(clusters)]

    clf_prompt = (
        "다음은 장애인 정책 음성 Q&A가 답하지 못한 사용자 질문 군집의 대표 문장입니다.\n"
        "각 군집을 분류하세요. 기존 정책 목록을 참고해 이미 다루는 주제인지 판단하세요.\n\n"
        f"[기존 정책]\n{titles_txt}\n\n"
        "[질문 군집]\n" + "\n".join(f'{r["idx"]}: "{r["query"]}" (유사 {r["count"]}건)' for r in reps) + "\n\n"
        "JSON 배열로만 답: "
        '[{"idx":0,"policy_related":true,"klass":"new|gap|covered","covered_by":"B0xx 또는 null","gap_detail":"klass=gap일 때 빠진 세부","topic":"주제 한 줄"}]\n'
        "policy_related=장애인 지원정책/제도 관련(아이돌·영화·잡담은 false). "
        "klass: 기존 정책에 전혀 없는 새 주제=new / 기존 정책 B0xx가 주제는 다루나 질문이 요구하는 세부가 빠짐=gap(covered_by 필수, gap_detail 기재) / 기존 정책이 이미 충분히 답함=covered. "
        "보수적으로: 확신 없으면 gap 으로 분류하지 말고 new 또는 covered 로(신뢰된 기존 정책을 잘못 건드리지 않도록)."
    )
    try:
        clf = _parse_json(_classify_generate(clf_prompt))
    except Exception as e:
        return {"clusters": len(clusters), "candidates": 0, "error": f"분류 실패: {e}"}

    if not isinstance(clf, list):
        # 배열이 아닌 응답은 군집별 판정으로 쓸 수 없다. 아무 질의도 표시하지 않고 끝낸다.
        return {"clusters": len(clusters), "candidates": 0, "error": "분류 실패: 응답이 배열이 아님"}
    # 군집 번호를 해석할 수 있는 항목만 쓴다. 같은 번호가 두 번 오면 먼저 온 것을 쓴다.
    by_idx = {}
    for c in clf:
        k = _cluster_idx(c, len(clusters))
        if k is not None and k not in by_idx:
            by_idx[k] = c

    enums = _schema_enums()
    new_cl = [(k, c) for k, c in by_idx.items() if c.get("policy_related") and c.get("klass") == "new"]
    gap_cl = [(k, c) for k, c in by_idx.items()
              if c.get("policy_related") and c.get("klass") == "gap" and c.get("covered_by")]
    # 결과가 확정된 군집 번호 — 아래 '처리됨' 표시의 유일한 근거.
    done_idx = set()       # 처리됨(covered / 후보 저장 / 보강 적재)
    excluded_idx = set()   # 정책 무관으로 판정
    for k, c in by_idx.items():
        if not c.get("policy_related"):
            excluded_idx.add(k)
        elif c.get("klass") == "covered":
            done_idx.add(k)
    _CAND_DIR.mkdir(parents=True, exist_ok=True)
    created = []
    for k, c in new_cl:
        cl = clusters[k]
        topic = c.get("topic", "")
        member_qs = [m["q"] for m in cl["members"]]
        member_ids = [m["id"] for m in cl["members"]]
        draft_prompt = (
            "대한민국 장애인 지원 정책 중 다음 주제의 신규 정책 항목 초안을 작성하세요. "
            "공식 출처(law.go.kr·보건복지부·복지로 등)를 웹에서 찾아 근거로 쓰고, 추측 금지.\n"
            f"주제: {topic}\n관련 질문: {member_qs}\n\n"
            "JSON 하나만 출력(설명·코드블록 없이). 스키마 enum 을 반드시 지키세요.\n"
            f"- leaflet_section 은 반드시 다음 중 하나: {enums['leaflet_section']} (지역·기타 정책은 \"기타\")\n"
            f"- category 는 반드시 다음 중 하나: {enums['category']}\n"
            f"- benefit_type 은 반드시 다음 중 하나: {enums['benefit_type']} (현금 지급은 \"현금지급\")\n"
            "키: id(빈 문자열), leaflet_section, leaflet_number(0), title, short_summary, category, "
            "benefit_type, supported_amount{rate,amount,scope}, "
            "eligibility{target, severity_levels(배열), income_criteria, has_income_criteria(true/false), "
            "age_criteria, age_min, age_max}, legal_basis(배열), "
            'legal_basis(배열, 각 항목은 객체 {"name":법령명(필수), "article":조항(선택), "url":(선택)} — 확실치 않으면 빈 배열 []), ' "how_to_use{default}, application{}, last_verified, version(\"1.0.0\"), "
            "sources(배열). \n"
            "\n[eligibility 작성 규칙]\n"
            "- severity_levels: 대상 중증도 [\"심한 장애(중증)\", \"심하지 않은 장애(경증)\"] 중 해당하는 것. 중증도와 무관하면 []\n"
            "- has_income_criteria: 신청 자격에 소득·재산 조건이 있으면 true(일부 유형에만 있어도 true). "
            "본인부담금 차등·지원 순서에만 소득을 쓰면 false. 조건 내용은 income_criteria 문장에\n"
            "- age_min·age_max: 원칙 기준 만 나이(정수, 둘 다 포함 — '65세 미만'은 age_max 64). 제한이 없으면 null. "
            "예외는 age_criteria 문장에\n"
            "\n[sources 작성 규칙 — 반드시 지킬 것]\n"
            "이 정책은 등록 후 정기적으로 출처를 다시 읽어 변경을 감지합니다. 따라서 출처는 "
            "'그 정책 내용이 실제로 적힌 페이지' 여야 하며, 아래 규칙을 어기면 그 정책은 이후 갱신되지 않습니다.\n"
            '- 각 항목 필수키: title, publisher, url, priority(["primary","secondary","supplementary"] 중 하나)\n'
            "- **최소 3개** 이상. 근거 법령 페이지 + 소관 부처/기관 안내 페이지 + 신청 안내 페이지를 각각 찾으세요.\n"
            "- **도메인 루트 URL 금지.** https://www.bokjiro.go.kr 처럼 첫 화면을 가리키면 안 됩니다. "
            "해당 제도를 설명하는 구체 페이지 경로까지 포함하세요.\n"
            '- 각 항목에 crawl 객체를 함께 넣으세요: {"frequency": "monthly|quarterly", '
            '"change_detection_method": "page_hash|last_modified_field|pdf_hash", '
            '"css_selector_hint": 본문 위치 힌트 또는 null, "notes": 무엇을 감시하는지 한 줄}\n'
            "- 법령 페이지(law.go.kr·easylaw.go.kr)는 last_modified_field, PDF 는 pdf_hash, 일반 안내 페이지는 page_hash 를 쓰세요.\n"
            "\n확인 안 되는 필드는 보수적으로 비우되(배열은 [], 객체는 {}) sources 는 실제 URL 과 publisher 를 포함. 모든 배열·객체는 위 키 구조를 지킬 것."
        )
        draft = None
        try:
            draft = _parse_json(_gemini(draft_prompt, grounding=True, model=_model_for("draft")))
        except Exception as e:
            logger.warning("초안 실패(topic=%s): %s", topic, e)
        if not isinstance(draft, dict) or not draft:
            # 초안을 얻지 못한 군집은 후보로 저장하지 않고 '처리됨' 표시도 하지 않는다.
            # 초안 없는 후보를 저장하면서 표시만 하면 그 질의는 승인할 수 없는 후보에 묶인 채
            # 발굴 대상에서 빠지고, 저장하면서 표시를 안 하면 회차마다 같은 후보가 중복 생성된다.
            # → 이번 회차는 건너뛰고 다음 회차에 초안 생성을 다시 시도한다.
            logger.warning("초안 없음 — 후보 저장 생략, 다음 회차 재시도(topic=%s)", topic)
            continue
        draft = _coerce_schema_shapes(draft)
        cid = "C" + datetime.now().strftime("%Y%m%d%H%M%S%f")[:18]
        cand = {"candidate_id": cid, "topic": topic, "cluster_queries": member_qs,
                "query_ids": member_ids, "classification": c, "draft_item": draft, "status": "pending",
                "created_at": datetime.now().isoformat(timespec="seconds")}
        try:
            (_CAND_DIR / f"{cid}.json").write_text(json.dumps(cand, ensure_ascii=False, indent=2), encoding="utf-8")
        except OSError as e:
            # 후보 파일을 쓰지 못했으면 저장된 것이 없으므로 표시하지 않는다(다음 회차 재시도).
            logger.warning("후보 저장 실패(topic=%s): %s", topic, e)
            continue
        created.append(cid)
        done_idx.add(k)

    # 보강(gap): 기존 정책 B0xx 누락 세부를 채워 기존 검토 큐(staging)로 적재(사람 승인 필요)
    gaps = []
    for k, c in gap_cl:
        cl = clusters[k]
        try:
            r = _make_gap_staged(c.get("covered_by"), [m["q"] for m in cl["members"]],
                                 [m["id"] for m in cl["members"]],
                                 c.get("gap_detail") or c.get("topic") or "")
            if r.get("ok"):
                gaps.append({"policy_id": r["policy_id"], "changed": r.get("changed")})
                done_idx.add(k)
            else:
                # ok: False — 응답 없음·파싱 실패·스키마 검증 실패·대상 정책 없음·추가 내용 없음.
                # staging 에 적재된 것이 없으므로 표시하지 않는다(다음 회차 재시도).
                logger.info("보강 미적재(pid=%s): %s", c.get("covered_by"), r.get("error"))
        except Exception as e:
            logger.warning("보강 staged 실패(pid=%s): %s", c.get("covered_by"), e)

    # 결과가 확정된 군집의 질의만 '발굴됨'으로 표시 → 다음 발굴에서 제외(중복 후보 방지).
    # 정책과 무관하다고 분류된 군집은 '제외됨'으로 따로 표시해 콘솔에서 구분되게 한다.
    # done_idx·excluded_idx 어디에도 없는 군집(실패·누락)은 표시하지 않고 남겨 둔다.
    excluded_ids, processed_ids, retry_ids = [], [], []
    for k, cl in enumerate(clusters):
        ids = [m["id"] for m in cl["members"]]
        if k in excluded_idx:
            excluded_ids.extend(ids)
        elif k in done_idx:
            processed_ids.extend(ids)
        else:
            retry_ids.extend(ids)
    try:
        _mark_processed(processed_ids, excluded=False)
        _mark_processed(excluded_ids, excluded=True)
    except Exception as e:
        logger.warning("processed 표시 실패: %s", e)

    _REPORT_DIR.mkdir(parents=True, exist_ok=True)
    summary = {"date": date.today().isoformat(), "clusters": len(clusters),
               "classified": clf, "new": len(new_cl), "gap": len(gap_cl), "candidates": created,
               "gaps": gaps, "excluded": len(excluded_ids),
               # 이번 회차에 결과를 내지 못해 다음 회차에 다시 대상이 되는 질의 수
               "retry": len(retry_ids)}
    (_REPORT_DIR / f"{date.today().isoformat()}.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"clusters": len(clusters), "new_candidates": len(created), "gap_staged": len(gaps),
            "processed": len(processed_ids), "excluded": len(excluded_ids),
            "retry": len(retry_ids)}


def list_candidates():
    _CAND_DIR.mkdir(parents=True, exist_ok=True)
    out = []
    for f in sorted(_CAND_DIR.glob("C*.json"), reverse=True):
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
            di = d.get("draft_item") or {}
            out.append({"candidate_id": d["candidate_id"], "topic": d.get("topic"),
                        "title": di.get("title"), "category": di.get("category"),
                        "status": d.get("status"), "n_queries": len(d.get("cluster_queries") or []),
                        "has_draft": bool(d.get("draft_item")), "created_at": d.get("created_at"),
                        "status_at": d.get("status_at")})
        except Exception:
            pass
    return out


def candidate_query_index():
    """후보 파일의 cluster_queries 역색인 → {질의문: {candidate_id,status,topic}}.
    미답변질의 '반영'(=신규 후보로 분류된 질의) 판정에 사용. approved 후보를 우선."""
    _CAND_DIR.mkdir(parents=True, exist_ok=True)
    idx = {}
    for f in _CAND_DIR.glob("C*.json"):
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
        except Exception:
            continue
        info = {"candidate_id": d.get("candidate_id"), "status": d.get("status"), "topic": d.get("topic")}
        for q in (d.get("cluster_queries") or []):
            if q not in idx or info.get("status") == "approved":
                idx[q] = info
    return idx


def referenced_query_ids():
    """발굴 산출물이 근거로 참조 중인 미답변 질의 id 집합을 돌려준다.

    보존기간 파기(scripts/purge_old_queries)가 지우면 안 되는 행을 가려내는 데 쓴다.
    참조로 보는 것:
      - 신규 후보 파일(candidates/C*.json)의 query_ids — 검토가 끝나지 않은 것
        (상태가 rejected·approved 가 아닌 것).
        · 반려된 후보의 질의는 재분류 대기로 되돌려지므로 더 이상 근거가 아니다.
        · 승인된 후보는 정책으로 등록이 끝났고, 승인 뒤에 query_ids 로 질의 행을 다시 읽는
          처리가 없다(id 를 쓰는 곳은 반려 시 재분류 대기로 되돌리는 것뿐이다). 후보 파일이
          질의 문장(cluster_queries)을 따로 갖고 있어 화면 표시에도 행이 필요하지 않다.
          승인분까지 남기면 그 질의 행은 보존기간이 지나도 파기되지 않는다.
        · 상태가 없거나 알 수 없는 값이면 검토 대기로 보고 남긴다(지우지 않는 쪽).
      - 검토 대기 중인 보강 제안(staging/*.disc.json)의 query_ids.
        (반려 시 이 id 로 원 질의를 재분류 대기로 되돌린다. 반영·반려가 끝난 제안의
        파일은 .applied/.rejected 로 옮겨져 여기서 읽히지 않는다.)

    반환: int id 의 set.
    실패: 후보·제안 파일을 읽거나 해석하지 못하면 예외(OSError/ValueError)를 그대로 올린다.
          읽지 못한 파일을 건너뛰면 그 파일이 참조하는 행이 파기 대상에 들어가므로,
          호출자(파기 스크립트)는 예외 시 파기를 중단한다.
    """
    ids = set()

    def _add(values):
        for v in (values or []):
            if isinstance(v, bool):
                continue
            if isinstance(v, int):
                ids.add(v)
            elif isinstance(v, str) and v.strip().isdigit():
                ids.add(int(v.strip()))

    if _CAND_DIR.is_dir():
        for f in sorted(_CAND_DIR.glob("C*.json")):
            d = json.loads(f.read_text(encoding="utf-8"))
            # 검토가 끝난 후보(반려·승인)는 참조로 보지 않는다 — 근거는 위 docstring
            if isinstance(d, dict) and d.get("status") not in ("rejected", "approved"):
                _add(d.get("query_ids"))
    if _STAGING_DIR.is_dir():
        for f in sorted(_STAGING_DIR.glob("*.disc.json")):
            d = json.loads(f.read_text(encoding="utf-8"))
            if isinstance(d, dict):
                _add(d.get("query_ids"))
    return ids


# 후보 id 는 "C" + 날짜·시각 숫자(C20261204153012123456). 주소에서 받은 값을 파일 이름에 쓰므로
# 형식이 다르면 파일을 찾지 않는다 — '/'·'..' 이 섞인 값이 후보 폴더 밖 파일을 가리키지 못하게.
_CID_RE = re.compile(r"C[0-9A-Za-z_-]{1,40}")


def _cand_file(cid):
    """후보 id → 후보 파일 경로. 형식이 맞지 않거나 후보 폴더 밖을 가리키면 None."""
    if not isinstance(cid, str) or not _CID_RE.fullmatch(cid):
        return None
    root = os.path.normpath(str(_CAND_DIR))
    p = os.path.normpath(os.path.join(root, cid + ".json"))
    if not p.startswith(root + os.sep):
        return None
    return Path(p)


def get_candidate(cid):
    f = _cand_file(cid)
    return json.loads(f.read_text(encoding="utf-8")) if f and f.exists() else {"error": "후보 없음"}


def set_status(cid, status, policy_id=None):
    f = _cand_file(cid)
    if not f or not f.exists():
        return {"ok": False, "error": "후보 없음"}
    d = json.loads(f.read_text(encoding="utf-8"))
    d["status"] = status
    d["status_at"] = datetime.now().isoformat(timespec="seconds")
    if policy_id:
        d["approved_policy_id"] = policy_id
    f.write_text(json.dumps(d, ensure_ascii=False, indent=2), encoding="utf-8")
    reopened = 0
    if status == "rejected" and d.get("query_ids"):
        try:
            reopened = _reopen_queries(d["query_ids"])
        except Exception as e:
            logger.warning("질의 재오픈 실패(%s): %s", cid, e)
    return {"ok": True, "status": status, "reopened": reopened}


# ── 후보 보강(재보강) — 승인 전 핵심 운영 정보 채우기 (이슈 #143) ──
# 비어 있는 운영 필드만 외부검색(grounding)으로 채우고, 기존 값은 보존. status 변경/등록 없음.
ENRICH_FIELDS = ["operating_agencies", "supported_amount", "how_to_use", "application",
                 "validity", "exceptions_and_caveats", "contact", "faq",
                 "eligibility", "legal_basis", "sources", "last_verified"]


def _is_empty(v):
    return v is None or v == "" or v == [] or v == {}


def _schema_keys():
    try:
        sc = json.loads((_APP / "policy_db" / "schema.json").read_text(encoding="utf-8"))
        return set((sc.get("properties") or {}).keys())
    except Exception:
        return set()


def _deep_fill(base, add):
    """add 의 값으로 base 의 빈 필드만 채움(재귀). 채워진 최상위 키 목록 반환."""
    filled = []
    if not isinstance(add, dict):
        return filled
    for k, v in add.items():
        if _is_empty(v):
            continue
        if k not in base or _is_empty(base.get(k)):
            base[k] = v
            filled.append(k)
        elif isinstance(base.get(k), dict) and isinstance(v, dict):
            if _deep_fill(base[k], v):
                filled.append(k)
    return filled


# ── 초안 형태 보정 — LLM 초안의 흔한 구조 불일치를 스키마 형태로 감싼다(등록 스키마 검증 실패 방지) ──
# 값 자체는 보존하고 구조만 맞춘다(추측·창작 없음). object 자리에 온 문자열은 대표 키로 감싸고,
# object 배열 자리에 온 문자열 원소도 대표 키로 감싼다. application.where.method 는 enum 으로 매핑.
_METHOD_ENUM = {"방문", "온라인", "전화", "우편", "모바일 앱"}


def _guess_method(text):
    """자유 텍스트 신청방법을 스키마 enum 중 하나로 매핑(불명확하면 None)."""
    t = str(text or "")
    if any(w in t for w in ("모바일", "어플", "앱", "APP", "app")):
        return "모바일 앱"
    if any(w in t for w in ("온라인", "인터넷", "누리집", "홈페이지", "웹", "http", "www", "복지로", "정부24")):
        return "온라인"
    if any(w in t for w in ("전화", "콜센터", "유선", "☎")):
        return "전화"
    if any(w in t for w in ("우편", "등기", "팩스")):
        return "우편"
    if any(w in t for w in ("방문", "센터", "구청", "주민센터", "행정복지", "동사무소", "접수처", "창구", "군청", "시청")):
        return "방문"
    return None


def _wrap_str(v, key):
    """문자열이면 {key: 문자열} 로 감싸 반환, 그 외(dict/None)면 그대로."""
    return {key: v} if isinstance(v, str) and v.strip() else v


def _coerce_schema_shapes(d):
    """LLM 초안의 흔한 형태 불일치를 스키마 형태로 보정. 등록 전 승인/생성/보강 경로에서 호출."""
    if not isinstance(d, dict):
        return d
    # object 자리에 문자열이 온 경우 대표 키로 감싸기
    for key, subkey in (("supported_amount", "scope"), ("eligibility", "target"),
                        ("how_to_use", "default"), ("validity", "expiry")):
        if isinstance(d.get(key), str):
            d[key] = _wrap_str(d[key], subkey)
    # object 배열 자리: 문자열(단일) → [{대표키: 문자열}], 리스트 안 문자열 원소 → {대표키: 문자열}
    for key, subkey in (("operating_agencies", "agency"), ("legal_basis", "name"),
                        ("contact", "name")):
        v = d.get(key)
        if isinstance(v, str) and v.strip():
            d[key] = [{subkey: v}]
        elif isinstance(v, list):
            d[key] = [(_wrap_str(it, subkey) if isinstance(it, str) else it) for it in v]
    # string 배열 자리: 문자열(단일) → [문자열]
    for key in ("exceptions_and_caveats", "related_items"):
        if isinstance(d.get(key), str) and d[key].strip():
            d[key] = [d[key]]
    # application: 문자열이면 where 로 감싸고, where[].method 를 enum 으로 매핑, fee 문자열이면 감싸기
    app = d.get("application")
    if isinstance(app, str):
        app = {"where": [{"channel": app}]}
        d["application"] = app
    if isinstance(app, dict):
        where = app.get("where")
        if isinstance(where, list):
            fixed = []
            for w in where:
                if isinstance(w, str):
                    w = {"channel": w}
                if isinstance(w, dict):
                    m = w.get("method")
                    if m is not None and m not in _METHOD_ENUM:
                        if not w.get("channel"):
                            w["channel"] = m        # 원문은 channel 에 보존
                        g = _guess_method(m)
                        if g:
                            w["method"] = g
                        else:
                            w.pop("method", None)   # 매핑 불가 → 선택 필드이므로 생략
                fixed.append(w)
            app["where"] = fixed
        if isinstance(app.get("fee"), str):
            app["fee"] = {"default": app["fee"]}
        if isinstance(app.get("required_documents"), str) and app["required_documents"].strip():
            app["required_documents"] = [app["required_documents"]]
    # 자격요건 구조화 칸(소득기준 여부·나이 범위·중증도) — 초안에 없으면 문구에서 추정해 채운다.
    # 대상 문장만 있는 초안이 그대로 등록되면 검색 조건에서 빠지거나 소득기준이 '없음'으로 적재된다.
    # 채운 값은 검토 화면에 그대로 보이므로 승인 전에 고칠 수 있다.
    if isinstance(d.get("eligibility"), dict):
        _fill_eligibility(d["eligibility"])
    return d


def _fill_eligibility(elig):
    pdb = str(_APP / "policy_db")
    if pdb not in sys.path:
        sys.path.insert(0, pdb)
    from eligibility_fields import fill_missing
    return fill_missing(elig)


def enrich_candidate(cid, draft_override=None):
    """신규 후보 초안의 비어 있는 핵심 운영 정보를 외부검색으로 보강.
    - status 변경/items 등록 없음(검토 전용). 후보 파일에 보강 결과 저장.
    - draft_override(관리자 편집본)가 오면 그 위에 보강."""
    if not GEMINI_API_KEY:
        return {"ok": False, "error": "GEMINI_API_KEY 없음"}
    f = _cand_file(cid)
    if not f or not f.exists():
        return {"ok": False, "error": "후보 없음"}
    cand = json.loads(f.read_text(encoding="utf-8"))
    if cand.get("status") == "approved":
        return {"ok": False, "error": "이미 승인된 후보(보강 불가)"}
    draft = draft_override if (isinstance(draft_override, dict) and draft_override) else (cand.get("draft_item") or {})
    queries = cand.get("cluster_queries") or []
    topic = cand.get("topic") or draft.get("title") or ""
    enums = _schema_enums()

    prompt = (
        "대한민국 장애인 지원 정책 항목의 '핵심 운영 정보'를 보강하세요. "
        "아래 기존 초안에서 비어 있는 운영 필드를, 공식·신뢰 출처(law.go.kr·보건복지부·복지로·지자체·해당 기관/은행 공식 안내)를 "
        "웹에서 찾아 사실에 근거해 채웁니다. 추측·창작 금지, 확인 안 되면 비웁니다.\n"
        f"주제: {topic}\n"
        f"사용자가 실제로 궁금해한 질문(이 질문들에 답할 수 있도록 보강): {queries}\n\n"
        "[기존 초안 JSON]\n" + json.dumps(draft, ensure_ascii=False) + "\n\n"
        "다음 키를 가능한 한 구체적으로 채운 JSON 하나만 출력(설명·코드블록 없이):\n"
        "- operating_agencies: 실제 운영/취급 기관. 각 항목은 객체 {agency:기관·업체명, region, apply_channel, url, notes}(상품이면 agency 에 취급 은행명)\n"
        "- supported_amount{rate,amount,scope}: 실제 수치(금리·금액). 변동되는 값은 기준 시점을 scope 에 명시\n"
        "- how_to_use{default, ...}: 실제 이용·가입 절차\n"
        "- application{where[{channel,method,url}], required_documents[], processing_period, fee, online_available, proxy_allowed}: 신청·가입 방법\n"
        "- validity: 적용/유효 기간·갱신 주기\n"
        "- exceptions_and_caveats: 예외·유의사항(은행·지역·시점별로 달라지면 그 점을 명시)\n"
        "- contact: 문의처(기관명·전화·URL)\n"
        "- faq: 기존 초안의 faq 와 겹치지 않는 새로운 질문·답변을 3~5개 생성(재보강을 반복하면 누적되어 10개 이상까지 쌓이도록). 사용자가 실제 물어본 질문 + 관련해 자주 묻는 질문. 각 답변은 위에서 보강한 운영정보에 근거해 구체적으로, 확인 안 된 내용은 지어내지 말 것\n"
        "- sources: 근거 출처(각 항목 title·publisher·url + priority 는 primary/secondary/supplementary 중 하나, 실제 URL)\n"
        f"category enum: {enums['category']} / benefit_type enum: {enums['benefit_type']} (해당 키를 새로 채울 때만 enum 준수). "
        "확인 안 되는 필드는 넣지 말 것(빈 값으로 출력 금지)."
    )
    raw = _gemini(prompt, grounding=True, max_tokens=8000, model=_model_for("enrich"))
    if not raw.strip():
        reason = _LAST_GEMINI_ERR or "외부검색 실패 또는 빈 응답"
        return {"ok": False, "error": f"보강 응답 없음 — {reason}"}
    try:
        add = _parse_json(raw)
    except Exception as e:
        return {"ok": False, "error": f"보강 응답 파싱 실패: {e}"}
    if not isinstance(add, dict):
        return {"ok": False, "error": "보강 응답 형식 오류"}

    allowed = _schema_keys() or set(ENRICH_FIELDS)
    add = {k: v for k, v in add.items() if k in allowed}
    # faq 는 '빈칸 채우기'가 아니라 '누적' — 기존과 겹치지 않는 새 Q만 덧붙임(재보강 반복 시 10+ 축적)
    faq_added = 0
    if isinstance(add.get("faq"), list):
        def _qn(x):
            q = (x.get("q") if isinstance(x, dict) else "") or ""
            return "".join(ch for ch in q.lower() if ch.isalnum())
        existing = draft.get("faq") if isinstance(draft.get("faq"), list) else []
        seen = {_qn(it) for it in existing if isinstance(it, dict)}
        merged = list(existing)
        for it in add["faq"]:
            qa = _as_qa(it)
            if qa:
                k = _qn(qa)
                if k and k not in seen:
                    seen.add(k)
                    merged.append(qa)
                    faq_added += 1
        draft["faq"] = merged
        add.pop("faq", None)  # _deep_fill 이 덮어쓰지 않도록 제거
    filled = _deep_fill(draft, add)
    if faq_added:
        filled = list(dict.fromkeys(filled + ["faq"]))
    draft["last_verified"] = date.today().isoformat()
    draft = _coerce_schema_shapes(draft)
    cand["draft_item"] = draft
    cand["enriched_at"] = datetime.now().isoformat(timespec="seconds")
    cand["enrich_count"] = int(cand.get("enrich_count") or 0) + 1
    f.write_text(json.dumps(cand, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"ok": True, "draft_item": draft, "added_fields": filled, "faq_added": faq_added, "faq_total": len(draft.get("faq") or []), "grounded": True}


# ── 보강(gap) 경로: 기존 정책 누락 세부를 기존 검토 큐(staging)로 적재 (이슈 후속) ──
def _reopen_queries(ids):
    """반려된 제안의 원 미답변 질의를 재분류 대기로 되돌림(discovery_processed_at=NULL)."""
    ids = [i for i in (ids or []) if i is not None]
    if not ids:
        return 0
    con = _db(); cur = con.cursor()
    cur.execute("UPDATE unresolved_queries SET discovery_processed_at = NULL WHERE id = ANY(%s)", (ids,))
    n = cur.rowcount
    con.commit(); con.close()
    return n


def _load_existing_policy(pid):
    files = list(_ITEMS.glob(f"{pid}_*.json"))
    if not files:
        return None
    try:
        return json.loads(files[0].read_text(encoding="utf-8"))
    except Exception:
        return None


def _norm_txt(x):
    if isinstance(x, dict):
        x = x.get("q") or x.get("url") or json.dumps(x, ensure_ascii=False)
    return "".join(ch for ch in str(x or "").lower() if ch.isalnum())


def _as_qa(it):
    """faq 항목을 {q,a}로 정규화 — q/question/Q, a/answer/A 키 변형 허용."""
    if not isinstance(it, dict):
        return None
    q = it.get("q") or it.get("question") or it.get("Q")
    a = it.get("a") or it.get("answer") or it.get("A")
    return {"q": q, "a": a} if (q and a) else None


def _merge_additive(base, add):
    """기존 정책(base)에 보강(add)을 추가 병합(기존 보존). 변경된 최상위 키 목록 반환.
    faq/operating_agencies/sources 는 비중복 append, 그 외는 빈 칸만 채움."""
    changed = []
    if not isinstance(add, dict):
        return changed
    add = dict(add)
    if isinstance(add.get("faq"), list):
        ex = base.get("faq") if isinstance(base.get("faq"), list) else []
        seen = {_norm_txt(it) for it in ex if isinstance(it, dict)}
        merged = list(ex); n = 0
        for it in add["faq"]:
            qa = _as_qa(it)
            if qa and _norm_txt(qa) not in seen:
                seen.add(_norm_txt(qa)); merged.append(qa); n += 1
        if n:
            base["faq"] = merged; changed.append("faq")
        add.pop("faq", None)
    for k, keyfn in (("operating_agencies", lambda it: _norm_txt(it.get("agency") if isinstance(it, dict) else it)),
                     ("sources", lambda it: (it.get("url") if isinstance(it, dict) else _norm_txt(it)))):
        if isinstance(add.get(k), list):
            ex = base.get(k) if isinstance(base.get(k), list) else []
            seen = {keyfn(it) for it in ex}
            merged = list(ex); n = 0
            for it in add[k]:
                kk = keyfn(it)
                if kk and kk not in seen:
                    seen.add(kk); merged.append(it); n += 1
            if n:
                base[k] = merged; changed.append(k)
            add.pop(k, None)
    changed += _deep_fill(base, add)
    return list(dict.fromkeys(changed))


def _compact_policy(p):
    """gap 보강 프롬프트용 — 정책에서 판단·중복확인에 필요한 핵심 필드만 추려 입력을 경량화.
    (전체 JSON 임베드 시 프롬프트가 커져 grounding 응답이 느려지는 문제 회피)"""
    if not isinstance(p, dict):
        return {}
    keys = ["id", "title", "category", "benefit_type", "supported_amount", "eligibility",
            "operating_agencies", "how_to_use", "application", "validity",
            "exceptions_and_caveats", "contact"]
    out = {k: p.get(k) for k in keys if p.get(k) not in (None, "", [], {})}
    # faq 는 질문만(중복 회피 컨텍스트) — 답변 본문은 제외해 크기 절감
    faqs = p.get("faq")
    if isinstance(faqs, list) and faqs:
        out["faq_questions"] = [(_as_qa(it) or {}).get("q") for it in faqs if _as_qa(it)]
    return out


def _make_gap_staged(pid, member_qs, member_ids, gap_detail):
    """기존 정책 pid 의 누락 세부를 외부검색으로 보강해, 변경분이 있으면 staging 적재.
    직접 적용/등록 없음 — 기존 검토 큐에서 사람이 승인해야 반영."""
    if not GEMINI_API_KEY:
        return {"ok": False, "error": "GEMINI_API_KEY 없음"}
    existing = _load_existing_policy(pid)
    if not existing:
        return {"ok": False, "error": f"기존 정책 {pid} 없음"}
    prompt = (
        f"대한민국 장애인 지원 정책 '{existing.get('title')}'({pid})에 빠진 세부 정보를 보강합니다.\n"
        f"빠진 것으로 의심되는 세부: {gap_detail}\n"
        f"사용자가 답을 못 받은 질문: {member_qs}\n\n"
        "[기존 정책 요약]\n" + json.dumps(_compact_policy(existing), ensure_ascii=False) + "\n\n"
        "공식·신뢰 출처를 웹에서 찾아, 위 정책에 '추가되어야 할' 부분만 JSON 하나로 출력(설명·코드블록 없이). "
        "기존에 이미 있는 내용은 반복하지 말 것. 추측·창작 금지(확인 안 되면 비움).\n"
        "채울 수 있는 키: operating_agencies(추가 기관·업체. 각 항목은 객체 {agency:기관·업체명(필수), region, apply_channel, url, notes}), supported_amount{rate,amount,scope}, "
        "how_to_use{...}, application{where[{channel,method,url}],required_documents[],processing_period,fee}, "
        "validity, exceptions_and_caveats, contact, faq([{q,a}]), "
        "sources(각 항목 title·publisher·url + priority 는 primary/secondary/supplementary 중 하나, 실제 URL). "
        "확인 안 되는 키는 넣지 말 것."
    )
    raw = _gemini(prompt, grounding=True, max_tokens=8000, model=_model_for("gap"))
    if not raw.strip():
        return {"ok": False, "error": f"보강 응답 없음 — {_LAST_GEMINI_ERR or '외부검색 실패'}"}
    try:
        add = _parse_json(raw)
    except Exception as e:
        return {"ok": False, "error": f"보강 응답 파싱 실패: {e}"}
    if not isinstance(add, dict):
        return {"ok": False, "error": "보강 응답 형식 오류"}
    allowed = _schema_keys() or set(ENRICH_FIELDS)
    add = {k: v for k, v in add.items() if k in allowed}
    import copy as _copy
    updated = _copy.deepcopy(existing)
    changed = _merge_additive(updated, add)
    if not changed:
        return {"ok": False, "skipped": True, "error": "실제 추가될 내용 없음(오탐 가능)"}
    updated["last_verified"] = date.today().isoformat()
    try:
        import jsonschema
        schema = json.loads((_APP / "policy_db" / "schema.json").read_text(encoding="utf-8"))
        jsonschema.validate(updated, schema)
    except ImportError:
        pass
    except Exception as e:
        logger.warning("보강 스키마 검증 실패(%s): %s", pid, e)
        return {"ok": False, "error": f"스키마 검증 실패: {e}"}
    _STAGING_DIR.mkdir(parents=True, exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d%H%M%S")
    staged = _STAGING_DIR / f"{pid}_disc{ts}.staged.json"
    staged.write_text(json.dumps(updated, ensure_ascii=False, indent=2), encoding="utf-8")
    (_STAGING_DIR / f"{pid}_disc{ts}.disc.json").write_text(json.dumps({
        "source": "discovery_gap", "policy_id": pid, "gap_detail": gap_detail,
        "query_ids": member_ids, "cluster_queries": member_qs, "changed_fields": changed,
        "created_at": datetime.now().isoformat(timespec="seconds")},
        ensure_ascii=False, indent=2), encoding="utf-8")
    logger.info("보강 staged 적재: %s (변경 %s)", staged.name, changed)
    return {"ok": True, "policy_id": pid, "changed": changed, "staged": staged.name}


# ── 재보강 비동기 실행(상태를 후보 파일에 기록) — nginx 동기 타임아웃 우회 ──
def _set_enrich_status(cid, status):
    f = _cand_file(cid)
    if not f or not f.exists():
        return
    try:
        d = json.loads(f.read_text(encoding="utf-8"))
        d["enrich_status"] = status
        f.write_text(json.dumps(d, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception as e:
        logger.warning("enrich_status 기록 실패(%s): %s", cid, e)


def enrich_candidate_run(cid, draft_override=None):
    """백그라운드 러너 — enrich_candidate 를 돌리고 진행/결과 상태를 후보 파일에 남김.
    프론트는 후보 GET 으로 enrich_status 를 폴링(긴 동기요청/프록시 타임아웃 회피)."""
    now = datetime.now().isoformat(timespec="seconds")
    _set_enrich_status(cid, {"state": "running", "started_at": now})
    try:
        r = enrich_candidate(cid, draft_override)
        if r.get("ok"):
            _set_enrich_status(cid, {"state": "done", "at": datetime.now().isoformat(timespec="seconds"),
                                     "added_fields": r.get("added_fields"), "faq_total": r.get("faq_total")})
        else:
            _set_enrich_status(cid, {"state": "error", "at": datetime.now().isoformat(timespec="seconds"),
                                     "error": r.get("error")})
    except Exception as e:
        logger.exception("enrich 러너 실패(%s)", cid)
        _set_enrich_status(cid, {"state": "error", "error": str(e)})
