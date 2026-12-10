# admin_router.py
# 관리자 콘솔 검토 큐 API + 페이지 (v1-1)
#   GET  /admin                          관리자 페이지(HTML)
#   GET  /admin/api/staging              대기 정책 목록
#   GET  /admin/api/staging/{policy_id}  단일 정책 필드 diff/검토 정보
#   POST /admin/api/staging/{id}/apply   선택 필드 반영(+자동 ingest)
#   POST /admin/api/staging/{id}/reject  staging 폐기
#   POST /admin/api/discovery/candidate/{cid}/enrich  후보 핵심정보 보강(검토 전용)
import logging
import sys
from pathlib import Path

from fastapi import APIRouter, Body, Depends, HTTPException
from fastapi.responses import HTMLResponse
from datetime import datetime, timedelta, timezone
from typing import Optional
from sqlalchemy import select, desc, func as safunc

_PDB = Path(__file__).resolve().parent / "policy_db"
if str(_PDB) not in sys.path:
    sys.path.insert(0, str(_PDB))
from crawler import review_core as rc  # noqa: E402
from crawler import policy_core as pc  # noqa: E402
from crawler import target_sync as tsync  # noqa: E402
from database import AsyncSessionLocal, get_iitp_db, iitp_db_configured  # noqa: E402
import models  # noqa: E402
import scheduler as ops  # noqa: E402
import discovery_core as dc  # noqa: E402
from admin_auth import require_admin  # noqa: E402

# 이 라우터의 모든 경로(화면·API)는 관리자 확인을 거친다 — 경로마다 따로 달지 않아 빠뜨릴 수 없다.
router = APIRouter(tags=["admin"], dependencies=[Depends(require_admin)])
logger = logging.getLogger("admin_router")


def _check_policy_id(policy_id):
    """경로 파라미터의 정책 ID 형식을 확인한다. 틀리면 400.

    정책 ID 는 아래 계층에서 파일 glob 패턴·파일 이름·하위 프로세스 인자로 그대로 쓰인다.
    "*" 나 "../" 가 든 값이 거기까지 내려가지 않도록 진입점에서 거른다.
    """
    try:
        return pc.validate_policy_id(policy_id)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


def _targets_file_http_error(e):
    """크롤 타겟 파일을 읽지 못했을 때의 오류 응답(HTTPException)을 만든다.

    인자: e — target_sync.TargetsFileError.
    반환: 상태 500, detail={"ok": False, "error": 문구} 인 HTTPException(호출부가 raise 한다).
          detail 모양은 다른 관리 엔드포인트의 실패 응답({"ok": False, "error": ...})과 같아
          화면이 같은 방식으로 문구를 보여 줄 수 있다.

    잡지 않으면 본문 없는 500 이 되어 운영자가 원인(어느 파일이 깨졌는지)을 알 수 없다.
    상태 코드를 500 으로 두는 이유: 요청이 잘못된 것이 아니라 서버의 파일이 깨진 상태다.
    문구에는 파일 이름까지만 싣는다 — 파일을 열지 못한 경우(OSError) 원인 문구에 서버의
    전체 경로가 들어 있으므로 그때는 "<파일 이름> 을(를) 읽을 수 없음" 까지만 남긴다.
    내용 해석 실패(JSON 오류 위치 등)는 경로가 없어 그대로 싣는다. 전체 내용은 로그에 남긴다.
    """
    logger.error("크롤 타겟 파일 오류: %s", e)
    msg = str(e)
    if isinstance(e.__cause__, OSError):
        msg = msg.split(":", 1)[0]
    return HTTPException(status_code=500, detail={
        "ok": False,
        "error": "크롤 타겟 파일을 읽지 못했습니다 — %s. 파일 내용을 복구한 뒤 다시 시도하세요." % msg,
    })


def _reingest_job(ids):
    """백그라운드 재적재 스레드의 본체.

    rc.trigger_reingest 는 실패를 예외가 아닌 {"ok": False, "reingest_error": ...} 로
    돌려주고 로그를 남긴다. 그 밖의 예상하지 못한 예외도 여기서 잡아 로그에 남긴다 —
    스레드 안에서 잡지 않은 예외는 응답(이미 "running" 으로 나감)에 실리지 않으므로
    로그가 유일한 흔적이다.
    """
    try:
        r = rc.trigger_reingest(ids)
        if not r.get("ok"):
            logger.error("백그라운드 DB 재적재 실패(대상 %s): %s", ids, r.get("reingest_error"))
    except Exception:
        logger.exception("백그라운드 DB 재적재 중 예외(대상 %s)", ids)


def _reingest_bg(policy_ids):
    """DB 부분 재적재(임베딩 재생성)를 백그라운드 스레드로 실행 — 동기 응답의 nginx 타임아웃 회피."""
    ids = [i for i in (policy_ids or []) if i]
    if not ids:
        return
    import threading
    threading.Thread(target=_reingest_job, args=(ids,), daemon=True).start()


@router.get("/admin/api/staging")
def staging_list():
    return rc.list_pending()


@router.get("/admin/api/staging/{policy_id}")
def staging_review(policy_id: str):
    _check_policy_id(policy_id)
    r = rc.get_review(policy_id)
    if r.get("error"):
        raise HTTPException(status_code=404, detail=r["error"])
    return r


@router.post("/admin/api/staging/{policy_id}/apply")
def staging_apply(policy_id: str, payload: dict = Body(default={})):
    _check_policy_id(policy_id)
    want_reingest = bool(payload.get("reingest", True))
    # 파일 반영은 동기(빠름), DB 재적재(임베딩 재생성)는 느려 nginx 프록시 타임아웃(HTML 504)을
    # 유발 → 재적재는 백그라운드 스레드로 분리하고 즉시 응답.
    r = rc.apply_selected(
        policy_id,
        payload.get("selected_keys", []),
        reingest=False,
    )
    if not r.get("ok"):
        raise HTTPException(status_code=400, detail=r)
    if want_reingest:
        _reingest_bg([policy_id])
        r["reingested"] = "running"
    return r


@router.post("/admin/api/staging/{policy_id}/reject")
def staging_reject(policy_id: str):
    _check_policy_id(policy_id)
    r = rc.reject(policy_id)
    if not r.get("ok"):
        raise HTTPException(status_code=400, detail=r)
    ids = r.get("reopen_query_ids")
    if ids:
        try:
            r["reopened"] = dc._reopen_queries(ids)  # 발굴 보강 반려 → 원 질의 재분류 대기로
        except Exception:
            pass
    return r


@router.post("/admin/api/staging/{policy_id}/triage")
def staging_triage(policy_id: str, payload: dict = Body(default={})):
    _check_policy_id(policy_id)
    r = rc.set_triage(policy_id, priority=payload.get("priority"),
                      hold=payload.get("hold"), note=payload.get("note"))
    if not r.get("ok"):
        raise HTTPException(status_code=400, detail=r)
    return r


# ── 정책 관리 (CRUD + soft delete) ──
@router.get("/admin/api/policies")
def policies_list():
    return pc.list_policies()


# ⚠️ 이 정적 경로는 아래 /admin/api/policy/{policy_id} 보다 먼저 등록해야 한다.
#    FastAPI 는 등록 순서로 매칭하므로, 뒤에 두면 policy_id="crawl-coverage" 로
#    잡혀 항상 404 가 난다.
@router.get("/admin/api/policy/crawl-coverage")
def policy_crawl_coverage():
    """크롤 대상에 등록되지 않은 정책 목록 (#235)."""
    # 타겟 파일(기본·오버레이)이 깨져 있으면 등록 현황을 계산할 수 없다 → 원인을 담아 응답
    try:
        missing = tsync.unregistered_policies()
    except tsync.TargetsFileError as e:
        raise _targets_file_http_error(e)
    return {"unregistered": missing, "count": len(missing)}


@router.get("/admin/api/policy/{policy_id}")
def policy_get(policy_id: str):
    _check_policy_id(policy_id)
    r = pc.get_policy(policy_id)
    if r.get("error"):
        raise HTTPException(status_code=404, detail=r["error"])
    return r


@router.put("/admin/api/policy/{policy_id}")
def policy_update(policy_id: str, payload: dict = Body(...)):
    _check_policy_id(policy_id)
    r = pc.update_policy(policy_id, payload)
    if not r.get("ok"):
        raise HTTPException(status_code=400, detail=r)
    return r


@router.post("/admin/api/policy")
def policy_create(payload: dict = Body(...)):
    data = payload.get("data") or payload
    r = pc.create_policy(data, slug=payload.get("slug"))
    if not r.get("ok"):
        raise HTTPException(status_code=400, detail=r)
    return r


@router.post("/admin/api/policy/{policy_id}/deactivate")
def policy_deactivate(policy_id: str):
    _check_policy_id(policy_id)
    r = pc.deactivate(policy_id)
    if not r.get("ok"):
        raise HTTPException(status_code=400, detail=r)
    return r


@router.post("/admin/api/policy/{policy_id}/reactivate")
def policy_reactivate(policy_id: str):
    _check_policy_id(policy_id)
    r = pc.reactivate(policy_id)
    if not r.get("ok"):
        raise HTTPException(status_code=400, detail=r)
    return r


@router.post("/admin/api/policy/{policy_id}/crawl")
def policy_crawl(policy_id: str):
    _check_policy_id(policy_id)
    return ops.run_crawl_policy(policy_id)


@router.post("/admin/api/policy/{policy_id}/init-baseline")
def policy_init_baseline(policy_id: str):
    _check_policy_id(policy_id)
    return ops.run_init_baseline(policy_id)


# ── 크롤 대상 등록 (#235) ──
# 정책의 출처가 크롤 대상에 없으면 그 정책은 변경 감지를 받지 못한다.
@router.post("/admin/api/policy/{policy_id}/register-crawl")
def policy_register_crawl(policy_id: str):
    _check_policy_id(policy_id)
    d = pc.get_policy(policy_id)
    if d.get("error"):
        raise HTTPException(status_code=404, detail=d["error"])
    # 타겟 파일이 깨져 있으면 register_policy 는 아무것도 쓰지 않고 예외를 올린다
    # (깨진 파일 위에 새 타겟만 얹어 기존 등록을 잃지 않게). 그 사실을 원인과 함께 응답한다.
    try:
        r = tsync.register_policy(d)
    except tsync.TargetsFileError as e:
        raise _targets_file_http_error(e)
    if not r.get("ok"):
        raise HTTPException(status_code=400, detail=r)
    # 새로 등록한 출처는 비교 기준이 없어 첫 크롤에서 전부 변경으로 잡힌다 → baseline 확정
    # 출처 URL 이 바뀌어 갱신된 타겟(updated)도 옛 기준이 지워진 상태라 같은 처리가 필요하다.
    if r.get("added") or r.get("updated"):
        try:
            r["baseline"] = ops.run_init_baseline(policy_id)
        except Exception as e:
            r["baseline"] = {"started": False, "reason": str(e)}
    return r


# ── 미답변 질의 조회 (읽기 전용) ──
_FALLBACK_REASONS = ["low_similarity", "empty_result", "category_mismatch",
                     "explicit_no_info", "no_tool_call", "google_search",
                     "tool_error", "needs_input", "out_of_service_area",
                     "unknown"]
# 미답변 탭의 두 층(v1.41.0). 적재 자체는 그대로 두고 화면에서만 나눈다.
#   unanswered = 상담원이 답을 주지 못했거나 도구가 실패한 턴
#   candidate  = 답은 했지만 정책 DB 도구 없이(자기 지식·외부 검색) 답한 턴 — 발굴 후보
_TIER_REASONS = {
    "unanswered": ["low_similarity", "empty_result", "category_mismatch", "explicit_no_info",
                   "tool_error", "needs_input", "out_of_service_area", "unknown"],
    "candidate": ["no_tool_call", "google_search"],
}


def _reflect_status(user_query, processed_at, cand_idx, excluded=False):
    """반영 구분.

    reflected = 신규 후보로 분류됨 / excluded = 발굴에서 정책 무관으로 걸러짐
    reviewed  = 발굴 처리만 됨(후보 아님) / pending = 미처리
    """
    info = cand_idx.get(user_query)
    if info:
        return "reflected", info
    if excluded:
        return "excluded", None
    if processed_at is not None:
        return "reviewed", None
    return "pending", None


def _ser_unresolved(r, cand_idx=None):
    fr = r.fallback_reason
    cand_idx = cand_idx or {}
    dpa = getattr(r, "discovery_processed_at", None)
    exc = bool(getattr(r, "discovery_excluded", False))
    status, info = _reflect_status(r.user_query, dpa, cand_idx, exc)
    return {
        "id": r.id,
        "created_at": r.created_at.isoformat() if r.created_at else None,
        "user_query": r.user_query,
        "fallback_reason": getattr(fr, "value", str(fr)),
        "ai_final_answer": (r.ai_final_answer or "")[:600],
        "session_id": str(r.session_id),
        "intent_group_id": str(r.intent_group_id),
        "turn_in_group": r.turn_in_group,
        "embedded": r.embedded_at is not None,
        "has_grounding": bool(r.grounding_info),
        "discovery_processed_at": dpa.isoformat() if dpa else None,
        "deleted_at": r.deleted_at.isoformat() if getattr(r, "deleted_at", None) else None,
        "reflected": status,
        "candidate_id": (info or {}).get("candidate_id"),
        "candidate_status": (info or {}).get("status"),
        "candidate_topic": (info or {}).get("topic"),
    }


@router.get("/admin/api/unresolved/summary")
async def unresolved_summary():
    live = models.UnresolvedQuery.deleted_at.is_(None)   # 삭제(숨김)분은 집계에서 제외
    async with AsyncSessionLocal() as db:
        total = (await db.execute(
            select(safunc.count()).select_from(models.UnresolvedQuery).where(live)
        )).scalar_one()
        deleted = (await db.execute(
            select(safunc.count()).select_from(models.UnresolvedQuery)
            .where(models.UnresolvedQuery.deleted_at.isnot(None))
        )).scalar_one()
        rows = (await db.execute(
            select(models.UnresolvedQuery.fallback_reason, safunc.count())
            .where(live).group_by(models.UnresolvedQuery.fallback_reason)
        )).all()
        by = {getattr(k, "value", str(k)): v for k, v in rows}
        qrows = (await db.execute(
            select(models.UnresolvedQuery.user_query,
                   models.UnresolvedQuery.discovery_processed_at,
                   models.UnresolvedQuery.discovery_excluded).where(live)
        )).all()
    cand_idx = dc.candidate_query_index()
    by_reflected = {"reflected": 0, "excluded": 0, "reviewed": 0, "pending": 0}
    for uq, dpa, exc in qrows:
        st, _ = _reflect_status(uq, dpa, cand_idx, bool(exc))
        by_reflected[st] = by_reflected.get(st, 0) + 1
    by_tier = {t: sum(by.get(r, 0) for r in rs) for t, rs in _TIER_REASONS.items()}
    return {"total": total, "deleted": deleted, "by_reason": by,
            "reasons": _FALLBACK_REASONS, "by_reflected": by_reflected,
            "tiers": _TIER_REASONS, "by_tier": by_tier}


@router.get("/admin/api/unresolved")
async def unresolved_list(limit: int = 50, offset: int = 0,
                          fallback_reason: Optional[str] = None,
                          tier: Optional[str] = None,
                          days: Optional[int] = None,
                          include_deleted: bool = False):
    lim = min(max(limit, 1), 200)
    off = max(offset, 0)
    conds = []
    if not include_deleted:
        conds.append(models.UnresolvedQuery.deleted_at.is_(None))
    if tier:
        if tier not in _TIER_REASONS:
            raise HTTPException(status_code=400, detail=f"잘못된 tier: {tier}")
        conds.append(models.UnresolvedQuery.fallback_reason.in_(
            [models.FallbackReason(r) for r in _TIER_REASONS[tier]]))
    if fallback_reason:
        try:
            conds.append(models.UnresolvedQuery.fallback_reason == models.FallbackReason(fallback_reason))
        except ValueError:
            raise HTTPException(status_code=400, detail=f"잘못된 fallback_reason: {fallback_reason}")
    if days:
        conds.append(models.UnresolvedQuery.created_at >= datetime.now(timezone.utc) - timedelta(days=int(days)))
    async with AsyncSessionLocal() as db:
        base = select(models.UnresolvedQuery)
        if conds:
            base = base.where(*conds)
        total = (await db.execute(select(safunc.count()).select_from(base.subquery()))).scalar_one()
        rows = (await db.execute(
            base.order_by(desc(models.UnresolvedQuery.created_at)).limit(lim).offset(off)
        )).scalars().all()
    cand_idx = dc.candidate_query_index()
    return {"total": total, "count": len(rows), "limit": lim, "offset": off,
            "items": [_ser_unresolved(r, cand_idx) for r in rows]}


# ── 미답변 질의 삭제(숨김) / 복원 ──
#
# 물리 삭제하지 않는 이유: 신규 후보가 query_ids 로 원 질의를 참조한다.
# 행을 지우면 이미 승인된 후보의 근거가 끊기고 되돌릴 수 없다.
# deleted_at 만 찍어 목록·집계·발굴 대상에서 제외한다.
async def _set_deleted(ids: list, value):
    ids = [int(i) for i in (ids or [])][:500]
    if not ids:
        raise HTTPException(status_code=400, detail="ids 가 비어 있습니다")
    async with AsyncSessionLocal() as db:
        rows = (await db.execute(
            select(models.UnresolvedQuery).where(models.UnresolvedQuery.id.in_(ids))
        )).scalars().all()
        for r in rows:
            r.deleted_at = value
        await db.commit()
        return len(rows)


@router.post("/admin/api/unresolved/delete")
async def unresolved_delete(payload: dict = Body(...)):
    n = await _set_deleted(payload.get("ids"), datetime.now(timezone.utc))
    return {"ok": True, "deleted": n}


@router.post("/admin/api/unresolved/restore")
async def unresolved_restore(payload: dict = Body(...)):
    n = await _set_deleted(payload.get("ids"), None)
    return {"ok": True, "restored": n}


# ── 운영(크롤/백업 지금 실행 + 상태) ──
@router.get("/admin/api/ops/status")
def ops_status():
    return ops.get_status()


@router.post("/admin/api/ops/crawl/run")
def ops_crawl_run():
    return ops.run_crawl_now()


@router.post("/admin/api/ops/crawl/hashcheck")
def ops_crawl_hashcheck():
    return ops.run_crawl_hashcheck()


@router.post("/admin/api/ops/backup/run")
def ops_backup_run():
    return ops.run_backup_now()


@router.post("/admin/api/ops/init-baseline")
def ops_init_baseline(payload: dict = Body(default={})):
    # policy_id 는 선택값(없으면 전체). 주어졌으면 경로 파라미터와 같은 형식 검증을 거친다.
    if payload.get("policy_id"):
        _check_policy_id(payload.get("policy_id"))
    return ops.run_init_baseline(payload.get("policy_id"))


# ── 생성 모델 설정 (용도별 기본·차선·교차검증) ──
import model_router as _mr  # noqa: E402


@router.get("/admin/api/models")
def models_status():
    """모델 목록(키 설정 여부·오늘 사용량)과 용도별 현재 설정."""
    return _mr.describe()


@router.put("/admin/api/models/routing")
def models_routing_save(payload: dict = Body(default={})):
    """용도별 설정 저장 — {"roles": {"policy_update": {"primary","fallback":[...],"verifier"} | null}}.
    null 은 그 용도를 종전 동작(환경변수)으로 되돌린다."""
    roles = payload.get("roles")
    if not isinstance(roles, dict) or not roles:
        raise HTTPException(status_code=422, detail={"error": "roles 가 비어 있습니다."})
    unknown = [r for r in roles if r not in _mr.ROLES]
    if unknown:
        raise HTTPException(status_code=422, detail={"error": f"알 수 없는 용도: {', '.join(unknown)}"})
    try:
        _mr.save_routing(roles)
    except _mr.RouterError as e:
        raise HTTPException(status_code=422, detail={"error": str(e)})
    return _mr.describe()


@router.post("/admin/api/models/test")
def models_test(payload: dict = Body(default={})):
    """짧은 고정 문장으로 모델 하나를 호출해 응답 시간과 JSON 형식을 본다(호출 한도 1회 사용)."""
    mid = payload.get("model")
    if mid not in _mr.MODELS:
        raise HTTPException(status_code=422, detail={"error": "알 수 없는 모델"})
    return _mr.test_model(mid)


# ── 신규 발굴 (Phase 5 Track B) ──
@router.post("/admin/api/discovery/run")
def discovery_run():
    return ops.run_discovery_now()


@router.get("/admin/api/discovery/candidates")
def discovery_candidates():
    return dc.list_candidates()


@router.get("/admin/api/discovery/candidate/{cid}")
def discovery_candidate(cid: str):
    r = dc.get_candidate(cid)
    if r.get("error"):
        raise HTTPException(status_code=404, detail=r["error"])
    return r


@router.post("/admin/api/discovery/candidate/{cid}/reject")
def discovery_reject(cid: str):
    r = dc.set_status(cid, "rejected")
    if not r.get("ok"):
        raise HTTPException(status_code=400, detail=r)
    return r


@router.post("/admin/api/discovery/candidate/{cid}/approve")
def discovery_approve(cid: str, payload: dict = Body(default={})):
    cand = dc.get_candidate(cid)
    if cand.get("error"):
        raise HTTPException(status_code=404, detail=cand["error"])
    # 이미 승인된 후보의 재승인 차단 — 중복 정책 등록 방지
    if cand.get("status") == "approved":
        raise HTTPException(status_code=400, detail={
            "error": "이미 승인된 후보입니다 (중복 등록 방지)",
            "policy_id": cand.get("approved_policy_id")})
    # 관리자가 편집한 초안을 보내면 그걸 사용(저장도 갱신), 아니면 저장된 초안
    draft = payload.get("draft_item") or cand.get("draft_item")
    if not draft:
        raise HTTPException(status_code=400, detail={"error": "초안 없음 — 승인 불가"})
    # LLM 초안의 흔한 구조 불일치(문자열/enum)를 스키마 형태로 보정해 등록 검증 실패를 방지.
    draft = dc._coerce_schema_shapes(draft)
    # 파일 등록은 동기, DB 재적재는 느려 nginx 타임아웃 → 백그라운드로 분리.
    r = pc.create_policy(draft, slug=(draft.get("title") or "new"), reingest=False)
    if not r.get("ok"):
        raise HTTPException(status_code=400, detail=r)
    dc.set_status(cid, "approved", policy_id=r.get("policy_id"))
    _reingest_bg([r.get("policy_id")])
    return {"ok": True, "policy_id": r.get("policy_id"), "candidate": cid, "reingested": "running"}


@router.post("/admin/api/discovery/candidate/{cid}/enrich")
def discovery_enrich(cid: str, payload: dict = Body(default={})):
    """승인 전 후보 핵심 운영 정보 보강(외부검색). status 변경/등록 없음 — 검토 전용."""
    cand = dc.get_candidate(cid)
    if cand.get("error"):
        raise HTTPException(status_code=404, detail=cand["error"])
    if cand.get("status") == "approved":
        raise HTTPException(status_code=400, detail={"error": "이미 승인된 후보입니다 (보강 불가)"})
    import threading
    # 보강 grounding 은 수십~수백 초 → 동기 응답 시 nginx 프록시 타임아웃(HTML 504) 발생.
    # 백그라운드로 돌리고 즉시 반환, 프론트는 후보의 enrich_status 를 폴링.
    threading.Thread(target=dc.enrich_candidate_run,
                     args=(cid, payload.get("draft_item")), daemon=True).start()
    return {"ok": True, "state": "running"}


# ---------------------------------------------------------------------------
# 이동편의 데이터 조회 (이슈 #165) — iitp_db read-only
# 01 v1.1.0 테이블 + sys_ext_api_info 를 콘솔에서 확인. SELECT 전용.
# ---------------------------------------------------------------------------
from sqlalchemy import text as _sqltext  # noqa: E402
from sqlalchemy.ext.asyncio import AsyncSession as _AsyncSession  # noqa: E402

_MOBILITY_SOURCES = ("GBIS", "KORAIL_CONV", "KRNA_LIFT", "KOWSI_FACL", "TOUR_BF_API")

# 테이블 화이트리스트: key -> (표시명, count SQL, preview SQL)
_MOBILITY_TABLES = {
    "bus": (
        "버스 노선·배차 (tran_bus_route_info)",
        "SELECT count(*) FROM tran_bus_route_info WHERE del_yn='N'",
        "SELECT route_name, route_type_name, region_name, admin_name,"
        " start_station_name, end_station_name, peek_alloc, npeek_alloc,"
        " up_first_time, up_last_time, to_char(base_dt,'YYYY-MM-DD') AS base_dt"
        " FROM tran_bus_route_info WHERE del_yn='N'"
        " ORDER BY route_name LIMIT :limit",
    ),
    "station": (
        "역 편의 현황 (poi_station_access_status)",
        "SELECT count(*) FROM poi_station_access_status WHERE del_yn='N'",
        "SELECT stn_name, line_name, elevator_cnt, escalator_cnt,"
        " wheelchair_lift_cnt, dis_slope_yn, dis_toilet_yn, anyang_yn,"
        " to_char(base_dt,'YYYY-MM-DD') AS base_dt"
        " FROM poi_station_access_status WHERE del_yn='N'"
        " ORDER BY anyang_yn DESC, stn_name LIMIT :limit",
    ),
    "lift": (
        "휠체어리프트 상세 (poi_station_wheelchair_lift)",
        "SELECT count(*) FROM poi_station_wheelchair_lift WHERE del_yn='N'",
        "SELECT line_name, stn_name, mng_no, exit_no, detail_loc,"
        " start_floor, end_floor, to_char(base_dt,'YYYY-MM-DD') AS base_dt"
        " FROM poi_station_wheelchair_lift WHERE del_yn='N'"
        " ORDER BY line_name, stn_name, mng_no LIMIT :limit",
    ),
    "facility": (
        "건물 편의시설 (poi_facility_accessibility)",
        "SELECT count(*) FROM poi_facility_accessibility WHERE del_yn='N'",
        "SELECT facl_name, facl_type, addr, latitude, longitude,"
        " elevator_yn, dis_toilet_yn, dis_parking_yn,"
        " to_char(base_dt,'YYYY-MM-DD') AS base_dt"
        " FROM poi_facility_accessibility WHERE del_yn='N'"
        " ORDER BY facl_name LIMIT :limit",
    ),
    "tour": (
        "무장애 관광지 (poi_tour_bf_facility)",
        "SELECT count(*) FROM poi_tour_bf_facility WHERE del_yn='N'",
        "SELECT fclt_name, sido_code, toilet_yn, elevator_yn, parking_yn,"
        " slope_yn, wheelchair_rent_yn, audio_guide_yn, addr_road,"
        " to_char(base_dt,'YYYY-MM-DD') AS base_dt"
        " FROM poi_tour_bf_facility WHERE del_yn='N'"
        " ORDER BY fclt_id DESC LIMIT :limit",
    ),
}


@router.get("/admin/api/mobility/sources")
async def mobility_sources(db: _AsyncSession = Depends(get_iitp_db)):
    """소스별 연동 정보(sys_ext_api_info) + 대상 테이블 건수."""
    rows = (await db.execute(_sqltext(
        "SELECT ext_sys, if_name, to_char(latest_sync_time,'YYYY-MM-DD HH24:MI') AS latest_sync,"
        " coalesce(memo,'') AS memo, status"
        " FROM sys_ext_api_info WHERE del_yn='N' AND ext_sys = ANY(:src)"
        " ORDER BY ext_api_id"), {"src": list(_MOBILITY_SOURCES)})).mappings().all()
    counts = {}
    for key, (label, count_sql, _p) in _MOBILITY_TABLES.items():
        counts[key] = {
            "label": label,
            "count": (await db.execute(_sqltext(count_sql))).scalar() or 0,
        }
    anyang = (await db.execute(_sqltext(
        "SELECT count(*) FROM poi_station_access_status WHERE del_yn='N' AND anyang_yn='Y'"
    ))).scalar() or 0
    return {"configured": True, "sources": [dict(r) for r in rows],
            "tables": counts, "anyang_station_count": anyang}


@router.get("/admin/api/mobility/preview")
async def mobility_preview(table: str, limit: int = 50,
                           db: _AsyncSession = Depends(get_iitp_db)):
    """화이트리스트 테이블 미리보기 (read-only)."""
    if table not in _MOBILITY_TABLES:
        raise HTTPException(status_code=400, detail=f"unknown table: {table}")
    limit = max(1, min(int(limit), 200))
    label, _c, preview_sql = _MOBILITY_TABLES[table]
    result = await db.execute(_sqltext(preview_sql), {"limit": limit})
    cols = list(result.keys())
    rows = [list(r) for r in result.fetchall()]
    return {"label": label, "columns": cols, "rows": rows}


@router.get("/admin/api/mobility/status")
def mobility_status():
    """iitp_db 연결 설정 여부 (프론트 최초 진입용, DB 미접속에도 응답)."""
    return {"configured": iitp_db_configured()}


# ---------------------------------------------------------------------------
# 데이터 수집 배치 상태 · 이상 알림 설정 (v2.2.0) — iitp_db
# 08 수집 배치가 남기는 sys_batch_run_log 를 작업별로 보여 주고, 알림 수신 주소·사용 여부를 고친다.
# iitp_db 쓰기는 collect_ops.save_alert_config 의 sys_ops_setting 두 행으로만 한정한다.
# ---------------------------------------------------------------------------
import collect_ops as _co  # noqa: E402


@router.get("/admin/api/collect/status")
async def collect_status(db: _AsyncSession = Depends(get_iitp_db)):
    """작업별 최근 실행·연속 실패·알림 결과 + 현재 알림 설정. 표가 없으면 ready=false."""
    return await _co.collect_status(db)


@router.put("/admin/api/collect/alert-config")
async def collect_alert_config_save(payload: dict = Body(default={}),
                                    db: _AsyncSession = Depends(get_iitp_db)):
    """알림 설정 저장 — {"enabled": bool, "emails": "a@x, b@y" 또는 [..]}."""
    if not await _co.tables_ready(db):
        raise HTTPException(status_code=409, detail={"error": "수집 기록 표가 없습니다(DB v1.9.0 미적용)"})
    try:
        return await _co.save_alert_config(db, payload.get("enabled"), payload.get("emails"))
    except _co.AlertConfigError as e:
        raise HTTPException(status_code=422, detail={"error": str(e)})


@router.get("/admin", response_class=HTMLResponse)
def admin_page():
    html = (Path(__file__).resolve().parent / "static" / "admin.html").read_text(encoding="utf-8")
    return HTMLResponse(content=html)


# ─────────────────────────────────────────────────────────────
# 접근성 제보 검토 (v1.34.0) — 02 경로 API 패스스루.
# 자동화 수위: 경고는 접수 즉시 자동, 속성 변경(curb_cut 등)은 여기서 승인해야 반영된다.
# ─────────────────────────────────────────────────────────────
import route_client as _rc  # noqa: E402
from fastapi.responses import Response as _Resp  # noqa: E402
import photo_guard as _pg  # noqa: E402


@router.get("/admin/api/nav-reports")
async def nav_reports_list(status: str = "", limit: int = 100, offset: int = 0):
    return await _rc.list_access_reports(status, min(int(limit), 200), max(int(offset), 0))


@router.get("/admin/api/nav-reports/{report_id}/photo")
async def nav_reports_photo(report_id: int):
    """제보 사진 바이트 — 응답 형식은 경로 서비스가 준 값이 아니라 바이트 시그니처로 정한다.

    저장된 형식 값은 제보 시점의 입력에서 왔다(v2.24.0 이전 접수분은 검증 없이 저장됐다).
    그 값을 Content-Type 으로 쓰면 이미지가 아닌 바이트가 콘솔 오리진의 문서로 열릴 수 있다.
    그래서 허용 이미지(JPEG·PNG·WebP)로 판정된 경우만 그 형식으로 inline 응답하고, 나머지는
    application/octet-stream + attachment 로 내려받게만 한다. 어느 쪽이든 nosniff 와
    CSP(default-src 'none'; sandbox) 를 붙여 문서로 해석·실행될 여지를 없앤다(photo_guard).
    """
    data, _upstream_mime = await _rc.get_report_photo(report_id)   # 경로 서비스 형식 값은 쓰지 않는다
    if data is None:
        raise HTTPException(status_code=404, detail="사진이 없습니다")
    media_type, headers = _pg.photo_response_parts(data, report_id)
    return _Resp(content=data, media_type=media_type, headers=headers)


@router.delete("/admin/api/nav-reports/{report_id}")
async def nav_reports_delete(report_id: int):
    """제보 삭제 — 기각(reject)과 다르다. 기각은 기록을 남기고, 삭제는 기록째 지운다.

    오검·중복·시험 제보를 콘솔에서 정리하기 위한 것이며, 제보에서 자동 생성된
    경고 오버라이드도 02 경로 서비스에서 함께 삭제된다.
    """
    return await _rc.delete_access_report(report_id)


@router.post("/admin/api/nav-reports/{report_id}/review")
async def nav_reports_review(report_id: int, payload: dict = Body(default={})):
    action = payload.get("action")
    if action not in ("confirm", "reject", "apply"):
        raise HTTPException(status_code=422, detail="action 은 confirm | reject | apply")
    body = {"action": action, "note": payload.get("note")}
    if action == "apply":
        body["attr"] = payload.get("attr")
        body["value"] = payload.get("value")
        if payload.get("radius_m"):
            body["radius_m"] = float(payload["radius_m"])
    return await _rc.review_access_report(report_id, body)
