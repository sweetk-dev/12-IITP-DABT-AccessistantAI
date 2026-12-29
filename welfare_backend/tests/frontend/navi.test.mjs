/**
 * accessistant.html 런타임 검증 (jsdom)
 *
 * 구문 검사(node --check)만으로는 화면 전환·경로 렌더·스텝 진행 회귀를 잡지 못한다.
 * 실제 DOM 위에서 다음을 실행해 확인한다.
 *   1) 기능 플래그가 켜지면 '이동·관광' 진입점이 노출된다
 *   2) 무장애 관광지 목록이 카드로 렌더된다
 *   3) 관광지를 선택하면 경로 요약(거리·시간·최대경사·계단)이 표시된다
 *   4) 안내 시작 -> 턴바이턴 스텝 카드 + 음성 발화
 *   5) 다음 안내 지점에 근접하면 스텝이 자동 전환된다
 *   6) 상담 세션의 ui_action(show_route)으로 지도 화면이 열린다
 *   7) 답변 텍스트가 제목·항목·유의사항 카드로 파싱된다
 */
import { readFileSync } from "node:fs";
import { JSDOM } from "jsdom";
import assert from "node:assert/strict";

const HTML = readFileSync(new URL("../../static/accessistant.html", import.meta.url), "utf8");

const SPOTS = {
  status: "success",
  results: [
    { poi_id: "TBF-1", name: "테스트 무장애 공원", addr: "경기도 안양시 만안구 1",
      facilities: ["장애인 화장실", "엘리베이터", "경사로"], score: 0.9 },
    { poi_id: "TBF-2", name: "안양예술공원", addr: "경기도 안양시 만안구 2",
      facilities: ["경사로"], score: 0.5 },
  ],
};

const ROUTE = {
  status: "success",
  route_id: "r_test",
  ui_action: {
    action: "show_route",
    route: {
      route_id: "r_test",
      destination: { resolved_by: "facility_centroid",
                     note: "시설 대표 좌표 기준 — 건물 중심일 수 있으니 도착 후 출입구를 확인하세요" },
      fallback: { used: true, reason: "권장 경사를 만족하는 경로가 없어 6도까지 완화했습니다" },
      routes: [{
        summary: { total_distance_m: 320, duration_sec: 457, max_slope_deg: 3.6,
                   stairs_cnt: 0, crossing_cnt: 2, warnings: ["턱낮춤 없는 횡단보도 구간이 있습니다"] },
        geometry: [[37.3900, 126.9500], [37.3905, 126.9505], [37.3909, 126.9511]],
        steps: [
          { idx: 0, maneuver: "depart", instruction: "중앙로를 따라 120m 앞으로 이동합니다.",
            distance_m: 120, coord: [37.3900, 126.9500], warnings: [] },
          { idx: 1, maneuver: "crossing", instruction: "횡단보도를 건너 60m 이동합니다.",
            distance_m: 60, coord: [37.3905, 126.9505], warnings: ["턱낮춤 없음"] },
          { idx: 2, maneuver: "arrive", instruction: "목적지에 도착했습니다.",
            distance_m: 0, coord: [37.3909, 126.9511], warnings: [] },
        ],
      }],
    },
  },
};

const MMROUTE = {
  status: "success",
  route_id: "r_mm",
  mode_used: "walk_bus",
  mode_label: "도보+버스",
  ui_action: {
    action: "show_route",
    route: {
      route_id: "r_mm",
      destination: { resolved_by: "accessible_entrance", note: null },
      fallback: { used: false },
      routes: [{
        summary: { total_distance_m: 2400, duration_sec: 1500, walk_distance_m: 300,
                   max_slope_deg: 2.0, stairs_cnt: 0, crossing_cnt: 1,
                   eta_note: "소요시간은 정거장 수 기반 추정이며 차량 대기 시간은 포함되지 않습니다",
                   warnings: [] },
        geometry: [[37.3900, 126.9500], [37.3905, 126.9505], [37.3909, 126.9511]],
        steps: [
          { idx: 0, maneuver: "depart", instruction: "정류장까지 100m 이동합니다.",
            distance_m: 100, coord: [37.3900, 126.9500], link_type: "sidewalk", warnings: [] },
          { idx: 1, maneuver: "bus_board", instruction: "소방서 정류장에서 마을버스 2번 버스에 승차합니다 — 신성중 방면, 8개 정거장 이동",
            distance_m: 2000, coord: [37.3903, 126.9503], link_type: "bus", warnings: [] },
          { idx: 2, maneuver: "bus_alight", instruction: "아르테자이정문 정류장에서 하차합니다",
            distance_m: 0, coord: [37.3907, 126.9509], link_type: "bus", warnings: [] },
          { idx: 3, maneuver: "arrive", instruction: "목적지에 도착했습니다.",
            distance_m: 0, coord: [37.3909, 126.9511], link_type: null, warnings: [] },
        ],
        legs: [
          { kind: "walk", to_label: "소방서 정류장",
            summary: { total_distance_m: 100, duration_sec: 90 }, geometry: [] },
          { kind: "bus", route: { route_id: "241253001", name: "2", type: "마을버스", end_station: "신성중" },
            board: { name: "소방서", mobile_no: "09156", station_seq: 21 },
            alight: { name: "아르테자이정문", mobile_no: "09328", station_seq: 41 },
            stop_cnt: 8, warnings: ["저상버스 정차 여부는 보장되지 않습니다"], geometry: [] },
          { kind: "walk", to_label: "목적지",
            summary: { total_distance_m: 200, duration_sec: 180 }, geometry: [] },
        ],
      }],
    },
  },
};

const CONFIG = {
  kakao_js_key: "test-key",
  features: { route: true, tour: true },
  service_area: {
    region: "안양시",
    bbox: { min_lat: 37.357, min_lng: 126.8775, max_lat: 37.449, max_lng: 126.9819 },
    network_version: "anyang-osm-dem5-2026Q3",
  },
  map: { default_center: { lat: 37.3943, lng: 126.9568 }, default_level: 5 },
};

const levelOpts = [], dotRadii = [];   // 지도 확대 방식과 위치 표시 크기 (v2.38.1)
function fakeKakao() {
  const noop = () => {};
  class LatLng { constructor(a, b) { this.a = a; this.b = b; } }
  class Bounds { extend() {} }
  const mk = () => ({ setMap: noop, setPosition: noop });
  return {
    maps: {
      load: (cb) => cb(),
      Map: class {
        constructor() { this.__isMap = true; this.__level = 5; }
        getLevel() { return this.__level; }
        setLevel(lv, o) { this.__level = lv; levelOpts.push(o || null); zoomHandlers.forEach((cb) => cb()); }
        setBounds(b) { mapCalls.push(["setBounds", b]); }
        setCenter(c) { mapCalls.push(["setCenter", c]); }
        relayout() { mapCalls.push(["relayout"]); }
      },
      LatLng,
      LatLngBounds: Bounds,
      Marker: function () { return mk(); },
      Circle: function () { const m = mk(); m.setRadius = (r) => dotRadii.push(r); return m; },
      Polyline: function (o) { const m = mk(); m.opts = o; return m; },   // 연결선 검사용으로 옵션을 남긴다 (v2.12.0)
      CustomOverlay: class {
        constructor(o) { this.content = o.content; this.position = o.position; this.visible = false; overlays.push(this); }
        setMap(m) { this.visible = !!m; }
      },
      event: {
        addListener: (target, type, cb) => {
          if (!target || !target.__isMap) return;
          if (type === "click") mapClickHandlers.push(cb);
          if (type === "zoom_changed") zoomHandlers.push(cb);
        },
      },
    },
  };
}

const spoken = [];
const mapClickHandlers = [];
const mapCalls = [];
const zoomHandlers = [];
const overlays = [];
const results = [];
function check(name, fn) {
  try { fn(); results.push(["PASS", name]); }
  catch (e) { results.push(["FAIL", name + " — " + e.message]); }
}

const dom = new JSDOM(HTML, { runScripts: "dangerously", pretendToBeVisual: true, url: "https://example.test/navi" });
const { window } = dom;

// ── 외부 의존성 스텁 ──
let lastPlanQuery = null;
const fetchLog = [];
window.fetch = async (url) => {
  const u = String(url);
  fetchLog.push(u);
  if (u.includes("plan_accessible_route")) lastPlanQuery = u;
  const body = u.includes("/api/v1/config") ? CONFIG
    : u.includes("find_bf_tour_spots") ? SPOTS
    : u.includes("plan_accessible_route")
      ? (u.includes("mode=walk_bus") ? MMROUTE : ROUTE)
    : {};
  return { ok: true, json: async () => body };
};
let watchCb = null;
window.navigator.geolocation = {
  watchPosition: (ok) => { watchCb = ok; return 1; },
  clearWatch: () => {},
};
window.SpeechSynthesisUtterance = function (t) { this.text = t; };
window.speechSynthesis = {
  cancel: () => {},
  speak: (u) => { spoken.push(u.text); if (u.onend) u.onend(); },
};
window.kakao = fakeKakao();
// 카카오 SDK <script> 는 jsdom 이 로드하지 않으므로 onload 를 직접 발화시킨다
const origAppend = window.document.head.appendChild.bind(window.document.head);
window.document.head.appendChild = (el) => {
  const r = origAppend(el);
  if (el.tagName === "SCRIPT" && String(el.src).includes("dapi.kakao.com") && el.onload) {
    setTimeout(() => el.onload(), 0);
  }
  return r;
};

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

await sleep(50);
window.document.dispatchEvent(new window.Event("DOMContentLoaded"));
await sleep(120);

const $ = (id) => window.document.getElementById(id);

// 1) 진입점 노출
check("기능 플래그 ON -> '이동·관광' 모드 버튼 노출", () => {
  assert.equal($("modeNaviBtn").style.display, "");
});

// 위치 확보
watchCb({ coords: { latitude: 37.3900, longitude: 126.9500 } });
await sleep(20);
check("현재 위치 확인 상태 표시", () => {
  assert.match($("naviStatus").textContent, /현재 위치를 확인했습니다/);
});

// 1-b) 서비스 지역 밖 -> 안내 + 지도에서 출발지 지정
watchCb({ coords: { latitude: 37.5665, longitude: 126.9780 } });   // 서울시청
await sleep(20);
check("서비스 지역 밖이면 출발지 지정을 안내", () => {
  assert.match($("naviStatus").textContent, /안양시 지역만 안내합니다/);
  assert.match($("naviStatus").textContent, /지도를 눌러 출발지를 지정/);
});

window.NAVI.openNavi();
await sleep(30);
check("첫 진입: 장애유형 선택 게이트 표시 (목록 미로드)", () => {
  assert.ok($("naviTypeGo"), "'관광지 보기' 버튼 없음");
  assert.equal(window.document.querySelectorAll("#naviFilters .chip").length, 4);
  assert.equal($("naviSpots"), null, "게이트 전에 목록이 로드됨");
});
check("게이트: 기본 선택 = 지체장애", () => {
  const on = [...window.document.querySelectorAll('#naviFilters .chip[aria-pressed="true"]')];
  assert.equal(on.length, 1);
  assert.equal(on[0].getAttribute("data-dis"), "지체장애");
});
check("장애 유형 칩 4개와 '관광지 보기' 버튼이 같은 한 줄에 있다", () => {
  const row = $("naviFilters");
  assert.ok(row.classList.contains("typerow"), "한 줄 레이아웃 클래스(typerow)가 없음");
  assert.equal(row.querySelectorAll("button.chip").length, 4, "유형 칩이 4개가 아님");
  assert.ok(row.querySelector("#naviTypeGo"), "'관광지 보기' 버튼이 같은 줄에 없음");
  assert.equal(row.children.length, 5, "한 줄에 5개가 아님");
});
check("라벨을 두 줄로 접어도 읽히는 이름은 원래 문구 그대로", () => {
  const row = $("naviFilters");
  const labels = [...row.querySelectorAll("button.chip")].map((b) => b.getAttribute("aria-label"));
  assert.deepEqual(labels, ["지체장애", "시각장애", "청각장애", "영유아 동반"]);
  assert.equal(row.querySelector("#naviTypeGo").getAttribute("aria-label"), "이 유형으로 관광지 보기");
});
$("naviTypeGo").dispatchEvent(new window.Event("click"));
await sleep(60);
check("유형 확인 후 목록 로드 + 지역 밖 안내가 목록 패널에도 표시", () => {
  assert.ok($("naviSpots"), "목록 미로드");
  assert.match($("naviSheetBody").textContent, /현재 위치가 안양시 밖입니다/);
});
check("목록 화면에도 유형 칩 유지 (변경 가능)", () => {
  assert.equal(window.document.querySelectorAll("#naviFilters .chip").length, 4);
  assert.ok($("naviFilters").classList.contains("typerow"), "목록 화면 칩이 한 줄 레이아웃이 아님");
});

// 1-c) 범위 밖 안내 — 문장만이 아니라 다음에 할 동작을 함께 준다
check("범위 밖 배너에 '지도에서 출발지 지정' 조치 버튼", () => {
  const note = window.document.querySelector("#naviSheetBody .navi-note");
  assert.ok(note, "배너 없음");
  assert.match(note.querySelector(".navi-note__t").textContent, /현재 위치가 안양시 밖입니다/);
  assert.ok($("naviPickOrigin"), "'지도에서 출발지 지정' 버튼 없음");
});
check("이동경로 안내에서는 범위 밖 배너에 '정책 상담으로 돌아가기' 버튼을 만들지 않는다", () => {
  // 이 제품에는 화면 탭이 없다 — 상담(채팅) 화면으로 넘어가면 길안내 화면으로 돌아올 수 없다
  const note = window.document.querySelector("#naviSheetBody .navi-note");
  assert.equal($("naviBackToChat"), null, "'정책 상담으로 돌아가기' 버튼이 있음");
  assert.equal(note.querySelectorAll("button").length, 1, "배너의 버튼이 1개가 아님");
  assert.ok(!/정책 상담으로 돌아가기/.test(note.textContent));
});
check("범위 밖 상태 표시는 경고 색으로 구분", () => {
  assert.ok($("naviStatus").classList.contains("navi-status--warn"), "경고 표시 미적용");
});
check("범위 밖 배너의 버튼을 눌러도 길안내 화면에 머문다", () => {
  window.document.querySelectorAll("#naviSheetBody .navi-note button").forEach((b) => b.dispatchEvent(new window.Event("click")));
  assert.ok($("view-navi").classList.contains("active"), "길안내 화면을 떠남");
  assert.ok(!$("view-chat").classList.contains("active"), "상담 화면으로 넘어감");
});
check("'지도에서 출발지 지정'은 지도를 넓히되 손잡이로 되돌릴 수 있어야 한다", () => {
  $("naviPickOrigin").dispatchEvent(new window.Event("click"));
  assert.ok($("naviSheet").classList.contains("collapsed"), "지도를 넓히지 않음");
  assert.equal($("naviGripLabel").textContent, "목록 펼치기");
  $("naviGrip").dispatchEvent(new window.MouseEvent("pointerdown", { clientY: 700, bubbles: true }));
  $("naviGrip").dispatchEvent(new window.MouseEvent("pointerup", { clientY: 700, bubbles: true }));
  assert.ok(!$("naviSheet").classList.contains("collapsed"), "손잡이로 다시 펼쳐지지 않음");
});

check("지도 클릭 핸들러 등록됨", () => assert.ok(mapClickHandlers.length >= 1));

check("서비스 지역 밖에서 지도를 현위치(서울)로 옮기지 않음", () => {
  // 현위치로 중심을 잡으면 안양 관광지 핀이 화면 밖으로 나가 아무것도 못 한다.
  const centers = mapCalls.filter((c) => c[0] === "setCenter").map((c) => c[1]);
  const seoul = centers.filter((c) => c && Math.abs(c.a - 37.5665) < 0.01);
  assert.equal(seoul.length, 0, "서울로 중심 이동함");
});
mapClickHandlers[0]({ latLng: { getLat: () => 37.3943, getLng: () => 126.9568 } });  // 안양시청
await sleep(30);
check("지도 클릭으로 출발지 지정", () => {
  assert.match($("naviStatus").textContent, /출발지를 지정했습니다/);
  assert.match($("naviSheetBody").textContent, /지도에서 지정한 출발지에서 안내합니다/);
});

check("지역 밖 지점은 출발지로 거부", () => {
  mapClickHandlers[0]({ latLng: { getLat: () => 37.5665, getLng: () => 126.9780 } });
  assert.match($("naviStatus").textContent, /출발지는 안양시 안에서 선택해 주세요/);
});

// 현재 위치를 안양 안으로 되돌린 뒤 이후 시나리오 진행
watchCb({ coords: { latitude: 37.3900, longitude: 126.9500 } });
await sleep(20);

// 2) 관광지 목록
window.NAVI.openNavi();
await sleep(60);
check("무장애 관광지 목록 렌더", () => {
  const spots = window.document.querySelectorAll("#naviSpots .spot");
  assert.equal(spots.length, 2);
  assert.match(spots[0].textContent, /테스트 무장애 공원/);
  assert.match(spots[0].textContent, /엘리베이터/);
});
check("이동·관광 화면 활성화", () => {
  assert.ok($("view-navi").classList.contains("active"));
});

check("지도 로드 성공 시 폴백 오버레이가 숨겨짐", () => {
  // hidden 속성만으로는 부족하다 — CSS 클래스(display:flex)가 명시도에서 이기면
  // 지도가 정상으로 떠도 '불러오지 못했습니다' 오버레이가 계속 덮는다.
  assert.equal($("naviMapFallback").hidden, true);
  const css = window.document.querySelector("style").textContent;
  assert.match(css, /\.map-fallback\[hidden\]\s*\{\s*display:\s*none/);
});

// 3) 관광지 선택 -> 출발/도착 팝업 -> 경로 요약 (#196: 즉시 경로 대신 팝업)
const choiceBtn = (re) =>
  [...window.document.querySelectorAll(".spot-choice__btn")].find((b) => re.test(b.textContent));
window.document.querySelectorAll("#naviSpots .spot")[0].dispatchEvent(new window.Event("click"));
await sleep(20);
check("목록 선택 -> 출발지/도착지 선택 팝업 표시", () => {
  assert.ok(window.document.querySelector(".spot-choice"), "팝업 없음");
  assert.match(window.document.querySelector(".spot-choice__nm").textContent, /테스트 무장애 공원/);
  assert.ok(choiceBtn(/여기로 가기/), "도착지 버튼 없음");
  assert.ok(choiceBtn(/여기서 출발/), "출발지 버튼 없음");
});
choiceBtn(/여기로 가기/).dispatchEvent(new window.Event("click"));
await sleep(80);
check("경로 요약(거리·시간·최대경사·계단) 표시", () => {
  const t = $("naviSheetBody").textContent;
  assert.match(t, /320m/);
  assert.match(t, /8분/);          // 457초 -> 8분
  assert.match(t, /3\.6°/);
  assert.match(t, /0곳/);
});
check("경고·제약 완화 사유를 사용자에게 고지", () => {
  const t = $("naviSheetBody").textContent;
  assert.match(t, /턱낮춤 없는 횡단보도/);
  assert.match(t, /6도까지 완화/);
});

check("도착 지점 해석 근거 고지 (건물 중심 과신 방지)", () => {
  assert.match($("naviSheetBody").textContent, /도착 지점: 시설 대표 좌표 기준/);
});

check("지정한 출발지가 경로 요청에 사용됨", () => {
  const q = lastPlanQuery || "";
  assert.match(q, /origin_lat=37\.3943/);
  assert.match(q, /origin_lng=126\.9568/);
});

// 3-b) 이동 방식 카드 + 멀티모달 렌더 (#251)
check("이동 방식 카드 5개(도보+지하철 포함, v1.48.0) — 기본 '추천' 선택", () => {
  const cards = [...window.document.querySelectorAll(".mode-cards button")];
  assert.equal(cards.length, 5);
  assert.deepEqual(cards.map((b) => b.getAttribute("data-mode")), ["auto", "walk", "walk_subway", "walk_bus", "walk_bus_subway"]);
  assert.equal(cards[0].getAttribute("aria-pressed"), "true");
  assert.match(cards[0].textContent, /추천/);
});
const busCard = [...window.document.querySelectorAll(".mode-cards button")]
  .find((b) => b.getAttribute("data-mode") === "walk_bus");
busCard.dispatchEvent(new window.Event("click"));
await sleep(60);
check("'도보+버스' 카드 선택 → mode 파라미터로 재요청", () => {
  assert.match(lastPlanQuery || "", /mode=walk_bus/);
});
check("멀티모달 legs 렌더 — 버스 승차 카드·방면·저상 고지", () => {
  const card = window.document.querySelector(".leg-card");
  assert.ok(card, "버스 leg 카드 없음");
  assert.match(card.textContent, /마을버스 2번/);
  assert.match(card.textContent, /신성중 방면/);
  assert.match(card.textContent, /8개 정거장/);
  assert.match(card.textContent, /저상버스 정차는 보장되지 않습니다/);
});
check("멀티모달 요약 — 추정 표기 + 도보 거리 분리", () => {
  const t = $("naviSheetBody").textContent;
  assert.match(t, /예상 시간\(추정\)/);
  assert.match(t, /추정이며 차량 대기 시간은 포함되지 않습니다/);
});
// 이후 시나리오는 도보 경로 기준 — '추천' 카드로 복귀(도보 응답 재수신)
[...window.document.querySelectorAll(".mode-cards button")]
  .find((b) => b.getAttribute("data-mode") === "auto")
  .dispatchEvent(new window.Event("click"));
await sleep(60);
check("'추천' 복귀 시 mode 파라미터 없이 재요청", () => {
  assert.doesNotMatch(lastPlanQuery || "", /mode=walk_bus/);
});

// 4) 안내 시작 -> 스텝 + 음성
const startBtn = [...$("naviSheetBody").querySelectorAll("button")].find((b) => b.textContent === "안내 시작");
check("'안내 시작' 버튼 존재", () => assert.ok(startBtn));
check("경로 표시 직후: 시트 맨 위에 안내시작·취소, 신고·긴급·기준 배지는 숨김 (v2.22.0)", () => {
  const acts = $("routeActs");
  assert.ok(acts, "맨 위 버튼 줄 없음");
  assert.equal(acts.previousElementSibling.className, "rhead", "제목 줄 바로 아래가 아님");
  assert.equal($("naviGoBtn").textContent, "안내 시작"); assert.equal($("naviCancelBtn").textContent, "취소");
  assert.ok($("view-navi").classList.contains("route-ready"), "route-ready 아님");
  assert.ok(![...$("naviSheetBody").querySelectorAll("button")].some((b) => b.textContent === "목록으로"), "'목록으로' 버튼이 남아 있음");
});
// ── 이동 중 대화 (#248): 가짜 WS 로 nav_state 송신 관찰 ──
const wsSent = [];
const fakeWs = { readyState: 1, send: (s) => wsSent.push(JSON.parse(s)) };
window.NAVI.attachWs(fakeWs);
check("세션 연결 시 이동 중 질문바 노출", () => {
  assert.equal($("naviAskwrap").hidden, false, "질문바가 숨겨져 있음");
  assert.ok($("naviTextInput"), "질문 입력창 없음");
  assert.ok($("naviMicState"), "마이크 상태 표시 없음");
});
startBtn.dispatchEvent(new window.Event("click"));
await sleep(30);
check("안내를 시작하면 신고·긴급 버튼 복귀 (v2.22.0)", () => assert.ok(!$("view-navi").classList.contains("route-ready")));
check("첫 턴바이턴 스텝 카드 + 음성 발화", () => {
  const card = window.document.querySelector(".step-now .ins");
  assert.match(card.textContent, /중앙로를 따라 120m/);
  assert.equal(spoken.at(-1), "중앙로를 따라 120m 앞으로 이동합니다.");
  assert.equal(window.document.querySelector(".step-now").getAttribute("aria-live"), "assertive");
});
check("다음 방향 띠·전체 경로 바 표시 (v2.21.0)", () => {
  assert.equal($("mvBanner").hidden, false, "방향 띠가 숨겨져 있음");
  assert.equal($("routeBar").hidden, false, "경로 바가 숨겨져 있음");
  assert.ok($("mvArrow").querySelector(".mv-emoji"), "다음 안내(횡단보도)는 그림 문자 표식이어야 함");
  assert.match($("mvIns").textContent, /횡단보도/);
  assert.match($("mvDist").textContent, /m$/);
  assert.match($("mvRemain").textContent, /남은 거리/);
  assert.ok($("rbMe"), "내 위치 표식 없음");
  assert.ok($("rbMe").classList.contains("pb-electric"), "기본 전동 기준 아이콘이 아님");
  assert.ok($("rbMe").querySelector("svg"), "휠체어 아이콘 없음");
  const marks = [...$("rbTrack").querySelectorAll(".rb-mark")].map((m) => m.getAttribute("data-ic"));
  assert.ok(marks.includes("curb"), "턱낮춤 없는 횡단보도는 턱 표식이어야 함: " + marks.join(","));   // 같은 지점의 횡단보도 표식보다 턱이 우선
  assert.ok($("mvBanner").compareDocumentPosition($("naviMap")) & window.Node.DOCUMENT_POSITION_FOLLOWING, "띠가 지도 앞(위)에 있지 않음");
});

// 5) 다음 지점 근접 -> 스텝 자동 전환
watchCb({ coords: { latitude: 37.39051, longitude: 126.95051 } });
await sleep(30);
check("다음 안내 지점 근접 시 스텝 자동 전환 — 앞 안내는 끊지 않고 큐에 이어진다 (v1.43.0)", () => {
  const card = window.document.querySelector(".step-now .ins");
  assert.match(card.textContent, /횡단보도를 건너/);
  assert.equal(spoken.at(-1), "중앙로를 따라 120m 앞으로 이동합니다.", "앞 안내가 잘렸다");
  assert.equal(window.NAVI._internals().speakBusy(), true, "다음 안내가 대기 중이어야 한다");
});
// 앞 안내의 최소 보장 시간(추정 길이의 60%)이 지나면 대기하던 스텝 안내가 이어진다
for (let i = 0; i < 60 && spoken.at(-1) !== "횡단보도를 건너 60m 이동합니다."; i++) await sleep(50);
window.show("view-navi");   // 이 대기 중 스플래시 1.5초 자동 전환이 뷰를 빼앗을 수 있다 — 되돌린다
check("앞 안내가 끝난 뒤 다음 스텝 안내 재발화", () => {
  const card = window.document.querySelector(".step-now .ins");
  assert.equal(spoken.at(-1), "횡단보도를 건너 60m 이동합니다.");
  assert.match(window.document.querySelector(".step-now .wr").textContent, /턱낮춤 없음/);
});
check("스텝 전환 뒤 방향 띠는 도착 표식, 진행 바가 채워짐 (v2.21.0)", () => {
  assert.match($("mvIns").textContent, /도착/);
  assert.ok($("mvArrow").querySelector('[data-ic="arrive"]'), "도착 기호가 아님");
  assert.ok(parseFloat($("rbFill").style.height) > 0, "진행 바가 채워지지 않음: " + $("rbFill").style.height);
  assert.equal($("rbMe").style.bottom, $("rbFill").style.height, "내 위치 표식이 채움 높이와 다름");
});

// 5-b) 이동 중 대화 (#248) — nav_state 송신·답변 스트립·안내 복귀
check("안내 시작·진행이 nav_state 로 세션에 전달", () => {
  const nav = wsSent.filter((m) => m.type === "nav_state");
  assert.ok(nav.length >= 2, "nav_state 미송신");
  const started = nav.find((m) => m.guiding && m.step_idx === 0);
  assert.ok(started, "안내 시작 nav_state 없음");
  assert.equal(started.route_id, "r_test");
  assert.equal(started.total_steps, 3);
  assert.match(started.current, /중앙로를 따라 120m/);
  const last = nav.at(-1);
  assert.equal(last.step_idx, 1, "스텝 전환이 nav_state 에 반영 안 됨");
  assert.match(last.current, /횡단보도를 건너/);
  assert.match(String(last.next), /목적지에 도착/);
});
check("상담원 답변 텍스트가 지도 화면 스트립에 표시", () => {
  window.NAVI.onAiText("2번 마을버스는 ");
  window.NAVI.onAiText("순번으로 방면을 구분해요.");
  const el = $("naviAnswer");
  assert.equal(el.hidden, false);
  assert.match(el.textContent, /순번으로 방면을 구분해요/);
});
check("턴 종료 후 다음 답변은 스트립을 새로 시작", () => {
  window.NAVI.onAiTurnComplete();
  window.NAVI.onAiText("새 답변입니다.");
  assert.equal($("naviAnswer").textContent, "새 답변입니다.");
});
check("길안내 TTS barge-in: bargeStop 이 발화를 즉시 중단", () => {
  window.__NAVI_SPEAKING = true;
  window.NAVI.bargeStop();
  assert.equal(window.__NAVI_SPEAKING, false, "발화가 멈추지 않음");
});
// 답변이 끝나면(턴 종료 + 음성 없음) 직전 안내 문장으로 복귀한다.
// 스플래시의 1.5초 자동 전환(show("view-mode"))이 이 대기 중에 뒤늦게 발화해
// navi 뷰를 빼앗으면 복귀가 (의도대로) 억제되므로, 타이머 경과 후 뷰를 되돌린다.
await sleep(1600);
window.show("view-navi");
window.NAVI.onAiTurnComplete();
await sleep(2400);
check("답변 종료 후 직전 안내 문장 자동 복귀", () => {
  assert.match(spoken.at(-1), /^안내를 이어갈게요\. 횡단보도를 건너/);
});
// v2.8.0 — 발화 감지로 끊겼는데 상담원 답이 없으면(주변 소리) "안내를 이어갈게요" 없이 끊긴 문장만 다시 읽는다 (#359)
{
  window.__NAVI_SPEAKING = true;
  const nB = spoken.length;
  window.NAVI.bargeStop();
  await sleep(3600);
  check("소리로 끊긴 안내는 '안내를 이어갈게요' 없이 3초 안팎에 다시 읽는다 (#359)", () => {
    const s = spoken.slice(nB);
    assert.ok(s.length >= 1, "복귀 발화 없음");
    assert.match(s.at(-1), /^횡단보도를 건너/);
  });
}
check("상단 종료 버튼 — 안내 중엔 '안내 종료', 누르면 안내만 종료·버튼은 계속 활성 (v1.35.0)", () => {
  const eb = $("naviEndBtn");
  assert.ok(eb, "종료 버튼 없음");
  assert.equal(eb.disabled, false, "안내 중인데 비활성");
  assert.equal(eb.textContent, "안내 종료");
  eb.dispatchEvent(new window.Event("click"));
  // v2.0.3: 안내 중에는 먼저 묻는다 — 확인을 눌러야 끝난다
  assert.equal($("naviEndModal").hidden, false, "안내 종료에 확인 창이 뜨지 않음");
  assert.ok(window.NAVI.isBusy(), "확인 전에 안내가 끝났다");
  $("naviEndConfirmBtn").dispatchEvent(new window.Event("click"));
  assert.ok($("naviSpots"), "종료 후 목록 패널로 복귀하지 않음");
  assert.equal(eb.disabled, false, "종료 후 비활성 — 항시 활성이어야 함");
  assert.equal(eb.textContent, "초기화", "안내 종료 후엔 초기화 모드여야 함");
});
check("안내 종료는 지도의 경로와 도착지까지 지운다 (v2.0.2)", () => {
  assert.equal(window.NAVI._internals().routeLines().length, 0, "경로선이 남아 있음");
  assert.equal(window.NAVI._internals().tripDest(), null, "도착지가 남아 있음");
});
// 뒤 검증(도착지가 정해진 상태의 지도 조작)을 위해 같은 도착지로 경로만 다시 만든다
{
  await sleep(120);
  window.document.querySelectorAll("#naviSpots .spot")[0].dispatchEvent(new window.Event("click"));
  await sleep(20);
  const again = [...window.document.querySelectorAll(".spot-choice__btn")].find((b) => /여기로 가기/.test(b.textContent));
  if (again) again.dispatchEvent(new window.Event("click"));
  await sleep(80);
}
check("음성안내 토글은 스텝 카드로 이동 (상단 토글 제거)", () => {
  assert.equal(window.document.getElementById("naviVoiceBtn"), null);
  assert.match(HTML, /음성 끄기/);
});
check("상담원 답변 스트립은 4줄 제한(내 말 1줄 + 답 3줄, v2.16.0)", () => {
  assert.match(HTML, /\.navi-answer\{max-height:5\.6em/);
});
check("세션 미연결 상태의 텍스트 질문은 안내문으로 거절", () => {
  $("naviTextInput").value = "지금 어디로 가요?";
  $("naviSendBtn").dispatchEvent(new window.Event("click"));
  assert.match($("naviStatus").textContent, /상담 세션이 아직 연결되지 않았습니다/);
});
check("마이크 게이트 barge-in 배선 존재 (소스 레벨 가드)", () => {
  assert.match(HTML, /naviBargeHit\(m\.rms \|\| 0, m\.vz\)/);   // v1.45.0 창 판정 · v2.8.0 이어마이크여도 기준을 낮추지 않는다(#359) · v2.33.2 유성음 정도
  assert.match(HTML, /NAVI\.bargeStop/);
  assert.doesNotMatch(HTML, /if \(window\.__NAVI_SPEAKING\) return;   \/\/ 길안내 음성 발화 중에도 동일하게 차단/);
});

// 6) 상담 세션 ui_action -> 자동 전환 없이 데이터 준비 + 이동 버튼 (#213)
const uiAct = window.NAVI.onUiAction({ type: "ui_action", action: "show_route", payload: ROUTE.ui_action });
await sleep(20);
check("ui_action(show_route): 자동 전환 없이 라벨 반환 + 경로 데이터 준비", () => {
  assert.ok(uiAct && /경로 보기/.test(uiAct.label), "라벨 없음");
  assert.match($("naviSheetBody").textContent, /320m/);   // 시트에는 미리 렌더됨
});
const uiAct2 = window.NAVI.onUiAction({ type: "ui_action", action: "show_tour_spots",
  payload: { items: SPOTS.results } });
check("ui_action(show_tour_spots): 목록 준비 + 개수 포함 라벨", () => {
  assert.ok(uiAct2 && /관광지 보기/.test(uiAct2.label));
  assert.match(uiAct2.label, /2곳/);
});
window.NAVI.showPreparedView();
await sleep(30);
check("버튼(showPreparedView) 선택 시에만 지도 화면 전환", () => {
  assert.ok($("view-navi").classList.contains("active"));
});
// 음성 명령 화면 이동 (#215): open_navi ui_action -> 버튼 없이 즉시 전환
const uiAct3 = window.NAVI.onUiAction({ type: "ui_action", action: "open_navi", payload: {} });
await sleep(30);
check("ui_action(open_navi): 음성 요청 시 즉시 화면 전환 + 버튼 라벨 없음", () => {
  assert.equal(uiAct3, null, "이동 버튼이 뜨면 안 됨");
  assert.ok($("view-navi").classList.contains("active"));
});

// 7) 답변 카드 렌더러
const target = window.document.createElement("div");
window.renderAnswerCard(target, [
  "장애인 지하철 요금은 **전액 면제**입니다.",
  "",
  "## 필요 서류",
  "- 복지카드",
  "- 신분증",
  "※ 동반 보호자 1인까지 함께 면제됩니다.",
].join("\n"), { title: "지하철 요금 감면" });
check("답변 카드: 제목·강조·체크항목·유의사항 파싱", () => {
  assert.equal(target.querySelector(".c-title").textContent, "지하철 요금 감면");
  assert.equal(target.querySelector("mark").textContent, "전액 면제");
  assert.equal(target.querySelector(".c-sub").textContent, "필요 서류");
  assert.equal(target.querySelectorAll("li").length, 2);
  assert.match(target.querySelector(".c-note").textContent, /동반 보호자/);
});
check("답변 카드: HTML 주입 방지(이스케이프)", () => {
  const t2 = window.document.createElement("div");
  window.renderAnswerCard(t2, "<img src=x onerror=alert(1)>");
  assert.equal(t2.querySelectorAll("img").length, 0);
});

// 7-b) 정책 답변 표준 템플릿 (#197) — 핵심 요약 + 5섹션 블록
const polTarget = window.document.createElement("div");
window.renderAnswerCard(polTarget, [
  "장애인 활동지원 서비스는 혼자 일상생활이 어려운 장애인을 돕는 제도입니다.",
  "",
  "## 지원 대상",
  "- **만 6세~65세 미만** 등록 장애인",
  "",
  "## 지원 내용",
  "- 월 **60~480시간** 활동지원급여 바우처",
  "",
  "## 신청 방법",
  "- 주소지 행정복지센터 방문 또는 복지로 온라인",
  "",
  "## 구비 서류",
  "- 사회보장급여 신청서",
  "",
  "## 문의처",
  "- 보건복지상담센터 **129**",
  "※ 65세 이후에는 노인장기요양보험으로 전환될 수 있어요.",
].join("\n"));
check("정책 템플릿: 첫 단락 -> 핵심 요약 카드", () => {
  const sum = polTarget.querySelector(".c-sum");
  assert.ok(sum, "핵심 요약 카드 없음");
  assert.match(sum.textContent, /핵심 요약/);
  assert.match(sum.textContent, /활동지원 서비스/);
});
check("정책 템플릿: 표준 5섹션 아이콘 블록 렌더", () => {
  assert.ok(polTarget.querySelector(".p-sec--target"), "지원 대상 없음");
  assert.ok(polTarget.querySelector(".p-sec--benefit"), "지원 내용 없음");
  assert.ok(polTarget.querySelector(".p-sec--how"), "신청 방법 없음");
  assert.ok(polTarget.querySelector(".p-sec--docs"), "구비 서류 없음");
  assert.ok(polTarget.querySelector(".p-sec--contact"), "문의처 없음");
  assert.match(polTarget.querySelector(".p-sec--target .p-sec__h").textContent, /^지원 대상$/);
  assert.match(polTarget.querySelector(".p-sec--target .p-sec__b").textContent, /만 6세~65세 미만/);
});
check("정책 템플릿: 섹션 내부 강조·유의사항 유지", () => {
  assert.ok([...polTarget.querySelectorAll("mark")].some((m) => m.textContent === "129"));
  assert.match(polTarget.querySelector(".p-sec--contact .c-note").textContent, /노인장기요양보험/);
});
check("정책 템플릿: 표준 섹션 2개 미만이면 기존 카드 유지", () => {
  const t3 = window.document.createElement("div");
  window.renderAnswerCard(t3, ["요금 안내입니다.", "", "## 필요 서류", "- 복지카드"].join("\n"));
  assert.equal(t3.querySelector(".c-sum"), null, "일반 답변에 요약 카드가 생김");
  assert.ok(t3.querySelector(".c-sub"), "기존 소제목 렌더가 사라짐");
});
check("정책 템플릿: 유사 표기(신청 절차·필요 서류 등) 인식", () => {
  const t4 = window.document.createElement("div");
  window.renderAnswerCard(t4, ["요약입니다.", "", "## 신청 절차", "- 방문", "", "## 필요 서류", "- 신분증"].join("\n"));
  assert.ok(t4.querySelector(".p-sec--how"), "신청 절차 미인식");
  assert.ok(t4.querySelector(".p-sec--docs"), "필요 서류 미인식");
});

// 8) 무장애 목록 — 10개 단위 무한스크롤 + 현위치 거리순 (#194)
let lastSpotsQuery = null;
const page = (offset, n, total) => ({
  status: "success",
  total, offset, has_more: offset + n < total,
  results: Array.from({ length: n }, (_, i) => ({
    poi_id: "TBF-P" + (offset + i),
    name: "관광지 " + (offset + i + 1),
    addr: "경기도 안양시 " + (offset + i + 1),
    lat: 37.39 + (offset + i) * 0.001, lng: 126.95,
    distance_m: (offset + i) === 0 ? 378 : (offset + i) * 120 + 378,
    facilities: ["경사로"], score: 0.5,
  })),
});
window.fetch = async (url) => {
  const u = String(url);
  if (u.includes("find_bf_tour_spots")) {
    lastSpotsQuery = u;
    const m = u.match(/offset=(\d+)/);
    const off = m ? parseInt(m[1], 10) : 0;
    return { ok: true, json: async () => page(off, Math.min(10, 25 - off), 25) };
  }
  if (u.includes("/api/v1/config")) return { ok: true, json: async () => CONFIG };
  if (u.includes("plan_accessible_route")) { lastPlanQuery = u; return { ok: true, json: async () => ROUTE }; }
  return { ok: true, json: async () => ({}) };
};
// jsdom 에는 IntersectionObserver 가 없다 — 콜백을 잡아 수동으로 발화시킨다
const ioObserved = [];
let ioCallback = null;
window.IntersectionObserver = function (cb) {
  ioCallback = cb;
  return { observe: (el) => ioObserved.push(el), disconnect: () => {} };
};
window.NAVI.openNavi();
await sleep(60);
check("무한스크롤: 1페이지 10건 렌더 + 감시 지점 등록", () => {
  assert.equal(window.document.querySelectorAll("#naviSpots .spot").length, 10);
  assert.ok($("naviSpotsMore"), "sentinel 없음");
  assert.ok(ioObserved.length >= 1, "IntersectionObserver 미등록");
});
check("거리순 요청: origin_lat/lng·offset·topk 파라미터 전달", () => {
  assert.match(lastSpotsQuery, /origin_lat=37\.3943/);
  assert.match(lastSpotsQuery, /origin_lng=126\.9568/);
  assert.match(lastSpotsQuery, /offset=0/);
  assert.match(lastSpotsQuery, /topk=10/);
});
check("가까운 곳부터 거리 라벨 표시", () => {
  const d = window.document.querySelectorAll("#naviSpots .spot .dist");
  assert.equal(d[0].textContent, "378m");
});
ioCallback([{ isIntersecting: true }]);
await sleep(30);
check("무한스크롤: 감시 지점 도달 시 다음 10건 이어붙임", () => {
  assert.equal(window.document.querySelectorAll("#naviSpots .spot").length, 20);
  assert.match(lastSpotsQuery, /offset=10/);
});
check("km 단위 거리 라벨", () => {
  const d = window.document.querySelectorAll("#naviSpots .spot .dist");
  assert.match(d[10].textContent, /km$/);
});
ioCallback([{ isIntersecting: true }]);
await sleep(30);
check("무한스크롤: 마지막 페이지(총 25건) 후 감시 지점 제거", () => {
  assert.equal(window.document.querySelectorAll("#naviSpots .spot").length, 25);
  assert.equal($("naviSpotsMore"), null);
});

// 9) 지도 이름 태그 + 겹침 묶음/줌 분리 (#195)
const liveTags = () => overlays.filter((o) => o.visible);
check("이름 태그: 마커 대신 CustomOverlay 태그로 표시", () => {
  assert.ok(liveTags().length > 0, "태그 없음");
  assert.match(liveTags()[0].content.className, /poi-tag/);
  assert.ok(liveTags()[0].content.textContent.length > 0);
});
check("겹침: 대표 1개만 표시 + '외 N' 묶음 태그", () => {
  assert.ok(liveTags().length < 25, "묶이지 않음 — 25개 전부 표시됨");
  assert.ok(liveTags().some((o) => /외 \d+/.test(o.content.textContent)), "'외 N' 태그 없음");
});
const tagsBefore = liveTags().length;
const multiTag = liveTags().find((o) => o.content.className.includes("poi-tag--multi"));
multiTag.content.dispatchEvent(new window.Event("click"));
await sleep(20);
check("묶음 태그 클릭(줌 확대) 시 태그 분리", () => {
  assert.ok(liveTags().length > tagsBefore,
    `분리 안 됨 (${tagsBefore} -> ${liveTags().length})`);
});
// 단일 태그가 나올 때까지 묶음 태그를 눌러 계속 확대 (레벨 1 하한까지)
let singleTag = null;
for (let i = 0; i < 6 && !singleTag; i++) {
  singleTag = liveTags().find((o) => !o.content.className.includes("poi-tag--multi"));
  if (singleTag) break;
  const m = liveTags().find((o) => o.content.className.includes("poi-tag--multi"));
  if (!m) break;
  m.content.dispatchEvent(new window.Event("click"));
  await sleep(10);
}
// 도착지 유지 상태를 다시 만든다 (v2.26.0) — 앞에서 말로 받은 경로(6번)는 좌표 목적지라 도착지 기억을 지운다.
// 관광지 번호가 있는 목적지의 경로를 받아 '도착지가 기억된 상태'를 이 시험의 전제로 분명히 둔다.
{
  const keepDest = JSON.parse(JSON.stringify(ROUTE.ui_action));
  keepDest.route.destination = Object.assign({}, keepDest.route.destination, { poi_id: "TBF-1" });
  window.NAVI.onUiAction({ type: "ui_action", action: "show_route", payload: keepDest });
  await sleep(20);
}
lastPlanQuery = null;
singleTag.content.dispatchEvent(new window.Event("click"));
await sleep(20);
check("도착지 유지 상태에서 태그 클릭 -> 맥락 팝업 (#210)", () => {
  assert.ok(window.document.querySelector(".spot-choice"), "팝업 없음");
  assert.ok(choiceBtn(/도착지를 여기로 변경/), "도착지 변경 버튼 없음");
});
choiceBtn(/도착지를 여기로 변경/).dispatchEvent(new window.Event("click"));
await sleep(60);
check("도착지 변경(출발지 있음) -> 즉시 경로 요청", () => {
  assert.ok(lastPlanQuery, "경로 요청 안 감");
});

// 10) 출발지/도착지 상호 보완 플로우 (#196)
// 10-a) 출발지 먼저: 태그에서 '여기서 출발' -> 다음 선택이 도착지가 된다
window.NAVI._internals().resetTrip();   // 직전 여정 초기화 (#210: 도착지는 유지되는 상태)
window.NAVI.openNavi();
await sleep(60);
let tag0 = liveTags().filter((o) => !o.content.className.includes("poi-tag--multi"));
if (tag0.length < 2) {
  // 확대해서 단일 태그 2개 확보
  for (let i = 0; i < 6 && tag0.length < 2; i++) {
    const m = liveTags().find((o) => o.content.className.includes("poi-tag--multi"));
    if (!m) break;
    m.content.dispatchEvent(new window.Event("click"));
    await sleep(10);
    tag0 = liveTags().filter((o) => !o.content.className.includes("poi-tag--multi"));
  }
}
tag0[0].content.dispatchEvent(new window.Event("click"));
await sleep(20);
choiceBtn(/여기서 출발/).dispatchEvent(new window.Event("click"));
await sleep(30);
check("출발지 먼저 선택 -> 도착지 선택 안내", () => {
  assert.match($("naviStatus").textContent, /도착지를 선택/);
});
lastPlanQuery = null;
const tag1 = liveTags().filter((o) => !o.content.className.includes("poi-tag--multi"));
tag1[1].content.dispatchEvent(new window.Event("click"));
await sleep(60);
check("이어서 태그 선택 = 도착지 -> 즉시 경로 요청", () => {
  assert.ok(lastPlanQuery, "경로 요청 안 감");
});

// 10-b) 도착지 먼저(출발지 없음): 출발지 물음 -> 지도·목록에서 선택 -> 자동 안내
window.NAVI.openNavi();
await sleep(60);
// 출발지 초기화: '현재 위치로 되돌리기' + 현재 위치 제거
const resetBtn = [...$("naviSheetBody").querySelectorAll("button")]
  .find((b) => /현재 위치로 되돌리기/.test(b.textContent));
if (resetBtn) { resetBtn.dispatchEvent(new window.Event("click")); await sleep(40); }
window.NAVI._internals().setHere(null);
window.NAVI._internals().resetTrip();
let tags = liveTags().filter((o) => !o.content.className.includes("poi-tag--multi"));
tags[0].content.dispatchEvent(new window.Event("click"));
await sleep(20);
choiceBtn(/여기로 가기/).dispatchEvent(new window.Event("click"));
await sleep(20);
check("출발지 없이 도착지 선택 -> 출발지 선택 팝업", () => {
  assert.match(window.document.querySelector(".spot-choice__nm").textContent, /출발지를 선택/);
  assert.ok(choiceBtn(/현재 위치에서 출발/), "현위치 버튼 없음");
});
choiceBtn(/지도·목록에서 출발지 선택/).dispatchEvent(new window.Event("click"));
await sleep(20);
check("지도·목록 선택 모드 안내", () => {
  assert.match($("naviStatus").textContent, /출발지를 선택해 주세요/);
});
lastPlanQuery = null;
tags = liveTags().filter((o) => !o.content.className.includes("poi-tag--multi"));
tags[1].content.dispatchEvent(new window.Event("click"));
await sleep(60);
check("출발지 태그 선택 -> 대기 중 도착지로 자동 안내", () => {
  assert.ok(lastPlanQuery, "경로 요청 안 감");
  assert.match($("naviSheetBody").textContent, /320m/);
});

// 11) 도착지 선택 유지 (#204) — 팝업을 닫아도 도착지를 기억하고, 출발지 선택 시 자동 안내
window.NAVI.openNavi();
await sleep(60);
const resetBtn2 = [...$("naviSheetBody").querySelectorAll("button")]
  .find((b) => /현재 위치로 되돌리기/.test(b.textContent));
if (resetBtn2) { resetBtn2.dispatchEvent(new window.Event("click")); await sleep(40); }
window.NAVI._internals().setHere(null);
window.NAVI._internals().resetTrip();
let tagsB = liveTags().filter((o) => !o.content.className.includes("poi-tag--multi"));
tagsB[0].content.dispatchEvent(new window.Event("click"));
await sleep(20);
choiceBtn(/여기로 가기/).dispatchEvent(new window.Event("click"));
await sleep(20);
check("출발지 팝업 '닫기'가 도착지를 유지함을 안내", () => {
  assert.ok(choiceBtn(/닫기.*도착지는 유지/), "닫기 버튼 없음");
});
choiceBtn(/닫기/).dispatchEvent(new window.Event("click"));
await sleep(20);
tagsB = liveTags().filter((o) => !o.content.className.includes("poi-tag--multi"));
tagsB[1].content.dispatchEvent(new window.Event("click"));
await sleep(20);
check("닫은 뒤 다른 태그 클릭 -> 도착지 유지 맥락 팝업", () => {
  assert.ok(choiceBtn(/여기서 출발 →/), "'여기서 출발 → 도착지' 버튼 없음");
  assert.ok(choiceBtn(/도착지를 여기로 변경/), "도착지 변경 버튼 없음");
  assert.ok(choiceBtn(/선택 초기화/), "초기화 버튼 없음");
});
lastPlanQuery = null;
choiceBtn(/여기서 출발 →/).dispatchEvent(new window.Event("click"));
await sleep(60);
check("맥락 팝업에서 출발지 선택 -> 도착지 재선택 없이 자동 안내", () => {
  assert.ok(lastPlanQuery, "경로 요청 안 감");
  assert.match($("naviSheetBody").textContent, /320m/);
});

// 11-b) #210 핵심 시나리오: 안내 이후 '지도 빈 곳 클릭'으로 출발지를 바꿔도
//       태그로 바꿀 때와 동일하게 같은 도착지로 자동 재안내되어야 한다
lastPlanQuery = null;
mapClickHandlers[0]({ latLng: { getLat: () => 37.3950, getLng: () => 126.9550 } });
await sleep(20);
check("경로가 떠 있을 때 지도 탭 -> 바로 옮기지 않고 출발지 변경 확인 팝업 (v1.44.0)", () => {
  assert.equal(lastPlanQuery, null, "확인 전에 재안내가 나갔다");
  const dlg = window.document.querySelector(".spot-choice");
  assert.ok(dlg, "확인 팝업 없음");
  assert.match(dlg.textContent, /출발지를 변경할까요/);
  assert.match(dlg.textContent, /까지 다시 안내합니다/);
});
[...window.document.querySelectorAll(".spot-choice__btn")].find((b) => /이 지점을 출발지로/.test(b.textContent)).dispatchEvent(new window.Event("click"));
await sleep(60);
check("지도 클릭 출발지 변경 -> 같은 도착지로 자동 재안내 (#210)", () => {
  assert.ok(lastPlanQuery, "재안내 안 감");
  assert.match(lastPlanQuery, /origin_lat=37\.395/);
  assert.match($("naviSheetBody").textContent, /320m/);
});
check("재안내 음성/상태 안내", () => {
  assert.match(spoken.at(-1) || "", /다시 안내/);
});
// 선택 초기화 후에는 지도 클릭 = 출발지만 지정(목록 갱신), 재안내 없음
window.NAVI._internals().resetTrip();
lastPlanQuery = null;
mapClickHandlers[0]({ latLng: { getLat: () => 37.3960, getLng: () => 126.9560 } });
await sleep(20);
check("초기화 뒤에도 경로선이 남아 있으면 확인 팝업 — 도착지 없음 문구 (v1.44.0)", () => {
  const dlg = window.document.querySelector(".spot-choice");
  assert.ok(dlg, "확인 팝업 없음");
  assert.match(dlg.textContent, /새 출발지로 합니다/);
});
[...window.document.querySelectorAll(".spot-choice__btn")].find((b) => /이 지점을 출발지로/.test(b.textContent)).dispatchEvent(new window.Event("click"));
await sleep(60);
check("초기화 후 지도 클릭 -> 재안내 없이 목록 화면 (#210)", () => {
  assert.equal(lastPlanQuery, null, "초기화 후에도 재안내됨");
  assert.ok($("naviSpots"), "목록 미표시");
});

// 12) 유휴 방지·카드 배선 존재 검증 (#203·#205) — 소스 레벨 회귀 가드
check("이동·관광 화면 체류 하트비트 코드 존재", () => {
  assert.match(HTML, /navi_view_heartbeat/);
  assert.match(HTML, /guidance_heartbeat/);
});
check("answer_card 수신 배선 존재", () => {
  assert.match(HTML, /case "answer_card"/);
  assert.match(HTML, /applyAnswerCard/);
});

// 13) 정책 카드 선표시 + 전사 병행 배치 (#208)
const C = window.__CHAT;
check("__CHAT 테스트 훅 노출", () => assert.ok(C && C.applyAnswerCard && C.appendAiTranscript));
// (a) 카드가 전사보다 먼저 도착 (도구 기반 선표시 경로)
C.applyAnswerCard("활동지원 요약입니다.\n\n## 지원 대상\n- **등록 장애인**\n\n## 문의처\n- 129");
C.appendAiTranscript("장애인 활동지원 서비스는 ");
C.appendAiTranscript("행정복지센터에서 신청하실 수 있어요.");
check("선도착 카드: 말풍선 생성 시 전사 '위'에 부착", () => {
  const bubbles = window.document.querySelectorAll("#chat .bubble--ai");
  const b = bubbles[bubbles.length - 1];
  const kids = [...b.children];
  const cardIdx = kids.findIndex((k) => k.querySelector && k.querySelector(".card"));
  const txtIdx = kids.indexOf(b._textNode);
  assert.ok(cardIdx >= 0, "카드 없음");
  assert.ok(txtIdx > cardIdx, "카드가 전사 아래에 있음");
  assert.match(b.querySelector(".c-sum").textContent, /활동지원 요약/);
  assert.match(b._textNode.textContent, /행정복지센터/);
});
C.finalizeAiBubble();
// (b) 턴 종료 후 늦게 도착한 카드(전사 폴백 경로)도 그 말풍선 상단에
C.appendAiTranscript("보청기는 최대 백삼십일만원까지 지원됩니다.");
C.finalizeAiBubble();
C.applyAnswerCard("보청기 요약.\n\n## 지원 내용\n- **131만원**\n\n## 신청 방법\n- 주민센터");
check("턴 종료 후 도착한 카드도 해당 말풍선 상단에 부착", () => {
  const bubbles = window.document.querySelectorAll("#chat .bubble--ai");
  const b = bubbles[bubbles.length - 1];
  assert.ok(b.querySelector(".p-sec--benefit"), "카드 없음");
  const kids = [...b.children];
  const cardIdx = kids.findIndex((k) => k.querySelector && k.querySelector(".p-sec--benefit"));
  assert.ok(kids.indexOf(b._textNode) > cardIdx, "카드가 전사 아래에 있음");
});

// 13-b) 카드 컨테이너·비표준 소제목 카드 (#218)
check("카드 컨테이너: 헤더·테두리로 전사와 구분", () => {
  const wrap = window.document.querySelector("#chat .answer-card-wrap");
  assert.ok(wrap, "컨테이너 없음");
  assert.match(wrap.querySelector(".answer-card-wrap__head").textContent, /정책 요약 카드/);
});
C.appendAiTranscript("여러 제도를 안내드릴게요.");
C.finalizeAiBubble();
C.applyAnswerCard("주거 지원 제도 두 가지를 안내드립니다.\n\n## 장애인연금\n- **기초급여** 지원\n\n## 무주택 특별공급\n- 특별 분양 알선");
check("비표준 소제목(정책명) 카드도 핵심요약 + 중립 섹션 블록으로 렌더", () => {
  const wraps = window.document.querySelectorAll("#chat .answer-card-wrap");
  const w = wraps[wraps.length - 1];
  assert.ok(w.querySelector(".c-sum"), "요약 박스 없음");
  const secs = w.querySelectorAll(".p-sec--etc");
  assert.equal(secs.length, 2, "중립 섹션 블록 미적용");
  assert.match(secs[0].querySelector(".p-sec__h").textContent, /장애인연금/);
});
check("일반(비카드) 답변 렌더는 기존 유지 — assumePolicy 없이 요약 박스 미생성", () => {
  const t5 = window.document.createElement("div");
  window.renderAnswerCard(t5, ["요금 안내입니다.", "", "## 필요 서류", "- 복지카드"].join("\n"));
  assert.equal(t5.querySelector(".c-sum"), null);
});

// 13-c) 내장 음성 중단 배선 (#217) — 소스 레벨 회귀 가드
check("내장 TTS 중단(stopLocalTts)·barge-in 배선 존재", () => {
  assert.match(HTML, /stopLocalTts/);
  assert.match(HTML, /LOCAL_TTS_BARGE_RMS/);
  assert.match(HTML, /서버\(상담원\) 음성이 오면 기기 내장 음성은 즉시 멈춘다/);
});

// 14) 이동·관광 화면 이동 버튼 말풍선 (#213)
C.addNaviJumpBubble("🗺️ 지도에서 무장애 관광지 보기 (5곳)");
check("이동 버튼 말풍선이 대화에 표시", () => {
  const btn = [...window.document.querySelectorAll("#chat .bubble--nav .navjump")].pop();
  assert.ok(btn, "버튼 없음");
  assert.match(btn.textContent, /지도에서 무장애 관광지 보기/);
});

// 15) 하단 시트 접힘 UX — 지도 조작 후에도 목록으로 돌아갈 수 있어야 한다
const sheetEl = $("naviSheet");
const gripEl = $("naviGrip");
const mapEl = $("naviMap");
const ptr = (type, x, y) =>
  mapEl.dispatchEvent(new window.MouseEvent(type, { clientX: x, clientY: y, bubbles: true }));

check("지도를 '탭'만 하면 목록이 접히지 않는다 (한 번 누르는 조작 보호)", () => {
  ptr("pointerdown", 100, 200);
  ptr("pointerup", 100, 200);
  assert.ok(!sheetEl.classList.contains("collapsed"), "탭만으로 접힘");
});

check("지도를 실제로 움직이면(패닝) 목록이 접힌다", () => {
  ptr("pointerdown", 100, 200);
  ptr("pointermove", 100, 120);
  assert.ok(sheetEl.classList.contains("collapsed"), "패닝인데 안 접힘");
});

check("접힘 상태: 본문은 감추고 손잡이는 '펼치기'로 라벨이 바뀐다", () => {
  // 예전에는 max-height:38px 로 잘라 본문 첫 줄이 반쯤 잘린 채 남았다
  assert.match(HTML, /\.sheet\.collapsed #naviSheetBody\{display:none;\}/);
  assert.equal($("naviGripLabel").textContent, "목록 펼치기");
  assert.equal(gripEl.getAttribute("aria-expanded"), "false");
  assert.equal(gripEl.getAttribute("aria-label"), "관광지 목록 펼치기");
});

check("손잡이 터치 영역이 앱 최소 기준(--tap-min)을 따른다", () => {
  assert.match(HTML, /\.gripzone\{[^}]*min-height:var\(--tap-min\)/);
  assert.doesNotMatch(HTML, /\.sheet\.collapsed\{max-height:38px/);
});

check("상단바는 세로 공간이 부족해도 줄어들지 않는다(flex:none)", () => {
  assert.match(HTML, /#view-navi>\.appbar\{flex:none;\}/);
});


/* ===== 수집 장치화 (v1.34.0): 접근성 신고 + 주행 트랙 ===== */
const navPosts = [];
window.fetch = async (url, opts) => {
  const u = String(url);
  if (u.includes("/api/v1/nav/")) {
    navPosts.push({ url: u, body: JSON.parse(opts && opts.body || "{}") });
    return { ok: true, json: async () => ({ report_id: 7, stored_points: 3 }) };
  }
  if (u.includes("/api/v1/config")) return { ok: true, json: async () => CONFIG };
  if (u.includes("plan_accessible_route")) { lastPlanQuery = u; return { ok: true, json: async () => ROUTE }; }
  if (u.includes("find_bf_tour_spots")) return { ok: true, json: async () => page(0, 10, 25) };
  return { ok: true, json: async () => ({}) };
};

watchCb({ coords: { latitude: 37.39, longitude: 126.95, accuracy: 8 } });
await sleep(20);

check("신고 버튼이 지도 위에 상시 노출, 시트는 접힘", () => {
  assert.ok($("naviReportBtn"), "신고 버튼 없음");
  assert.equal($("reportSheet").hidden, true);
});
$("naviReportBtn").dispatchEvent(new window.Event("click"));
check("신고 버튼 -> 사유 시트 열림 (6개 사유 + 사진 첨부 + 닫기)", () => {
  assert.equal($("reportSheet").hidden, false);
  assert.equal($("reportSheet").querySelectorAll("button[data-reason]").length, 6);
  assert.ok($("repPhotoInput"), "사진 입력 없음");
  assert.ok($("reportCancelBtn"), "닫기 버튼 없음");
});
$("reportCancelBtn").dispatchEvent(new window.Event("click"));
check("닫기 버튼으로 시트가 닫힘", () => assert.equal($("reportSheet").hidden, true));
// #306 — 신고 창은 지도 영역 밖, 화면 전체 배경 위 가운데 팝업
check("신고 창은 앱 전체를 덮는 반투명 배경(reportPop) 안에 있고 닫히면 배경도 숨는다", () => {
  const pop = $("reportPop");
  assert.ok(pop, "reportPop 없음");
  assert.ok(pop.classList.contains("modal-backdrop") && pop.classList.contains("navi-pop"));
  assert.equal($("reportSheet").parentElement, pop);
  assert.ok(!pop.closest(".navi-wrap"), "지도 영역 안에 있으면 안 된다");
  assert.equal(pop.hidden, true);
});
$("naviReportBtn").dispatchEvent(new window.Event("click"));
check("신고 버튼 → 배경과 창이 함께 열림", () => {
  assert.equal($("reportPop").hidden, false);
  assert.equal($("reportSheet").hidden, false);
});
check("팝업이 떠 있는 동안 뒤 화면은 inert", () => assert.ok($("view-navi").hasAttribute("inert")));
$("naviEndModal").hidden = false;
window.document.dispatchEvent(new window.KeyboardEvent("keydown", { key: "Escape" }));
check("종료 확인 창이 위에 떠 있으면 Esc 가 신고 팝업을 닫지 않는다", () => assert.equal($("reportPop").hidden, false));
$("naviEndModal").hidden = true;
$("reportPop").dispatchEvent(new window.Event("click"));
check("어두운 배경을 누르면 닫힘", () => {
  assert.equal($("reportPop").hidden, true);
  assert.equal($("reportSheet").hidden, true);
  assert.ok(!$("view-navi").hasAttribute("inert"), "닫힌 뒤 inert 해제");
  assert.equal(window.document.activeElement, $("naviReportBtn"), "초점이 신고 버튼으로 돌아온다");
});
$("naviReportBtn").dispatchEvent(new window.Event("click"));
$("reportSheet").querySelector("h3").dispatchEvent(new window.Event("click", { bubbles: true }));
check("창 안쪽을 누르면 닫히지 않음", () => assert.equal($("reportPop").hidden, false));
window.document.dispatchEvent(new window.KeyboardEvent("keydown", { key: "Escape" }));
check("Esc 로 닫힘", () => assert.equal($("reportPop").hidden, true));
$("naviReportBtn").dispatchEvent(new window.Event("click"));
$("reportSheet").querySelector('button[data-reason="curb"]').dispatchEvent(new window.Event("click"));
await sleep(40);
check("사유 원터치 -> 즉시 전송(좌표·사유·route_id) + 접수 안내", () => {
  const p = navPosts.find((x) => x.url.includes("/nav/report"));
  assert.ok(p, "신고 POST 없음");
  assert.equal(p.body.reason, "curb");
  assert.ok(Math.abs(p.body.lat - 37.39) < 0.02, "좌표 이상: " + p.body.lat);
  assert.equal($("reportSheet").hidden, true);
  assert.match($("naviStatus").textContent, /접수되었습니다/);
});

// 트랙: 새 경로 -> 안내 시작 -> 위치 갱신 -> 안내 종료 -> 업로드
window.NAVI.openNavi();
await sleep(60);
window.document.querySelectorAll("#naviSpots .spot")[0].dispatchEvent(new window.Event("click"));
await sleep(20);
const cgo = [...window.document.querySelectorAll(".spot-choice__btn")].find((b) => /여기로 가기/.test(b.textContent));
cgo.dispatchEvent(new window.Event("click"));
await sleep(80);
const sgBtn = [...$("naviSheetBody").querySelectorAll("button")].find((b) => b.textContent === "안내 시작");
check("트랙 검증용 경로에 '안내 시작' 버튼", () => assert.ok(sgBtn));
sgBtn.dispatchEvent(new window.Event("click"));
await sleep(30);
watchCb({ coords: { latitude: 37.3902, longitude: 126.9502, accuracy: 5 } });
watchCb({ coords: { latitude: 37.3905, longitude: 126.9506, accuracy: 5 } });
await sleep(20);
$("naviEndBtn").dispatchEvent(new window.Event("click"));
$("naviEndConfirmBtn").dispatchEvent(new window.Event("click"));   // v2.0.3: 안내 중에는 먼저 묻는다
await sleep(40);
check("안내 종료 -> 주행 트랙 업로드 (points + outcome=canceled + 경로선)", () => {
  const posts = navPosts.filter((x) => x.url.includes("/nav/track"));
  assert.ok(posts.length >= 1, "트랙 POST 없음");
  const p = posts[posts.length - 1];
  assert.ok(p.body.points.length >= 2, "트랙 점 부족: " + p.body.points.length);
  assert.equal(p.body.meta.outcome, "canceled");
  assert.equal(p.body.route_id, "r_test");
  assert.ok(Array.isArray(p.body.meta.geometry) && p.body.meta.geometry.length >= 2, "경로선 없음");
  assert.equal(p.body.meta.planned_dist_m, 320);
  assert.ok(p.body.points[0].ts, "타임스탬프 없음");
});
check("트랙 업로드에 참여자 식별 필드가 없다 (route_id 익명)", () => {
  const p = navPosts.filter((x) => x.url.includes("/nav/track")).pop();
  const keys = Object.keys(p.body).sort().join(",");
  assert.equal(keys, "meta,points,route_id");
});


/* ===== v1.35.0: 종료 버튼 서비스 종료 + 신고 버튼 축소 + 경로 이탈 자동 재안내 ===== */
check("신고 버튼 축소 — 짧은 라벨 + 절반 크기 패딩 (지도 가림 최소화)", () => {
  assert.equal($("naviReportBtn").textContent, "신고");
  assert.match(HTML, /\.reportbtn\{[^}]*padding:9px 10px/);
});

// 평시(안내 없음) 버튼 = 초기화 — 화면·세션은 그대로 두고 경로만 지운다 (v2.0.2)
check("평시 버튼 활성 + '초기화' 라벨", () => {
  const eb = $("naviEndBtn");
  assert.equal(eb.disabled, false);
  assert.equal(eb.textContent, "초기화");
});
$("naviEndBtn").dispatchEvent(new window.Event("click"));
check("평시 초기화 클릭 -> 확인 창 없이 이 화면에 머문다 · 세션 유지 (v2.0.2)", () => {
  const m = $("naviEndModal");
  assert.ok(m, "종료 확인 팝업이 없음");
  assert.equal(m.hidden, true, "평시 초기화에 확인 창이 떴다");
  assert.ok($("view-navi").classList.contains("active"), "화면을 떠남");
  assert.equal($("naviAskwrap").hidden, false, "질문 바가 사라짐(세션이 끝남)");
  assert.equal(window.NAVI._internals().routeLines().length, 0, "경로선이 남아 있음");
});
check("확인 팝업 문구·구조 (뒤로 가기용)", () => {
  const m = $("naviEndModal");
  assert.equal(m.getAttribute("class"), "modal-backdrop");
  const card = m.querySelector(".modal-card");
  assert.equal(card.getAttribute("role"), "dialog");
  assert.equal(card.getAttribute("aria-modal"), "true");
  assert.equal(card.getAttribute("aria-labelledby"), "naviEndTitle");
  assert.equal($("naviEndTitle").textContent, "안내를 끝낼까요?");
  assert.equal($("naviEndCancelBtn").textContent, "취소");
  assert.equal($("naviEndConfirmBtn").textContent, "확인");
});
$("naviEndModal").hidden = false;
$("naviEndCancelBtn")?.dispatchEvent(new window.Event("click"));
check("취소 -> 팝업만 닫히고 안내 화면에 그대로 머문다", () => {
  assert.equal($("naviEndModal").hidden, true, "팝업이 닫히지 않음");
  assert.ok($("view-navi").classList.contains("active"), "취소했는데 화면을 떠남");
  assert.equal($("naviAskwrap").hidden, false, "취소했는데 질문 바가 사라짐");
});
$("naviEndModal").hidden = false;
$("naviEndConfirmBtn")?.dispatchEvent(new window.Event("click"));
check("확인 -> 시작 화면으로 나가지 않고 이 화면에 머문다 · 세션 유지 (v2.0.2)", () => {
  assert.equal($("naviEndModal").hidden, true, "팝업이 남아 있음");
  assert.ok($("view-navi").classList.contains("active"), "길안내 화면을 떠남");
  assert.ok(!$("view-mode").classList.contains("active"), "시작 화면으로 나갔다");
  assert.equal($("naviAskwrap").hidden, false, "질문 바가 사라짐(세션이 끝남)");
});

// 경로 이탈 -> 자동 재탐색 -> 안내 자동 재개
window.show("view-navi");
window.NAVI.openNavi();
await sleep(60);
window.document.querySelectorAll("#naviSpots .spot")[0].dispatchEvent(new window.Event("click"));
await sleep(20);
const cgo2 = [...window.document.querySelectorAll(".spot-choice__btn")].find((b) => /여기로 가기/.test(b.textContent));
cgo2.dispatchEvent(new window.Event("click"));
await sleep(80);
const sgBtn2 = [...$("naviSheetBody").querySelectorAll("button")].find((b) => b.textContent === "안내 시작");
sgBtn2.dispatchEvent(new window.Event("click"));
await sleep(30);
check("안내 재시작 -> 버튼이 '안내 종료'로 전환", () => {
  assert.equal($("naviEndBtn").textContent, "안내 종료");
});
const spokenBefore = spoken.length;
const trackPostsBefore = navPosts.filter((x) => x.url.includes("/nav/track")).length;
// 경로(37.390x대)에서 ~600m 북쪽 — 서비스 지역 안, 경로선 밖 45m 초과를 4회 연속·12초 이상 (v1.44.0)
const realNowOff = window.Date.now; let vnowOff = realNowOff(); window.Date.now = () => vnowOff;
watchCb({ coords: { latitude: 37.3955, longitude: 126.9500, accuracy: 5 } });
watchCb({ coords: { latitude: 37.3956, longitude: 126.9502, accuracy: 5 } });
watchCb({ coords: { latitude: 37.3957, longitude: 126.9504, accuracy: 5 } });
vnowOff += 2000;
watchCb({ coords: { latitude: 37.3957, longitude: 126.9504, accuracy: 5 } });
check("이탈 4회라도 12초가 안 지났으면 재탐색하지 않는다 (v1.44.0)", () => {
  assert.equal(spoken.slice(spokenBefore).filter((s) => /경로를 벗어나셨어요/.test(s)).length, 0);
});
vnowOff += 11000;
watchCb({ coords: { latitude: 37.3957, longitude: 126.9504, accuracy: 80 } });   // 정확도 80m — 세지 않는다
check("정확도가 나쁜 점(80m)은 이탈로 세지 않는다 (v1.44.0)", () => {
  assert.equal(spoken.slice(spokenBefore).filter((s) => /경로를 벗어나셨어요/.test(s)).length, 0);
});
watchCb({ coords: { latitude: 37.3957, longitude: 126.9504, accuracy: 5 } });
window.Date.now = realNowOff;
await sleep(120);
check("이탈 4회 연속·12초 이상 -> 이탈 안내 발화 + 트랙 마감(outcome=rerouted)", () => {
  const said = spoken.slice(spokenBefore).join(" | ");
  assert.match(said, /경로를 벗어나셨어요/, "이탈 안내 없음: " + said);
  const posts = navPosts.filter((x) => x.url.includes("/nav/track"));
  assert.ok(posts.length > trackPostsBefore, "이탈 트랙 업로드 없음");
  assert.equal(posts[posts.length - 1].body.meta.outcome, "rerouted");
});
check("재탐색 후 안내 자동 재개 — 스텝 카드 + 첫 안내 발화", () => {
  assert.ok(window.document.querySelector(".step-now"), "스텝 카드 없음 (안내 미재개)");
  const said = spoken.slice(spokenBefore).join(" | ");
  assert.match(said, /중앙로를 따라/, "재개 첫 안내 발화 없음: " + said);
  assert.equal($("naviEndBtn").textContent, "안내 종료", "재개 후 버튼 상태");
});
check("GPS 튐 1~2회는 재탐색을 유발하지 않는다 (연속 4회 조건)", () => {
  // 위에서 발화 1건 — 추가로 1회 이탈 후 정상 복귀 시 카운터 리셋 확인
  const beforeCnt = spoken.filter((s) => /경로를 벗어나셨어요/.test(s)).length;
  watchCb({ coords: { latitude: 37.3955, longitude: 126.9500, accuracy: 5 } });
  watchCb({ coords: { latitude: 37.3901, longitude: 126.9502, accuracy: 5 } });  // 경로 복귀
  watchCb({ coords: { latitude: 37.3955, longitude: 126.9500, accuracy: 5 } });
  watchCb({ coords: { latitude: 37.3901, longitude: 126.9502, accuracy: 5 } });
  const afterCnt = spoken.filter((s) => /경로를 벗어나셨어요/.test(s)).length;
  assert.equal(afterCnt, beforeCnt, "간헐 이탈에 재탐색이 발화됨");
});

// ── 종료 버튼: 상태 갱신 인터벌이 돈 뒤에도 활성이 유지되어야 한다 ──
// (구 #251 코드가 600ms 마다 disabled 를 되돌려 놓아 홈으로 갈 수 없었다)
window.show("view-navi");
window.NAVI.openNavi();
await sleep(60);
// 안내를 먼저 끝내 '평시' 상태로 만든 뒤에 틱을 지나게 한다 —
// 구 코드는 이 조건(guiding=false)에서 버튼을 다시 잠갔다.
if ($("naviEndBtn").textContent === "안내 종료") {
  $("naviEndBtn").dispatchEvent(new window.Event("click"));
  $("naviEndConfirmBtn").dispatchEvent(new window.Event("click"));
  await sleep(20);
}
await sleep(700);   // 상태 갱신 틱을 최소 한 번 지나게 한다
check("평시에도 종료 버튼은 상태 갱신 틱이 돌아도 잠기지 않는다", () => {
  const eb = $("naviEndBtn");
  assert.equal(eb.disabled, false, "600ms 틱이 종료 버튼을 다시 잠갔음");
  assert.ok(["초기화", "안내 종료"].includes(eb.textContent), "라벨이 두 상태 중 하나가 아님");
});

// ── 신고: '기타 문제' 프롬프트를 취소하면 아무것도 보내지 않는다 ──
$("naviReportBtn").dispatchEvent(new window.Event("click"));
await sleep(10);
const repBefore = navPosts.filter((x) => x.url.includes("/nav/report")).length;
const origPrompt = window.prompt;
window.prompt = () => null;                     // 사용자가 '취소'를 누른 상황
$("reportSheet").querySelector('button[data-reason="etc"]').dispatchEvent(new window.Event("click"));
await sleep(40);
check("'기타 문제' 프롬프트 취소 -> 전송하지 않고 시트도 그대로", () => {
  const after = navPosts.filter((x) => x.url.includes("/nav/report")).length;
  assert.equal(after, repBefore, "취소했는데 신고가 전송됨");
  assert.equal($("reportSheet").hidden, false, "취소했는데 시트가 닫힘");
});
window.prompt = () => "보도에 자전거가 세워져 있어요";   // 이번엔 '확인'
$("reportSheet").querySelector('button[data-reason="etc"]').dispatchEvent(new window.Event("click"));
await sleep(40);
check("'기타 문제' 프롬프트 확인 -> detail 과 함께 전송", () => {
  const posts = navPosts.filter((x) => x.url.includes("/nav/report"));
  assert.equal(posts.length, repBefore + 1, "확인했는데 전송되지 않음");
  assert.equal(posts[posts.length - 1].body.reason, "etc");
  assert.equal(posts[posts.length - 1].body.detail, "보도에 자전거가 세워져 있어요");
});
window.prompt = origPrompt;

// ══════════════════════════════════════════════════════════════════
// 목적지 지정 경로 확장 + 안내 실패 시 화면·말 일치 (v1.38.0)
//
// 종전에는 (1) 관광지 태그·목록에 없는 곳은 도착지로 지정할 방법이 아예 없었고,
// (2) 경로를 만들지 못해도 이전 경로가 지도·시트에 그대로 남아 "안내할 수 없다"는
// 말과 화면이 어긋났다.
// ══════════════════════════════════════════════════════════════════
const NAV = window.NAVI._internals();
const SEARCH_HITS = {
  status: "success", query: "안양시청", count: 1,
  items: [{ type: "building", poi_id: null, name: "안양시청",
            addr: null, lat: 37.39429, lng: 126.95687 }],
};
let planResponse = ROUTE;
let searchResponse = SEARCH_HITS;
const origFetch = window.fetch;
window.fetch = async (url, opt) => {
  const u = String(url);
  if (u.includes("search_places")) return { ok: true, json: async () => searchResponse };
  if (u.includes("plan_accessible_route")) {
    lastPlanQuery = u;
    return { ok: true, json: async () => planResponse };
  }
  return origFetch(url, opt);
};

// 깨끗한 상태에서 시작 — 안양 안 현위치 + 목록 화면
window.NAVI.openNavi();
watchCb({ coords: { latitude: 37.3900, longitude: 126.9500 } });
await sleep(30);
NAV.resetTrip();
NAV.renderSpotsPanel();
await sleep(20);

check("목록 화면에 장소 이름 검색과 '지도에서 도착지 지정'이 있다", () => {
  assert.ok($("placeQ"), "장소 검색 입력창 없음");
  assert.ok($("naviDestPick"), "'지도에서 도착지 지정' 버튼 없음");
});

$("placeQ").value = "안양시청";
$("placeQ").parentElement.querySelector("button").dispatchEvent(new window.Event("click"));
await sleep(40);
check("이름으로 찾은 장소가 결과 목록에 뜬다 (관광지가 아니어도)", () => {
  const hits = $("placeResults").querySelectorAll("button.spot");
  assert.equal(hits.length, 1, "검색 결과가 렌더되지 않음");
  assert.match(hits[0].textContent, /안양시청/);
  assert.match(hits[0].textContent, /건물/, "장소 종류 표기 없음");
});

planResponse = ROUTE;
$("placeResults").querySelector("button.spot").dispatchEvent(new window.Event("click"));
await sleep(20);
window.document.querySelector(".spot-choice__btn--dest").dispatchEvent(new window.Event("click"));
await sleep(60);
check("검색 결과를 도착지로 고르면 좌표+building 타입으로 경로를 요청한다", () => {
  assert.match(lastPlanQuery, /destination_lat=37\.39429/);
  assert.match(lastPlanQuery, /destination_lng=126\.95687/);
  assert.match(lastPlanQuery, /destination_type=building/,
    "건물은 출입구 접근점 해석을 거쳐야 하므로 building 이어야 한다");
  assert.ok(!/destination_poi_id=\w/.test(lastPlanQuery), "없는 poi_id 를 보냄");
});

// ── 지도에서 도착지 지정 ──
NAV.resetTrip();
NAV.renderSpotsPanel();
await sleep(20);
$("naviDestPick").dispatchEvent(new window.Event("click"));
await sleep(20);
check("'지도에서 도착지 지정' -> 지도를 넓히고 무엇을 할지 안내", () => {
  assert.ok($("naviSheet").classList.contains("collapsed"), "지도를 넓히지 않음");
  assert.match($("naviStatus").textContent, /도착지로 정합니다/);
});
lastPlanQuery = null;
mapClickHandlers[0]({ latLng: { getLat: () => 37.3960, getLng: () => 126.9577 } });
await sleep(60);
check("도착지 지정 모드에서 지도를 누르면 그 지점으로 경로를 요청한다", () => {
  assert.ok(lastPlanQuery, "경로 요청이 나가지 않음");
  assert.match(lastPlanQuery, /destination_lat=37\.396/);
  assert.match(lastPlanQuery, /destination_type=coord/,
    "지도에서 콕 집은 점은 좌표 그대로 써야 한다");
});
NAV.resetTrip();
check("도착지 지정은 1회성 — 다음 지도 클릭은 다시 출발지다 (경로가 있으니 확인 뒤)", () => {
  mapClickHandlers[0]({ latLng: { getLat: () => 37.3901, getLng: () => 126.9502 } });
  const dlg = window.document.querySelector(".spot-choice");
  assert.ok(dlg && /출발지를 변경할까요/.test(dlg.textContent), "출발지 확인 팝업 없음");
  [...dlg.querySelectorAll(".spot-choice__btn")].find((b) => /이 지점을 출발지로/.test(b.textContent)).dispatchEvent(new window.Event("click"));
  assert.match($("naviStatus").textContent, /출발지를 지정했습니다/);
});

await sleep(80);   // 앞선 출발지 지정이 부른 목록 재조회가 시트를 덮어쓰지 않도록

// ── 안내 실패: 말과 화면이 어긋나지 않는다 ──
NAV.resetTrip();
planResponse = ROUTE;
NAV.requestRoute({ poi_id: "TBF-1", name: "테스트 무장애 공원" });
await sleep(60);
check("(사전) 경로가 화면에 표시된 상태", () => {
  assert.match($("naviSheetBody").textContent, /테스트 무장애 공원 까지/);
});

planResponse = {
  status: "place_not_found", tool_name: "plan_accessible_route",
  message: "목적지 '○○복지관'의 위치를 찾지 못했습니다",
};
NAV.requestRoute({ poi_id: "", name: "○○복지관", lat: 37.3905, lng: 126.9505, kind: "coord" });
await sleep(60);
check("안내 중이 아닐 때 경로 실패 -> 이전 경로 요약이 화면에서 사라진다", () => {
  assert.ok(!/테스트 무장애 공원 까지/.test($("naviSheetBody").textContent),
    "이전 경로 요약이 화면에 그대로 남아 있다 (말과 화면 불일치)");
  assert.match($("naviSheetBody").textContent, /경로를 안내하지 못했습니다/);
  assert.match($("naviStatus").textContent, /위치를 찾지 못했습니다/);
});
check("실패 안내는 '지역 밖'이라고 말하지 않는다", () => {
  assert.ok(!/안양시 밖/.test($("naviStatus").textContent),
    "이름을 못 찾은 것을 '지역 밖'으로 안내함");
  assert.match($("naviStatus").textContent, /지도에서 가려는 지점/);
});
check("실패 화면에서도 이름 검색·지도 지정으로 이어갈 수 있다", () => {
  assert.ok($("placeQ") && $("naviDestPick"));
});
check("실패한 목적지를 기억하지 않는다 (출발지를 바꿔도 같은 실패를 되풀이하지 않음)", () => {
  lastPlanQuery = null;
  mapClickHandlers[0]({ latLng: { getLat: () => 37.3902, getLng: () => 126.9503 } });
  assert.equal(lastPlanQuery, null, "실패한 도착지로 자동 재요청함");
});

await sleep(80);   // 앞선 출발지 지정이 부른 목록 재조회가 시트를 덮어쓰지 않도록

// ── 안내 중 실패: 진행 중 안내는 유지하되 그 사실을 말한다 ──
NAV.resetTrip();
planResponse = ROUTE;
NAV.requestRoute({ poi_id: "TBF-1", name: "테스트 무장애 공원" });
await sleep(60);
NAV.startGuidance();
await sleep(30);
planResponse = {
  status: "out_of_service_area", tool_name: "plan_accessible_route",
  message: "목적지 '서울시청'는 경로 안내가 가능한 지역(안양시) 밖입니다",
};
NAV.requestRoute({ poi_id: "", name: "서울시청", lat: 37.5665, lng: 126.9780, kind: "building" });
await sleep(60);
check("안내 중 새 목적지 실패 -> 진행 중 안내는 유지되고, 계속된다고 말한다", () => {
  assert.match($("naviStatus").textContent, /안내는 그대로 계속됩니다/);
  assert.match($("naviSheetBody").textContent, /안내 1 \/ 3/, "진행 중 스텝 카드가 사라짐");
});

// ── 대화(ui_action)로 온 실패도 화면에 반영된다 ──
window.NAVI.onUiAction({ action: "route_unavailable",
  payload: { reason: "place_not_found", kind: "목적지", place: "○○복지관" } });
await sleep(20);
check("안내 중에는 대화 실패 신호가 와도 안내를 끊지 않는다", () => {
  assert.match($("naviStatus").textContent, /안내는 그대로 계속됩니다/);
});
NAV.clearRouteDisplay();   // 안내 종료 상태로 되돌린다
check("취소 버튼: 경로를 지우고 관광지 목록으로, 도착지 초기화 (v2.22.0)", () => {
  NAV.showRoute(ROUTE.ui_action.route, "테스트");
  assert.ok($("naviCancelBtn"));
  $("naviCancelBtn").dispatchEvent(new window.Event("click"));
  assert.equal(NAV.routeLines().length, 0); assert.equal(NAV.tripDest(), null);
  assert.ok(!$("view-navi").classList.contains("route-ready"));
  assert.match($("naviStatus").textContent, /경로를 취소했습니다/);
  assert.ok($("naviSpots") || /무장애 관광지/.test($("naviSheetBody").textContent), "목록 화면이 아님");
});
check("경로를 지우면 방향 띠·경로 바도 숨긴다 (v2.21.0)", () => {
  assert.equal($("mvBanner").hidden, true);
  assert.equal($("routeBar").hidden, true);
  assert.equal(NAV.hudOn(), false);
});
NAV.resetTrip();
planResponse = ROUTE;
NAV.requestRoute({ poi_id: "TBF-1", name: "테스트 무장애 공원" });
await sleep(60);
window.NAVI.onUiAction({ action: "route_unavailable",
  payload: { reason: "out_of_service_area", kind: "목적지", place: "서울시청" } });
await sleep(20);
check("안내 전이면 대화 실패 신호로 이전 경로 표시를 정리한다", () => {
  assert.ok(!/테스트 무장애 공원 까지/.test($("naviSheetBody").textContent),
    "대화로 실패했는데 이전 경로가 화면에 남아 있다");
  assert.match($("naviStatus").textContent, /안양시 밖이라 경로를 안내할 수 없습니다/);
});


// ── 실시간 저상버스·역 설비 (v1.39.0, 02 v1.19.0) ──
const LIVE_ROUTE = JSON.parse(JSON.stringify(MMROUTE.ui_action.route));
LIVE_ROUTE.route_id = "r_live";
LIVE_ROUTE.routes[0].legs[1].realtime = {
  status: "success", items: [{ route_id: "241253001" }],
  next_low_floor: { route_id: "241253001", route_name: "2", predict_min: 4, stops_away: 2 },
};
LIVE_ROUTE.routes[0].legs[1].board.poi_id = "208000156";
LIVE_ROUTE.routes[0].legs.push({ kind: "subway", line: "1호선", station_cnt: 1, warnings: [], geometry: [],
  board: { name: "안양", poi_id: "3900039",
           facilities: { elevators: [{ exit_no: "2", detail_loc: "(2F) 1번출구 맞이방 서쪽" }, { exit_no: "내부", detail_loc: "x" }],
                         lifts: [], dis_toilet: "yes", safety_plate: "yes" } },
  alight: { name: "명학", poi_id: "KRNA_1_MHK", facilities: { elevators: [], lifts: [{ exit_no: "1", detail_loc: "계단 옆" }], dis_toilet: "unknown" } } });
LIVE_ROUTE.routes[0].steps[1].leg_ref = { kind: "bus", route_id: "241253001", route_name: "2",
  board_station_id: "208000156", board_name: "소방서", alight_station_id: "208000328" };
LIVE_ROUTE.routes[0].steps[2].leg_ref = LIVE_ROUTE.routes[0].steps[1].leg_ref;
const LIVE_PLAN = { status: "success", route_id: "r_live", mode_used: "walk_bus", mode_label: "도보+버스",
  ui_action: { action: "show_route", route: LIVE_ROUTE } };
let arrivalsResp = { status: "success", station_id: "208000156", items: [{ route_name: "2" }],
  next_low_floor: { route_name: "2", predict_min: 3, stops_away: 1 } };
const arrivalCalls = [];
const prevFetch2 = window.fetch;
window.fetch = async (url, opt) => {
  const u = String(url);
  if (u.includes("bus_arrivals")) { arrivalCalls.push(u); return { ok: true, json: async () => arrivalsResp }; }
  if (u.includes("plan_accessible_route")) { lastPlanQuery = u; return { ok: true, json: async () => LIVE_PLAN }; }
  return prevFetch2(url, opt);
};
NAV.clearRouteDisplay(); NAV.resetTrip();
NAV.requestRoute({ poi_id: "TBF-1", name: "테스트 무장애 공원" });
await sleep(60);
check("이동 방식 라벨은 요청 방식이 아니라 실제 구간(legs) 기준 (v1.41.0)", () => {
  // LIVE_ROUTE 는 mode 를 안 실었으므로 여기서 요청 방식만 지하철 포함으로 표시했다고 가정
  const NAVi = window.NAVI._internals();
  const noSub = JSON.parse(JSON.stringify(LIVE_ROUTE)); noSub.mode = "walk_bus_subway";
  noSub.routes[0].legs = noSub.routes[0].legs.filter((l) => l.kind !== "subway");
  NAVi.showRoute(noSub, "테스트 무장애 공원");
  const autoBtn = [...window.document.querySelectorAll(".mode-cards button")].find((b) => b.getAttribute("data-mode") === "auto");
  assert.match(autoBtn.textContent, /도보\+버스/);
  assert.doesNotMatch(autoBtn.textContent, /지하철/);
  NAV.requestRoute({ poi_id: "TBF-1", name: "테스트 무장애 공원" });
});
await sleep(60);
check("버스 카드: 실시간 저상 확인 결과가 고정 경고를 대체한다", () => {
  const cards = [...window.document.querySelectorAll(".leg-card")];
  const bus = cards.find((c) => /마을버스 2번/.test(c.textContent));
  assert.ok(bus, "버스 카드 없음");
  assert.match(bus.textContent, /저상 2번 약 4분 후 도착 \(2 정거장 전\)/);
  assert.doesNotMatch(bus.textContent, /보장되지 않습니다/);
});
check("지하철 카드: 승차역 승강기 출입구·장애인화장실, 하차역 리프트 경고", () => {
  const sub = [...window.document.querySelectorAll(".leg-card")].find((c) => /1호선/.test(c.textContent));
  assert.ok(sub, "지하철 카드 없음");
  assert.match(sub.textContent, /승차 안양역 승강기: 2번 출입구 — \(2F\) 1번출구 맞이방 서쪽 외 1곳 · 장애인화장실 있음/);
  assert.match(sub.textContent, /하차 명학역은 휠체어리프트만 있어/);
});
const startBtn2 = [...$("naviSheetBody").querySelectorAll("button")].find((b) => b.textContent === "안내 시작");
window.NAVI.attachWs(fakeWs);
startBtn2.dispatchEvent(new window.Event("click"));
await sleep(30);
check("안내 시작 시 nav_state 에 다음 승차 정류장·노선이 실린다", () => {
  const nav = wsSent.filter((m) => m.type === "nav_state" && m.route_id === "r_live");
  assert.ok(nav.length, "nav_state 없음");
  const last = nav.at(-1);
  assert.equal(last.board_station_id, "208000156");
  assert.equal(last.board_route_id, "241253001");
  assert.equal(last.board_stop_name, "소방서");
});
const nextBtn2 = [...$("naviSheetBody").querySelectorAll("button")].find((b) => b.textContent === "다음 ▶");
nextBtn2.dispatchEvent(new window.Event("click"));
await sleep(60);
check("승차 스텝: 실시간 도착정보를 조회해 카드에 표시하고 1회 음성 안내", () => {
  assert.ok(arrivalCalls.length >= 1, "bus_arrivals 미호출");
  assert.match(arrivalCalls[0], /station_id=208000156/);
  assert.match(arrivalCalls[0], /route_id=241253001/);
  const live = $("stepLive");
  assert.ok(live, "스텝 카드 실시간 표시 없음");
  assert.match(live.textContent, /저상 2번 약 3분 후 도착/);
  assert.ok(spoken.some((t) => /저상버스 2번이 약 3분 뒤 도착 예정/.test(t)), "저상 도착 음성 없음");
});
const spokenBeforeLive = spoken.length;
arrivalsResp = { status: "success", station_id: "208000156", items: [{ route_name: "2" }], next_low_floor: null };
await NAV.refreshArrivals({ board_station_id: "208000156", route_id: "241253001", route_name: "2" });
check("갱신 결과에 저상이 없으면 '저상이 아니다'로 표시하고 추가 음성은 없다", () => {
  assert.match($("stepLive").textContent, /지금 오는 2번 차량은 저상이 아닙니다/);
  assert.ok($("stepLive").classList.contains("off"));
  assert.equal(spoken.length, spokenBeforeLive);
});
arrivalsResp = { status: "unavailable", reason: "HTTP 403", items: [], next_low_floor: null };
await NAV.refreshArrivals({ board_station_id: "208000156", route_id: "241253001", route_name: "2" });
check("실시간 실패는 안내판 확인 문구로 — 안내는 계속", () => {
  assert.match($("stepLive").textContent, /실시간 도착정보를 받지 못했습니다/);
  assert.match($("naviSheetBody").textContent, /안내 2 \/ 4/);
});
nextBtn2.dispatchEvent(new window.Event("click"));
await sleep(30);
check("하차 스텝으로 넘어가면 실시간 표시가 사라지고 폴링이 멈춘다", () => {
  assert.equal($("stepLive"), null);
  assert.equal(NAV.arrivalPollingActive(), false);
});
window.fetch = prevFetch2;


// ── 상담 답변 숫자 표기 정규화·에코 판정 (v1.40.0) ──
const TN = window.__TEXT_NORM;
check("숫자 표기 정규화: 전화번호·주소·단위 수를 아라비아 숫자로", () => {
  assert.ok(TN, "__TEXT_NORM 노출 없음");
  assert.equal(TN.normalizeKoreanNumbers("대표전화는 일오칠칠에 천번입니다."), "대표전화는 1577-1000번입니다.");
  assert.equal(TN.normalizeKoreanNumbers("연락처는 공삼일 삼팔구 일이삼사입니다."), "연락처는 031-389-1234입니다.");
  assert.equal(TN.normalizeKoreanNumbers("안양지사는 관평로 백팔십이에 있습니다."), "안양지사는 관평로 182에 있습니다.");
  assert.equal(TN.normalizeKoreanNumbers("십오층입니다. 만원입니다."), "15층입니다. 10000원입니다.");
});
check("숫자 표기 정규화: 낱말·한 글자 수·이미 숫자인 문장은 그대로", () => {
  for (const t of ["구사일생으로 살아났다는 이야기입니다.", "이 층에 있어요. 삼층으로 가세요.", "그렇게 하십시오. 원래 그렇습니다.",
                   "관평로 182에 있고 대표전화는 1577-1000번입니다.", ""]) {
    assert.equal(TN.normalizeKoreanNumbers(t), t);
  }
});
check("에코 판정: 직전 상담원 발화 끝말과 같은 짧은 전사만 에코", () => {
  assert.equal(TN.looksLikeEcho("요", "지원 정책을 안내해 드릴게요"), true);
  assert.equal(TN.looksLikeEcho("게요.", "안내해 드릴게요."), true);
  assert.equal(TN.looksLikeEcho("네", "안내해 드릴게요"), false);
  assert.equal(TN.looksLikeEcho("아니요", "안내해 드릴게요"), false);
  assert.equal(TN.looksLikeEcho("", "안내해 드릴게요"), false);
});
check("상담 마이크 게이트: 상담원 음성 중·직후엔 지속 발화만 통과 (소스 레벨 가드)", () => {
  assert.match(HTML, /if \(!forced && aiAudioActive\(\)\) \{[\s\S]*?LOCAL_TTS_BARGE_RMS/, "상담 화면에도 barge-in 게이트가 적용돼야 한다");
  assert.doesNotMatch(HTML, /aiAudioActive\(\) && document\.getElementById\("view-navi"\)/, "navi 화면 한정 게이트가 남아 있다");
  assert.match(HTML, /AI_ECHO_TAIL_MS = 800/);
  assert.match(HTML, /echoTailActive\(\) && looksLikeEcho\(msg\.content, lastAiText\)/, "user_transcript 에코 억제 없음");
  assert.match(HTML, /echoTailActive\(\) && looksLikeEcho\(tr, lastAiText\)/, "STT 에코 억제 없음");
});

// ── v1.57.0 연속 횡단보도 체인 한 문장 발화 ──
{
  const NV = window.NAVI._internals();
  NV.resetTrip();
  const Q = (k) => [37.3891 - 0.0001 * k, 126.9487 - 0.0001 * k];
  const cw = (i, id, m, k) => ({ idx: i, maneuver: "crossing", link_type: "crossing", instruction: "횡단보도를 건너 " + m + "m 이동합니다.", distance_m: m, coord: Q(k), warnings: [], crosswalk_id: id });
  NV.showRoute({ status: "success", route_id: "r_chain", destination: { poi_id: "TBF-CH" }, routes: [{
    summary: { total_distance_m: 622, duration_sec: 600, max_slope_deg: 1, stairs_cnt: 0, crossing_cnt: 7, warnings: [] },
    geometry: [Q(0), Q(1), Q(2), Q(3), Q(4), Q(5), Q(6), Q(7), Q(8), Q(9)],
    steps: [
      { idx: 0, maneuver: "straight", instruction: "89m 직진합니다.", distance_m: 89, coord: Q(0), warnings: [] },
      cw(1, "2024120776", 11, 1), cw(2, "2024120776", 6, 2),
      cw(3, "2024120778", 27, 3), cw(4, "2024120778", 20, 4),
      cw(5, "2024120783", 15, 5), cw(6, "2024120783", 12, 6), cw(7, "2024120783", 8, 7),
      { idx: 8, maneuver: "right", instruction: "우회전 후 434m 이동합니다.", distance_m: 434, coord: Q(8), warnings: [] },
      { idx: 9, maneuver: "arrive", instruction: "목적지에 도착했습니다.", distance_m: 0, coord: Q(9), warnings: [] },
    ] }] }, "횡단보도 체인 테스트");
  check("횡단보도 체인 — 첫 조각에서 개수·총거리 한 문장, 같은 횡단보도 조각은 무음, 다음 횡단보도 진입만 짧게 (v1.57.0)", () => {
    assert.equal(NV.stepUtterance(1, true), "횡단보도 3개를 교통섬을 거쳐 연달아 건넙니다. 총 99m입니다.");
    assert.equal(NV.stepUtterance(2), "");
    assert.equal(NV.stepUtterance(3), "다음 횡단보도입니다.");
    assert.equal(NV.stepUtterance(4), "");
    assert.equal(NV.stepUtterance(5), "다음 횡단보도입니다.");
    assert.equal(NV.stepUtterance(6), "");
    assert.equal(NV.stepUtterance(7), "");
    assert.equal(NV.stepUtterance(8), "우회전 후 434m 이동합니다.");
  });
  check("횡단보도 체인 — 머리를 건너뛰고 조각에 들어서면 머리 문장을 대신 말한다 (v1.57.0)", () => {
    NV.resetTrip(); NV.showRoute({ status: "success", route_id: "r_chain_j", destination: { poi_id: "TBF-CHJ" }, routes: [{
      summary: { total_distance_m: 622, duration_sec: 600, max_slope_deg: 1, stairs_cnt: 0, crossing_cnt: 7, warnings: [] },
      geometry: [Q(0), Q(1), Q(2), Q(3), Q(4), Q(5), Q(6), Q(7), Q(8), Q(9)],
      steps: [
        { idx: 0, maneuver: "straight", instruction: "89m 직진합니다.", distance_m: 89, coord: Q(0), warnings: [] },
        cw(1, "2024120776", 11, 1), cw(2, "2024120776", 6, 2), cw(3, "2024120778", 27, 3), cw(4, "2024120778", 20, 4),
        cw(5, "2024120783", 15, 5), cw(6, "2024120783", 12, 6), cw(7, "2024120783", 8, 7),
        { idx: 8, maneuver: "right", instruction: "우회전 후 434m 이동합니다.", distance_m: 434, coord: Q(8), warnings: [] },
        { idx: 9, maneuver: "arrive", instruction: "목적지에 도착했습니다.", distance_m: 0, coord: Q(9), warnings: [] },
      ] }] }, "체인 점프");
    // 새 경로라 아직 어느 머리도 발화되지 않았으니 조각 2 에서 머리 문장이 나와야 한다
    assert.equal(NV.stepUtterance(2, true), "횡단보도 3개를 교통섬을 거쳐 연달아 건넙니다. 총 99m입니다.");
    assert.equal(NV.stepUtterance(4, true), "");                 // 머리를 말한 뒤 같은 횡단보도 조각은 무음
    assert.equal(NV.stepUtterance(5, true), "다음 횡단보도입니다.");
  });
  // 노드 스텝(crossing_point) 뒤에 체인이 오면 체인 문장으로 잇고, 경고는 노드+체인 합집합
  NV.showRoute({ status: "success", route_id: "r_chain_np", destination: { poi_id: "TBF-CHN" }, routes: [{
    summary: { total_distance_m: 60, duration_sec: 60, max_slope_deg: 1, stairs_cnt: 0, crossing_cnt: 2, warnings: [] },
    geometry: [Q(0), Q(1), Q(2), Q(3), Q(4)],
    steps: [
      { idx: 0, maneuver: "straight", instruction: "20m 직진합니다.", distance_m: 20, coord: Q(0), warnings: [] },
      { idx: 1, maneuver: "crossing_point", instruction: "횡단보도가 있습니다. 횡단보도를 건너세요. (턱낮춤 미상)", distance_m: 0, coord: Q(1), warnings: ["턱낮춤 미상"] },
      { idx: 2, maneuver: "crossing", link_type: "crossing", instruction: "횡단보도를 건너 11m 이동합니다.", distance_m: 11, coord: Q(1), warnings: [], crosswalk_id: "A" },
      { idx: 3, maneuver: "crossing", link_type: "crossing", instruction: "횡단보도를 건너 27m 이동합니다.", distance_m: 27, coord: Q(2), warnings: ["경사 4.6도 구간"], crosswalk_id: "B" },
      { idx: 4, maneuver: "arrive", instruction: "목적지에 도착했습니다.", distance_m: 0, coord: Q(4), warnings: [] },
    ] }] }, "노드+체인");
  check("노드 스텝 뒤 체인 — 한 문장·경고 합집합·머리 조각은 무음 표시 (v1.57.0)", () => {
    assert.equal(NV.stepUtterance(1, true), "횡단보도 2개를 교통섬을 거쳐 연달아 건넙니다. 총 38m입니다. (턱낮춤 미상, 경사 4.6도 구간)");
    assert.equal(NV.stepUtterance(3, true), "다음 횡단보도입니다.");
  });
  // 직진으로 지나는 교차로의 옆길 횡단보도(crossing_ahead) — "건넌 뒤"를 덧붙이지 않고 노드 문장 + 다음 문장
  NV.showRoute({ status: "success", route_id: "r_ahead", destination: { poi_id: "TBF-AH" }, routes: [{
    summary: { total_distance_m: 220, duration_sec: 200, max_slope_deg: 1, stairs_cnt: 0, crossing_cnt: 0, warnings: [] },
    geometry: [Q(0), Q(1), Q(2), Q(3)],
    steps: [
      { idx: 0, maneuver: "depart", instruction: "안양로를 따라 100m 앞으로 이동합니다.", distance_m: 100, coord: Q(0), warnings: [] },
      { idx: 1, maneuver: "crossing_point", instruction: "교차로입니다. 왼쪽 보도로 가는 중이면 옆길 횡단보도를 건넙니다. (턱낮춤 없음)", distance_m: 0, coord: Q(1), warnings: ["턱낮춤 없음"], crossing_ahead: true, crossing_side: "left", crossing_length_m: 18, crosswalk_ids: ["K1"] },
      { idx: 2, maneuver: "straight", instruction: "안양로를 따라 120m 직진합니다.", distance_m: 120, coord: Q(1), warnings: [] },
      { idx: 3, maneuver: "arrive", instruction: "목적지에 도착했습니다.", distance_m: 0, coord: Q(3), warnings: [] },
    ] }] }, "옆길 횡단보도");
  check("직진 교차로의 옆길 횡단보도 — '건넌 뒤' 없이 잇고 다음 스텝은 무음 표시 (v1.59.1)", () => {
    const u = NV.stepUtterance(1, true);
    assert.equal(u, "교차로입니다. 왼쪽 보도로 가는 중이면 옆길 횡단보도를 건넙니다. (턱낮춤 없음) 안양로를 따라 120m 직진합니다.");
    assert.ok(!/건넌 뒤/.test(u));
  });
  // 모퉁이 ㄷ자 횡단 — 경계에서 방향이 90° 꺾이면 "교통섬을 거쳐"를 말하지 않는다
  const R = [[37.3891, 126.9487], [37.3891, 126.9489], [37.3893, 126.9489], [37.3895, 126.9489]];
  NV.showRoute({ status: "success", route_id: "r_corner", destination: { poi_id: "TBF-CR" }, routes: [{
    summary: { total_distance_m: 60, duration_sec: 60, max_slope_deg: 1, stairs_cnt: 0, crossing_cnt: 2, warnings: [] },
    geometry: R,
    steps: [
      { idx: 0, maneuver: "crossing", link_type: "crossing", instruction: "횡단보도를 건너 18m 이동합니다.", distance_m: 18, coord: R[0], warnings: [], crosswalk_id: "E" },
      { idx: 1, maneuver: "crossing", link_type: "crossing", instruction: "횡단보도를 건너 22m 이동합니다.", distance_m: 22, coord: R[1], warnings: [], crosswalk_id: "F" },
      { idx: 2, maneuver: "arrive", instruction: "목적지에 도착했습니다.", distance_m: 0, coord: R[2], warnings: [] },
    ] }] }, "모퉁이 횡단");
  check("모퉁이 ㄷ자 횡단 — 교통섬 문구 없이 개수·총거리만 (v1.57.0)", () => {
    assert.equal(NV.stepUtterance(0), "횡단보도 2개를 연달아 건넙니다. 총 40m입니다.");
  });
  // crosswalk_id 가 없으면(경로 서비스 구버전) 조각 수로 세되, 한 조각뿐인 횡단보도는 종전 문장 그대로
  NV.showRoute({ status: "success", route_id: "r_chain2", destination: { poi_id: "TBF-CH2" }, routes: [{
    summary: { total_distance_m: 60, duration_sec: 60, max_slope_deg: 1, stairs_cnt: 0, crossing_cnt: 1, warnings: [] },
    geometry: [Q(0), Q(1), Q(2)],
    steps: [
      { idx: 0, maneuver: "straight", instruction: "20m 직진합니다.", distance_m: 20, coord: Q(0), warnings: [] },
      { idx: 1, maneuver: "crossing", link_type: "crossing", instruction: "횡단보도를 건너 14m 이동합니다.", distance_m: 14, coord: Q(1), warnings: [] },
      { idx: 2, maneuver: "arrive", instruction: "목적지에 도착했습니다.", distance_m: 0, coord: Q(2), warnings: [] },
    ] }] }, "단일 횡단보도");
  check("횡단보도 하나뿐이면 종전 문장 그대로 (v1.57.0)", () => {
    assert.equal(NV.stepUtterance(1), "횡단보도를 건너 14m 이동합니다.");
  });
  NV.showRoute({ status: "success", route_id: "r_chain3", destination: { poi_id: "TBF-CH3" }, routes: [{
    summary: { total_distance_m: 60, duration_sec: 60, max_slope_deg: 1, stairs_cnt: 0, crossing_cnt: 3, warnings: [] },
    geometry: [Q(0), Q(1), Q(2), Q(3), Q(4)],
    steps: [
      { idx: 0, maneuver: "straight", instruction: "20m 직진합니다.", distance_m: 20, coord: Q(0), warnings: [] },
      { idx: 1, maneuver: "crossing", link_type: "crossing", instruction: "횡단보도를 건너 11m 이동합니다.", distance_m: 11, coord: Q(1), warnings: [] },
      { idx: 2, maneuver: "crossing", link_type: "crossing", instruction: "횡단보도를 건너 6m 이동합니다.", distance_m: 6, coord: Q(2), warnings: ["턱낮춤 미상"] },
      { idx: 3, maneuver: "crossing", link_type: "crossing", instruction: "횡단보도를 건너 27m 이동합니다.", distance_m: 27, coord: Q(3), warnings: [] },
      { idx: 4, maneuver: "arrive", instruction: "목적지에 도착했습니다.", distance_m: 0, coord: Q(4), warnings: [] },
    ] }] }, "관리번호 없는 체인");
  check("crosswalk_id 없는 체인(구버전 02) — 개수 없이 총거리만, 조각은 무음 (v1.57.0)", () => {
    assert.equal(NV.stepUtterance(1, true), "횡단보도를 연달아 건넙니다. 총 44m입니다. (턱낮춤 미상)");
    assert.equal(NV.stepUtterance(2), "");
    assert.equal(NV.stepUtterance(3), "");
  });
}

// ── v1.43.0 안내 발화 큐 · 횡단보도 병합 발화 · 진행거리 기준 전환 ──
{
  const NV = window.NAVI._internals();
  NV.resetTrip();
  // 스텝 좌표를 geometry 위에 둔다: 출발 → (105m) 횡단보도 노드 → 같은 좌표에서 횡단보도 링크(14m) → (14m) 좌회전 → (60m) 도착
  const P0 = [37.3900, 126.9500], P1 = [37.39094, 126.9500], P2 = [37.39107, 126.9500], P3 = [37.39161, 126.9500];
  NV.showRoute({ status: "success", route_id: "r_cw", destination: { poi_id: "TBF-CW" }, routes: [{
    summary: { total_distance_m: 193, duration_sec: 240, max_slope_deg: 1, stairs_cnt: 0, crossing_cnt: 1, warnings: [] },
    geometry: [P0, P1, P2, P3],
    steps: [
      { idx: 0, maneuver: "depart", instruction: "105m 앞으로 이동합니다.", distance_m: 105, coord: P0, warnings: [] },
      { idx: 1, maneuver: "crossing_point", instruction: "횡단보도가 있습니다. 횡단보도를 건너세요. (턱낮춤 미상)", distance_m: 0, coord: P1, warnings: ["턱낮춤 미상"] },
      { idx: 2, maneuver: "crossing", link_type: "crossing", instruction: "횡단보도를 건너 14m 이동합니다.", distance_m: 14, coord: P1, warnings: [] },
      { idx: 3, maneuver: "left", instruction: "좌회전 후 60m 이동합니다.", distance_m: 60, coord: P2, warnings: [] },
      { idx: 4, maneuver: "arrive", instruction: "목적지에 도착했습니다.", distance_m: 0, coord: P3, warnings: [] },
    ] }] }, "횡단보도 테스트");
  check("횡단보도 노드 스텝은 다음 링크 스텝과 한 문장으로 발화 (v1.43.0)", () => {
    assert.equal(NV.stepUtterance(1), "횡단보도가 있습니다. 횡단보도를 건너 14m 이동합니다. (턱낮춤 미상)");
    assert.equal(NV.stepUtterance(0), "105m 앞으로 이동합니다.");
    assert.equal(NV.stepUtterance(3), "좌회전 후 60m 이동합니다.");
  });
  // 가상 시계로 실보행 재현 — 1초마다 1m 씩 북쪽으로
  const realNow = window.Date.now; let vnow = realNow(); window.Date.now = () => vnow;   // 페이지 쪽 시계를 가상으로
  spoken.length = 0;
  NV.startGuidance();
  await sleep(5);
  const before = spoken.length;
  for (let t = 1; t <= 200; t++) {
    vnow += 1000;
    NV.setHere({ lat: P0[0] + 0.000009 * t, lng: P0[1] });
    NV.advanceStep();
    NV.drainSpeak();
    await sleep(0);   // 서버 합성 fetch 스텁(비동기) → 폴백 발화가 기록되도록 마이크로태스크를 비운다
  }
  vnow += 20000; NV.drainSpeak(); await sleep(5);
  const busyAfter = NV.speakBusy();
  window.Date.now = realNow;
  check("실보행: 노드 스텝→링크 스텝이 한 번만, 끊기지 않고 발화되고 다음 안내로 이어진다 (v1.43.0)", () => {
    // 도착 확인 질문은 실제 시간 0.5초 주기로 뜨므로 측정에서 뺀다 — 질문 자체는 v1.46.0 블록에서 검사
    const stepSpeaks = spoken.slice(before).filter((t) => !/다음 안내까지|처음 화면으로 돌아갈까요/.test(t));
    assert.deepEqual(stepSpeaks, [
      "횡단보도가 있습니다. 횡단보도를 건너 14m 이동합니다. (턱낮춤 미상)",
      "좌회전 후 60m 이동합니다.",
      "목적지에 도착했습니다.",   // 종료 확인 질문은 확인 창이 뜰 때 말한다 (v1.46.0)
    ], JSON.stringify(spoken.slice(before)));
    // 막혀 있지 않은지만 본다 — 실제 시간으로 뜬 도착 확인 질문이 지금 재생 중일 수는 있다
    assert.ok(!busyAfter || spoken.slice(before).some((t) => /처음 화면으로 돌아갈까요/.test(t)), "안내 음성이 끝나지 않았다");
  });
  NV.cancelArrivalReset();   // 이 블록은 발화만 본다 — 첫 화면 복귀는 v1.44.0 블록에서 따로 검증
  check("스텝 안내가 대기 중이면 중간 거리 안내는 버린다 / 즉시 발화는 대기열을 비운다 (v1.43.0)", () => {
    NV.speak("첫 스텝 안내입니다 첫 스텝 안내입니다", { queue: true, kind: "step" });   // 재생 중(최소 보장 시간 안)
    NV.speak("두 번째 스텝 안내입니다", { queue: true, kind: "step" });
    NV.speak("다음 안내까지 약 300미터입니다", { queue: true, kind: "interim" });
    assert.equal(NV.speakBusy(), true);
    NV.speak("경로를 벗어나셨어요.");   // 즉시 발화 — 대기열 폐기
    assert.equal(NV.speakBusy(), true, "즉시 발화도 재생 중으로 잡혀야 한다");
  });
  await sleep(5);
  check("즉시 발화가 대기열을 비우고 마지막에 재생된다 (v1.43.0)", () => {
    assert.equal(spoken.at(-1), "경로를 벗어나셨어요.");
    assert.equal(spoken.includes("두 번째 스텝 안내입니다"), false, "폐기됐어야 할 대기 안내가 재생됐다");
    assert.equal(spoken.includes("다음 안내까지 약 300미터입니다"), false, "폐기됐어야 할 중간 안내가 재생됐다");
  });
  check("모의 주행은 안내 음성이 재생 중이면 가상 이동을 멈춘다 (소스 레벨 가드)", () => {
    assert.match(HTML, /_drainSpeak\(\);\s*if\(speakBusy\(\)\) return;\s*\/\/ 안내 음성이 끝날 때까지 가상 이동 일시정지/);
    assert.match(HTML, /if\(_reachedStep\(simPos, stepIdx\+1\)\)/);
    assert.match(HTML, /if\(_reachedStep\(here, stepIdx\+1\)\)/);
  });
  NV.cancelArrivalReset();   // 블록 격리 — 도착 확인 창·대기 중 발화가 다음 블록으로 새지 않도록 (v1.46.0)
  NV.stopSpeak();
  NV.resetTrip();
}

// ── v1.43.1 합성 대기 안전 — 서버 TTS 가 5~9초 걸려도 잘리거나 폐기되지 않는다 ──
{
  const NV = window.NAVI._internals();
  const realNow2 = window.Date.now; let vnow2 = realNow2() + 60000; window.Date.now = () => vnow2;   // 앞 블록의 발화가 끝난 뒤
  const prevFetch3 = window.fetch;
  let pendingTts = [];                       // 지연 합성: resolve 를 손으로 호출
  window.fetch = async (url, opt) => {
    const u = String(url);
    if (u.includes("/api/v1/tts")) return new Promise((res) => pendingTts.push({ url: u, res }));
    return prevFetch3(url, opt);
  };
  const played = [];
  window.URL.createObjectURL = () => "blob:x";
  window.Audio = function(){ const self = this; this.duration = 3.0; this.play = () => { played.push(self); return Promise.resolve(); }; this.pause = () => { self.paused = true; }; };
  const resolveOne = (i = 0) => { const p = pendingTts.splice(i, 1)[0]; if (p) p.res({ ok: true, blob: async () => ({}) }); };

  NV.stopSpeak(); pendingTts.length = 0;   // 앞 블록에서 넘어온 대기 발화를 비우고 시작한다 (v1.46.0)
  NV.speak("첫 안내 문장입니다", { queue: true, kind: "step" });
  await sleep(2);
  check("합성 대기 중에는 추정 길이가 지나도 busy 를 유지한다 (v1.43.1)", () => {
    assert.equal(pendingTts.length, 1, "합성 요청이 하나 나가야 한다");
    vnow2 += 6000;                          // 종전 창(추정×1.3+1s ≈ 4.9s)을 넘겨도
    assert.equal(NV.speakBusy(), true);
  });
  NV.speak("두 번째 안내 문장입니다", { queue: true, kind: "step" });
  await sleep(2);
  check("합성 대기 중 도착한 다음 스텝은 앞 안내를 끊지 않고 대기열에 남는다 (v1.43.1)", () => {
    assert.equal(pendingTts.length, 1, "대기 중인 문장을 끊고 새로 합성하면 안 된다");
    assert.equal(played.length, 0);
  });
  resolveOne(); await sleep(5);
  check("합성이 끝나면 실제 재생 시작 시각 + duration 으로 종료를 판정한다 (v1.43.1)", () => {
    assert.equal(played.length, 1, "첫 문장이 재생돼야 한다");
    vnow2 += 1500; NV.drainSpeak();
    assert.equal(played[0].paused, undefined, "재생 1.5초 만에 끊겼다");
    assert.equal(pendingTts.length, 0, "재생 중엔 다음 합성을 시작하지 않는다");
  });
  vnow2 += 3000 * 1.3 + 1100; NV.drainSpeak(); await sleep(5);   // onended 가 없어도 상한이 지나면 다음으로
  check("상한이 지나면 대기열의 다음 문장을 합성한다 (v1.43.1)", () => {
    assert.equal(pendingTts.length, 1, "대기 중: " + JSON.stringify(pendingTts.map((p) => decodeURIComponent(p.url).slice(-60))));
    assert.match(pendingTts[0].url, /%EB%91%90%20%EB%B2%88%EC%A7%B8|두 번째/);
  });
  // 합성이 12초를 넘기면 내장 TTS 로 대신 말하고, 늦게 온 서버 음성은 재생하지 않는다
  const spokenBefore3 = spoken.length;
  vnow2 += 12100; await sleep(20);
  check("합성이 12초를 넘기면 내장 TTS 로 대신 말한다 (v1.43.1)", () => {
    // 실제 타이머는 실시간이라 안 돌았다 → drainSpeak 의 지각 폴백 경로
    NV.drainSpeak();
    assert.equal(spoken.slice(spokenBefore3).filter((t) => t === "두 번째 안내 문장입니다").length, 1);
  });
  resolveOne(); await sleep(5);
  check("늦게 도착한 서버 음성은 재생하지 않는다 — 중복 재생 방지 (v1.43.1)", () => {
    assert.equal(played.length, 1, "폴백 후 서버 음성이 또 재생됐다");
  });
  check("같은 문장의 합성 요청은 한 번만 나간다 / 모바일은 브라우저 STT 를 쓰지 않는다 (소스 레벨 가드)", () => {
    assert.match(HTML, /if\(ttsPending\[key\]\) return ttsPending\[key\];/);
    assert.match(HTML, /if \(isMobileUA\(\)\) return false;/);
    assert.match(HTML, /try\{ prefetchTts\(\); \}catch\(e\)\{ _ign\(e\); \}/, "경로 표시 시점 프리페치 없음");
  });
  NV.resetTrip(); NV.speak("정리");   // 대기열·타이머 정리
  window.fetch = prevFetch3; window.Date.now = realNow2;
}

// ── v1.43.2 실기기 확인 라운드 2 — 모의주행 barge-in 없음·실안내 barge 임계 상향·프리페치 한도 중단 (소스 레벨 가드) ──
check("모의 주행 중에는 barge-in 으로 안내를 끊지 않고, 실안내 barge-in 은 0.035/0.8초 임계 (v1.43.2)", () => {
  assert.match(HTML, /function bargeStop\(\)\{\s*if\(simActive\) return;/);
  // v1.45.0: 연속 6청크 조건은 실기기에서 질문을 전부 놓쳤다 → 창 판정(8청크 중 4, 0.028) + 프리롤
  assert.match(HTML, /const NAVI_BARGE_RMS = 0\.028;/);
  assert.match(HTML, /const NAVI_BARGE_WIN = 8;/);
  assert.match(HTML, /const NAVI_BARGE_NEED = 4;/);
  assert.match(HTML, /sendActivity\("navi_barge"\)/);
});
check("프리페치는 합성 한도 소진(503)을 받으면 멈추고, 일시 실패는 2초 뒤 계속한다 (v1.43.2)", () => {
  assert.match(HTML, /e\.quota = \(r\.status === 503\)/);
  assert.match(HTML, /if\(err && err\.quota\)\{ queue\.length = 0; return; \}/);
  assert.match(HTML, /setTimeout\(r, 2000\)/);
});

// ── v1.44.0 실증 라운드 3 (2026-09-03) — 도착 자동 종료 · 현재 위치 버튼 · 지도 재시도 · 구간별 경로선 · 레이아웃 ──
{
  const NV = window.NAVI._internals();
  NV.resetTrip();
  window.show("view-navi");
  // 중간 안내 — 짧은 스텝·투영 튐 (v2.13.0, #369)
  {
    const A0 = [37.3900, 126.9500];
    const pt = (m) => [37.3900 + m / 110540, 126.9500];                       // 북쪽으로 m 미터
    NV.showRoute({ status: "success", route_id: "r_v2130", destination: { poi_id: "x" }, routes: [{
      summary: { total_distance_m: 640, duration_sec: 600, max_slope_deg: 1, stairs_cnt: 0, crossing_cnt: 0, warnings: [] },
      geometry: [A0, pt(80), pt(580), pt(640)],
      steps: [
        { idx: 0, maneuver: "depart", instruction: "80m 앞으로 이동합니다.", distance_m: 80, coord: A0, warnings: [] },
        { idx: 1, maneuver: "straight", instruction: "500m 직진합니다.", distance_m: 500, coord: pt(80), warnings: [] },
        { idx: 2, maneuver: "left", instruction: "좌회전 후 60m 이동합니다.", distance_m: 60, coord: pt(580), warnings: [] },
        { idx: 3, maneuver: "arrive", instruction: "도착", distance_m: 0, coord: pt(640), warnings: [] },
      ] }] }, "v2130");
    NV.startGuidance();
    const ll = (m) => ({ lat: pt(m)[0], lng: pt(m)[1] });
    check("150m 보다 짧은 스텝 시작 직후에는 '약 150미터'를 말하지 않는다 (v2.13.0)", () => {
      NV.setStepIdxForTest(0); NV.interimAnnounce(ll(5), 5);               // 다음 안내까지 75m — 스텝 길이 80m
      assert.ok(!NV.interimDone()["0:150"], "80m 스텝에서 150미터 안내");
    });
    check("긴 스텝은 기준 거리 바로 아래에서 한 번 말한다 (v2.13.0)", () => {
      NV.setStepIdxForTest(1);
      NV.interimAnnounce(ll(240), 240);                                        // 남은 340m — 아직
      assert.ok(!NV.interimDone()["1:300"]);
      NV.interimAnnounce(ll(300), 300);                                        // 남은 280m
      assert.ok(NV.interimDone()["1:300"]);
      NV.interimAnnounce(ll(370), 370);                                        // 남은 210m — 150 창(110~150) 아님
      assert.ok(!NV.interimDone()["1:150"]);
      NV.interimAnnounce(ll(450), 450);                                        // 남은 130m
      assert.ok(NV.interimDone()["1:150"]);
    });
    check("위치 투영이 지나온 구간으로 튀면 중간 안내를 하지 않는다 (v2.13.0)", () => {
      NV.setStepIdxForTest(1); delete NV.interimDone()["1:300"];
      NV.interimAnnounce(ll(0), 0);                                            // 스텝 시작(80m)보다 80m 뒤
      assert.ok(!NV.interimDone()["1:300"]);
    });
    window.NAVI._internals().clearRouteDisplay();
  }
  check("상태 줄 닫기 — 같은 문구는 다시 안 띄우고 새 문구는 띄운다 (v2.13.0)", () => {
    const st = $("naviStatus"), bt = $("naviStatusClose");
    window.NAVI._internals(); // noop
    st.textContent = "이 서비스는 안양시 지역만 안내합니다. 지도를 눌러 출발지를 지정해 주세요.";
    bt.dispatchEvent(new window.Event("click"));
    assert.ok(st.classList.contains("navi-status--closed") && bt.hidden);
    assert.equal(st.textContent, "이 서비스는 안양시 지역만 안내합니다. 지도를 눌러 출발지를 지정해 주세요.");   // 닫기 단추 글자가 섞이지 않는다
    NV.statusForTest && NV.statusForTest("이 서비스는 안양시 지역만 안내합니다. 지도를 눌러 출발지를 지정해 주세요.");
    assert.ok(st.classList.contains("navi-status--closed"), "같은 문구로 다시 열림");
    NV.statusForTest("경로를 표시했습니다.");
    assert.ok(!st.classList.contains("navi-status--closed") && !bt.hidden, "새 문구인데 닫혀 있음");
  });
  // 역 → 출구 연결선 (v2.12.0, #367) — 지하철 구간은 역 대표점에서 끝나고 도보는 출구 앞에서 시작한다
  {
    const W0 = [37.4182, 126.9183], WB = [37.41890, 126.90922];          // 도보 → 관악역 2번 출구 앞
    const SB = [37.419578, 126.908476], SA = [37.384435, 126.935579];   // 관악역·명학역 대표점(지하철 구간 선 끝)
    const XA = { lat: 37.3854642, lng: 126.9350199 };                    // 명학역 1번 출구
    const W1 = [37.3854642, 126.9350199], WE = [37.384688, 126.931893];
    NV.showRoute({ status: "success", route_id: "r_v2120", mode: "walk_subway", destination: { poi_id: "16779" }, routes: [{
      summary: { total_distance_m: 6000, duration_sec: 2000, max_slope_deg: 1, stairs_cnt: 0, crossing_cnt: 0, warnings: [] },
      geometry: [W0, WB, SB, SA, W1, WE],
      legs: [
        { kind: "walk", geometry: [W0, WB] },
        { kind: "subway", line: "1호선", geometry: [SB, SA], station_cnt: 2, warnings: [],
          board: { name: "관악" }, alight: { name: "명학" },
          board_exit: { exit_no: "2", lat: 37.4188986, lng: 126.9092237 }, alight_exit: { exit_no: "1", lat: XA.lat, lng: XA.lng } },
        { kind: "walk", geometry: [W1, WE] },
      ],
      steps: [
        { idx: 0, maneuver: "depart", instruction: "앞으로 이동합니다.", distance_m: 900, coord: W0, warnings: [] },
        { idx: 1, maneuver: "subway_board", instruction: "관악역에서 승차합니다", distance_m: 0, coord: SB, warnings: [] },
        { idx: 2, maneuver: "subway_alight", instruction: "명학역에서 하차합니다", distance_m: 0, coord: SA, warnings: [] },
        { idx: 3, maneuver: "station_exit", instruction: "명학역 1번 출구입니다.", distance_m: 0, coord: W1, warnings: [] },
        { idx: 4, maneuver: "arrive", instruction: "목적지에 도착했습니다.", distance_m: 0, coord: WE, warnings: [] },
      ] }] }, "v2120 테스트");
    check("지하철 구간 앞뒤로 역 ↔ 출구 연결선을 그린다 (v2.12.0)", () => {
      const lines = NV.routeLines();
      assert.equal(lines.length, 5, "구간 3 + 연결선 2 가 아님");
      const conn = lines.filter((l) => l.opts && l.opts.strokeStyle === "shortdot");
      assert.equal(conn.length, 2, "연결선(옅은 점선) 수");
      const pts = (l) => JSON.parse(JSON.stringify(l.opts.path.map((p) => [p.a, p.b])));   // 창(jsdom) 배열 → 이 쪽 배열
      // 승차: 도보 끝 → 관악역 2번 출구 → 역 대표점
      assert.deepEqual(pts(conn[0]), [WB, [37.4188986, 126.9092237], SB]);
      // 하차: 역 대표점 → 명학역 1번 출구 (도보 첫 점이 출구와 같은 자리면 한 점으로 끝난다 — 같은 점 반복은 길이 0)
      assert.deepEqual(pts(conn[1])[0], SA);
      assert.deepEqual(pts(conn[1])[1], W1);
      assert.notEqual(NV.routeLines()[0].opts.strokeStyle, "shortdot", "첫 줄(routeLine)이 연결선이 됨");
    });
    check("도보만 있는 경로·출구 좌표가 붙어 있는 경로에는 연결선이 없다 (v2.12.0)", () => {
      NV.showRoute({ status: "success", route_id: "r_v2120b", destination: { poi_id: "x" }, routes: [{
        summary: { total_distance_m: 100, duration_sec: 90, max_slope_deg: 1, stairs_cnt: 0, crossing_cnt: 0, warnings: [] },
        geometry: [W1, WE], legs: [{ kind: "walk", geometry: [W1, WE] }],
        steps: [{ idx: 0, maneuver: "depart", instruction: "앞으로", distance_m: 100, coord: W1, warnings: [] },
                { idx: 1, maneuver: "arrive", instruction: "도착", distance_m: 0, coord: WE, warnings: [] }] }] }, "도보");
      assert.equal(NV.routeLines().filter((l) => l.opts && l.opts.strokeStyle === "shortdot").length, 0);
    });
  }
  const P0 = [37.3900, 126.9500], P1 = [37.39050, 126.9500];
  const mmLegs = [
    { kind: "walk", geometry: [P0, P1] },
    { kind: "bus", geometry: [P1, [37.3920, 126.9500]], route: { name: "10-1" } },
    { kind: "walk", geometry: [[37.3920, 126.9500], [37.3925, 126.9500]] },
  ];
  NV.showRoute({ status: "success", route_id: "r_v144", destination: { poi_id: "TBF-144" }, routes: [{
    summary: { total_distance_m: 280, duration_sec: 300, max_slope_deg: 1, stairs_cnt: 0, crossing_cnt: 0, warnings: [] },
    geometry: [P0, P1, [37.3920, 126.9500], [37.3925, 126.9500]],
    legs: mmLegs,
    steps: [
      { idx: 0, maneuver: "depart", instruction: "55m 앞으로 이동합니다.", distance_m: 55, coord: P0, warnings: [] },
      { idx: 1, maneuver: "bus_board", instruction: "정류장에서 10-1번 버스에 승차합니다", distance_m: 0, coord: P1, warnings: [] },
      { idx: 2, maneuver: "bus_alight", instruction: "하차합니다", distance_m: 0, coord: [37.3920, 126.9500], warnings: [] },
      { idx: 3, maneuver: "arrive", instruction: "목적지에 도착했습니다.", distance_m: 0, coord: [37.3925, 126.9500], warnings: [] },
    ] }] }, "v144 테스트");
  check("구간(legs)이 있으면 경로선을 구간별로 나눠 그린다 — 도보 실선·버스 점선 (v1.44.0)", () => {
    assert.equal(NV.routeLines().length, 3, "구간 수만큼 폴리라인이 아님");
    assert.match(HTML, /strokeStyle:"shortdash"/, "대중교통 구간 점선 스타일 없음");
  });
  check("현재 위치 버튼이 신고 버튼 줄(지도 위)에 있고 기본은 추적 중", () => {
    const lb = $("naviLocBtn");
    assert.ok(lb, "현재 위치 버튼 없음");
    assert.equal(lb.parentElement, $("naviReportBtn").parentElement, "신고 버튼과 같은 컨테이너가 아님");
    assert.match(HTML, /\.locbtn\{position:absolute;right:12px;bottom:12px/);
    assert.equal(lb.getAttribute("aria-pressed"), "true");
  });
  // 안내 시작 → 지도를 끌면 추적 해제, 버튼으로 복귀
  const realNow4 = window.Date.now; let vnow4 = realNow4() + 120000; window.Date.now = () => vnow4;
  spoken.length = 0;
  NV.startGuidance();
  await sleep(5);
  const mapEl = $("naviMap");
  const pd = new window.Event("pointerdown"); pd.clientX = 100; pd.clientY = 100; mapEl.dispatchEvent(pd);
  const pm = new window.Event("pointermove"); pm.clientX = 160; pm.clientY = 100; mapEl.dispatchEvent(pm);
  const pu = new window.Event("pointerup"); mapEl.dispatchEvent(pu);
  check("안내 중 지도를 끌면 현재 위치 추적이 풀린다 (v1.44.0)", () => {
    assert.equal(NV.followMe(), false);
    assert.equal($("naviLocBtn").getAttribute("aria-pressed"), "false");
    assert.ok($("naviLocBtn").classList.contains("off"));
  });
  const centersBefore = mapCalls.filter((c) => c[0] === "setCenter").length;
  NV.setHere({ lat: 37.39010, lng: 126.9500 }); NV.advanceStep();
  window.NAVI._internals();   // followCamera 는 watchPosition 콜백에서 불린다 — 직접 흉내
  check("추적이 풀린 동안은 위치 갱신에도 카메라를 옮기지 않는다 (소스 가드)", () => {
    assert.match(HTML, /if\(!map \|\| !guiding \|\| !followMe\) return;/);
  });
  $("naviLocBtn").dispatchEvent(new window.Event("click"));
  check("현재 위치 버튼 -> 추적 재개 + 지도 중심 이동", () => {
    assert.equal(NV.followMe(), true);
    assert.equal($("naviLocBtn").getAttribute("aria-pressed"), "true");
    assert.ok(mapCalls.filter((c) => c[0] === "setCenter").length > centersBefore, "setCenter 호출 없음");
  });
  // 승차 구간에서는 경로선(정류장을 이은 직선)에서 멀어져도 이탈이 아니다
  const offBefore = spoken.filter((s) => /벗어나/.test(s)).length;
  NV.setHere({ lat: 37.39050, lng: 126.9500 }); NV.advanceStep(); NV.drainSpeak();   // bus_board 도달
  check("승차 스텝으로 전환", () => assert.match(window.document.querySelector(".step-now .ins").textContent, /승차/));
  for (let i = 0; i < 6; i++) {
    vnow4 += 5000;
    watchCb({ coords: { latitude: 37.3910, longitude: 126.9520, accuracy: 5 } });   // 경로선에서 170m 밖
  }
  check("버스 승차 구간에서는 경로선을 벗어나도 이탈 안내를 하지 않는다 (v1.44.0)", () => {
    assert.equal(spoken.filter((s) => /벗어나/.test(s)).length, offBefore);
    assert.match(HTML, /if\(\/_board\$\/\.test\(String\(cur\.maneuver\|\|""\)\)\)\{ offRouteCnt = 0; offRouteSince = 0; return; \}/);
  });
  // 도착 → 종료 확인 창 → 첫 화면(관광지 목록) 복귀 (v1.46.0)
  NV.setHere({ lat: 37.3920, lng: 126.9500 }); NV.advanceStep(); NV.drainSpeak();   // 하차
  vnow4 += 5000;
  NV.setHere({ lat: 37.3925, lng: 126.9500 }); NV.advanceStep(); NV.drainSpeak();   // 도착
  for (let i = 0; i < 8; i++) { vnow4 += 15000; NV.drainSpeak(); await sleep(5); }   // 대기열(하차·도착·종료)이 순서대로 재생되도록
  check("도착 스텝에서 안내가 끝나고 안내 상태가 풀린다 (v1.46.0)", () => {
    const i = spoken.indexOf("목적지에 도착했습니다.");
    assert.ok(i >= 0, "도착 안내 없음: " + JSON.stringify(spoken));
    assert.equal(NV.guiding(), false);
  });
  // v1.46.0 — 자동으로 넘기지 않고 확인 창을 띄운다. 경로를 더 보고 싶은 사람은 남을 수 있다.
  let arrDlg = null;
  for (let i = 0; i < 40 && !arrDlg; i++) { vnow4 += 5000; await sleep(50); arrDlg = window.document.querySelector(".spot-choice"); }
  check("도착 안내가 끝나면 종료 확인 창이 뜬다 (v1.46.0)", () => {
    assert.ok(arrDlg, "도착 확인 창이 뜨지 않음");
    assert.match(arrDlg.textContent, /도착했습니다/);
    assert.match(arrDlg.textContent, /처음 화면으로/);
    assert.match(arrDlg.textContent, /경로 더 보기/);
    assert.ok(spoken.some((t) => /처음 화면으로 돌아갈까요/.test(t)), "확인 창과 함께 음성으로도 물어야 한다");
    assert.ok($("naviSpots") === null || window.document.querySelector(".step-now"),
              "확인 전에 화면이 먼저 바뀌면 안 된다");
  });
  const homeBtn = Array.from(arrDlg ? arrDlg.querySelectorAll("button") : [])
    .find((b) => /처음 화면으로/.test(b.textContent));
  if (homeBtn) homeBtn.click();
  await sleep(20);
  window.Date.now = realNow4;
  check("확인을 누르면 이동·관광 첫 화면(관광지 목록)으로 복귀 + 경로 정리 (v1.46.0)", () => {
    assert.ok($("naviSpots"), "관광지 목록 화면이 아님");
    assert.match($("naviSheetBody").textContent, /가까운 무장애 장소/);
    assert.equal(window.document.querySelector(".step-now"), null, "스텝 카드가 남아 있음");
    assert.equal(NV.routeLines().length, 0, "경로선이 남아 있음");
    assert.equal(NV.tripDest(), null, "도착지가 남아 있음");
    assert.match($("naviStatus").textContent, /도착해 안내를 종료했습니다/);
    assert.equal($("naviEndBtn").textContent, "초기화");
  });
  // 지도 재시도 — 실패 상태를 만든 뒤 재시도 → 복원
  check("지도 로드 실패 시 10초→20초→40초→60초 재시도 + 온라인 복귀 즉시 (소스 가드)", () => {
    assert.match(HTML, /KAKAO_RETRY_BASE_MS=10000, KAKAO_RETRY_MAX_MS=60000/);
    assert.match(HTML, /if\(!kakaoReady\)\{ if\(f\) f\.hidden=false; scheduleKakaoRetry\(\); return; \}/);
    assert.match(HTML, /window\.addEventListener\("online", function\(\)\{[\s\S]*?scheduleKakaoRetry\(500\);/);
    assert.match($("naviMapFallback").textContent, /자동으로 다시 시도합니다/);
  });
  NV.setKakaoReady(false);
  NV.scheduleKakaoRetry(10);
  check("재시도 예약됨", () => assert.equal(NV.kakaoRetryPending(), true));
  await sleep(80);
  check("재시도 성공 -> 지도 생성·폴백 숨김·관광지 태그 복원 (v1.44.0)", () => {
    assert.equal(NV.kakaoRetryPending(), false);
    assert.equal($("naviMapFallback").hidden, true, "폴백 안내가 남아 있음");
    assert.match($("naviStatus").textContent, /지도를 다시 불러왔습니다/);
    assert.ok(overlays.filter((o) => o.visible).length >= 1, "관광지 태그 복원 안 됨");
  });
  check("레이아웃: 지도 영역 최소 높이 확보·시트가 대신 줄어듦·손잡이 고정 (v1.44.0)", () => {
    assert.match(HTML, /\.navi-wrap\{flex:1;display:flex;flex-direction:column;min-height:clamp\(200px,36vh,380px\)/);
    assert.match(HTML, /\.sheet\{flex:0 1 auto;min-height:0;/);
    assert.match(HTML, /\.gripzone\{position:sticky;top:0;z-index:2;/);
    assert.match(HTML, /function sheetTop\(\)/);
  });
}

// ── v1.45.0 안내 중 음성 입력 불통 — 마이크 게이트 창 판정 · 재생 종료 안전장치 · Cloud TTS ──
{
  const G = window.__NAVI_GATE;
  check("마이크 게이트 함수 노출 (v1.45.0)", () => { assert.ok(G && typeof G.hit === "function"); assert.equal(G.RMS, 0.028); assert.equal(G.WIN, 8); assert.equal(G.NEED, 4); });
  const feed = (seq) => { G.reset(); let hitAt = -1; seq.forEach((r, i) => { if (hitAt < 0 && G.hit(r)) hitAt = i; }); return hitAt; };
  // 보통 크기의 말 — 음절 사이 숨(0.01)이 청크마다 끼어든다. 종전 '연속 6청크 ≥0.035' 로는 절대 성립하지 않던 패턴
  const speech = [0.04, 0.012, 0.035, 0.05, 0.009, 0.045, 0.03, 0.011, 0.05, 0.04];
  check("음절 사이 끊김이 있는 보통 발화는 1초 안에 barge-in 성립 (v1.45.0)", () => {
    const at = feed(speech); assert.ok(at >= 0 && at <= 7, "성립 안 됨 또는 너무 늦음: " + at);
    let run = 0, oldHit = false; speech.forEach((r) => { run = r >= 0.035 ? run + 1 : 0; if (run >= 6) oldHit = true; });
    assert.equal(oldHit, false, "종전 조건이면 성립하지 않았어야 하는 패턴이다(테스트 전제)");
  });
  check("스피커 에코 잔여(0.015~0.025 수준)·짧은 충격음은 barge-in 이 아니다", () => {
    assert.equal(feed([0.02, 0.025, 0.018, 0.024, 0.02, 0.026, 0.022, 0.019, 0.025, 0.02]), -1, "잔여 에코에 성립");
    assert.equal(feed([0.06, 0.07, 0.005, 0.004, 0.003, 0.004, 0.003, 0.002, 0.003, 0.004]), -1, "충격음 2청크에 성립");
    assert.equal(feed([0.03, 0.005, 0.005, 0.005, 0.005, 0.005, 0.005, 0.005, 0.03, 0.005, 0.005, 0.005, 0.005, 0.005, 0.005, 0.005, 0.03]), -1, "드문드문 한 청크씩은 성립 안 함");
  });
  check("프리롤·게이트 배선 (소스 가드)", () => {
    assert.match(HTML, /naviPreRoll\.push\(btoa\(binp\)\)/);
    assert.match(HTML, /const pre = naviPreRoll\.splice\(0\);/);
    assert.match(HTML, /for \(const b of pre\) ws\.send\(JSON\.stringify\(\{ type: "audio_chunk", data: b \}\)\);/);
    assert.match(HTML, /window\.NAVI\.noteUserSpeech\(\);\s*\} else if \(naviDuckHit\(\)[\s\S]{0,200}?window\.NAVI\.bargeDuck\(\);\s*\}\s*\}\s*return;/);   // v2.14.0 조기 감지 분기 추가
  });
  // 재생 종료 안전장치 — onend 가 오지 않아도 추정 길이×1.3+1초 뒤 __NAVI_SPEAKING 해제
  const NV = window.NAVI._internals();
  const realSpeak = window.speechSynthesis.speak;
  window.speechSynthesis.speak = (u) => { spoken.push(u.text); };   // onend 를 부르지 않는다(Android 누락 재현)
  const realNow5 = window.Date.now; let vnow5 = realNow5() + 300000; window.Date.now = () => vnow5;
  const prevFetch5 = window.fetch;
  window.fetch = async (url, opt) => { if (String(url).includes("/api/v1/tts")) return { ok: false, status: 503 }; return prevFetch5(url, opt); };
  NV.speak("안내 종료 안전장치 검증 문장입니다");
  await sleep(30);
  check("내장 TTS onend 누락 시에도 재생 중 상태로 잡힌다(직후)", () => { assert.equal(window.__NAVI_SPEAKING, true); assert.equal(NV.speakBusy(), true); });
  vnow5 += 60000;                       // 추정 길이(≈5초)×1.3+1초를 훌쩍 넘긴다 — 실제 타이머는 실시간이라 아래에서 기다린다
  window.Date.now = realNow5;
  await sleep(50);
  check("종료 안전장치 소스 가드 (v1.45.0)", () => {
    assert.match(HTML, /speakEndTimer = setTimeout\(function\(\)\{[\s\S]*?_speakEnded\(\);[\s\S]*?\}, Math\.max\(50, speakPlaying\.maxEnd - now\)\);/);
    assert.match(HTML, /if\(speakEndTimer\)\{ clearTimeout\(speakEndTimer\); speakEndTimer=null; \}\s*_setNaviSpeaking\(false\);/);
  });
  NV.speak("정리"); window.speechSynthesis.speak = realSpeak; window.fetch = prevFetch5;
}
{
  // 종료 안전장치 — 실제 타이머로 짧은 문장(추정 0.8초 → 상한 ≈2초) 검증
  const NV = window.NAVI._internals();
  const realSpeak = window.speechSynthesis.speak;
  window.speechSynthesis.speak = (u) => { spoken.push(u.text); };
  const prevFetch6 = window.fetch;
  window.fetch = async (url, opt) => { if (String(url).includes("/api/v1/tts")) return { ok: false, status: 503 }; return prevFetch6(url, opt); };
  NV.speak("가");
  await sleep(30);
  const speakingRightAfter = window.__NAVI_SPEAKING;
  for (let i = 0; i < 60 && window.__NAVI_SPEAKING; i++) await sleep(50);
  check("onend 가 오지 않아도 상한 시각에 __NAVI_SPEAKING 이 풀린다 (v1.45.0)", () => {
    assert.equal(speakingRightAfter, true, "재생 직후엔 참이어야 한다");
    assert.equal(window.__NAVI_SPEAKING, false, "상한이 지나도 게이트가 닫혀 있다");
    assert.equal(NV.speakBusy(), false);
  });
  window.speechSynthesis.speak = realSpeak; window.fetch = prevFetch6;
}

check("시트 손잡이가 시트 맨 위에 붙고(위 여백 0) 상하 간격이 줄었다 (v1.45.1)", () => {
  assert.match(HTML, /\.sheet\{[^}]*padding:0 16px 18px;/, "시트 padding-top 이 남아 있다");
  assert.match(HTML, /#naviSheetBody\{padding-top:6px;\}/);
  assert.match(HTML, /\.gripzone\{position:sticky;top:0;z-index:2;[^}]*min-height:var\(--tap-min\);margin:0;background:#fff;[^}]*padding:0;/);
  const g = $("naviGrip"); assert.equal(g.parentElement.firstElementChild, g, "손잡이가 시트 첫 자식이 아님");
});

// ── v1.46.1 홈 화면 설치 아이콘 — manifest 에 PNG(any·maskable) 가 있어야 한다 ──
// SVG 만 등록돼 있으면 안드로이드 크롬이 홈 화면 아이콘을 만들지 못하고 글자 아바타로 폴백한다.
{
  const MANIFEST = JSON.parse(readFileSync(new URL("../../static/manifest.webmanifest", import.meta.url), "utf8"));
  const png = MANIFEST.icons.filter((i) => i.type === "image/png");
  check("manifest 아이콘에 192·512 PNG 와 maskable 이 모두 있다 (v1.46.1)", () => {
    assert.ok(png.some((i) => i.sizes === "192x192" && i.purpose === "any"), "192 any PNG 없음");
    assert.ok(png.some((i) => i.sizes === "512x512" && i.purpose === "any"), "512 any PNG 없음");
    assert.ok(png.some((i) => i.sizes === "192x192" && i.purpose === "maskable"), "192 maskable PNG 없음");
    assert.ok(png.some((i) => i.sizes === "512x512" && i.purpose === "maskable"), "512 maskable PNG 없음");
  });
  check("manifest 가 가리키는 아이콘 파일이 실제로 있고 PNG 시그니처를 갖는다 (v1.46.1)", () => {
    for (const i of png) {
      // v2.1.0: manifest 의 아이콘 주소는 매니페스트 위치(static/) 기준 상대 주소다
      const buf = readFileSync(new URL("../../static/" + i.src.replace(/^\/?(static\/)?/, ""), import.meta.url));
      assert.equal(buf.subarray(0, 8).toString("hex"), "89504e470d0a1a0a", i.src + " 가 PNG 가 아님");
    }
  });
  check("head 에 apple-touch-icon·favicon PNG 링크가 있다 (v1.46.1)", () => {
    // v2.1.0: 하위 경로 배포 대응으로 링크는 파싱 중 document.write 로 기준 경로를 붙여 쓴다(product.test 에서 실제 href 확인)
    assert.match(HTML, /\["apple-touch-icon","180x180","","\/static\/icons\/apple-touch-icon-180\.png"\]/);
    assert.match(HTML, /\["icon","32x32","image\/png","\/static\/icons\/favicon-32\.png"\]/);
    assert.match(HTML, /\["icon","16x16","image\/png","\/static\/icons\/favicon-16\.png"\]/);
  });
  check("정적 자원이 바뀌었으므로 서비스워커 캐시 이름이 올라가고 셸에 아이콘이 들어간다 (v1.46.1)", () => {
    const SW = readFileSync(new URL("../../static/sw.js", import.meta.url), "utf8");
    assert.match(SW, /const CACHE = "accessistant-v8";/);   // v2.38.0 글꼴·그림 추가 · v1.49.0 긴급·편의 시트로 셸이 바뀜 → v2.1.0 하위 경로 배포 대응 → v2.35.0 계정 바꾸기·실패 응답 미캐시
    assert.match(SW, /"\/static\/icons\/icon-512\.png"/);
    assert.match(SW, /"\/static\/icons\/apple-touch-icon-180\.png"/);
  });
  check("스플래시 인트로 마크가 홈 화면 아이콘과 같은 원본이다 (v1.46.1)", () => {
    const m = HTML.match(/<div class="mark"><img src="data:image\/png;base64,([^"]+)"/);
    assert.ok(m, "스플래시 마크 이미지가 없다");
    assert.ok(Buffer.from(m[1], "base64").subarray(0, 8).toString("hex") === "89504e470d0a1a0a", "PNG 가 아님");
  });
}


// ── 저상버스 우선 스위치 (v1.47.0, #291 · 02 v1.22.0) ──
{
  const LF_ROUTE = JSON.parse(JSON.stringify(MMROUTE.ui_action.route));
  LF_ROUTE.route_id = "r_lf";
  LF_ROUTE.low_floor = { mode: true, tier: 1, expanded_radius: false, queried_at: Math.floor(Date.now()/1000), valid_for_sec: 120, wait_sec: 420 };
  LF_ROUTE.routes[0].summary.eta_note = "소요시간은 정거장 수 기반 추정에 저상버스 대기 시간(조회 시점 실시간)을 더한 값입니다";
  LF_ROUTE.routes[0].legs[1].route = { route_id: "208000013", name: "6", type: "일반형시내버스", end_station: "벌말초교" };
  LF_ROUTE.routes[0].legs[1].board = { name: "만안평생교육센터", mobile_no: "09167", station_seq: 5, poi_id: "208000053" };
  LF_ROUTE.routes[0].legs[1].low_floor = { tier: 1, wait_sec: 420, predict_min: 12, stops_away: 8, plate_no: "경기71바0002", route_name: "6", source: "arrivals" };
  LF_ROUTE.routes[0].legs[1].warnings = ["저상버스 6번이 약 12분 뒤 도착 예정입니다(8 정거장 전) — 실시간 정보라 변동될 수 있습니다"];
  const lfPlan = () => ({ status: "success", route_id: "r_lf", mode_used: "walk_bus", mode_label: "도보+버스",
    low_floor: LF_ROUTE.low_floor, ui_action: { action: "show_route", route: JSON.parse(JSON.stringify(LF_ROUTE)) } });
  const prevFetchLF = window.fetch;
  const planCalls = [];
  window.fetch = async (url, opt) => {
    const u = String(url);
    if (u.includes("plan_accessible_route")) { lastPlanQuery = u; planCalls.push(u); return { ok: true, json: async () => lfPlan() }; }
    return prevFetchLF(url, opt);
  };
  NAV.clearRouteDisplay(); NAV.resetTrip();
  NAV.requestRoute({ poi_id: "TBF-1", name: "안양시청" });
  await sleep(60);
  check("휠체어 프로필: 경로 요청에 low_floor=true 가 기본으로 실린다", () => {
    assert.match(lastPlanQuery || "", /low_floor=true/);
  });
  check("결과 화면 이동 조건에 '저상버스 우선' 스위치 — 기본 켜짐", () => {
    const t = $("lowFloorToggle");
    assert.ok(t, "스위치 없음");
    assert.equal(t.getAttribute("aria-pressed"), "true");
    assert.match(t.textContent, /저상버스 우선/);
    assert.ok(t.closest("#routeCond"), "이동 조건 바꾸기 안에 있어야 한다");
  });
  check("버스 카드: 저상 우선 판정(tier 1)이 도착 문구로 표시된다", () => {
    const bus = [...window.document.querySelectorAll(".leg-card")].find((c) => /6번/.test(c.textContent));
    assert.ok(bus, "버스 카드 없음");
    assert.match(bus.textContent, /만안평생교육센터/);
    assert.match(bus.textContent, /저상 6번 약 12분 후 도착 \(8 정거장 전\)/);
    assert.doesNotMatch(bus.textContent, /보장되지 않습니다/);
    assert.match($("naviSheetBody").textContent, /저상버스 대기 시간\(조회 시점 실시간\)을 더한/);
  });
  spoken.length = 0;
  $("lowFloorToggle").dispatchEvent(new window.Event("click"));
  check("스위치 off: '경로를 재 탐색 합니다' 안내가 상태줄에 먼저 뜬다", () => {
    assert.match($("naviStatus").textContent, /경로를 재 탐색 합니다 — 일반 버스 포함/);
  });
  await sleep(120);
  check("off 재요청 파라미터 + 음성 안내", () => {
    assert.match(lastPlanQuery || "", /low_floor=false/);
    assert.ok(spoken.some((t) => /경로를 재 탐색 합니다/.test(t)), "음성 안내 없음: " + JSON.stringify(spoken.slice(-3)));
  });
  // 서버는 여전히 mode:true 응답을 준다고 가정하면 스위치는 서버 값(true)을 따른다 — 여기서는 off 응답으로 바꿔 준다
  LF_ROUTE.low_floor = { mode: false };
  delete LF_ROUTE.routes[0].legs[1].low_floor;
  NAV.requestRoute({ poi_id: "TBF-1", name: "안양시청" });
  await sleep(60);
  check("off 응답이면 스위치가 꺼진 상태로 렌더되고 버스 카드는 종전 고정 경고로 돌아간다", () => {
    assert.equal($("lowFloorToggle").getAttribute("aria-pressed"), "false");
    const bus = [...window.document.querySelectorAll(".leg-card")].find((c) => /6번/.test(c.textContent));
    assert.match(bus.textContent, /저상버스 정차는 보장되지 않습니다/);
  });
  $("lowFloorToggle").dispatchEvent(new window.Event("click"));
  await sleep(60);
  check("스위치 on: low_floor=true 로 재요청", () => {
    assert.match(lastPlanQuery || "", /low_floor=true/);
  });
  // tier 3 — 저상 없음: 최상단 경고
  LF_ROUTE.low_floor = { mode: true, tier: 3, queried_at: Math.floor(Date.now()/1000), valid_for_sec: 120 };
  LF_ROUTE.routes[0].legs[1].low_floor = { tier: 3, route_name: "6" };
  LF_ROUTE.routes[0].summary.warnings = ["현재 운행 중인 저상버스가 없습니다 — 일반 버스 경로로 안내합니다. 정류장에서 저상 차량을 다시 확인하세요"];
  NAV.requestRoute({ poi_id: "TBF-1", name: "안양시청" });
  await sleep(60);
  check("저상이 없으면(tier 3) 경고가 보이고 버스 카드도 '없음' 으로 표시", () => {
    const t = $("naviSheetBody").textContent;
    assert.match(t, /현재 운행 중인 저상버스가 없습니다/);
    assert.match(t, /지금 운행 중인 저상버스가 없습니다 — 일반 버스 기준 안내/);
  });
  // 유효시간 경과 — 안내 시작 시 재탐색
  LF_ROUTE.low_floor = { mode: true, tier: 1, queried_at: Math.floor(Date.now()/1000) - 400, valid_for_sec: 120 };
  NAV.requestRoute({ poi_id: "TBF-1", name: "안양시청" });
  await sleep(60);
  const before = planCalls.length;
  const startLF = [...$("naviSheetBody").querySelectorAll("button")].find((b) => b.textContent === "안내 시작");
  startLF.dispatchEvent(new window.Event("click"));
  check("저상 정보가 2분 넘게 오래됐으면 안내 시작 전에 다시 탐색한다", () => {
    assert.match($("naviStatus").textContent, /오래되어 경로를 다시 탐색합니다/);
  });
  await sleep(60);
  check("재탐색 요청이 나갔고, 그래도 오래된 응답이면 되풀이하지 않고 안내를 시작한다", () => {
    assert.equal(planCalls.length, before + 1);
    assert.equal(window.NAVI._internals().stepIdx, 0);
  });
  window.fetch = prevFetchLF;
}

// ── 전동 휠체어 기본 프로필 · 배지 · 전환 · 도보+지하철 · 계측 사유 (v1.48.0, #294 · 02 v1.25.0) ──
{
  const SUB_ROUTE = JSON.parse(JSON.stringify(MMROUTE.ui_action.route));
  SUB_ROUTE.route_id = "r_sub"; SUB_ROUTE.mode = "walk_subway"; SUB_ROUTE.low_floor = { mode: false };
  SUB_ROUTE.routes[0].legs = [
    { kind: "walk", summary: { total_distance_m: 300, duration_sec: 270 }, to_label: "명학역" },
    { kind: "subway", line: "1호선", board: { name: "명학" }, alight: { name: "관악" }, station_cnt: 2, warnings: [] },
    { kind: "walk", summary: { total_distance_m: 700, duration_sec: 640 }, to_label: "목적지" },
  ];
  SUB_ROUTE.routes[0].steps = ROUTE.ui_action.route.routes[0].steps;
  const prevFetchPF = window.fetch;
  const pfCalls = [];
  window.fetch = async (url, opt) => {
    const u = String(url);
    if (u.includes("plan_accessible_route")) {
      lastPlanQuery = u; pfCalls.push(u);
      const sub = u.includes("mode=walk_subway");
      return { ok: true, json: async () => ({ status: "success", route_id: sub ? "r_sub" : "r_test",
        mode_used: sub ? "walk_subway" : "walk", mode_label: sub ? "도보+지하철" : "도보",
        ui_action: { action: "show_route", route: JSON.parse(JSON.stringify(sub ? SUB_ROUTE : ROUTE.ui_action.route)) } }) };
    }
    return prevFetchPF(url, opt);
  };
  check("기본 경로 프로필은 전동 휠체어", () => {
    assert.equal(NAV.profile(), "wheelchair_electric");
    assert.equal(NAV.wheelProfile(), "wheelchair_electric");
  });
  check("지도 위 배지에 '전동휠체어 기준' 상시 표시", () => {
    const b = $("profBadge");
    assert.ok(b, "배지 없음");
    assert.match(b.textContent, /전동휠체어 기준/);
    assert.equal(b.hidden, false);
  });
  NAV.clearRouteDisplay(); NAV.resetTrip();
  NAV.requestRoute({ poi_id: "TBF-1", name: "안양문화원" });
  await sleep(60);
  check("경로 요청에 profile=wheelchair_electric + reason=first 가 실린다", () => {
    assert.match(lastPlanQuery || "", /profile=wheelchair_electric/);
    assert.match(lastPlanQuery || "", /reason=first/);
  });
  check("이동 조건에 전동|수동 전환이 있고 전동이 눌려 있다", () => {
    const seg = $("profSeg");
    assert.ok(seg, "전환 없음");
    const btns = [...seg.querySelectorAll("button")];
    assert.deepEqual(btns.map((b) => b.getAttribute("data-profile")), ["wheelchair_electric", "wheelchair_manual"]);
    assert.equal(btns[0].getAttribute("aria-pressed"), "true");
    assert.ok(seg.closest("#routeCond"), "이동 조건 바꾸기 안에 있어야 한다");
  });
  spoken.length = 0;
  [...$("profSeg").querySelectorAll("button")].find((b) => b.getAttribute("data-profile") === "wheelchair_manual")
    .dispatchEvent(new window.Event("click"));
  check("수동으로 전환: 배지·상태줄이 바뀌고 재탐색 문구가 뜬다", () => {
    assert.equal(NAV.profile(), "wheelchair_manual");
    assert.match($("profBadge").textContent, /수동휠체어 기준/);
    assert.match($("naviStatus").textContent, /재 탐색|수동휠체어 기준/);
  });
  await sleep(120);
  check("전환 음성 안내 + 재요청에 profile=wheelchair_manual + reason=profile + 직전 route_id", () => {
    assert.ok(spoken.some((t) => /수동휠체어 기준으로 바꿨습니다/.test(t)), JSON.stringify(spoken.slice(-3)));
    assert.match(lastPlanQuery || "", /profile=wheelchair_manual/);
    assert.match(lastPlanQuery || "", /reason=profile/);
    assert.match(lastPlanQuery || "", /prev_route_id=r_test/);
  });
  check("선택이 단말에 저장된다", () => {
    assert.equal(window.localStorage.getItem("acc_profile"), "wheelchair_manual");
  });
  $("profBadge").dispatchEvent(new window.Event("click"));
  await sleep(80);
  check("배지를 누르면 다시 전동으로 돌아간다", () => {
    assert.equal(NAV.profile(), "wheelchair_electric");
    assert.match($("profBadge").textContent, /전동휠체어 기준/);
    assert.match(lastPlanQuery || "", /profile=wheelchair_electric/);
  });
  // #306 — 아이콘 배지: 바꾸면 '○○휠체어 기준으로 변경' 이 펼쳐졌다가 아이콘만 남는다
  const electricSvg = $("profBadge").querySelector("svg") && $("profBadge").querySelector("svg").outerHTML;
  check("배지 — 아이콘(svg) + 글자가 펼쳐진 상태, 글자는 '전동휠체어 기준으로 변경'", () => {
    const b = $("profBadge");
    assert.ok(b.querySelector("svg"), "아이콘 없음");
    assert.ok(b.classList.contains("expanded"), "바꾼 직후 펼쳐져 있어야 한다");
    assert.equal(b.querySelector(".pb-label").textContent, "전동휠체어 기준으로 변경");
    assert.match(b.getAttribute("aria-label"), /경로 기준 프로필: 전동휠체어/);
  });
  check("안내 줄은 '바꿨습니다' 없이 수치 위주 (배지와 중복 안내 없음)", () => {
    const t = $("naviStatus").textContent;
    assert.ok(!/바꿨습니다/.test(t), t);
  });
  await sleep(3200);
  check("잠시 뒤 글자가 접히고 아이콘만 남는다", () => assert.ok(!$("profBadge").classList.contains("expanded")));
  check("접힌 뒤 라벨은 기본 '전동휠체어 기준' 으로 되돌아간다", () => assert.equal($("profBadge").querySelector(".pb-label").textContent, "전동휠체어 기준"));
  check("전동 기준 배지는 pb-electric 색", () => assert.ok($("profBadge").classList.contains("pb-electric")));
  $("profBadge").dispatchEvent(new window.Event("click"));
  await sleep(30);
  check("수동으로 바꾸면 아이콘이 수동휠체어 모양으로 바뀐다", () => {
    const svg = $("profBadge").querySelector("svg").outerHTML;
    assert.notEqual(svg, electricSvg);
    assert.equal($("profBadge").querySelector(".pb-label").textContent, "수동휠체어 기준으로 변경");
  });
  check("색으로도 구분 — 수동은 pb-manual, 전동은 pb-electric", () => {
    assert.ok($("profBadge").classList.contains("pb-manual"));
    assert.ok(!$("profBadge").classList.contains("pb-electric"));
  });
  $("profBadge").dispatchEvent(new window.Event("click"));
  await sleep(80);
  check("배지는 안내 줄이 있는 좌상단이 아니라 우측(현재 위치 위)에 놓인다", () => {
    const css = [...window.document.querySelectorAll("style")].map((x) => x.textContent).join("\n");
    const rule = (css.match(/\.prof-badge\{[^}]*\}/) || [""])[0];
    assert.match(rule, /right:12px/); assert.ok(!/top:54px/.test(rule), rule);
  });
  // 도보+지하철 카드
  [...window.document.querySelectorAll(".mode-cards button")].find((b) => b.getAttribute("data-mode") === "walk_subway")
    .dispatchEvent(new window.Event("click"));
  await sleep(80);
  check("'도보+지하철' 카드 → mode=walk_subway + reason=mode 로 재요청", () => {
    assert.match(lastPlanQuery || "", /mode=walk_subway/);
    assert.match(lastPlanQuery || "", /reason=mode/);
  });
  check("지하철만 있는 결과의 라벨은 '도보+지하철' (버스+지하철 아님)", () => {
    const auto = [...window.document.querySelectorAll(".mode-cards button")].find((b) => b.getAttribute("data-mode") === "auto");
    assert.match(auto.textContent, /도보\+지하철/);
    assert.doesNotMatch(auto.textContent, /버스\+지하철/);
    const t = $("naviSheetBody").textContent;
    assert.match(t, /1호선/);
  });
  {
    // v2.18.0 — 응답을 받으면 카드 표시는 '추천'으로 돌아가지만, 이탈 재탐색은 고른 방식(도보+지하철)을 지킨다
    const NVr = window.NAVI._internals();
    lastPlanQuery = null;
    await NVr.requestRoute(NVr.tripDest(), { reroute: 987654 });
    check("이탈 재탐색은 이번 여정에서 고른 방식(도보+지하철)으로 다시 찾는다 (v2.18.0)", () => {
      assert.match(lastPlanQuery || "", /mode=walk_subway/, "재탐색 요청: " + lastPlanQuery);
    });
  }
  {
    // v2.33.3 — 경로 미리보기·모의 주행 중 유형을 바꾸면 지금 경로의 출발지에서 다시 찾는다.
    // 전에는 휴대폰의 실제 위치에서 찾아, 그곳이 안양 밖이면 "현재 위치가 안양시 밖" 으로 끝났다(2026-11-16).
    const NV3 = window.NAVI._internals();
    const OUT = { lat: 37.4695, lng: 126.9228 };   // 안양시 범위 밖
    const mkRoute = (withOrigin) => {
      const R = JSON.parse(JSON.stringify(ROUTE.ui_action.route));
      R.destination.poi_id = "TBF-1";
      if (withOrigin) R.origin = { lat: 37.3900, lng: 126.9500 };
      return R;
    };
    const other = () => (NAV.profile() === "wheelchair_electric" ? "wheelchair_manual" : "wheelchair_electric");
    NAV.clearRouteDisplay(); NAV.resetTrip();
    NV3.setHere(OUT);
    NV3.showRoute(mkRoute(true), "테스트 무장애 공원");
    NV3.startSimulation();
    check("모의 주행이 시작됐다 (v2.33.3 준비)", () => assert.equal(NV3.isSim(), true));
    spoken.length = 0; lastPlanQuery = null;
    NV3.setWheelProfile(other());
    await sleep(120);
    check("모의 주행 중 유형 전환 — 실제 위치(안양 밖)가 아니라 경로 출발지에서 다시 찾는다 (v2.33.3)", () => {
      assert.match(lastPlanQuery || "", /origin_lat=37\.39(&|$)/, String(lastPlanQuery));
      assert.match(lastPlanQuery || "", /origin_lng=126\.95(&|$)/);
      assert.match(lastPlanQuery || "", /reason=profile/);
      assert.ok(!spoken.some((t) => /밖입니다/.test(t)), JSON.stringify(spoken));
    });
    check("새 경로가 오면 모의 주행을 멈추고 그 이유를 알린다 (v2.33.3)", () => {
      assert.equal(NV3.isSim(), false);
      assert.ok(spoken.some((t) => /모의 주행은 멈췄으니/.test(t)) || /모의 주행은 멈췄으니/.test($("naviStatus").textContent),
        JSON.stringify(spoken));
    });
    // 다시 찾기가 실패해도(범위 밖 응답) 기준이 바뀌었다는 사실은 실패 안내 앞에 함께 말한다
    NAV.clearRouteDisplay(); NAV.resetTrip();
    NV3.setHere({ lat: 37.3902, lng: 126.9502 });
    NV3.showRoute(mkRoute(true), "테스트 무장애 공원");
    const fetchOK = window.fetch;
    window.fetch = async (url, opt) => (String(url).includes("plan_accessible_route")
      ? { ok: true, json: async () => ({ status: "out_of_service_area" }) } : fetchOK(url, opt));
    spoken.length = 0;
    NV3.setWheelProfile(other());
    await sleep(80);
    window.fetch = fetchOK;
    check("다시 찾지 못해도 '○○휠체어 기준으로 바꿨습니다' 를 실패 안내 앞에 붙인다 (v2.33.3)", () => {
      assert.ok(spoken.some((t) => /휠체어 기준으로 바꿨습니다\. 이 서비스는 .+ 안에서만/.test(t)), JSON.stringify(spoken));
      assert.match($("naviStatus").textContent, /기준으로 바꿨습니다/);
    });
    check("실패 안내 앞붙임 — 범위 밖 조기 종료 경로에도 같은 문장 (소스 가드, v2.33.3)", () => {
      assert.match(HTML, /speak\(lead \+ "현재 위치가 " \+ regionName\(\) \+ " 밖입니다/);
    });
    // 실제 안내 중 — 현재 위치에서 다시 찾고, 새 경로로 안내를 이어 간다
    NAV.clearRouteDisplay(); NAV.resetTrip();
    NV3.setHere({ lat: 37.3902, lng: 126.9502 });
    NV3.showRoute(mkRoute(true), "테스트 무장애 공원");
    NV3.startGuidance();
    lastPlanQuery = null;
    NV3.setWheelProfile(other());
    await sleep(120);
    check("실제 안내 중 유형 전환 — 현재 위치에서 다시 찾는다 (v2.33.3)", () => {
      assert.match(lastPlanQuery || "", /origin_lat=37\.3902/, String(lastPlanQuery));
    });
    check("실제 안내 중 유형 전환 — 새 기준 경로로 안내가 이어진다 (v2.33.3)", () => assert.equal(NV3.isGuiding(), true));
    NAV.clearRouteDisplay(); NAV.resetTrip(); NV3.setHere(null);
    if (NAV.profile() !== "wheelchair_electric") NV3.setWheelProfile("wheelchair_electric");
    await sleep(30);
  }
  window.fetch = prevFetchPF;
}

// ── 긴급·편의 시트 — 충전소·수리·콜택시·화장실 + 경로 충전기 요약 (v1.49.0, #296 · 02 v1.26.0) ──
{
  const SUPPORT = { status: "success", tool_name: "find_emergency_support", count: 2, items: [
    { support_type: "charge", type_label: "충전소", name: "안양시청", install_desc: "본관 1층 로비", addr: "시민대로 235",
      dist_m: 320, tel: "031-8045-0000", open_hours: "09:00~18:00", open_hours_status: "known",
      source_label: "행정안전부 표준데이터", confidence: "H", coord_suspect: false, lat: 37.3943, lng: 126.9568 },
    { support_type: "charge", type_label: "충전소", name: "안양역 환승센터", addr: "만안로 232",
      dist_m: 640, tel: null, open_hours: null, open_hours_status: "unknown",
      source_label: "행정안전부 표준데이터", coord_suspect: true, lat: 37.4019, lng: 126.9226 } ] };
  const TOILET = { status: "success", tool_name: "find_toilet", count: 1, items: [
    { name: "시청 화장실", type: "공중화장실", addr: "a", dist_m: 120, accessible: true, dis_male_cnt: 1, dis_female_cnt: 1,
      unisex: false, open_time: "24시간", emg_bell: true, tel: null, lat: 37.3904, lng: 126.9505 } ] };
  const prevFetchS = window.fetch;
  const sosCalls = [];
  window.fetch = async (url, opt) => {
    const u = String(url);
    if (u.includes("find_emergency_support")) { sosCalls.push(u); return { ok: true, json: async () => (u.includes("types=repair") ? { status: "success", items: [] } : SUPPORT) }; }
    if (u.includes("find_toilet")) { sosCalls.push(u); return { ok: true, json: async () => TOILET }; }
    if (u.includes("plan_accessible_route")) {
      lastPlanQuery = u;
      const r = JSON.parse(JSON.stringify(ROUTE));
      r.ui_action.route.support_hint = { charge_within_m: 1000, charge_cnt: 2, nearest: { name: "안양시청", dist_to_route_m: 85 } };
      return { ok: true, json: async () => r };
    }
    return prevFetchS(url, opt);
  };
  check("지도 위에 '긴급·편의' 버튼", () => {
    const b = $("naviSosBtn");
    assert.ok(b && !b.hidden);
    assert.match(b.textContent, /긴급·편의/);
  });
  $("naviSosBtn").dispatchEvent(new window.Event("click"));
  await sleep(60);
  check("버튼 → 시트 열림, 충전소 탭 기본, 현재 위치로 조회", () => {
    assert.equal($("sosSheet").hidden, false);
    assert.equal($("sosTabs").querySelector("button[data-kind='charge']").getAttribute("aria-pressed"), "true");
    assert.ok(sosCalls.some((u) => /find_emergency_support.*types=charge/.test(u)), JSON.stringify(sosCalls));
  });
  check("카드: 이름·설치 지점·거리·전화·운영시간, 미상은 '확인 필요', 위치 의심 표시", () => {
    const cards = [...$("sosList").querySelectorAll(".sos-card")];
    assert.equal(cards.length, 2);
    assert.match(cards[0].textContent, /안양시청 — 본관 1층 로비/);
    assert.match(cards[0].textContent, /320m/);
    assert.match(cards[0].textContent, /운영시간 09:00~18:00/);
    const tel = cards[0].querySelector("a.tel");
    assert.ok(tel && tel.getAttribute("href") === "tel:03180450000");
    assert.match(cards[1].textContent, /운영시간 확인 필요/);
    assert.match(cards[1].textContent, /위치 확인 필요/);
    assert.ok(!cards[1].querySelector("a.tel"), "전화 없는 곳엔 전화 버튼이 없다");
    assert.match(cards[0].textContent, /출처: 행정안전부/);
  });
  $("sosTabs").querySelector("button[data-kind='repair']").dispatchEvent(new window.Event("click", { bubbles: true }));
  await sleep(60);
  check("수리 탭 — 결과 없음 문구", () => {
    assert.match($("sosList").textContent, /근처에 등록된 수리센터이\(가\) 없습니다/);
  });
  $("sosTabs").querySelector("button[data-kind='toilet']").dispatchEvent(new window.Event("click", { bubbles: true }));
  await sleep(60);
  check("화장실 탭 — 장애인 화장실·비상벨·개방시간", () => {
    const c = $("sosList").querySelector(".sos-card");
    assert.ok(c);
    assert.match(c.textContent, /시청 화장실/);
    assert.match(c.textContent, /장애인 화장실 있음/);
    assert.match(c.textContent, /비상벨/);
    assert.match(c.textContent, /운영시간 24시간/);
  });
  $("sosTabs").querySelector("button[data-kind='charge']").dispatchEvent(new window.Event("click", { bubbles: true }));
  await sleep(30);
  const goBtn = [...$("sosList").querySelectorAll(".sos-acts button")][0];
  goBtn.dispatchEvent(new window.Event("click"));
  await sleep(80);
  check("'여기로 안내' → 시트 닫고 좌표 목적지(building)로 경로 요청, reason=sos_charge", () => {
    assert.equal($("sosSheet").hidden, true);
    assert.match(lastPlanQuery || "", /destination_lat=37\.3943/);
    assert.match(lastPlanQuery || "", /destination_type=building/);
    assert.match(lastPlanQuery || "", /reason=sos_charge/);
  });
  check("경로 요약에 '경로 1km 안 충전 가능한 곳' 한 줄", () => {
    assert.match($("naviSheetBody").textContent, /경로 1km 안에 충전 가능한 곳 2곳 — 가장 가까운 안양시청 \(경로에서 85m\)/);
  });
  // 상담(음성)에서 온 결과
  const act = NAV.onUiAction({ action: "show_support", payload: { items: SUPPORT.items.concat([
    { support_type: "calltaxi", type_label: "장애인콜택시", name: "경기도 광역이동지원센터", dist_m: 1500, tel: "1666-0420",
      open_hours: "24시간", open_hours_status: "known", lat: 37.39, lng: 126.95 }]), types: "charge,calltaxi", base: { lat: 37.39, lng: 126.95 } } });
  check("상담 결과 show_support → 시트 데이터 준비 + 상담 화면용 이동 버튼은 만들지 않는다", () => {
    assert.equal(act, null, JSON.stringify(act));
    assert.equal(NAV.sosItems().calltaxi.length, 1);
  });
  await sleep(30);
  check("말로 요청한 결과는 버튼 없이 시트가 바로 열린다 · 콜택시 카드는 전화만(안내 없음)", () => {
    assert.equal($("sosSheet").hidden, false);
    $("sosTabs").querySelector("button[data-kind='calltaxi']").dispatchEvent(new window.Event("click", { bubbles: true }));
    const c = $("sosList").querySelector(".sos-card");
    assert.match(c.textContent, /1666-0420/);
    assert.ok(!c.querySelector(".sos-acts button"), "콜택시는 '여기로 안내'가 없어야 한다");
  });
  check("긴급·편의 창도 가운데 팝업(sosPop) — 열리면 배경이 보인다", () => {
    const pop = $("sosPop");
    assert.ok(pop && pop.classList.contains("navi-pop"));
    assert.equal($("sosSheet").parentElement, pop);
    assert.equal(pop.hidden, false);
  });
  $("sosCancelBtn").dispatchEvent(new window.Event("click"));
  check("닫기", () => { assert.equal($("sosSheet").hidden, true); assert.equal($("sosPop").hidden, true); });
  $("naviSosBtn").dispatchEvent(new window.Event("click"));
  $("sosPop").dispatchEvent(new window.Event("click"));
  check("긴급·편의 — 배경을 누르면 닫힘 (#306)", () => { assert.equal($("sosPop").hidden, true); assert.equal($("sosSheet").hidden, true); });
  $("naviSosBtn").dispatchEvent(new window.Event("click"));
  $("naviReportBtn").dispatchEvent(new window.Event("click"));
  check("긴급·편의가 열린 채 신고를 열면 긴급·편의 배경은 닫힌다", () => {
    assert.equal($("sosPop").hidden, true); assert.equal($("reportPop").hidden, false);
  });
  $("reportCancelBtn").dispatchEvent(new window.Event("click"));
  window.fetch = prevFetchS;
}

// ── 하차역 역 안/밖 안내 · 관리기관 전화 · 시설 내 화장실 (v1.50.0, #298 · 02 v1.27.0) ──
{
  const EG = { station: "관악", exit: { exit_no: "2", lat: 37.4189, lng: 126.9092, has_elevator: true, elevator: "(1F) 2번 출구 옆" },
    platform: [{ kind: "lift", detail_loc: "1F(석수역 방향 상행승강장 계단 옆)", side: "arrival" }],
    inside: ["내린 승강장 쪽에는 휠체어리프트만 있습니다 — 1F(석수역 방향 상행승강장 계단 옆). 역무원 호출이 필요할 수 있습니다",
             "2번 출구 승강기로 나갑니다 — (1F) 2번 출구 옆"],
    outside: "관악역 2번 출구 앞에서 도보 안내를 시작합니다. 다른 출구로 나오셨다면 경로를 다시 찾아 주세요",
    question: "지금 역 안(승강장)에 계신가요, 역 밖으로 나오셨나요?" };
  const EG_ROUTE = JSON.parse(JSON.stringify(MMROUTE.ui_action.route));
  EG_ROUTE.route_id = "r_eg"; EG_ROUTE.mode = "walk_subway"; EG_ROUTE.low_floor = { mode: false };
  EG_ROUTE.routes[0].legs = [
    { kind: "walk", summary: { total_distance_m: 60, duration_sec: 50 }, to_label: "안양역 1번 출구" },
    { kind: "subway", line: "1호선", board: { name: "안양" }, alight: { name: "관악" }, station_cnt: 1, warnings: [],
      alight_exit: EG.exit, egress: EG },
    { kind: "walk", summary: { total_distance_m: 1289, duration_sec: 1170 }, from_label: "관악역 2번 출구", to_label: "목적지" },
  ];
  EG_ROUTE.routes[0].steps = [
    { idx: 0, maneuver: "depart", instruction: "안양역까지 60m 이동합니다.", distance_m: 60, coord: [37.3900, 126.9500], link_type: "sidewalk", warnings: [] },
    { idx: 1, maneuver: "subway_board", instruction: "안양역에서 1호선에 승차합니다 — 1개 역 이동", distance_m: 2000, coord: [37.3903, 126.9503], link_type: "subway", warnings: [] },
    { idx: 2, maneuver: "subway_alight", instruction: "관악역에서 하차합니다 — 2번 출구(승강기)로 나갑니다", distance_m: 0, coord: [37.3905, 126.9505], link_type: "subway", warnings: [], egress: EG },
    { idx: 3, maneuver: "station_exit", instruction: "관악역 2번 출구입니다. 여기서부터 걸어서 이동합니다", distance_m: 0, coord: [37.3906, 126.9507], link_type: "walk", warnings: [], egress: EG },
    { idx: 4, maneuver: "straight", instruction: "예술공원로를 따라 600m 이동합니다.", distance_m: 600, coord: [37.3907, 126.9509], link_type: "sidewalk", warnings: [] },
    { idx: 5, maneuver: "arrive", instruction: "목적지에 도착했습니다.", distance_m: 0, coord: [37.3909, 126.9511], link_type: null, warnings: [] },
  ];
  const NE = window.NAVI._internals();
  NE.clearRouteDisplay(); NE.resetTrip();
  NE.showRoute(JSON.parse(JSON.stringify(EG_ROUTE)), "");
  await sleep(30);
  check("경로 카드에 하차 출구와 리프트 경고가 보인다", () => {
    const t = $("naviSheetBody").textContent;
    assert.match(t, /하차 후 2번 출구\(승강기\)로 나갑니다/);
    assert.match(t, /휠체어리프트만/);
  });
  check("하차 스텝 발화에 역 안/밖 질문이 붙는다", () => {
    const u = window.NAVI._internals().stepUtterance(2);
    assert.match(u, /하차합니다 — 2번 출구\(승강기\)로 나갑니다\. 지금 역 안\(승강장\)에 계신가요/);
    assert.equal(window.NAVI._internals().stepUtterance(4), "예술공원로를 따라 600m 이동합니다.");
  });
  NE.startGuidance();
  await sleep(30);
  window.NAVI._internals().gotoStep(2);
  await sleep(30);
  const egBox = () => $("naviSheetBody").querySelector(".egress");
  check("하차 스텝에 역 안/밖 선택 버튼", () => {
    assert.ok(egBox(), "egress 상자 없음");
    const btns = [...egBox().querySelectorAll("button[data-egress]")].map((b) => b.getAttribute("data-egress"));
    assert.deepEqual(btns, ["inside", "outside"]);
  });
  spoken.length = 0;
  egBox().querySelector("button[data-egress='inside']").dispatchEvent(new window.Event("click"));
  await sleep(60);
  check("'역 안' → 승강장·출구 승강기 순서 목록 + 음성, 응답 기록", () => {
    const li = [...egBox().querySelectorAll("ol li")].map((x) => x.textContent);
    assert.equal(li.length, 2);
    assert.match(li[1], /^2번 출구 승강기로 나갑니다/);
    assert.ok(egBox().querySelector("ol li.eg-warn"), "리프트 경고 강조 없음");
    assert.equal(window.NAVI._internals().egressWhere()["관악:2"], "inside");
    assert.ok(spoken.some((t) => /2번 출구 승강기로 나갑니다/.test(t)), JSON.stringify(spoken.slice(-3)));
  });
  egBox().querySelector("button[data-egress='exited']").dispatchEvent(new window.Event("click"));
  await sleep(60);
  check("'출구로 나왔어요' → 출구 스텝으로 이동, 출구 스텝에서는 다시 묻지 않는다", () => {
    assert.equal(window.NAVI._internals().stepIdx, 3);
    assert.equal(window.NAVI._internals().egressWhere()["관악:2"], "outside");
    assert.match($("naviSheetBody").textContent, /관악역 2번 출구입니다/);
    assert.equal(egBox(), null, "출구 스텝에 역 안/밖 질문이 다시 떴다");
  });
  window.NAVI._internals().gotoStep(2);
  await sleep(30);
  egBox().querySelector("button[data-egress='outside']").dispatchEvent(new window.Event("click"));
  await sleep(60);
  check("'역 밖' → 바로 출구 스텝(도보 안내)으로", () => {
    assert.equal(window.NAVI._internals().stepIdx, 3);
  });
  // 관리기관 전화 · 시설 내 화장실 — 상담 결과(ui_action)로 시트에 싣는다
  NE.onUiAction({ action: "show_support", payload: { types: "charge", items: [
    { support_type: "charge", name: "만안구청", install_desc: "1층 로비", dist_m: 180, tel: "031-455-1313",
      tel_owner: "manager", tel_owner_name: "온누리 부흥센터", open_hours: "평일 09:00-18:00", open_hours_status: "known",
      lat: 37.3866, lng: 126.9324 } ] } });
  NE.openSosSheet("charge");
  await sleep(30);
  check("충전기 전화: 버튼에는 번호만, 관리기관 이름은 버튼 위 글과 읽어 주는 이름에", () => {
    const a = $("sosList").querySelector("a.tel");
    assert.ok(a, "전화 링크 없음");
    assert.equal(a.textContent, "전화 031-455-1313");
    assert.equal(a.getAttribute("aria-label"), "관리기관 온누리 부흥센터 전화 031-455-1313");
    assert.match($("sosList").querySelector(".sos-owner").textContent, /관리기관\(온누리 부흥센터\)/);
  });
  NE.onUiAction({ action: "show_toilets", payload: { items: [
    { name: "김중업 건축박물관(옛 유유산업 공장) (시설 내 장애인화장실)", type: "시설 내 화장실", dist_m: 20,
      accessible: true, dis_male_cnt: null, dis_female_cnt: null, open_time: "시설 운영시간 내",
      facility_toilet: true, lat: 37.4178, lng: 126.9178 } ] } });
  NE.openSosSheet("toilet");
  await sleep(30);
  check("시설 내 장애인화장실 표기", () => {
    assert.match($("sosList").textContent, /시설 안 장애인 화장실\(시설 운영시간에 이용\)/);
  });
  $("sosCancelBtn").dispatchEvent(new window.Event("click"));
}

// ── 역에서 출발 — 역 안/밖 · 타고 온 방향 (v1.51.0, #300 · 02 v1.28.0) ──
{
  const NS = window.NAVI._internals();
  const HINT = { station: "관악", distance_m: 40, question: "지금 관악역 안(승강장)에 계신가요, 역 밖에 계신가요?",
    travel_question: "어느 쪽에서 열차를 타고 오셨나요?",
    choices: [{ travel: "south", updown: "하행", label: "석수·서울 쪽에서 타고 왔어요" },
              { travel: "north", updown: "상행", label: "안양·수원 쪽에서 타고 왔어요" }] };
  const WALK = (id, extra) => Object.assign({
    route_id: id, profile: "wheelchair_electric",
    origin: { lat: 37.3900, lng: 126.9500 },
    destination: { type: "tour", poi_id: "14792", lat: 37.3909, lng: 126.9511 },
    routes: [{ summary: { total_distance_m: 1289, duration_sec: 1170, max_slope_deg: 5.6, stairs_cnt: 0, warnings: [] },
      geometry: [[37.3900, 126.9500], [37.3905, 126.9505], [37.3909, 126.9511]],
      steps: [
        { idx: 0, maneuver: "depart", instruction: "예술공원로를 따라 600m 이동합니다.", distance_m: 600, coord: [37.3900, 126.9500], link_type: "sidewalk", warnings: [] },
        { idx: 1, maneuver: "arrive", instruction: "목적지에 도착했습니다.", distance_m: 0, coord: [37.3909, 126.9511], link_type: null, warnings: [] }] }],
    fallback: {} }, extra || {});
  const SEG = { station: "관악", travel: "south", question: null,
    exit: { exit_no: "2", lat: 37.3901, lng: 126.9501, has_elevator: true, elevator: "(1F) 2번 출구 옆" },
    inside: ["내린 승강장의 승강기로 이동합니다 — (1F) 안양역 방향 승강장 진행방향 앞쪽 끝",
             "2번 출구 승강기로 나갑니다 — (1F) 2번 출구 옆"],
    outside: "관악역 2번 출구 앞에서 도보 안내를 시작합니다." };
  const START = WALK("r_st2", { station_start: { station: "관악", travel: "south", exit: SEG.exit, egress: SEG } });
  START.routes[0].steps.unshift({ maneuver: "station_start", instruction: "관악역 안에서 출발합니다. 2번 출구(승강기)로 나간 뒤 걸어서 이동합니다",
    distance_m: 0, coord: [37.3901, 126.9501], link_type: "walk", warnings: [], egress: SEG });
  const prevFetchS2 = window.fetch;
  const planUrls = [];
  window.fetch = async (url, opt) => {
    const u = String(url);
    if (u.includes("/api/v1/tools/plan_accessible_route")) {
      planUrls.push(decodeURIComponent(u));
      return { ok: true, json: async () => ({ status: "success", mode_used: "walk", mode_label: "도보",
        ui_action: { action: "show_route", route: JSON.parse(JSON.stringify(START)) } }) };
    }
    return prevFetchS2(url, opt);
  };
  NS.clearRouteDisplay(); NS.resetTrip(); NS.setHere({ lat: 37.3900, lng: 126.9500 });
  NS.showRoute(WALK("r_st1", { station_nearby: HINT }), "김중업건축박물관");
  await sleep(30);
  check("역 근처 출발 — 경로 카드에 '안내 시작 때 묻는다' 안내", () => {
    assert.match($("naviSheetBody").textContent, /관악역 근처에서 출발합니다/);
    assert.equal(window.NAVI._internals().stationHint().station, "관악");
  });
  spoken.length = 0;
  NS.startGuidance();
  await sleep(30);
  const askBox = () => $("stationAsk");
  check("안내 시작 → 먼저 역 안/밖을 묻고 안내는 아직 시작하지 않는다", () => {
    assert.ok(askBox(), "질문 상자 없음");
    assert.equal(window.NAVI._internals().guiding(), false);
    const b = [...askBox().querySelectorAll("button[data-station]")].map((x) => x.getAttribute("data-station"));
    assert.deepEqual(b, ["inside", "outside"]);
    assert.ok(spoken.some((t) => /관악역 안\(승강장\)에 계신가요/.test(t)), JSON.stringify(spoken.slice(-2)));
  });
  askBox().querySelector("button[data-station='inside']").dispatchEvent(new window.Event("click"));
  await sleep(20);
  check("'역 안' → 타고 온 방향 선택지(두 방향 + 모름)", () => {
    const t = [...askBox().querySelectorAll("button[data-travel]")].map((x) => x.getAttribute("data-travel"));
    assert.deepEqual(t, ["south", "north", ""]);
    assert.match(askBox().textContent, /석수·서울 쪽에서 타고 왔어요 \(하행\)/);
    assert.equal(planUrls.length, 0, "방향을 고르기 전에 다시 요청하면 안 된다");
  });
  askBox().querySelector("button[data-travel='south']").dispatchEvent(new window.Event("click"));
  await sleep(80);
  check("방향 선택 → origin_station·origin_travel 로 다시 요청", () => {
    assert.equal(planUrls.length, 1);
    assert.match(planUrls[0], /origin_station=관악/);
    assert.match(planUrls[0], /origin_travel=south/);
    assert.match(planUrls[0], /reason=station_inside/);
  });
  check("새 경로로 곧바로 안내 시작 — 첫 스텝은 승강장 → 출구 승강기 목록", () => {
    const I = window.NAVI._internals();
    assert.equal(I.guiding(), true);
    assert.equal(I.stepIdx, 0);
    const li = [...$("naviSheetBody").querySelectorAll(".egress ol li")].map((x) => x.textContent);
    assert.equal(li.length, 2);
    assert.match(li[0], /안양역 방향 승강장 진행방향 앞쪽 끝/);
    assert.equal(I.egressWhere()["관악:2"], "inside");
    assert.equal(I.stationHint(), null);
    assert.match(I.stepUtterance(0), /관악역 안에서 출발합니다.*내린 승강장의 승강기로 이동합니다.*2번 출구 승강기로 나갑니다/);
  });
  NS.setHere({ lat: 37.3901, lng: 126.9501 }); NS.advanceStep(); await sleep(10);
  check("역 안 스텝은 위치로 넘어가지 않는다(버튼으로만)", () => assert.equal(window.NAVI._internals().stepIdx, 0));
  $("naviSheetBody").querySelector(".egress button[data-egress='exited']").dispatchEvent(new window.Event("click"));
  await sleep(40);
  check("'출구로 나왔어요' → 도보 안내로", () => {
    const I = window.NAVI._internals();
    assert.equal(I.stepIdx, 1);
    assert.equal(I.egressWhere()["관악:2"], "outside");
  });
  // 역 밖 — 바로 안내를 시작하고 같은 목적지에서는 다시 묻지 않는다
  NS.clearRouteDisplay(); NS.resetTrip();
  planUrls.length = 0;
  NS.showRoute(WALK("r_st3", { station_nearby: HINT, destination: { type: "tour", poi_id: "17245", lat: 37.39, lng: 126.95 } }), "안양아트센터");
  await sleep(20);
  NS.startGuidance(); await sleep(20);
  askBox().querySelector("button[data-station='outside']").dispatchEvent(new window.Event("click"));
  await sleep(30);
  check("'역 밖' → 다시 요청 없이 안내 시작", () => {
    const I = window.NAVI._internals();
    assert.equal(I.guiding(), true);
    assert.equal(I.stepIdx, 0);
    assert.equal(planUrls.length, 0);
    assert.equal(I.stationHint(), null);
  });
  NS.showRoute(WALK("r_st4", { station_nearby: HINT, destination: { type: "tour", poi_id: "17245", lat: 37.39, lng: 126.95 } }), "안양아트센터");
  await sleep(20);
  check("같은 역·같은 목적지 재탐색에서는 다시 묻지 않는다", () => assert.equal(window.NAVI._internals().stationHint(), null));
  // 음성으로 온 좌표 목적지 경로 — 이전 여행의 tripDest 로 재요청하면 안 된다 (리뷰 #1)
  NS.resetTrip(); NS.clearRouteDisplay(); planUrls.length = 0;
  NS.showRoute(WALK("r_old", { destination: { type: "tour", poi_id: "17245", lat: 37.39, lng: 126.95 } }), "안양아트센터");
  await sleep(10);
  NS.onUiAction({ action: "show_route", payload: { route: WALK("r_voice", { station_nearby: HINT,
    destination: { type: "coord", lat: 37.4183, lng: 126.9183 } }) } });
  await sleep(20);
  NS.startGuidance(); await sleep(20);
  askBox().querySelector("button[data-station='inside']").dispatchEvent(new window.Event("click"));
  await sleep(10);
  askBox().querySelector("button[data-travel='']").dispatchEvent(new window.Event("click"));
  await sleep(80);
  check("음성 좌표 경로의 역 안 재요청은 그 경로의 목적지로(이전 목적지 아님), 방향 모름은 빈 값", () => {
    assert.equal(planUrls.length, 1);
    assert.match(planUrls[0], /destination_lat=37\.4183/);
    assert.doesNotMatch(planUrls[0], /destination_poi_id=17245/);
    assert.match(planUrls[0], /origin_travel=(&|$)/);
  });
  // 역 안 출발 경로를 보는 중 프로필을 바꾸면 역 안 출발을 유지한다 (리뷰 #2)
  planUrls.length = 0;
  NS.setWheelProfile(NS.wheelProfile() === "wheelchair_electric" ? "wheelchair_manual" : "wheelchair_electric");
  await sleep(80);
  check("역 안 출발 경로에서 재탐색해도 origin_station 을 유지", () => {
    assert.equal(planUrls.length, 1);
    assert.match(planUrls[0], /origin_station=관악/);
  });
  NS.setWheelProfile("wheelchair_electric"); await sleep(60);
  NS.resetTrip(); NS.clearRouteDisplay();
  window.fetch = prevFetchS2;
}

// ── 손을 쓰지 않고 역을 나서기 (v1.52.0) — 말·위치로 역 안/밖·출구 확인 ──
{
  const NH = window.NAVI._internals();
  const AREA = [[[37.3897, 126.9497], [37.3897, 126.9500], [37.3900, 126.9500], [37.3900, 126.9497], [37.3897, 126.9497]]];
  const EG = { station: "관악", travel: "south", question: null, area: AREA,
    exit: { exit_no: "2", lat: 37.3901, lng: 126.9501, has_elevator: true, elevator: "(1F) 2번 출구 옆" },
    inside: ["내린 승강장의 승강기로 이동합니다 — (1F) 안양역 방향 승강장 진행방향 앞쪽 끝",
             "2번 출구 승강기로 나갑니다 — (1F) 2번 출구 옆"],
    outside: "관악역 2번 출구 앞에서 도보 안내를 시작합니다." };
  const ST_ROUTE = (id) => ({
    route_id: id, profile: "wheelchair_electric",
    origin: { lat: 37.3901, lng: 126.9501, label: "관악역 2번 출구" },
    destination: { type: "tour", poi_id: "14792", lat: 37.3909, lng: 126.9511 },
    station_start: { station: "관악", travel: "south", exit: EG.exit, egress: EG },
    routes: [{ summary: { total_distance_m: 1289, duration_sec: 1170, max_slope_deg: 5.6, stairs_cnt: 0, warnings: [] },
      geometry: [[37.3901, 126.9501], [37.3905, 126.9506], [37.3909, 126.9511]],
      steps: [
        { idx: 0, maneuver: "station_start", instruction: "관악역 안에서 출발합니다. 2번 출구(승강기)로 나간 뒤 걸어서 이동합니다",
          distance_m: 0, coord: [37.3901, 126.9501], link_type: "walk", warnings: [], egress: EG },
        { idx: 1, maneuver: "depart", instruction: "예술공원로를 따라 600m 이동합니다.", distance_m: 600, coord: [37.3901, 126.9501], link_type: "sidewalk", warnings: [] },
        { idx: 2, maneuver: "arrive", instruction: "목적지에 도착했습니다.", distance_m: 0, coord: [37.3909, 126.9511], link_type: null, warnings: [] }] }],
    fallback: {} });
  const sent = [];
  const fakeWs = { readyState: 1, send: (m) => sent.push(JSON.parse(m)) };
  const lastNav = () => [...sent].reverse().find((m) => m.type === "nav_state");
  const begin = async (id) => {
    NH.clearRouteDisplay(); NH.resetTrip(); NH.setHere({ lat: 37.3901, lng: 126.9501 });
    NH.showRoute(ST_ROUTE(id), "김중업건축박물관"); await sleep(20);
    NH.startGuidance(); await sleep(20);
  };
  const fix = (lat, lng, acc) => { NH.setHere({ lat, lng }); NH.setFixAcc(acc == null ? 8 : acc); NH.maybeAutoExit(); };
  NH.setExitGap(0, 0);

  // 음성 세션이 없을 때와 있을 때 안내 문장
  NH.setWs(null);
  await begin("r_hf0");
  check("음성 세션 없음 — 버튼 안내 + '걷기 시작하면 이어서 안내'", () => {
    const u = window.NAVI._internals().stepUtterance(0);
    assert.match(u, /출구로 나오시면 화면의 버튼을 눌러 주세요/);
    assert.match(u, /걷기 시작하시면 이어서 안내해 드려요/);
    assert.doesNotMatch(u, /말씀하시거나/);
  });
  NH.setWs(fakeWs);
  await begin("r_hf1");
  check("음성 세션 있음 — '나왔어요'라고 말해도 된다고 알린다", () => {
    const u = window.NAVI._internals().stepUtterance(0);
    assert.match(u, /출구 밖으로 나오시면 말씀해 주시거나 화면의 버튼/);
    assert.doesNotMatch(u, /나왔어요|나왔어/, "답할 말을 인용하면 스피커 소리가 답으로 인식될 수 있다");
  });
  check("세션에 출구 대기 상태(station_wait=exit)를 알린다", () => {
    const n = lastNav(); assert.ok(n, "nav_state 없음");
    assert.equal(n.station_wait.kind, "exit");
    assert.equal(n.station_wait.station, "관악");
  });

  // 승강장이 걷는 경로와 나란히 있는 역 — 승강장 위 GPS 가 경로선 가까이 찍혀도 역 밖으로 보지 않는다
  {
    const r = ST_ROUTE("r_hfA");
    const A2 = [[[37.3903, 126.9503], [37.3903, 126.9505], [37.3906, 126.9508], [37.3906, 126.9506], [37.3903, 126.9503]]];
    r.station_start.egress = Object.assign({}, EG, { area: A2 });
    r.routes[0].steps[0].egress = r.station_start.egress;
    NH.clearRouteDisplay(); NH.resetTrip(); NH.setHere({ lat: 37.3901, lng: 126.9501 });
    NH.showRoute(r, "김중업건축박물관"); await sleep(20); NH.startGuidance(); await sleep(20);
    fix(37.3904, 126.95048); fix(37.3904, 126.95049); fix(37.3904, 126.95050);
    check("승강장 윤곽 위(출구 30m 밖·경로선 가까이)는 역 밖으로 보지 않는다", () => assert.equal(window.NAVI._internals().stepIdx, 0));
    await begin("r_hf1b");
  }
  // 위치 — 출구 앞·승강장 옆·부정확한 점은 넘어가지 않는다
  fix(37.3901, 126.9501); fix(37.3901, 126.9501); fix(37.3901, 126.9501);
  check("출구 바로 앞은 역 밖으로 보지 않는다", () => assert.equal(window.NAVI._internals().stepIdx, 0));
  fix(37.38985, 126.94985); fix(37.38985, 126.94985); fix(37.38985, 126.94985);
  check("승강장 윤곽 옆(출구에서 30m 이상이어도)은 역 밖으로 보지 않는다", () => assert.equal(window.NAVI._internals().stepIdx, 0));
  fix(37.3904, 126.95048, 60); fix(37.3904, 126.95048, 60); fix(37.3904, 126.95048, 26);
  check("정확도가 나쁜 점(60m·26m)은 세지 않는다", () => {
    assert.equal(window.NAVI._internals().stepIdx, 0);
    assert.equal(window.NAVI._internals().exitFix(), 0);
  });
  fix(37.3904, 126.95048); fix(37.3904, 126.95049);
  check("경로를 따라 출구에서 약 45m — 두 번으로는 넘어가지 않는다", () => {
    assert.equal(window.NAVI._internals().stepIdx, 0);
    assert.equal(window.NAVI._internals().exitFix(), 2);
  });
  spoken.length = 0;
  fix(37.3904, 126.95050);
  await sleep(10);
  check("두 번 연속 — 도보 안내로 넘어가고 그 사실을 말한다", () => {
    const I = window.NAVI._internals();
    assert.equal(I.stepIdx, 1);
    assert.equal(I.egressWhere()["관악:2"], "outside");
    assert.ok(spoken.some((t) => /역 밖으로 나오신 것 같아 걸어서 안내를 시작할게요/.test(t)), JSON.stringify(spoken.slice(-2)));
    assert.ok($("naviSheetBody").querySelector("button[data-egress='undo-exit']"), "되돌리기 버튼 없음");
    assert.equal(I.stationWait().kind, "undo");
  });
  $("naviSheetBody").querySelector("button[data-egress='undo-exit']").dispatchEvent(new window.Event("click"));
  await sleep(10);
  check("'아직 역 안이에요' → 역 안 안내로 되돌린다", () => {
    const I = window.NAVI._internals();
    assert.equal(I.stepIdx, 0);
    assert.equal(I.egressWhere()["관악:2"], "inside");
    assert.equal(I.stationWait().kind, "exit");
  });
  fix(37.3904, 126.95048); fix(37.3904, 126.95049); fix(37.3904, 126.95050);
  check("되돌린 뒤에는 같은 역에서 위치로 다시 넘기지 않는다(말·버튼으로만)", () => assert.equal(window.NAVI._internals().stepIdx, 0));

  // 말 — 나가는 중이면 그대로, 나왔다면 넘어간다
  NH.onUiAction({ type: "ui_action", action: "station_position", payload: { where: "exiting" } });
  await sleep(10);
  check("말: '나가는 중이야' → 그대로 기다린다", () => assert.equal(window.NAVI._internals().stepIdx, 0));
  NH.onUiAction({ type: "ui_action", action: "station_position", payload: { where: "outside" } });
  await sleep(10);
  check("말: '나왔어' → 도보 안내로(되돌리기 버튼 없음)", () => {
    const I = window.NAVI._internals();
    assert.equal(I.stepIdx, 1);
    assert.equal(I.egressWhere()["관악:2"], "outside");
    assert.equal($("naviSheetBody").querySelector("button[data-egress='undo-exit']"), null);
  });
  NH.onUiAction({ type: "ui_action", action: "station_position", payload: { where: "outside" } });
  await sleep(10);
  check("기다리는 것이 없을 때의 말은 화면을 건드리지 않는다", () => assert.equal(window.NAVI._internals().stepIdx, 1));

  // 말 — 안내 시작 때의 역 안/밖 질문
  const HINT2 = { station: "관악", distance_m: 0, basis: "platform", question: "지금 관악역 안(승강장)에 계신가요, 역 밖에 계신가요?",
    travel_question: "어느 쪽에서 열차를 타고 오셨나요?",
    choices: [{ travel: "south", updown: "하행", label: "석수·서울 쪽에서 타고 왔어요" },
              { travel: "north", updown: "상행", label: "안양·수원 쪽에서 타고 왔어요" }] };
  const WALK2 = { route_id: "r_hf2", profile: "wheelchair_electric", origin: { lat: 37.3900, lng: 126.9500 },
    destination: { type: "tour", poi_id: "99001", lat: 37.3909, lng: 126.9511 }, station_nearby: HINT2,
    routes: [{ summary: { total_distance_m: 600, duration_sec: 540, max_slope_deg: 3, stairs_cnt: 0, warnings: [] },
      geometry: [[37.3900, 126.9500], [37.3909, 126.9511]],
      steps: [{ idx: 0, maneuver: "depart", instruction: "앞으로 이동합니다.", distance_m: 600, coord: [37.3900, 126.9500], warnings: [] },
              { idx: 1, maneuver: "arrive", instruction: "목적지에 도착했습니다.", distance_m: 0, coord: [37.3909, 126.9511], warnings: [] }] }],
    fallback: {} };
  NH.clearRouteDisplay(); NH.resetTrip(); NH.setHere({ lat: 37.3900, lng: 126.9500 });
  NH.showRoute(JSON.parse(JSON.stringify(WALK2)), "테스트 목적지"); await sleep(20);
  spoken.length = 0;
  NH.startGuidance(); await sleep(20);
  check("안내 시작 질문 — 말로도 답할 수 있다고 알리고, 세션에 ask_station 과 선택지를 보낸다", () => {
    assert.ok(spoken.some((t) => /말씀하시거나 화면에서 골라 주세요/.test(t)), JSON.stringify(spoken.slice(-2)));
    const n = lastNav();
    assert.equal(n.station_wait.kind, "ask_station");
    assert.deepEqual(n.station_wait.choices.map((c) => c.travel), ["south", "north"]);
  });
  NH.onUiAction({ type: "ui_action", action: "station_position", payload: { where: "inside" } });
  await sleep(10);
  check("말: '역 안이야'(방향 없음) → 타고 온 방향 선택지를 연다", () => {
    const t = [...$("stationAsk").querySelectorAll("button[data-travel]")].map((x) => x.getAttribute("data-travel"));
    assert.deepEqual(t, ["south", "north", ""]);
    assert.equal(window.NAVI._internals().guiding(), false);
  });
  NH.onUiAction({ type: "ui_action", action: "station_position", payload: { where: "outside" } });
  await sleep(20);
  check("말: '역 밖이야' → 다시 묻지 않고 안내 시작", () => {
    const I = window.NAVI._internals();
    assert.equal(I.guiding(), true);
    assert.equal(I.stationHint(), null);
  });
  // ── v1.52.1 교차검토 반영 ──
  // 넘어간 측위에서 다음 단계까지 건너뛰지 않는다 — 출구 뒤 첫 구간이 짧은 경로
  {
    const r = ST_ROUTE("r_hfB");
    r.routes[0].steps.splice(2, 0, { idx: 2, maneuver: "turn", instruction: "오른쪽으로 돕니다.", distance_m: 0, coord: [37.3904, 126.95049], warnings: [] });
    NH.clearRouteDisplay(); NH.resetTrip(); NH.setHere({ lat: 37.3901, lng: 126.9501 });
    NH.showRoute(r, "김중업건축박물관"); await sleep(20); NH.startGuidance(); await sleep(20);
    const wfix = (lat, lng) => { NH.setHere({ lat, lng }); NH.setFixAcc(8); if (!NH.maybeAutoExit()) NH.advanceStep(); };
    wfix(37.3904, 126.95048); wfix(37.3904, 126.95049); wfix(37.3904, 126.95050);
    await sleep(10);
    check("위치로 나선 측위에서는 다음 단계 판정을 쉰다 — 1단계만 넘어가고 되돌리기 유지", () => {
      const I = window.NAVI._internals();
      assert.equal(I.stepIdx, 1);
      assert.equal(I.undoExitOpen(), true);
    });
    wfix(37.3904, 126.95050); await sleep(10);
    check("넘어간 직후 4초는 다음 단계로 넘기지 않는다(쿨다운)", () => assert.equal(window.NAVI._internals().stepIdx, 1));
    NH.setAdvanceTs(0);
    wfix(37.3904, 126.95050); await sleep(10);
    check("그다음 측위에서 다음 단계로 가도 되돌리기는 남는다(두 단계까지)", () => {
      const I = window.NAVI._internals();
      assert.equal(I.stepIdx, 2);
      assert.equal(I.undoExitOpen(), true);
    });
    NH.onUiAction({ type: "ui_action", action: "station_position", payload: { where: "exiting" } });
    await sleep(10);
    check("되돌리기 대기 중 '나가는 중이야' → 역 안 안내로(서버 지시와 같은 동작)", () => assert.equal(window.NAVI._internals().stepIdx, 0));
  }
  // 승강장 윤곽이 없는 역은 위치로 넘기지 않는다
  {
    const r = ST_ROUTE("r_hfC");
    r.station_start.egress = Object.assign({}, EG, { area: [] });
    r.routes[0].steps[0].egress = r.station_start.egress;
    NH.clearRouteDisplay(); NH.resetTrip(); NH.setHere({ lat: 37.3901, lng: 126.9501 });
    NH.showRoute(r, "김중업건축박물관"); await sleep(20); NH.startGuidance(); await sleep(20);
    fix(37.3904, 126.95048); fix(37.3904, 126.95049); fix(37.3904, 126.95050); fix(37.3905, 126.95060);
    check("승강장 윤곽 없는 역(지하역) — 위치로 넘기지 않는다", () => assert.equal(window.NAVI._internals().stepIdx, 0));
    NH.onUiAction({ type: "ui_action", action: "station_position", payload: { where: "outside" } });
    await sleep(10);
    check("…말로는 넘어간다", () => assert.equal(window.NAVI._internals().stepIdx, 1));
  }
  // 방금 누른 뒤 늦게 도착한 말 답은 무시
  {
    NH.clearRouteDisplay(); NH.resetTrip(); NH.setHere({ lat: 37.3900, lng: 126.9500 });
    NH.showRoute(JSON.parse(JSON.stringify(WALK2)), "테스트 목적지"); await sleep(20);
    NH.startGuidance(); await sleep(20);
    NH.setTap("inside", Date.now());
    NH.onUiAction({ type: "ui_action", action: "station_position", payload: { where: "outside" } });
    await sleep(20);
    check("방금 '역 안'을 누른 뒤 도착한 '역 밖' 말 답은 덮어쓰지 않는다", () => {
      const I = window.NAVI._internals();
      assert.equal(I.guiding(), false);
      assert.ok($("stationAsk"));
    });
    NH.setTap(null, 0);
    spoken.length = 0;
    NH.onUiAction({ type: "ui_action", action: "station_position", payload: { where: "inside" } });
    await sleep(20);
    check("말로 '역 안이야' → 방향 선택지는 열되 화면 음성은 내지 않는다(상담원이 묻는다)", () => {
      assert.ok($("stationTravel"));
      assert.ok(!spoken.some((t) => /어느 쪽에서 열차를/.test(t)), JSON.stringify(spoken));
    });
    // 손으로 '역 안'을 누르고 방향은 말로 — 방금 누른 직후라도 방향 답은 받는다
    const prevF = window.fetch; const urls = [];
    window.fetch = async (url, opt) => { const u = String(url);
      if (u.includes("/api/v1/tools/plan_accessible_route")) { urls.push(decodeURIComponent(u));
        return { ok: true, json: async () => ({ status: "success", mode_used: "walk", mode_label: "도보", ui_action: { action: "show_route", route: ST_ROUTE("r_hfD") } }) }; }
      return prevF(url, opt); };
    NH.setTap("inside", Date.now());
    NH.onUiAction({ type: "ui_action", action: "station_position", payload: { where: "inside", travel: "south" } });
    await sleep(80);
    check("누른 직후라도 말로 한 방향 답(서울 쪽)은 받는다 → 역 안 출발로 다시 요청", () => {
      assert.equal(urls.length, 1);
      assert.match(urls[0], /origin_travel=south/);
    });
    window.fetch = prevF; NH.setTap(null, 0);
  }
  // 출구 앞 짧은 단계를 GPS 가 연달아 지나도 출구 80m 안이면 되돌리기가 남는다
  {
    const r = ST_ROUTE("r_hfE");
    r.routes[0].steps.splice(2, 0,
      { idx: 2, maneuver: "turn", instruction: "오른쪽으로 돕니다.", distance_m: 0, coord: [37.3904, 126.95049], warnings: [] },
      { idx: 3, maneuver: "turn", instruction: "왼쪽으로 돕니다.", distance_m: 0, coord: [37.39045, 126.95055], warnings: [] });
    NH.clearRouteDisplay(); NH.resetTrip(); NH.setHere({ lat: 37.3901, lng: 126.9501 });
    NH.showRoute(r, "김중업건축박물관"); await sleep(20); NH.startGuidance(); await sleep(20);
    const wfix = (lat, lng) => { NH.setHere({ lat, lng }); NH.setFixAcc(8); if (!NH.maybeAutoExit()) NH.advanceStep(); };
    wfix(37.3904, 126.95048); wfix(37.3904, 126.95049); wfix(37.3904, 126.95050);
    NH.setAdvanceTs(0); wfix(37.3904, 126.95050);
    NH.setAdvanceTs(0); wfix(37.39046, 126.95056);
    await sleep(10);
    check("세 단계 넘어가도 출구 80m 안이면 되돌리기 유지", () => {
      const I = window.NAVI._internals();
      assert.ok(I.stepIdx >= 3, "stepIdx=" + I.stepIdx);
      assert.equal(I.undoExitOpen(), true);
    });
  }
  NH.setWs(null); NH.setExitGap(2000, 8000);
  NH.resetTrip(); NH.clearRouteDisplay();
}

// ── 주변 랜드마크 안내 (#308, 02 v1.30.0) ──
{
  const LM = window.NAVI._internals();
  const lon = (m) => 126.95 + m / (111320 * Math.cos(37.39 * Math.PI / 180));
  const geom = []; for (let m = 0; m <= 900; m += 300) geom.push([37.39, lon(m)]);   // 꼭짓점이 드문 900m 직선
  const LMR = { route_id: "r_lm", routes: [{ summary: { total_distance_m: 900, duration_sec: 800, max_slope_deg: 1, stairs_cnt: 0, crossing_cnt: 0, warnings: [] },
    geometry: geom,
    steps: [{ idx: 0, maneuver: "depart", instruction: "예술공원로를 따라 900m 이동합니다.", distance_m: 900, coord: geom[0], warnings: [] },
            { idx: 1, maneuver: "arrive", instruction: "목적지에 도착했습니다.", distance_m: 0, coord: geom[3], warnings: [] }],
    landmarks: [
      { kind: "facility", name: "만안구보건소", along_m: 700, side: "left", speech: "왼쪽에 만안구보건소가 있습니다" },
      { kind: "bus_stop", name: "만안구청", along_m: 200, side: "right", speech: "오른쪽에 만안구청 정류장이 있습니다" },
      { kind: "facility", name: "퍼스트힐", along_m: 450, side: "right", speech: "오른쪽에 퍼스트힐이 있습니다" },
      { kind: "facility", name: "도착직전", along_m: 880, side: "right", speech: "오른쪽에 도착직전이 있습니다" } ] }] };
  LM.clearRouteDisplay(); LM.resetTrip(); LM.setHere({ lat: 37.39, lng: lon(0) });
  LM.showRoute(LMR, "시험 목적지"); await sleep(20);
  check("랜드마크를 진행거리 순으로 싣는다", () => {
    assert.deepEqual(window.NAVI._internals().landmarks().map((x) => x.along_m), [200, 450, 700, 880]);
  });
  check("긴 직선(꼭짓점 300m 간격)에서도 진행거리를 선분 투영으로 잰다", () => {
    const a = LM.alongOnRoute({ lat: 37.39, lng: lon(185) });
    assert.ok(Math.abs(a - 185) < 2, "along=" + a);
  });
  LM.startGuidance(); await sleep(20); LM.stopSpeak();
  const at = (m) => { LM.setHere({ lat: 37.39, lng: lon(m) }); LM.advanceStep(); };
  let base = spoken.length;
  at(150);
  check("랜드마크 30m 앞보다 멀면 아직 말하지 않는다", () => assert.ok(!spoken.slice(base).some((t) => /만안구청/.test(t))));
  at(180); await sleep(10);
  check("지나기 직전(30m 안)에 한 번 말한다", () => assert.ok(spoken.slice(base).some((t) => t === "오른쪽에 만안구청 정류장이 있습니다"), JSON.stringify(spoken.slice(base))));
  LM.stopSpeak(); base = spoken.length;
  at(190); await sleep(10);
  check("같은 랜드마크는 다시 말하지 않는다", () => assert.ok(!spoken.slice(base).some((t) => /만안구청/.test(t))));
  at(435); await sleep(10);
  check("앞 랜드마크 뒤 30초 안이면 다음 것을 미룬다", () => assert.ok(!spoken.slice(base).some((t) => /퍼스트힐/.test(t))));
  LM.stopSpeak(); LM.setLmLastTs(0);
  at(470); await sleep(5);                      // 측위 튐 — 한 번 창을 넘었다가
  at(440); await sleep(10);                     // 돌아오면 아직 말할 수 있다
  check("30초가 지나면 창 안의 다음 랜드마크를 말한다", () => assert.ok(spoken.slice(base).some((t) => /퍼스트힐/.test(t))));
  LM.stopSpeak(); LM.setLmLastTs(0); base = spoken.length;
  at(760); await sleep(10);
  check("이미 지나친 랜드마크(700m)는 뒤늦게 말하지 않는다", () => assert.ok(!spoken.slice(base).some((t) => /만안구보건소/.test(t))));
  LM.stopSpeak(); LM.setLmLastTs(0); base = spoken.length;
  at(870); await sleep(10);
  check("다음 안내 지점(도착) 40m 안에서는 랜드마크를 말하지 않는다", () => assert.ok(!spoken.slice(base).some((t) => /도착직전/.test(t))));
  // 이탈 재탐색 자동 재개 — 말한 목록·시간 간격을 잇는다
  LM.setLmKeepOnStart(true); LM.showRoute(LMR, "시험 목적지"); await sleep(10); LM.startGuidance(); await sleep(10); LM.stopSpeak();
  base = spoken.length; LM.setLmLastTs(0);
  at(185); await sleep(10);
  check("재탐색 자동 재개 뒤에는 이미 말한 랜드마크를 다시 말하지 않는다", () => {
    assert.ok(!spoken.slice(base).some((t) => /만안구청/.test(t)), JSON.stringify(spoken.slice(base)));
    assert.equal(window.NAVI._internals().lmDone()["만안구청@4"], "spoken");
  });
  LM.stopSpeak(); LM.startGuidance(); await sleep(10); LM.stopSpeak(); LM.setLmLastTs(0); base = spoken.length;
  at(185); await sleep(10);
  check("사용자가 새로 안내를 시작하면 처음부터 다시 말한다", () => assert.ok(spoken.slice(base).some((t) => /만안구청/.test(t))));
  LM.stopSpeak(); LM.resetTrip(); LM.clearRouteDisplay();
  check("경로를 지우면 랜드마크도 비운다", () => assert.equal(window.NAVI._internals().landmarks().length, 0));
}

// ── 음식점·공공건물 화장실 (v1.55.0, 02 v1.31.0) — 서버가 보내는 실제 모양(ui_action 전체가 payload) ──
{
  const NF = window.NAVI._internals();
  const actT = NF.onUiAction({ action: "show_toilets", payload: { action: "show_toilets", payload: { items: [
    { name: "안양시 만안구보건소 (건물 안 장애인화장실)", type: "국가 또는 지자체 청사", dist_m: 120, accessible: true,
      open_time: "건물 운영시간 내", facility_toilet: true, building_toilet: true, lat: 37.39, lng: 126.92 } ] } } });
  check("서버 모양 ui_action(한 겹 더 싼 payload)도 풀어서 시트에 싣는다 — 화장실", () => {
    assert.equal(actT, null, JSON.stringify(actT));
    assert.equal(NF.sosItems().toilet.length, 1);
    assert.equal($("sosSheet").hidden, false, "화장실 시트가 바로 열리지 않음");
    assert.equal($("sosTabs").querySelector("button[data-kind='toilet']").getAttribute("aria-pressed"), "true");
  });
  NF.openSosSheet("toilet");
  await sleep(30);
  check("공공건물 안 장애인 화장실 표기", () => {
    assert.match($("sosList").textContent, /공공건물 안 장애인 화장실\(건물 운영시간에 이용\)/);
  });
  $("sosCancelBtn").dispatchEvent(new window.Event("click"));
  const actF = NF.onUiAction({ action: "show_restaurants", payload: { action: "show_restaurants", payload: { items: [
    { name: "경사로식당", addr: "안양시 동안구 1", dist_m: 220, cuisine: "한식", entry_status: "yes",
      entry_label: "접근로·경사로 확인", facilities: ["접근로·경사로", "장애인 화장실"], record_type: "tour_listing",
      lat: 37.393, lng: 126.95, toilet: { status: "own", nearby: null } },
    { name: "흥부가", addr: "안양시 만안구 2", dist_m: 400, cuisine: "일반음식점", entry_status: "unknown",
      entry_label: "휠체어 정보 없음", facilities: [], record_type: "building_survey",
      survey_note: "건물 단위 실태조사(사용승인 시점) 기록입니다.", lat: 37.391, lng: 126.95,
      toilet: { status: "nearby", nearby: { name: "공원 공중화장실", dist_m: 44, open_time: "24시간" } } } ],
    total: 7, confirmed: 1 } } });
  check("show_restaurants → 시트 데이터 + 버튼 없이 바로 열림", () => {
    assert.equal(actF, null, JSON.stringify(actF));
    assert.equal(NF.sosItems().food.length, 2);
  });
  await sleep(30);
  check("식당 탭 — 확인된 곳은 출입 상태·시설 목록, 정보 없음은 전화 확인·실태조사 주의문", () => {
    assert.equal($("sosSheet").hidden, false);
    assert.equal($("sosTabs").querySelector("button[data-kind='food']").getAttribute("aria-pressed"), "true");
    const cards = [...$("sosList").querySelectorAll(".sos-card")];
    assert.equal(cards.length, 2);
    assert.match(cards[0].textContent, /접근로·경사로 확인 — 접근로·경사로, 장애인 화장실/);
    assert.match(cards[0].textContent, /220m · 안양시 동안구 1 · 한식/);
    assert.match(cards[1].textContent, /휠체어 정보 없음 · 방문 전 전화로 확인해 주세요/);
    assert.match(cards[1].textContent, /※ 건물 단위 실태조사/);
    assert.ok(cards[0].querySelector(".sos-acts button"), "'여기로 안내' 버튼이 있어야 한다");
  });
  check("식당 탭 — 근처 장애인 화장실 한 줄 (v1.56.0): own / nearby 이름·거리·운영시간", () => {
    const cards = [...$("sosList").querySelectorAll(".sos-card")];
    assert.match(cards[0].querySelector(".sos-toilet").textContent, /^장애인 화장실 있음\(등록\)/);
    assert.match(cards[1].querySelector(".sos-toilet").textContent, /가게 화장실 정보 없음 · 근처 장애인 화장실: 공원 공중화장실 44m \(24시간\)/);
    assert.ok(!cards[0].querySelector(".sos-toilet").classList.contains("unknown"));
  });
  const actF2 = NF.onUiAction({ action: "show_restaurants", payload: { action: "show_restaurants", payload: { items: [
    { name: "옛버전식당", addr: "x", dist_m: 100, entry_status: "unknown", entry_label: "휠체어 정보 없음", facilities: [], lat: 37.39, lng: 126.95 },
    { name: "화장실없음식당", addr: "y", dist_m: 120, entry_status: "unknown", entry_label: "휠체어 정보 없음", facilities: [], lat: 37.39, lng: 126.95,
      toilet: { status: "none", nearby: null } } ], total: 2, confirmed: 0 } } });
  await sleep(30);
  check("식당 탭 — toilet 없으면 줄 없음(정보 없음 ≠ 없음), none 이면 '확인된 화장실 없음' (v1.56.0)", () => {
    const cards = [...$("sosList").querySelectorAll(".sos-card")];
    assert.equal(cards.length, 2);
    assert.equal(cards[0].querySelector(".sos-toilet"), null);
    assert.match(cards[1].querySelector(".sos-toilet").textContent, /200m 안 확인된 장애인 화장실 없음/);
    assert.ok(cards[1].querySelector(".sos-toilet").classList.contains("unknown"));
  });
  $("sosCancelBtn").dispatchEvent(new window.Event("click"));
}

// ── 문화·체육 시설 (v2.4.0, 경로 서비스 v1.36.0) — 긴급·편의 창의 '도서관·체육' 탭 ──
{
  const NF = window.NAVI._internals();
  const CUL = [
    { facility_type: "braille_lib", type_label: "점자도서관", type_desc: "점자·음성(녹음) 도서를 빌려 주는 시각장애인 도서관",
      name: "경기도시각장애인도서관", addr: "경기도 수원시 팔달구 수성로157번길 27-4", dist_m: 14800, beyond_radius: true,
      in_service_area: false, tel: "031-213-5045", homepage: "lib.eyes1004.com", lat: 37.287, lng: 127.006 },
    { facility_type: "braille_lib", type_label: "점자도서관", type_desc: "점자·음성(녹음) 도서를 빌려 주는 시각장애인 도서관",
      name: "한마음점자도서관", addr: "경기도 성남시 분당구 야탑로 227", dist_m: 16200, beyond_radius: true,
      in_service_area: false, lat: 37.41, lng: 127.127 },
    { facility_type: "booknarae_lib", type_label: "책나래 신청 도서관",
      type_desc: "장애인이 책을 무료 택배로 빌려 보는 '책나래' 서비스를 신청할 수 있는 도서관",
      name: "석수<b>도서관</b>", addr: "경기도 안양시 만안구", dist_m: 850, beyond_radius: false, in_service_area: true,
      homepage: "https://lib.anyang.go.kr", lat: 37.40, lng: 126.92 },
    { facility_type: "sports_org", type_label: "장애인체육회", name: "안양시장애인체육회", addr: "경기도 안양시 만안구",
      dist_m: 2300, beyond_radius: false, lat: 37.393, lng: 126.93 },   // 경로 서비스 구버전 — in_service_area 없음
  ];
  const actC = NF.onUiAction({ action: "show_culture", payload: { action: "show_culture", payload: { items: CUL, types: "braille_lib,booknarae_lib,sports_org" } } });
  await sleep(30);
  check("show_culture → 시트 '도서관·체육' 탭이 버튼 없이 바로 열림", () => {
    assert.equal(actC, null, JSON.stringify(actC));
    assert.equal(NF.sosItems().culture.length, 4);
    assert.equal($("sosSheet").hidden, false);
    assert.equal($("sosTabs").querySelector("button[data-kind='culture']").getAttribute("aria-pressed"), "true");
  });
  check("종류 머리글은 종류마다 한 번 + 설명 한 줄", () => {
    const heads = [...$("sosList").querySelectorAll(".sos-grp")].map((h) => h.textContent);
    assert.deepEqual(heads, ["점자도서관", "책나래 신청 도서관", "장애인체육회"]);
    assert.match($("sosList").textContent, /'책나래' 서비스를 신청할 수 있는 도서관/);
    assert.equal($("sosList").querySelectorAll(".sos-grp-desc").length, 2, "설명이 없는 종류는 설명 줄을 만들지 않는다");
  });
  check("반경 밖·길안내 지역 밖은 글로 밝히고 '여기로 안내' 없음 — 전화·홈페이지는 남는다", () => {
    const c = $("sosList").querySelectorAll(".sos-card")[0];
    assert.match(c.textContent, /14\.8km · 경기도 수원시/);
    assert.match(c.textContent, /근처\(반경\)에는 없어 경기도 자료 중 가까운 곳을 보여 드려요/);
    assert.match(c.textContent, /길안내 지역 밖 — 전화로 문의해 주세요/);
    assert.equal(c.querySelector(".sos-acts button"), null, "지역 밖인데 안내 버튼이 있다");
    const links = [...c.querySelectorAll(".sos-acts a")];
    assert.equal(links[0].getAttribute("href"), "tel:0312135045");
    assert.equal(links[1].getAttribute("href"), "http://lib.eyes1004.com");
    assert.equal(links[1].getAttribute("rel"), "noopener noreferrer");
  });
  check("지역 안 시설은 m 거리·'여기로 안내', 이름은 글자로(태그 해석 안 함), https 주소는 그대로", () => {
    const c = $("sosList").querySelectorAll(".sos-card")[2];
    assert.match(c.textContent, /850m · 경기도 안양시 만안구/);
    assert.equal(c.querySelector("b").textContent, "석수<b>도서관</b>");
    assert.equal(c.querySelector("b").querySelectorAll("b").length, 0);
    assert.ok(c.querySelector(".sos-acts button"), "안내 버튼이 없다");
    assert.equal(c.querySelector(".sos-far"), null, "반경 안인데 반경 밖 문구가 붙었다");
    assert.equal(c.querySelector(".sos-acts a").getAttribute("href"), "https://lib.anyang.go.kr");
  });
  check("in_service_area 가 없으면(확인 안 됨) 안내 버튼을 숨기고 지역 밖 문구", () => {
    const c = $("sosList").querySelectorAll(".sos-card")[3];
    assert.equal(c.querySelector(".sos-acts button"), null);
    assert.match(c.textContent, /길안내 지역 밖 — 전화로 문의해 주세요/);
    assert.match(c.textContent, /2\.3km/);
  });
  check("문화·체육 탭 맨 위 안내 — 경기도 자료·방문 전 전화 확인", () => {
    assert.match($("sosList").firstChild.textContent, /경기도 자료입니다\. 운영시간·이용 대상은 방문 전에 전화로 확인해 주세요/);
  });
  check("탭 6개 — 큰 글씨에서도 잘리지 않게 줄바꿈 허용, 긴급·편의 버튼 읽기 문구에 도서관·체육", () => {
    assert.equal($("sosTabs").querySelectorAll("button").length, 6);
    assert.match($("naviSosBtn").getAttribute("aria-label"), /도서관·체육 시설/);
  });
  $("sosCancelBtn").dispatchEvent(new window.Event("click"));
  // 말로 일부 종류만 찾은 결과는 '부분' — 탭을 직접 누르면 4종 전체를 다시 부른다
  {
    const prevP = window.fetch; const purls = [];
    window.fetch = async (url) => { purls.push(String(url)); return { ok: true, status: 200, json: async () => ({ status: "success", items: CUL }) }; };
    NF.setHere({ lat: 37.3900, lng: 126.9500 });
    NF.onUiAction({ action: "show_culture", payload: { action: "show_culture", payload: { items: CUL.slice(0, 1), types: "braille_lib" } } });
    await sleep(30);
    check("말로 찾은 일부 결과(점자도서관 1곳)가 먼저 보인다", () => assert.equal($("sosList").querySelectorAll(".sos-card").length, 1));
    $("sosTabs").querySelector("button[data-kind='culture']").dispatchEvent(new window.Event("click", { bubbles: true }));
    await sleep(30);
    window.fetch = prevP;
    check("탭을 누르면 전체를 다시 불러 일부 결과에 갇히지 않는다", () => {
      assert.ok(purls.some((u) => /find_culture_sports/.test(u)), purls.join(" | "));
      assert.equal($("sosList").querySelectorAll(".sos-card").length, 4);
    });
    $("sosCancelBtn").dispatchEvent(new window.Event("click"));
  }
  // 탭을 직접 누르면 문화·체육 도구 REST 를 현재 위치로 부른다
  const prevF = window.fetch; const urls = [];
  window.fetch = async (url) => { urls.push(String(url)); return { ok: true, status: 200, json: async () => ({ status: "success", items: [] }) }; };
  NF.sosItems().culture.length = 0; NF.resetSosLoaded("culture");
  NF.setHere({ lat: 37.3900, lng: 126.9500 });   // 현재 위치 기준으로 부른다(앞 시험이 위치를 지웠을 수 있다)
  NF.openSosSheet("charge");
  $("sosTabs").querySelector("button[data-kind='culture']").dispatchEvent(new window.Event("click", { bubbles: true }));
  await sleep(30);
  window.fetch = prevF;
  check("탭 클릭 → find_culture_sports(반경 5km) 호출", () => {
    assert.ok(urls.some((u) => /\/api\/v1\/tools\/find_culture_sports\?lat=.*&radius_m=5000/.test(u)), urls.join(" | "));
  });
  $("sosCancelBtn").dispatchEvent(new window.Event("click"));
}

// ── 리프트만 있는 승강장 주의 (v2.0.8, 경로 서비스 v1.35.0) ──
// 안양 → 관악(북행) 하차 승강장은 승강기 없이 휠체어리프트만 있다. 출발 전에 눈에 띄게 보이고, 안내 시작 때 첫 안내보다 먼저 말해야 한다.
{
  const WARN = "관악역 하차 승강장(석수 방향)에는 대합실로 이어지는 승강기가 없고 휠체어리프트만 있습니다(폭 800mm·길이 1,100mm). 승강장의 리프트 호출 버튼을 누르거나 역무실에 연락해 역무원을 불러 주세요.";
  const SHORT_ALIGHT = "내릴 관악역 승강장(석수 방향)에는 휠체어리프트만 있습니다.";   // 승차 스텝용 짧은 문장(경로 서비스 v1.35.0)
  const PA = { station: "관악", side: "alight", line: "1호선", travel: "north", updown: "상행", toward: "석수", access: "lift_only",
               elevator: null, lift: { detail_loc: "1F(석수역 방향 상행승강장 계단 옆)", width_mm: 800, length_mm: 1100 }, warning: WARN };
  const EG2 = { station: "관악", exit: { exit_no: "2", lat: 37.4189, lng: 126.9092, has_elevator: true, elevator: "(1F) 2번 출입구 옆" },
    platform: [{ kind: "lift", detail_loc: "1F(석수역 방향 상행승강장 계단 옆)", side: "arrival", width_mm: 800, length_mm: 1100 }],
    platform_access: PA,
    inside: ["내린 승강장 쪽에는 휠체어리프트만 있습니다 — 1F(석수역 방향 상행승강장 계단 옆)(폭 800mm·길이 1,100mm). 승강장의 리프트 호출 버튼을 누르거나 역무실에 연락해 역무원을 불러 주세요",
             "2번 출구 승강기로 나갑니다 — (1F) 2번 출입구 옆"],
    outside: "관악역 2번 출구 앞에서 도보 안내를 시작합니다. 다른 출구로 나오셨다면 경로를 다시 찾아 주세요",
    question: "지금 역 안(승강장)에 계신가요, 역 밖으로 나오셨나요?" };
  const LR = JSON.parse(JSON.stringify(MMROUTE.ui_action.route));
  LR.route_id = "r_lift"; LR.mode = "walk_subway"; LR.low_floor = { mode: false };
  LR.routes[0].summary = { total_distance_m: 3638, duration_sec: 1578, walk_distance_m: 1310, max_slope_deg: 3, stairs_cnt: 0, crossing_cnt: 2,
    eta_note: "소요시간은 정거장 수 기반 추정이며 차량 대기 시간은 포함되지 않습니다",
    warnings: [WARN, "다른 경고 한 줄"], platform_access: [PA], platform_access_penalty_m: 1500 };
  LR.routes[0].legs = [
    { kind: "walk", summary: { total_distance_m: 17, duration_sec: 15 }, to_label: "안양역 2번 출구" },
    { kind: "subway", line: "1호선", board: { name: "안양" }, alight: { name: "관악" }, station_cnt: 1, warnings: [WARN],
      platform_access: { board: { station: "안양", side: "board", access: "elevator" }, alight: PA }, alight_exit: EG2.exit, egress: EG2 },
    { kind: "walk", summary: { total_distance_m: 1293, duration_sec: 1175 }, from_label: "관악역 2번 출구", to_label: "목적지" },
  ];
  LR.routes[0].steps = [
    { idx: 0, maneuver: "depart", instruction: "안양역까지 17m 이동합니다.", distance_m: 17, coord: [37.3900, 126.9500], link_type: "sidewalk", warnings: [] },
    { idx: 1, maneuver: "subway_board", instruction: "안양역에서 1호선에 승차합니다 — 1개 역 이동 (2번 출구 승강기 이용). 주의: " + SHORT_ALIGHT,
      distance_m: 2000, coord: [37.3903, 126.9503], link_type: "subway", warnings: ["승강설비를 사전 확인하세요", SHORT_ALIGHT], platform_access: [PA] },
    { idx: 2, maneuver: "subway_alight", instruction: "관악역에서 하차합니다 — 2번 출구(승강기)로 나갑니다. 주의: " + WARN,
      distance_m: 0, coord: [37.3905, 126.9505], link_type: "subway", warnings: [WARN], platform_access: [PA], egress: EG2 },
    { idx: 3, maneuver: "station_exit", instruction: "관악역 2번 출구입니다. 여기서부터 걸어서 이동합니다", distance_m: 0, coord: [37.3906, 126.9507], link_type: "walk", warnings: [], egress: EG2 },
    { idx: 4, maneuver: "arrive", instruction: "목적지에 도착했습니다.", distance_m: 0, coord: [37.3909, 126.9511], link_type: null, warnings: [] },
  ];
  const NL = window.NAVI._internals();
  NL.clearRouteDisplay(); NL.resetTrip();
  NL.showRoute(JSON.parse(JSON.stringify(LR)), "김중업건축박물관");
  await sleep(30);
  const count = (hay, needle) => hay.split(needle).length - 1;
  check("리프트 승강장: 경로 요약에 별도 주의 상자(승강장 주의)가 한 번만 보인다 (v2.0.8)", () => {
    const box = $("platWarn");
    assert.ok(box, "주의 상자 없음");
    assert.ok(box.classList.contains("plat-warn"));
    assert.equal(box.textContent, "승강장 주의: " + WARN);
    const t = $("naviSheetBody").textContent;
    assert.equal(count(t, WARN), 1, "주의 문장이 요약 주석·구간 카드에 되풀이됐다");
    assert.match(t, /다른 경고 한 줄/, "다른 경고는 종전대로 보여야 한다");
    // 주의 상자는 구간 카드보다 위(출발 전 가장 먼저 보이게)
    const legList = $("naviSheetBody").querySelector(".leg-list");
    assert.ok(box.compareDocumentPosition(legList) & window.Node.DOCUMENT_POSITION_FOLLOWING);
  });
  check("리프트 승강장: 하차 스텝 발화에 주의가 실린다(경로 서비스 문장 그대로)", () => {
    const u = window.NAVI._internals().stepUtterance(2);
    assert.match(u, /관악역에서 하차합니다 — 2번 출구\(승강기\)로 나갑니다\. 주의: 관악역 하차 승강장\(석수 방향\)/);
    assert.match(u, /지금 역 안\(승강장\)에 계신가요/);
  });
  check("리프트 승강장: 안내 시작 때 말할 주의 문장 (v2.0.8)", () => {
    assert.equal(window.NAVI._internals().platformCautionSpeech(LR.routes[0]), "출발 전에 알려 드립니다. " + WARN);
  });
  // 발화 순서 확인 — 발화 큐는 앞 문장의 추정 길이(글자 수 기준)만큼 다음 문장을 기다린다. 실제 문장(약 16초 대기)
  // 대신 짧은 경고 문장으로 같은 경로를 다시 표시해 순서만 빠르게 확인한다.
  const SHORT = "관악역 리프트";
  const LR2 = JSON.parse(JSON.stringify(LR));
  LR2.routes[0].summary.platform_access = [Object.assign({}, PA, { warning: SHORT })];
  NL.showRoute(LR2, "김중업건축박물관");
  await sleep(30);
  spoken.length = 0;
  NL.startGuidance();
  for (let i = 0; i < 80 && !spoken.includes("안양역까지 17m 이동합니다."); i++) await sleep(50);
  check("리프트 승강장: 안내 시작 때 첫 안내보다 먼저 주의를 말한다 (v2.0.8)", () => {
    const i = spoken.indexOf("출발 전에 알려 드립니다. " + SHORT);
    const j = spoken.indexOf("안양역까지 17m 이동합니다.");
    assert.ok(i >= 0, "주의 발화 없음: " + JSON.stringify(spoken));
    assert.ok(j > i, "첫 안내보다 먼저여야 한다: " + JSON.stringify(spoken));
  });
  window.NAVI._internals().gotoStep(2);
  await sleep(30);
  check("리프트 승강장: 하차 스텝 카드에 경고가 한 번만 보인다(문장의 '주의:'와 배지 중복 없음) (v2.0.8)", () => {
    const card = window.document.querySelector(".step-now");
    assert.equal(count(card.textContent, WARN), 1, card.textContent);
    assert.match(card.querySelector(".ins").textContent, /주의: 관악역 하차 승강장\(석수 방향\)/);
    assert.equal([...card.querySelectorAll(".wr")].filter((e) => e.textContent.includes(WARN)).length, 0);
  });
  window.NAVI._internals().gotoStep(1);
  await sleep(30);
  check("리프트 승강장: 승차 스텝 — 짧은 주의는 문장에 한 번, 다른 경고 배지는 종전대로 (v2.0.8)", () => {
    const card = window.document.querySelector(".step-now");
    assert.equal(count(card.textContent, SHORT_ALIGHT), 1, card.textContent);
    const badges = [...card.querySelectorAll(".wr")].map((e) => e.textContent);
    assert.deepEqual(badges, ["승강설비를 사전 확인하세요"]);
  });
  NL.clearRouteDisplay(); NL.resetTrip();

  // 역 안 출발(station_start) — 주의 상자는 보이지만, 첫 스텝 문장이 리프트 안내를 이미 말하므로 따로 말하지 않는다
  const SR = JSON.parse(JSON.stringify(ROUTE.ui_action.route));
  SR.route_id = "r_lift_start";
  SR.station_start = { station: "관악", travel: "north", exit: EG2.exit, egress: EG2 };
  SR.routes[0].summary.warnings = [WARN];
  SR.routes[0].steps = [{ idx: 0, maneuver: "station_start", instruction: "관악역 안에서 출발합니다. 2번 출구(승강기)로 나간 뒤 걸어서 이동합니다",
    distance_m: 0, coord: [37.4189, 126.9092], link_type: "walk", egress: Object.assign({}, EG2, { question: null }),
    warnings: [WARN], platform_access: [PA] }].concat(SR.routes[0].steps.map((s, k) => Object.assign({}, s, { idx: k + 1 })));
  NL.showRoute(SR, "목적지");
  await sleep(30);
  check("역 안 출발 리프트 승강장: 주의 상자 표시 · 안내 시작 전 별도 발화는 없음 (v2.0.8)", () => {
    assert.equal($("platWarn").textContent, "승강장 주의: " + WARN);
    assert.equal(window.NAVI._internals().platformCautionSpeech(SR.routes[0]), "");
  });
  NL.clearRouteDisplay(); NL.resetTrip();
  // 구버전 경로 서비스 응답(platform_access 없음) — 주의 상자가 없고 화면은 종전과 같다
  NL.showRoute(JSON.parse(JSON.stringify(ROUTE.ui_action.route)), "목적지");
  await sleep(30);
  check("platform_access 없는 응답: 주의 상자 없음 (v2.0.8)", () => {
    assert.equal($("platWarn"), null);
  });
  NL.clearRouteDisplay(); NL.resetTrip();
}

// ── v1.58.0 실증 기록(#318) — 실증 계정이 아니면 기록 요청을 하나도 보내지 않는다 ──
{
  const q = await window.__TRIAL.wsQuery();
  check("실증 계정 아님: 기록 꺼짐 · 웹소켓 주소에 기록 식별자 없음 (v1.58.0)", () => {
    assert.equal(window.__TRIAL.enabled, false);
    assert.equal(q, "");
  });
  check("실증 계정 아님: 길안내·상담을 거쳐도 기록 전송(events·audio) 0건 (v1.58.0)", () => {
    assert.equal(fetchLog.filter((u) => /\/api\/v1\/trial\/(events|audio)/.test(u)).length, 0);
  });
}

// ── v2.8.0 한 번에 한 목소리 (#359) — 상담원 음성과 길안내 문장이 겹치지 않는다 ──
{
  const NV = window.NAVI._internals();
  const C2 = window.__CHAT;
  const orig = { busy: C2.aiBusy, act: C2.aiAudioActive, hold: C2.holdAi };
  let aiOn = false; const holds = [];
  C2.aiBusy = () => aiOn; C2.aiAudioActive = () => aiOn; C2.holdAi = (on) => { holds.push(on); };
  NV.speak("준비");          // 앞 블록에서 남은 합성 대기·대기열을 비운다
  await sleep(100);
  aiOn = true; holds.length = 0;
  const n0 = spoken.length;
  NV.speak("다음 안내까지 약 200미터입니다", { queue: true, kind: "interim" });
  NV.speak("우회전 후 40m 이동합니다.", { queue: true, kind: "step" });
  await sleep(300);
  check("상담원 음성 중에는 턴바이턴 안내가 재생되지 않고 대기한다 (#359)", () => {
    assert.equal(spoken.length, n0, JSON.stringify(spoken.slice(n0)));
  });
  aiOn = false;
  for (let i = 0; i < 40 && !spoken.slice(n0).includes("우회전 후 40m 이동합니다."); i++) await sleep(50);
  check("상담원 음성이 끝나면 대기한 안내를 말하고 중간 거리 안내는 버린다 (#359)", () => {
    assert.deepEqual(spoken.slice(n0), ["우회전 후 40m 이동합니다."]);
  });
  check("안내 문장 재생 동안 상담원 음성을 멈췄다가 끝나면 푼다 (#359)", () => {
    assert.ok(holds.includes(true) && holds.at(-1) === false, JSON.stringify(holds));
  });
  await sleep(20);
  const realNow = window.Date.now; let vn = realNow(); window.Date.now = () => vn;
  aiOn = true; const n1 = spoken.length;
  NV.speak("좌회전 후 30m 이동합니다.", { queue: true, kind: "step" });
  vn += 3000; NV.drainSpeak();   // 앞 안내의 재생 창이 지난 뒤 — 이때부터 상담원 음성을 기다린다
  const waited = spoken.length === n1;
  vn += 6500; NV.drainSpeak(); await sleep(5);
  window.Date.now = realNow;
  check("상담원 음성이 6초 넘게 이어지면 안내를 말한다 (#359)", () => {
    assert.ok(waited, "곧바로 말했다");
    assert.equal(spoken.at(-1), "좌회전 후 30m 이동합니다.");
  });
  await sleep(20);
  const n2 = spoken.length;
  NV.speak("경로를 다시 탐색합니다.");
  check("즉시 발화도 상담원 음성 중이면 기다린다 (#359)", () => assert.equal(spoken.length, n2));
  aiOn = false;
  for (let i = 0; i < 40 && spoken.at(-1) !== "경로를 다시 탐색합니다."; i++) await sleep(50);
  check("상담원 음성이 끝나면 즉시 발화가 재생된다 (#359)", () => assert.equal(spoken.at(-1), "경로를 다시 탐색합니다."));
  C2.aiBusy = orig.busy; C2.aiAudioActive = orig.act; C2.holdAi = orig.hold;
  check("상담원 음성 대기 수·보류 배선 (소스 레벨 가드, #359)", () => {
    assert.match(HTML, /aiQueued\+\+;\s*pendingPlayback = pendingPlayback\.then/);
    assert.match(HTML, /\} finally \{ aiQueued = Math\.max\(0, aiQueued - 1\); \}/);
    assert.match(HTML, /if \(aiHeld\) \{ try \{ playbackCtx\.suspend\(\); \} catch \(e\) \{ _ign\(e\); \} \}/);
    assert.match(HTML, /var chimeMs = \(kind === "step"\) \? _playChime\(\) : 0;/);
  });
}

// ── v2.9.0 횡단보도 지도 표시 (#361, 경로 서비스 v1.37.0 crosswalks) ──
{
  const NV = window.NAVI._internals();
  NV.resetTrip();
  window.show("view-navi");
  const P0 = [37.4185, 126.9110], P1 = [37.4170, 126.9135];
  const mkRoute = (cw) => ({ status: "success", route_id: "r_cw361", destination: { poi_id: "TBF-361" }, routes: [{
    summary: { total_distance_m: 300, duration_sec: 280, max_slope_deg: 1, stairs_cnt: 0, crossing_cnt: 1, warnings: [] },
    geometry: [P0, P1],
    ...(cw ? { crosswalks: cw } : {}),
    steps: [
      { idx: 0, maneuver: "depart", instruction: "35m 앞으로 이동합니다.", distance_m: 35, coord: P0, warnings: [] },
      { idx: 1, maneuver: "arrive", instruction: "목적지에 도착했습니다.", distance_m: 0, coord: P1, warnings: [] },
    ] }] });
  const ov0 = overlays.length;
  NV.showRoute(mkRoute([
    { id: "2024121334", lat: 37.41851, lng: 126.91134, length_m: 32.1, role: "cross" },
    { id: "2024121372", lat: 37.41625, lng: 126.91574, length_m: 7.2, role: "side" },
    { id: "2024121232", lat: 37.41918, lng: 126.90980, length_m: 9.0, role: "near" },
    { id: null, lat: null, lng: 126.9, length_m: 5, role: "cross" },
  ]), "횡단보도 테스트");
  check("응답의 횡단보도 목록을 지도에 표시한다 — 좌표 없는 항목은 건너뜀 (#361)", () => {
    const m = NV.cwMarks();
    assert.equal(m.length, 3);
    assert.ok(m.every((o) => o.visible), "지도에 올라가지 않음");
    const cls = m.map((o) => o.content.className);
    assert.equal(JSON.stringify(cls), JSON.stringify(["cw-mark", "cw-mark", "cw-mark cw-mark--near"]));
    assert.equal(m[0].content.getAttribute("aria-hidden"), "true");
    assert.match(m[0].content.title, /약 32m/);
    assert.equal(overlays.length - ov0, 3);
  });
  const first = NV.cwMarks().slice();
  NV.showRoute(mkRoute([{ id: "A", lat: 37.418, lng: 126.912, length_m: 9, role: "cross" }]), "재탐색");
  check("새 경로를 그리면 이전 횡단보도 표시를 지운다 (#361)", () => {
    assert.ok(first.every((o) => !o.visible), "이전 표시가 남음");
    assert.equal(NV.cwMarks().length, 1);
  });
  NV.clearRouteDisplay();
  check("경로 지우기 때 횡단보도 표시도 지운다 (#361)", () => assert.equal(NV.cwMarks().length, 0));
  NV.showRoute(mkRoute(null), "구버전 응답");
  check("crosswalks 가 없는 구버전 응답은 표시 없음 (#361)", () => assert.equal(NV.cwMarks().length, 0));
  NV.clearRouteDisplay();
}

// ── v2.14.0 안내 중 말소리 조기 감지 — 먼저 볼륨만 낮추고 '들었어요', 소음이면 되돌린다 ──
{
  const G = window.__NAVI_GATE;
  check("조기 감지: 기준 넘는 청크 2개면 duck 성립, 끊기(hit)는 아직 아님 (v2.14.0)", () => {
    G.reset();
    assert.equal(G.hit(0.05), false); assert.equal(G.duck(), false, "1청크로는 낮추지 않는다");
    assert.equal(G.hit(0.05), false); assert.equal(G.duck(), true, "2청크면 낮춘다");
    G.reset();
  });
  check("조기 감지: 스피커 에코 수준(0.02)·끊어진 충격음은 duck 아님 (v2.14.0)", () => {
    G.reset();
    for (const r of [0.02, 0.022, 0.018]) G.hit(r);
    assert.equal(G.duck(), false);
    G.reset(); G.hit(0.06); G.hit(0.0); G.hit(0.0);
    assert.equal(G.duck(), false);
    G.reset();
  });
  const NV = window.NAVI._internals();
  const prevFetch5 = window.fetch;
  window.fetch = async (url, opt) => {
    const u = String(url);
    if (u.includes("/api/v1/tts")) return { ok: true, blob: async () => ({}) };
    return prevFetch5(url, opt);
  };
  const made = [];
  window.URL.createObjectURL = () => "blob:duck";
  window.Audio = function(){ const self = this; this.duration = 30.0; this.volume = 1; made.push(self); this.play = () => Promise.resolve(); this.pause = () => { self.paused = true; }; };
  window.show("view-navi");
  NV.stopSpeak();
  NV.speak("조기 감지 시험 문장입니다", { queue: true, kind: "interim" });
  await sleep(30);
  const a = made.at(-1);
  check("시험 준비 — 안내 재생 중, 평소 볼륨 0.8", () => {
    assert.ok(a, "Audio 생성 안 됨");
    assert.equal(window.__NAVI_SPEAKING, true);
    assert.equal(a.volume, 0.8);
  });
  const ok1 = window.NAVI.bargeDuck();
  check("bargeDuck: 볼륨을 0.2 로 낮추고 '들었어요' 표시, 안내는 계속 (v2.14.0)", () => {
    assert.equal(ok1, true);
    assert.equal(a.volume, 0.2);
    assert.equal(a.paused, undefined, "낮추기만 해야 하는데 멈췄다");
    assert.equal(window.__NAVI_SPEAKING, true);
    const el = $("naviMicState");
    assert.ok(el.classList.contains("heard"));
    assert.match(el.textContent, /들었어요/);
    assert.equal(NV.duckState().ducked, true);
  });
  check("이미 낮춘 상태에서 다시 불러도 그대로 (v2.14.0)", () => {
    assert.equal(window.NAVI.bargeDuck(), true);
    assert.equal(a.volume, 0.2);
  });
  await sleep(1350);
  check("1.2초 안에 끊기 판정이 없으면 소음 — 볼륨 0.8 복귀, 표시 내림 (v2.14.0)", () => {
    assert.equal(a.volume, 0.8);
    assert.equal(NV.duckState().ducked, false);
    assert.ok(!$("naviMicState").classList.contains("heard"));
    assert.equal(window.__NAVI_SPEAKING, true, "소음 판정으로 안내가 끊기면 안 된다");
  });
  check("되돌린 직후 1초는 다시 낮추지 않는다 — 소음에 볼륨 출렁임 방지 (v2.14.0)", () => {
    assert.equal(window.NAVI.bargeDuck(), false);
    assert.equal(a.volume, 0.8);
  });
  await sleep(1050);
  const ok2 = window.NAVI.bargeDuck();
  window.NAVI.bargeStop();
  check("낮춘 뒤 끊기 판정이 서면 안내를 멈추고 '들었어요'는 유지 (v2.14.0)", () => {
    assert.equal(ok2, true);
    assert.equal(window.__NAVI_SPEAKING, false);
    assert.equal(NV.duckState().ducked, false, "복귀 타이머가 남아 있다");
    assert.equal(NV.duckState().heard, true);
  });
  check("재생 중이 아니면 낮추지 않는다 (v2.14.0)", () => {
    assert.equal(window.NAVI.bargeDuck(), false);
  });
  check("마이크 게이트가 끊기 판정 전 조기 감지로 bargeDuck 을 부른다 (소스 가드)", () => {
    assert.match(HTML, /\} else if \(naviDuckHit\(\) && window\.NAVI && window\.NAVI\.bargeDuck\) \{/);
    assert.match(HTML, /ttsAudio\.volume = NAVI_TTS_VOL;/);
  });
  window.fetch = prevFetch5;
  NV.resetTrip(); NV.stopSpeak();
}

// ── v2.33.2 바람·주변 소리로 안내가 끊기던 문제 — 유성음 정도로 거르기 · 끊긴 곳부터 잇기 ──
{
  const G = window.__NAVI_GATE;
  const feed = (seq) => { G.reset(); let hitAt = -1; seq.forEach(([r, v], i) => { if (hitAt < 0 && G.hit(r, v)) hitAt = i; }); return hitAt; };
  check("유성음 정도: 크지만 주기 없는 소리(바람)는 끊지도 줄이지도 않는다 (v2.33.2)", () => {
    assert.equal(G.VOICED, 0.5);
    const wind = Array.from({ length: 12 }, () => [0.07, 0.27]);   // 현장 11/16 안내를 끊은 소리 청크 중앙값 수준
    assert.equal(feed(wind), -1);
    G.reset(); G.hit(0.08, 0.3); G.hit(0.09, 0.2); assert.equal(G.duck(), false);
    G.reset();
  });
  check("유성음 정도: 같은 크기라도 목소리(주기 뚜렷)는 종전처럼 1초 안에 끊는다 (v2.33.2)", () => {
    const voice = [[0.06, 0.7], [0.012, 0.1], [0.05, 0.8], [0.07, 0.75], [0.01, 0.0], [0.06, 0.66], [0.05, 0.72]];
    const at = feed(voice); assert.ok(at >= 0 && at <= 6, "성립 안 됨: " + at);
    G.reset(); G.hit(0.05, 0.7); G.hit(0.05, 0.8); assert.equal(G.duck(), true);
    G.reset();
  });
  check("유성음 정도가 없는 청크(옛 마이크 처리기)는 종전대로 크기만 본다 (v2.33.2)", () => {
    assert.ok(feed([[0.05], [0.05], [0.05], [0.05]].map(([r]) => [r, undefined])) >= 0);
    G.reset();
  });
  check("마이크 처리기를 새 판으로 부르고 vz 를 넘긴다 (소스 가드, v2.33.2)", () => {
    assert.match(HTML, /mic-processor\.js\?v=2\.33\.2/);
    const MP = readFileSync(new URL("../../static/mic-processor.js", import.meta.url), "utf8");
    assert.match(MP, /type: 'pcm', data: pcm\.buffer, rms, vz \}/);
    assert.match(MP, /for \(let k = 40; k <= kmax; k\+\+\)/);
  });

  const NV = window.NAVI._internals();
  const prevFetch6 = window.fetch;
  window.fetch = async (url, opt) => {
    const u = String(url);
    if (u.includes("/api/v1/tts")) return { ok: true, blob: async () => ({}) };
    return prevFetch6(url, opt);
  };
  const made = [];
  window.URL.createObjectURL = () => "blob:cut";
  window.Audio = function (src) { const self = this; this.src = src; this.duration = 4.0; this.currentTime = 0; this.readyState = 1; this.volume = 1; made.push(self);
    this.play = () => { self.playedFrom = self.currentTime; return Promise.resolve(); }; this.pause = () => { self.paused = true; }; this.addEventListener = () => {}; };
  window.show("view-navi");
  NV.stopSpeak();
  NV.speak("장내로를 따라 80m 직진합니다.", { queue: true, kind: "step" });
  await sleep(400);
  const a = made.at(-1);
  a.currentTime = 2.6;
  window.NAVI.bargeStop();
  check("끊을 때 끊긴 자리를 기억한다 (v2.33.2)", () => {
    const c = NV.bargeCut();
    assert.ok(c, "기억 없음");
    assert.equal(c.text, "장내로를 따라 80m 직진합니다.");
    assert.equal(c.pos, 2.6);
    assert.equal(c.url, "blob:cut");
    assert.equal(window.__NAVI_SPEAKING, false);
  });
  const ok = NV.playBargeCutForTest();
  await sleep(30);
  check("주변 소리였으면 끊긴 곳 1초 앞부터 이어 들려준다 — 처음부터 다시 읽지 않는다 (v2.33.2)", () => {
    assert.equal(ok, true);
    const b = made.at(-1);
    assert.notEqual(b, a);
    assert.equal(b.src, "blob:cut");
    assert.ok(Math.abs(b.playedFrom - 1.6) < 1e-6, "시작 위치 " + b.playedFrom);
    assert.equal(window.__NAVI_SPEAKING, true);
    assert.equal(NV.bargeCut(), null);
  });
  NV.stopSpeak();
  NV.speak("앞부분만 들은 문장입니다.", { queue: true, kind: "step" });
  await sleep(400);
  made.at(-1).currentTime = 0.8;
  window.NAVI.bargeStop();
  NV.playBargeCutForTest();
  await sleep(30);
  check("1.5초 안에 끊겼으면 처음부터 (v2.33.2)", () => assert.equal(made.at(-1).playedFrom, 0));
  NV.stopSpeak();
  NV.speak("새 안내 전에 끊긴 문장입니다.", { queue: true, kind: "step" });
  await sleep(400);
  made.at(-1).currentTime = 2.0;
  window.NAVI.bargeStop();
  NV.speak("새 안내가 나왔습니다.", { queue: true, kind: "step" });
  check("새 안내가 나오면 끊긴 문장은 잇지 않는다 (v2.33.2)", () => assert.equal(NV.bargeCut(), null));
  check("안내 복귀가 주변 소리 판정일 때 끊긴 곳부터 잇는다 (소스 가드, v2.33.2)", () => {
    assert.match(HTML, /if\(opt\.barge && !sawAi && _bargeCut && _playBargeCut\(\)\) return;/);
    assert.match(HTML, /_tev\("navi_barge"\); sendActivity\("navi_barge"\); _takeBargeCut\(\); stopSpeak\(\);/);
  });
  window.fetch = prevFetch6;
  NV.resetTrip(); NV.stopSpeak();
}

// ── v2.16.0 내 말 + 상담원 답을 한 영역에 · 듣는 중 색 표시 · 목록 크게 단계 ──
{
  window.show("view-navi");
  const A = () => $("naviAnswer");
  window.NAVI.onAiTurnComplete();
  window.NAVI.onUserText(" 안양아트센터");
  window.NAVI.onUserText("까지 얼마나 남았어?");
  check("내 말이 답변 영역에 파란 줄(ln-me)로 들어간다 — 별도 영역 없음 (v2.16.0)", () => {
    assert.equal($("naviHeard"), null, "별도 '내 말' 영역이 남아 있다");
    assert.equal($("naviAnsToggle"), null, "답변 펼치기 버튼이 남아 있다");
    assert.equal(A().hidden, false);
    const me = A().querySelector(".ln-me");
    assert.ok(me); assert.equal(me.textContent, "안양아트센터까지 얼마나 남았어?");
  });
  window.NAVI.onAiText("약 300미터 ");
  window.NAVI.onUserText(" 남았어");
  window.NAVI.onAiText("남았어요.");
  check("답은 같은 영역에서 내 말 바로 아래로 이어진다, 늦은 조각은 같은 말에 (v2.16.0)", () => {
    const kids = [...A().children].map((e) => e.className);
    assert.equal(JSON.stringify(kids), JSON.stringify(["ln-me", "ln-ai"]));
    assert.equal(A().querySelector(".ln-ai").textContent, "약 300미터 남았어요.");
    assert.match(A().querySelector(".ln-me").textContent, /남았어\? 남았어$/);
  });
  window.NAVI.onAiTurnComplete();
  window.NAVI.onUserText("화장실 어디야");
  check("답이 끝난 뒤 새 말은 지난 말·답을 지우고 새로 시작 (v2.16.0)", () => {
    assert.equal(A().children.length, 1);
    assert.equal(A().textContent, "화장실 어디야");
  });
  window.show("view-chat");
  window.NAVI.onUserText(" 상담 화면 말");
  check("길안내 화면이 아닐 때는 건드리지 않는다 (v2.16.0)", () => assert.equal(A().textContent, "화장실 어디야"));
  window.show("view-navi");
  window.NAVI.onAiTurnComplete();
  // 듣는 중 표시 — 마이크 쪽 호출(NAVI.noteUserSpeech). 앞 블록의 '들었어요' 표시가 끝난 뒤에 본다
  await sleep(1700);
  window.NAVI.noteUserSpeech();
  check("말소리를 보내는 동안 '말씀 듣는 중' + 입력칸 초록 테두리 (v2.16.0)", () => {
    assert.match($("naviMicState").textContent, /말씀 듣는 중/);
    assert.ok(window.document.querySelector(".navi-askbar").classList.contains("hearing"));
  });
  check("WS user_transcript 가 길안내 화면으로 이어진다 (소스 가드)", () => {
    assert.match(HTML, /appendUserTranscript\(msg\.content\);\s*\/\/[^\n]*\n\s*try \{ if \(window\.NAVI && window\.NAVI\.onUserText\) window\.NAVI\.onUserText\(msg\.content\); \} catch \(e\) \{ _ign\(e\); \}/);
    assert.match(HTML, /\.navi-askbar\.hearing \.field\{border-color:#16A34A;/);
  });
  // 목록 단계 — 손잡이 하나로 접힘 → 1단계 → 2단계(크게) → 접힘 (v2.17.0)
  const V = $("view-navi"), G = $("naviGrip"), L = () => $("naviGripLabel").textContent, SH = $("naviSheet");
  const tapG = () => { G.dispatchEvent(new window.MouseEvent("pointerdown", { clientY: 500, bubbles: true })); G.dispatchEvent(new window.MouseEvent("pointerup", { clientY: 500, bubbles: true })); };
  window.NAVI.sheetSetBig(false);
  check("별도 크게/작게 버튼은 없다 (v2.17.0)", () => assert.equal($("naviBigBtn"), null));
  check("1단계(기본)에서 손잡이 라벨은 '목록 펼치기' (v2.17.0)", () => {
    assert.ok(!SH.classList.contains("collapsed")); assert.ok(!V.classList.contains("big"));
    assert.equal(L(), "목록 펼치기");
  });
  tapG();
  check("누르면 2단계(지도는 위쪽 띠만), 라벨 '목록 접기' (v2.17.0)", () => {
    assert.ok(V.classList.contains("big"));
    assert.equal(L(), "목록 접기");
    assert.match(HTML, /html\.nmap #view-navi\.big \.navi-wrap\{grid-template-rows:auto auto 64px auto;\}/);   // v2.21.0: 1행이 방향 띠
  });
  tapG();
  check("다시 누르면 목록 최소화(접힘), 라벨 '목록 펼치기' (v2.17.0)", () => {
    assert.ok(SH.classList.contains("collapsed")); assert.ok(!V.classList.contains("big"));
    assert.equal(L(), "목록 펼치기"); assert.equal(G.getAttribute("aria-expanded"), "false");
  });
  tapG();
  check("또 누르면 1단계로 (v2.17.0)", () => {
    assert.ok(!SH.classList.contains("collapsed")); assert.ok(!V.classList.contains("big"));
  });
  G.dispatchEvent(new window.MouseEvent("pointerdown", { clientY: 360, bubbles: true }));
  G.dispatchEvent(new window.MouseEvent("pointerup", { clientY: 300, bubbles: true }));
  check("위로 끌면 한 단계 크게 (v2.17.0)", () => assert.ok(V.classList.contains("big")));
  G.dispatchEvent(new window.MouseEvent("pointerdown", { clientY: 300, bubbles: true }));
  G.dispatchEvent(new window.MouseEvent("pointerup", { clientY: 360, bubbles: true }));
  check("아래로 끌면 한 단계 작게 (v2.17.0)", () => { assert.ok(!V.classList.contains("big")); assert.ok(!SH.classList.contains("collapsed")); });
  window.NAVI.sheetSetBig(false);
}

// ── v2.18.0 지나친 안내 지점 따라잡기 · 지하철 하차 범위 ──
{
  const NV = window.NAVI._internals();
  const realNowR = window.Date.now; let vnowR = realNowR() + 900000; window.Date.now = () => vnowR;
  NV.stopSpeak();
  // 북쪽으로 곧게 가는 도보 경로 — 스텝 지점 약 55m 간격
  const pt = (k) => [37.40000 + 0.0005 * k, 126.95000];
  NV.showRoute({ status: "success", route_id: "r_resync", destination: { poi_id: "RS-1" }, routes: [{
    summary: { total_distance_m: 330, duration_sec: 300, max_slope_deg: 1, stairs_cnt: 0, crossing_cnt: 0, warnings: [] },
    geometry: [pt(0), pt(1), pt(2), pt(3), pt(4), pt(5), pt(6)],
    legs: [{ kind: "walk", geometry: [pt(0), pt(6)] }],
    steps: [0, 1, 2, 3, 4, 5].map((k) => ({ idx: k, maneuver: k ? "turn_left" : "depart", instruction: "구간 " + k, distance_m: 55, coord: pt(k), warnings: [] }))
      .concat([{ idx: 6, maneuver: "arrive", instruction: "도착", distance_m: 0, coord: pt(6), warnings: [] }]) }] }, "따라잡기 시험");
  NV.setHere({ lat: pt(0)[0], lng: pt(0)[1] });
  NV.startGuidance();
  await sleep(5);
  const idx = () => window.NAVI._internals().stepIdx;
  // 앱이 뒤에 있는 동안 구간 3 지점을 지나 3.4 지점까지 왔다 — 바로 다음(1)·(2) 지점 25m 안을 거치지 않았다
  const far = { lat: 37.40000 + 0.0005 * 3.4, lng: 126.95000 };
  NV.setHere(far); vnowR += 5000; NV.advanceStep();
  check("측위 한 번으로는 건너뛰지 않는다 — 튐 방지 (v2.18.0)", () => assert.equal(idx(), 0));
  vnowR += 5000; NV.advanceStep();
  check("같은 위치가 두 번 이어지면 마지막으로 지나친 구간(3)으로 따라잡는다 (v2.18.0)", () => assert.equal(idx(), 3));
  // 경로에서 떨어진 곳(동쪽 80m)은 건너뛰기 대상이 아니다 — 이탈 판정이 맡는다
  NV.setHere({ lat: 37.40000 + 0.0005 * 5.5, lng: 126.95090 }); vnowR += 5000; NV.advanceStep(); vnowR += 5000; NV.advanceStep();
  check("경로에서 30m 넘게 떨어진 위치로는 건너뛰지 않는다 (v2.18.0)", () => assert.equal(idx(), 3));
  // 도착 지점은 건너뛰기로 넘기지 않는다(도착 판정은 25m 도달로만)
  NV.setHere({ lat: 37.40000 + 0.0005 * 5.75, lng: 126.95000 }); vnowR += 5000; NV.advanceStep(); vnowR += 5000; NV.advanceStep();
  check("도착 스텝은 건너뛰지 않고 그 앞(5)까지만 따라잡는다 (v2.18.0)", () => assert.equal(idx(), 5));
  NV.resetTrip(); NV.stopSpeak();

  // 지하철 하차 — 승강장 가운데 점에서 100m 떨어진 승강장 끝(10-4)에서 내려도 하차로 본다
  const W0 = [37.4182, 126.9183], SB = [37.419578, 126.908476], SA = [37.384435, 126.935579];
  const W1 = [37.3854642, 126.9350199], WE = [37.384688, 126.931893];
  NV.showRoute({ status: "success", route_id: "r_alight", mode: "walk_subway", destination: { poi_id: "16779" }, routes: [{
    summary: { total_distance_m: 6000, duration_sec: 2000, max_slope_deg: 1, stairs_cnt: 0, crossing_cnt: 0, warnings: [] },
    geometry: [W0, SB, SA, W1, WE],
    legs: [{ kind: "walk", geometry: [W0, SB] }, { kind: "subway", line: "1호선", geometry: [SB, SA], board: { name: "관악" }, alight: { name: "명학" } }, { kind: "walk", geometry: [W1, WE] }],
    steps: [
      { idx: 0, maneuver: "depart", instruction: "앞으로", distance_m: 900, coord: W0, warnings: [] },
      { idx: 1, maneuver: "subway_board", instruction: "관악역에서 승차합니다", distance_m: 0, coord: SB, warnings: [] },
      { idx: 2, maneuver: "subway_alight", instruction: "명학역에서 하차합니다", distance_m: 0, coord: SA, warnings: [] },
      { idx: 3, maneuver: "turn_left", instruction: "출구로", distance_m: 100, coord: W1, warnings: [] },
      { idx: 4, maneuver: "arrive", instruction: "도착", distance_m: 0, coord: WE, warnings: [] },
    ] }] }, "하차 시험");
  NV.setHere({ lat: W0[0], lng: W0[1] });
  NV.startGuidance(); await sleep(5);
  NV.setStepIdxForTest(1);
  const end104 = { lat: 37.38530, lng: 126.93520 };   // 하차 점에서 약 100m
  NV.setHere(end104); vnowR += 5000; NV.advanceStep(); vnowR += 5000; NV.advanceStep();
  check("지하철 하차 점에서 150m 안(승강장 끝)이면 하차 단계로 넘어간다 (v2.18.0)", () => assert.equal(idx(), 2));
  NV.resetTrip(); NV.stopSpeak();
  NV.setHere({ lat: W0[0], lng: W0[1] });
  NV.showRoute({ status: "success", route_id: "r_alight2", mode: "walk_subway", destination: { poi_id: "16779" }, routes: [{
    summary: { total_distance_m: 6000, duration_sec: 2000, max_slope_deg: 1, stairs_cnt: 0, crossing_cnt: 0, warnings: [] },
    geometry: [W0, SB, SA, W1, WE],
    legs: [{ kind: "walk", geometry: [W0, SB] }, { kind: "subway", line: "1호선", geometry: [SB, SA], board: { name: "관악" }, alight: { name: "명학" } }, { kind: "walk", geometry: [W1, WE] }],
    steps: [
      { idx: 0, maneuver: "depart", instruction: "앞으로", distance_m: 900, coord: W0, warnings: [] },
      { idx: 1, maneuver: "subway_board", instruction: "관악역에서 승차합니다", distance_m: 0, coord: SB, warnings: [] },
      { idx: 2, maneuver: "subway_alight", instruction: "명학역에서 하차합니다", distance_m: 0, coord: SA, warnings: [] },
      { idx: 3, maneuver: "arrive", instruction: "도착", distance_m: 0, coord: WE, warnings: [] },
    ] }] }, "하차 시험2");
  NV.startGuidance(); await sleep(5);
  NV.setStepIdxForTest(1);
  NV.setHere({ lat: 37.3920, lng: 126.9300 }); vnowR += 5000; NV.advanceStep(); vnowR += 5000; NV.advanceStep();   // 하차역 900m 전
  check("하차역에 닿기 전(열차 안)에는 넘어가지 않는다 (v2.18.0)", () => assert.equal(idx(), 1));
  check("앱 복귀 시 위치를 바로 다시 받는다 (소스 가드)", () => {
    assert.match(HTML, /document\.visibilityState !== "visible" \|\| !guiding \|\| simActive/);
    assert.match(HTML, /_tev\("navi_resync"/);
  });
  NV.resetTrip(); NV.stopSpeak();
  window.Date.now = realNowR;
}

// ── v2.26.0: 말로 안내 시작 · 안내 중 새 경로에도 안내 유지 · 안내 복귀 반복 억제 ──
{
  const I = () => window.NAVI._internals();
  const act = (action, payload) => window.NAVI.onUiAction({ type: "ui_action", action, payload: payload || {} });
  const realNow = window.Date.now; let vnow = realNow() + 50_000_000; window.Date.now = () => vnow;
  I().resetTrip(); I().clearRouteDisplay(); I().stopSpeak();

  // 1) 경로 없이 "안내 시작해"
  act("start_guidance");
  check("말로 안내 시작: 표시된 경로가 없으면 시작하지 않고 알린다 (v2.26.0)", () => {
    assert.equal(I().isGuiding(), false);
    assert.match($("naviStatus").textContent, /표시된 경로가 없습니다/);
  });

  // 2) 말로 받은 경로 → 안내 전 → "안내 시작해"
  act("show_route", ROUTE.ui_action);
  await sleep(10);
  check("말로 받은 경로는 안내 전 상태로 표시된다", () => assert.equal(I().isGuiding(), false));
  const r1 = act("start_guidance");
  await sleep(10);
  check("말로 안내 시작: 버튼 없이 안내가 시작된다 (v2.26.0)", () => {
    assert.equal(r1, null, "이동 버튼 라벨을 만들면 안 된다");
    assert.equal(I().isGuiding(), true);
    assert.equal(I().stepIdx, 0);
  });

  // 3) 안내 중 "안내 시작해" — 처음부터 다시 시작하지 않는다
  I().setStepIdxForTest(1);
  check("말로 안내 시작: 이미 안내 중이면 다시 시작하지 않는다 (v2.26.0)", () => {
    assert.equal(I().voiceStartGuidance(), false);
    assert.equal(I().stepIdx, 1, "진행 단계가 처음으로 돌아가면 안 된다");
  });

  // 4) 안내 중에 말로 새 경로 — 안내가 꺼지지 않는다
  act("show_route", MMROUTE.ui_action);
  await sleep(10);
  check("안내 중 말로 받은 새 경로: 안내가 꺼지지 않고 새 경로로 이어진다 (v2.26.0)", () => {
    assert.equal(I().isGuiding(), true, "안내가 꺼졌다");
    assert.equal(I().steps.length, 4, "새 경로의 단계가 아니다");
    assert.equal(I().stepIdx, 0);
  });
  check("안내 전에 받은 새 경로는 종전대로 안내 전 상태 (소스 가드)", () => {
    assert.match(HTML, /if\(guiding && !simActive\) _ro\.keepGuiding = true;/);
  });
  I().resetTrip(); I().clearRouteDisplay(); I().stopSpeak();

  // 5) 안내 복귀 반복 억제 — 지하철 승차 단계(긴 문장, 탈 칸이 끝에 있다)
  const LONG = "2번 출구 승강기로 대합실에 올라가 승강기 전용 개찰구를 지나세요. 1호선 2개 역 뒤 명학역에서 내립니다. 10-4 칸에 타세요";
  I().showRoute({ route_id: "r_rep", routes: [{ summary: { total_distance_m: 900, duration_sec: 600 },
    geometry: [[37.4090, 126.9080], [37.4000, 126.9150], [37.3850, 126.9350]],
    steps: [
      { idx: 0, maneuver: "depart", instruction: "앞으로", distance_m: 100, coord: [37.4090, 126.9080], warnings: [] },
      { idx: 1, maneuver: "subway_board", instruction: LONG, distance_m: 0, coord: [37.4000, 126.9150], link_type: "subway", warnings: [],
        ingress: { car: { text: "10-4 칸에 타세요" } } },
      { idx: 2, maneuver: "subway_alight", instruction: "명학역에서 하차합니다", distance_m: 0, coord: [37.3850, 126.9350], link_type: "subway", warnings: [] },
      { idx: 3, maneuver: "arrive", instruction: "도착", distance_m: 0, coord: [37.3850, 126.9350], warnings: [] },
    ] }] }, "반복 시험");
  I().startGuidance(); await sleep(5);
  I().setStepIdxForTest(1);
  I().resumeRepForTest({ key: null, n: 0, ts: 0 });
  const said = [];
  said.push(I().resumeDecide()); vnow += 5000;
  said.push(I().resumeDecide()); vnow += 5000;
  said.push(I().resumeDecide()); vnow += 5000;
  said.push(I().resumeDecide()); vnow += 5000;
  check("안내 복귀: 같은 단계 첫 복귀는 전체 문장 (v2.26.0)", () => assert.equal(said[0], LONG));
  check("안내 복귀: 두 번째부터는 핵심(탈 칸)만 (v2.26.0)", () => {
    assert.equal(said[1], "10-4 칸에 타세요.");
    assert.equal(said[2], "10-4 칸에 타세요.");
  });
  check("안내 복귀: 세 번 말한 뒤 1분 안에는 다시 말하지 않는다 (v2.26.0)", () => assert.equal(said[3], ""));
  vnow += 61000;
  check("안내 복귀: 1분이 지나면 다시 짧게 말한다 (v2.26.0)", () => assert.equal(I().resumeDecide(), "10-4 칸에 타세요."));
  // 상담원이 현재 안내를 조회해 직접 답했다 — 복귀 발화는 건너뛴다(한 번만)
  I().resumeRepForTest({ key: null, n: 0, ts: 0 });
  window.NAVI.onToolCall("get_current_guidance");
  check("안내 복귀: 상담원이 방금 현재 안내를 답했으면 다시 읽지 않는다 (v2.26.0)", () => assert.equal(I().resumeDecide(), ""));
  check("안내 복귀: 그다음 복귀는 정상으로 돌아온다 (v2.26.0)", () => assert.equal(I().resumeDecide(), LONG));
  // 단계가 바뀌면 처음부터 다시 센다
  I().setStepIdxForTest(2);
  check("안내 복귀: 단계가 바뀌면 다시 전체 문장부터 (v2.26.0)", () => assert.match(I().resumeDecide(), /명학역에서 하차합니다/));
  check("짧게 말하기: 탈 칸 정보가 없는 긴 문장은 첫 문장만 (v2.26.0)", () => {
    I().setStepIdxForTest(1);
    const st = I().steps[1]; const keep = st.ingress; st.ingress = null;
    assert.equal(I().resumeShort(1), "2번 출구 승강기로 대합실에 올라가 승강기 전용 개찰구를 지나세요.");
    st.ingress = keep;
  });
  check("짧게 말하기: 그 구간의 주의는 줄이지 않는다 (v2.26.0)", () => {
    const st = I().steps[1]; const keep = st.ingress, kw = st.warnings; st.ingress = null; st.warnings = ["턱 있음", "경사 7.0도"];
    assert.equal(I().resumeShort(1), "2번 출구 승강기로 대합실에 올라가 승강기 전용 개찰구를 지나세요. (턱 있음, 경사 7.0도)");
    st.ingress = keep; st.warnings = kw;
  });
  check("안내 복귀: 소리로만 끊긴 복귀는 반복으로 세지 않는다 (v2.26.0)", () => {
    I().setStepIdxForTest(1); I().resumeRepForTest({ key: null, n: 0, ts: 0 });
    for (let k = 0; k < 5; k++) assert.equal(I().resumeDecide(true), LONG, "소음 복귀는 늘 전체 문장");
    assert.equal(I().resumeRepForTest().n, 0, "소음 복귀가 반복 횟수에 들어갔다");
  });
  // 말로 받은 좌표 목적지 — 이전 도착지 기억이 남지 않는다
  {
    const RC = JSON.parse(JSON.stringify(ROUTE.ui_action)); RC.route.destination = { lat: 37.3909, lng: 126.9511 };
    const RP = JSON.parse(JSON.stringify(ROUTE.ui_action)); RP.route.destination = { poi_id: "TBF-1" };
    act("show_route", RP); await sleep(5);
    check("(준비) 관광지 목적지는 도착지로 기억된다", () => assert.equal(String(I().tripDest().poi_id), "TBF-1"));
    act("show_route", RC); await sleep(5);
    check("말로 받은 좌표 목적지: 이전 도착지 기억을 지운다 — 이탈 재탐색이 옛 도착지로 가지 않게 (v2.26.0)", () => assert.equal(I().tripDest(), null));
  }
  I().resetTrip(); I().clearRouteDisplay(); I().stopSpeak();
  window.Date.now = realNow;
}

// ── v2.27.0: 회전 안내를 두 번 (예고 약 30m 앞 + 직전 약 5m 앞) ──
{
  const I = () => window.NAVI._internals();
  I().resetTrip(); I().clearRouteDisplay(); I().stopSpeak();
  // 북쪽으로 곧은 길 — 0m 출발, 200m 지점 좌회전, 230m 지점 우회전(앞 구간 30m — 짧다), 400m 도착
  const B0 = [37.4000, 126.9300], P = (m) => [B0[0] + m / 110540, B0[1]], LL = (m) => ({ lat: P(m)[0], lng: P(m)[1] });
  I().showRoute({ route_id: "r_turn", routes: [{ summary: { total_distance_m: 400, duration_sec: 360 },
    geometry: [P(0), P(100), P(200), P(230), P(400)],
    steps: [
      { idx: 0, maneuver: "depart", instruction: "문예로를 따라 200m 이동합니다.", distance_m: 200, coord: P(0), link_name: "문예로", warnings: [] },
      { idx: 1, maneuver: "left", instruction: "좌회전 후 30m 이동합니다.", distance_m: 30, coord: P(200), link_name: "만안로", warnings: ["턱 있음"] },
      { idx: 2, maneuver: "right", instruction: "우회전 후 170m 이동합니다.", distance_m: 170, coord: P(230), warnings: [] },
      { idx: 3, maneuver: "arrive", instruction: "목적지에 도착했습니다.", distance_m: 0, coord: P(400), warnings: [] },
    ] }] }, "회전 시험");
  I().startGuidance(); await sleep(5); I().stopSpeak();
  I().setFixAccForTest(5);
  const pre = () => !!I().interimDone()["pre:1"];
  I().setStepIdxForTest(0);
  I().setHere(LL(150)); I().turnPreAnnounce(LL(150));
  check("회전 예고: 50m 앞에서는 아직 말하지 않는다 (v2.27.0)", () => assert.equal(pre(), false));
  I().turnPreAnnounce(LL(168));
  check("회전 예고: 약 30m 앞에서 한 번 말한다 (v2.27.0)", () => assert.equal(pre(), true));
  check("회전 예고 문장 (v2.27.0)", () => assert.match(HTML, /"약 " \+ TURN_PRE_M \+ "미터 앞에서 " \+ TURN_WORD\[man\] \+ "입니다"/));
  check("회전 직전: 20m 앞에서는 아직 넘어가지 않는다 — 종전에는 여기서 말했다 (v2.27.0)", () => assert.equal(I().reachedStep(LL(180), 1), false));
  check("회전 직전: 10m 앞에서도 아직 (v2.27.0)", () => assert.equal(I().reachedStep(LL(190), 1), false));
  check("회전 직전: 8m 앞에서 넘어간다 — 약 5m 앞에서 들린다 (v2.27.0)", () => assert.equal(I().reachedStep(LL(192.5), 1), true));
  check("회전 지점을 10m 넘게 지나쳤는지 판정 (v2.27.0)", () => {
    assert.equal(I().turnPassed(LL(205), 1), false);
    assert.equal(I().turnPassed(LL(215), 1), true);
  });
  check("지나친 뒤에는 회전 문장 대신 '계속 이동' + 그 구간의 주의 (v2.27.0)", () => {
    assert.equal(I().continueUtterance(1), "만안로를 따라 계속 이동하세요. (턱 있음)");
  });
  check("앞 구간이 짧은 회전(30m)은 종전 규칙 — 예고 없음 (v2.27.0)", () => {
    I().setStepIdxForTest(1); I().turnPreAnnounce(LL(205));
    assert.ok(!I().interimDone()["pre:2"]);
    assert.equal(I().reachedStep(LL(218), 2), true, "종전 규칙(앞 구간 절반)으로 넘어가야 한다");
  });
  check("위치가 거칠면(정확도 15m 초과) 종전 규칙으로 일찍 말한다 (v2.27.0)", () => {
    I().setStepIdxForTest(0); I().setFixAccForTest(30);
    assert.equal(I().reachedStep(LL(180), 1), true);
    delete I().interimDone()["pre:1"]; I().turnPreAnnounce(LL(168));
    assert.ok(!I().interimDone()["pre:1"], "위치가 거칠 때는 예고도 하지 않는다");
    I().setFixAccForTest(5);
  });
  check("주행 루프에 예고·지나침 판정이 걸려 있다 (소스 가드, v2.27.0)", () => {
    assert.match(HTML, /_turnPreAnnounce\(here\);/);
    assert.match(HTML, /_turnPreAnnounce\(simPos\);/);
    assert.match(HTML, /_announceStep\(stepIdx, _passed\);/);
  });
  I().resetTrip(); I().clearRouteDisplay(); I().stopSpeak(); I().setFixAccForTest(null);
}

// ── v2.34.0: 말로 전화 걸기 — 전화 앱을 번호가 입력된 채로 연다 ──
{
  const I = () => window.NAVI._internals();
  let clicked = null;
  const realClick = window.HTMLAnchorElement.prototype.click;
  window.HTMLAnchorElement.prototype.click = function(){ clicked = this.getAttribute("href"); };
  const r = window.NAVI.onUiAction({ type: "ui_action", action: "dial", payload: { action: "dial", tel: "16660420", name: "센터" } });
  check("dial: tel: 링크로 전화 앱을 연다, 화면 버튼은 만들지 않는다 (v2.34.0)", () => {
    assert.equal(clicked, "tel:16660420");
    assert.equal(I().lastDial(), "16660420");
    assert.equal(r, null);
  });
  clicked = null;
  window.NAVI.onUiAction({ type: "ui_action", action: "dial", payload: { action: "dial", tel: "12" } });
  check("dial: 번호가 아니면 열지 않는다 (v2.34.0)", () => assert.equal(clicked, null));
  const dialHref = (tel) => { clicked = null; window.NAVI.onUiAction({ type: "ui_action", action: "dial", payload: { action: "dial", tel } }); return clicked; };
  check("dial: 하이픈·국가번호가 붙은 번호는 숫자만 남겨 연다 (v2.36.3)", () => {
    assert.equal(dialHref("031-389-0000"), "tel:0313890000");
    assert.equal(dialHref("+82-31-1234-5678"), "tel:+823112345678");
  });
  check("dial: + 가 맨 앞이 아니거나 자릿수가 넘치면 열지 않는다 (v2.36.3)", () => {
    assert.equal(dialHref("1+2345678901"), null);
    assert.equal(dialHref("12345678901234"), null);
    assert.equal(dialHref("javascript:alert(1)"), null);
  });
  window.HTMLAnchorElement.prototype.click = realClick;
}

// ── v2.30.2: 말로 목록 펼치기·접기 ──
{
  const I = () => window.NAVI._internals();
  const act = (action, payload) => window.NAVI.onUiAction({ type: "ui_action", action, payload: payload || {} });
  let drops = 0; const keepChat = window.__CHAT;
  window.__CHAT = Object.assign({}, keepChat || {}, { dropTurn: () => { drops++; } });
  window.show("view-navi");
  window.NAVI.sheetSetBig(false); I().voiceSheet("close");
  act("list_sheet", { dir: "open" }); await sleep(5);
  check("목록 열어줘: 접힘 → 기본, 상담원 말없이 (v2.30.2)", () => {
    assert.equal(JSON.stringify(I().sheetState()), JSON.stringify({ collapsed: false, big: false }));
    assert.match($("naviStatus").textContent, /목록을 펼쳤습니다/);
    assert.equal(drops, 1);
  });
  act("list_sheet", { dir: "open" }); await sleep(5);
  check("목록 펼쳐줘: 기본 → 크게 (v2.30.2)", () => assert.equal(JSON.stringify(I().sheetState()), JSON.stringify({ collapsed: false, big: true })));
  act("list_sheet", { dir: "open" }); await sleep(5);
  check("가장 크게 펼친 상태면 알리기만 (v2.30.2)", () => assert.match($("naviStatus").textContent, /가장 크게 펼쳐져/));
  act("list_sheet", { dir: "close" }); await sleep(5);
  check("목록 닫아줘: 손잡이 '목록 접기'처럼 접는다 (v2.30.2)", () => {
    assert.equal(JSON.stringify(I().sheetState()), JSON.stringify({ collapsed: true, big: false }));
    assert.match($("naviStatus").textContent, /목록을 접었습니다/);
  });
  act("list_sheet", { dir: "close" }); await sleep(5);
  check("이미 접혀 있으면 알리기만 (v2.30.2)", () => assert.match($("naviStatus").textContent, /이미 접혀/));
  I().voiceSheet("open");
  window.__CHAT = keepChat;
}

// ── v2.29.6: 탈 역의 역 안 이동을 세션에 보낸다 — 승강기는 경로의 하나만 답하는 근거 ──
check("nav_state 에 탈 역의 역 안 이동(station_ingress)을 싣고, 내릴 역 쪽이면 싣지 않는다 (소스 가드, v2.29.6)", () => {
  assert.match(HTML, /station_ingress: ig \? \{station: ig\.station, inside: ig\.inside \|\| \[\], car: \(ig\.car && ig\.car\.text\) \|\| null\} : null,/);
  assert.match(HTML, /if\(steps\[gi3\] && steps\[gi3\]\.egress\) break;/);
});

// ── v2.29.3: 상담원이 물음으로 답을 끝내면 답할 틈을 두고 안내로 돌아온다 ──
{
  const I = () => window.NAVI._internals();
  check("물음으로 끝난 답 판정 (v2.29.3)", () => {
    for (const t of ["이어서 말씀드릴까요?", "거기로 안내해 드릴까요", "더 들으시겠어요?", "도착하신 뒤에 자세히 안내해 드릴까요? "])
      assert.equal(I().endsWithQuestion(t), true, t);
    for (const t of ["약 300미터 남았어요.", "왼쪽으로 이동하세요.", ""]) assert.equal(I().endsWithQuestion(t), false, t);
    assert.equal(I().resumeGraceAfterAnswer("이어서 말씀드릴까요?"), 5000);
    assert.equal(I().resumeGraceAfterAnswer("남았어요."), 1500);
  });
  check("상담원 턴이 끝나면 물음 여부로 복귀 대기를 고른다 (소스 가드, v2.29.3)", () =>
    assert.match(HTML, /scheduleResume\(_askWait \? ANSWER_WAIT_MS : 1500\);/));
  const act = (action, payload) => window.NAVI.onUiAction({ type: "ui_action", action, payload: payload || {} });
  I().resetTrip(); I().clearRouteDisplay(); I().stopSpeak();
  window.show("view-navi");
  act("show_route", ROUTE.ui_action); await sleep(10);
  window.NAVI.showPreparedView(); await sleep(10);
  act("start_guidance"); await sleep(10);
  const resumed = () => spoken.some((t) => /안내를 이어갈게요/.test(t));
  // 대조: 물음이 아닌 답은 곧 안내로 돌아온다
  // 앞 블록의 반복 억제 횟수·'방금 말했다' 시각을 비운다 — 남아 있으면 복귀가 늦어져 대조가 안 된다
  const freshRep = () => { I().resumeRepForTest({ key: null, n: 0, ts: 0 }); I().setUserSpeechTsForTest(0); };
  I().stopSpeak(); spoken.length = 0; freshRep();
  window.NAVI.onAiTurnComplete(); window.NAVI.onAiText("약 300미터 남았어요."); window.NAVI.onAiTurnComplete();
  await sleep(2400);
  const plainResumed = resumed();
  // 물음으로 끝난 답은 2초 넘게 지나도 기다린다
  I().stopSpeak(); spoken.length = 0; freshRep();
  window.NAVI.onAiText("두 번째 단계까지 말씀드렸어요. 이어서 말씀드릴까요?"); window.NAVI.onAiTurnComplete();
  await sleep(2400);
  const askResumed = resumed();
  check("물음이 아닌 답 뒤에는 곧 안내로 돌아온다 (대조, v2.29.3)", () => assert.equal(plainResumed, true));
  check("'이어서 말씀드릴까요?' 뒤에는 답할 틈 동안 안내를 이어 말하지 않는다 (v2.29.3)", () => assert.equal(askResumed, false));
  I().resetTrip(); I().clearRouteDisplay(); I().stopSpeak();
}

// ── v2.28.0: 말로 하는 안내 제어 — 멈춤·재개·지도 크기·시작 확대·상담원 말없이 ──
{
  const I = () => window.NAVI._internals();
  const act = (action, payload) => window.NAVI.onUiAction({ type: "ui_action", action, payload: payload || {} });
  I().resetTrip(); I().clearRouteDisplay(); I().stopSpeak(); I().setGuideLevel(1);
  let drops = 0; const keepChat = window.__CHAT;
  window.__CHAT = Object.assign({}, keepChat || {}, { dropTurn: () => { drops++; } });
  act("show_route", ROUTE.ui_action); await sleep(10);
  window.NAVI.showPreparedView(); await sleep(10);
  const lvBefore = mapCalls.length;
  act("start_guidance"); await sleep(10);
  check("말로 안내 시작: 상담원 답을 내지 않는다 (v2.28.0)", () => assert.equal(drops, 1));
  check("웹 지도는 확대 동작 없이 단계를 바꾸고, 크게 확대하면 위치 표시를 줄인다 (v2.38.1)", () => {
    assert.ok(levelOpts.length && levelOpts.every((o) => !(o && o.animate)));
    assert.equal(dotRadii[dotRadii.length - 1], 4);
  });
  check("안내 시작 때 축척 20m 단계(level 1)로 확대한다 (v2.28.0)", () => {
    assert.equal(I().isGuiding(), true);
    assert.match(HTML, /zoomForGuide\(here\);/);
    assert.match(HTML, /zoomForGuide\(simPos\);/);
  });
  // 멈춤
  I().stopSpeak(); I().setStepIdxForTest(1);
  act("pause_guidance"); await sleep(5);
  check("안내 그만: 상담원 답 없이 바로 멈추고 화면에 표시 (v2.28.0)", () => {
    assert.equal(drops, 2);
    assert.equal(I().isPaused(), true);
    assert.equal(I().isGuiding(), true, "안내 상태는 유지(홀드)");
    assert.match($("naviStatus").textContent, /안내를 중단합니다/);
    assert.ok($("naviStatus").classList.contains("navi-status--paused"));
  });
  I().speak("다음 안내 시험 문장", { queue: true, kind: "step" });
  check("멈춘 동안에는 길안내 음성을 내지 않는다 (v2.28.0)", () => assert.equal(I().speakBusy(), false));
  check("멈춘 동안 대화가 끝나도 안내로 되돌아오지 않는다 (소스 가드, v2.28.0)", () => assert.match(HTML, /if\(guidePaused\) return;   \/\/ 말로 멈춘 안내 —/));
  // 재개 — 처음부터가 아니라 지금 단계부터
  act("start_guidance"); await sleep(5);
  check("다시 안내해줘: 멈춘 단계부터 이어서 (v2.28.0)", () => {
    assert.equal(I().isPaused(), false);
    assert.equal(I().stepIdx, 1, "처음 단계로 돌아가면 안 된다");
    assert.equal(drops, 3);
    assert.ok(!$("naviStatus").classList.contains("navi-status--paused"));
  });
  // 상태 줄을 눌러도 이어서
  I().pauseGuidance(); $("naviStatus").dispatchEvent(new window.Event("click"));
  check("멈춘 안내는 상태 줄을 눌러도 이어서 (v2.28.0)", () => assert.equal(I().isPaused(), false));
  // 지도 크기
  const lvl = () => window.NAVI._internals ? (window.__mapLevelForTest ? window.__mapLevelForTest() : null) : null;
  act("map_zoom", { dir: "out" }); await sleep(5);
  check("지도 축소: 한 단계(20m→30m), 상담원 말없이 (v2.28.0)", () => {
    assert.match($("naviStatus").textContent, /축소했습니다 — 축척 30m/);
    assert.equal(I().guideLevel(), 2, "안내 중 고른 단계를 기억");
    assert.equal(drops, 4);
  });
  act("map_zoom", { dir: "in" }); await sleep(5);
  check("지도 확대: 30m→20m (v2.28.0)", () => assert.match($("naviStatus").textContent, /확대했습니다 — 축척 20m/));
  act("map_zoom", { dir: "in" }); await sleep(5);
  check("가장 크게 보이는 단계에서는 더 확대하지 않고 알린다 (v2.28.0)", () => assert.match($("naviStatus").textContent, /가장 크게 보이는 단계/));
  // 안내가 없을 때 멈춤
  I().clearRouteDisplay();
  check("경로를 지우면 멈춤도 풀린다 (v2.28.0)", () => assert.equal(I().isPaused(), false));
  check("상담 화면: 말없이 처리한 턴의 음성·글자를 내지 않는다 (소스 가드, v2.28.0)", () => {
    assert.match(HTML, /if \(dropping\(\)\) break;   \/\/ 말없이 처리한 도구의 턴 — 길안내 음성을 끊지 않게/);
    assert.match(HTML, /case "ai_transcript":   if \(dropping\(\)\) break;/);
    assert.match(HTML, /if \(dropping\(\)\) \{ dropAiUntil = 0; activeAiText = ""; \}/);
  });
  window.__CHAT = keepChat;
  I().resetTrip(); I().stopSpeak(); I().setGuideLevel(1);
}

// ── v2.31.0: 위치 고착 알림 (실증 S-16) ──
{
  const I = () => window.NAVI._internals();
  I().resetTrip(); I().clearRouteDisplay(); I().stopSpeak();
  const B0 = [37.4000, 126.9300], P = (m) => [B0[0] + m / 110540, B0[1]];
  const fix = (m, ts, east) => ({ timestamp: ts, coords: { latitude: P(m)[0], longitude: P(m)[1] + (east || 0) / 88400, accuracy: 5 } });
  I().showRoute({ route_id: "r_stuck", routes: [{ summary: { total_distance_m: 400, duration_sec: 360 },
    geometry: [P(0), P(200), P(400)],
    steps: [
      { idx: 0, maneuver: "depart", instruction: "문예로를 따라 200m 이동합니다.", distance_m: 200, coord: P(0), warnings: [] },
      { idx: 1, maneuver: "crossing", instruction: "횡단보도를 건너 16m 이동합니다.", distance_m: 16, coord: P(200), warnings: [] },
      { idx: 2, maneuver: "arrive", instruction: "목적지에 도착했습니다.", distance_m: 0, coord: P(400), warnings: [] },
    ] }] }, "고착 시험");
  I().startGuidance(); await sleep(5); I().stopSpeak();
  I().setStepIdxForTest(0);
  const T = 1_800_000_000_000;
  I().stuckResetForTest();
  // 이동 중 — 알리지 않는다
  for (let k = 0; k <= 12; k++) I().noteFixForTest(fix(50 + k * 5, T + k * 5000), T + k * 5000);
  check("위치 고착: 움직이는 동안에는 알리지 않는다 (v2.31.0)", () => assert.equal(I().stuckCheckForTest(T + 60000), null));
  // 같은 자리 측위가 45초 넘게 — 단말이 흔들리는 중(움직이고 있다)이면 frozen
  const bins = (t1, sd) => Array.from({ length: 30 }, (_, i) => ({ sec: Math.floor(t1 / 1000) - 29 + i, sd }));
  for (let k = 1; k <= 10; k++) I().noteFixForTest(fix(110, T + 60000 + k * 5000), T + 60000 + k * 5000);
  I().motionForTest(bins(T + 112000, 0.05));
  check("위치 고착: 같은 자리라도 단말이 가만히 있으면(신호 대기·멈춤) 알리지 않는다 (v2.33.2)", () => {
    assert.equal(I().stuckCheckForTest(T + 112000), null);
    assert.equal(I().stuckState(), null);
  });
  I().motionForTest([]);
  check("위치 고착: 흔들림 자료가 없는 단말이면 frozen 은 알리지 않는다 (v2.33.2)", () => assert.equal(I().stuckCheckForTest(T + 112000), null));
  I().motionForTest(bins(T + 112000, 0.6));
  check("위치 고착: 측위는 오는데 45초 넘게 같은 자리이고 단말은 움직이면 알린다 (v2.31.0 · v2.33.2)", () => {
    assert.equal(I().stuckCheckForTest(T + 112000), "frozen");
    assert.match($("naviStatus").textContent, /위치가 한동안 바뀌지 않고 있습니다/);
  });
  check("위치 고착: 한 번 알리면 되풀이하지 않는다 (v2.31.0)", () => assert.equal(I().stuckCheckForTest(T + 120000), null));
  I().noteFixForTest(fix(125, T + 125000), T + 125000);
  check("위치 고착: 10m 넘게 움직이면 풀고 '다시 찾았습니다' (v2.31.0)", () => {
    assert.equal(I().stuckState(), null);
    assert.match($("naviStatus").textContent, /위치를 다시 찾았습니다/);
  });
  // 새 측위가 끊김 — nofix (같은 timestamp 되풀이는 새 측위가 아니다)
  I().stuckResetForTest(); I().setStepIdxForTest(0);
  const T2 = T + 400000;
  I().noteFixForTest(fix(130, T2), T2);
  for (let k = 1; k <= 5; k++) I().noteFixForTest(fix(130, T2), T2 + k * 5000);
  check("위치 고착: 같은 측위가 되풀이되며 20초 넘게 새 측위가 없으면 알린다 (v2.31.0)", () => {
    assert.equal(I().stuckCheckForTest(T2 + 26000), "nofix");
    assert.match($("naviStatus").textContent, /위치 신호가 잠시 끊겼습니다/);
  });
  I().noteFixForTest(fix(131, T2 + 30000), T2 + 30000);
  check("위치 고착: 새 측위가 오면 nofix 해제 (v2.31.0)", () => assert.equal(I().stuckState(), null));
  // 횡단보도 단계에서 경로 위에 서 있으면(신호 대기) 알리지 않는다
  I().stuckResetForTest(); I().setStepIdxForTest(1);
  const T3 = T + 800000;
  I().setHere({ lat: P(198)[0], lng: P(198)[1] });
  for (let k = 0; k <= 12; k++) I().noteFixForTest(fix(198, T3 + k * 5000), T3 + k * 5000);
  check("위치 고착: 횡단보도 앞 경로 위 대기는 알리지 않는다 (v2.31.0)", () => assert.equal(I().stuckCheckForTest(T3 + 61000), null));
  // 같은 횡단 단계라도 경로에서 20m 떨어져 멈추면(S-16) 알린다
  I().stuckResetForTest(); I().setStepIdxForTest(1);
  const T4 = T + 1200000, off = { lat: P(205)[0], lng: P(205)[1] + 22 / 88400 };
  I().setHere(off);
  for (let k = 0; k <= 12; k++) I().noteFixForTest(fix(205, T4 + k * 5000, 22), T4 + k * 5000);
  I().motionForTest(bins(T4 + 61000, 0.6));
  check("위치 고착: 횡단 단계라도 경로에서 20m 떨어져 멈추면 알린다 — S-16 (v2.31.0)", () => assert.equal(I().stuckCheckForTest(T4 + 61000), "frozen"));
  check("흔들림: 1초 묶음 표준편차로 움직임을 잰다 (v2.33.2)", () => {
    I().motionForTest([]);
    const now = Date.now();
    for (let i = 0; i < 30; i++) I().motionForTest(Array.from({ length: i + 1 }, (_, j) => ({ sec: Math.floor(now / 1000) - 29 + j, sd: j % 2 ? 0.5 : 0.1 })));
    const st = I().motionState(now);
    assert.equal(st.n, 30); assert.equal(st.share, 0.5); assert.equal(st.moving, true);
    I().motionForTest(Array.from({ length: 8 }, (_, j) => ({ sec: Math.floor(now / 1000) - j, sd: 1 })));
    assert.equal(I().motionState(now).moving, null, "10초 미만 자료는 판단하지 않는다");
  });
  check("흔들림: devicemotion 표본을 1초씩 묶는다 (v2.33.2)", () => {
    I().motionForTest([]);
    const ev = (v) => ({ accelerationIncludingGravity: { x: 0, y: 0, z: 9.8 + v } });
    for (let i = 0; i < 20; i++) I().onMotionForTest(ev(i % 2 ? 0.8 : -0.8));
    assert.equal(I().motionState(Date.now()).moving, null);   // 아직 1초가 닫히지 않았다
  });
  check("위치 고착: 측위 루프·안내 시작·경로 지우기에 걸려 있다 (소스 가드, v2.31.0)", () => {
    assert.match(HTML, /if\(guiding && !simActive\) _noteFix\(pos\);/);
    assert.match(HTML, /followCamera\(\); _stuckCheck\(\); \}/);
    assert.match(HTML, /_stuckReset\(\); _stuckArm\(\);/);
    assert.match(HTML, /guiding=false; _markPaused\(false\); _stuckReset\(\);/);
    assert.match(HTML, /maximumAge: fresh \? 0 : 5000/);
  });
  I().clearRouteDisplay();
  check("위치 고착: 경로를 지우면 상태도 비운다 (v2.31.0)", () => assert.equal(I().stuckState(), null));
  check("방향 띠: 높이 52px·화살표 46px 로 줄임 (v2.31.0)", () => {
    assert.match(HTML, /\.mv-banner\{[^}]*min-height:52px;\}/);
    assert.match(HTML, /\.mv-arrow\{flex:none;width:46px;height:46px;/);
  });
  I().resetTrip(); I().stopSpeak();
}

// ── v2.38.0: 큰 화살표 판, 상황 카드, 신고 취소 ──
{
  const I = () => window.NAVI._internals();
  const D = window.document;
  I().resetTrip(); I().clearRouteDisplay(); I().stopSpeak();
  // 동쪽 100m → 왼쪽(북쪽) 100m → 도착. 도는 곳 뒤에 가파른 구간
  const at = (e, n) => ({ lat: 37.39 + n / 110540, lng: 126.95 + e / 88400 });
  const xy = (e, n) => [at(e, n).lat, at(e, n).lng];
  const mkRoute = (steps, geometry, extra) => ({ route_id: "r_pan", destination: { poi_id: "TBF-1" }, fallback: { used: false },
    routes: [Object.assign({ summary: { total_distance_m: 200, duration_sec: 240, max_slope_deg: 5, stairs_cnt: 0, crossing_cnt: 0, warnings: [] }, geometry, steps }, extra || {})] });
  const st = (idx, maneuver, instruction, coord, more) => Object.assign({ idx, maneuver, instruction, distance_m: 100, coord, warnings: [] }, more || {});
  const TURN = () => mkRoute([st(0, "depart", "앞으로 이동합니다.", xy(0, 0)), st(1, "left", "왼쪽으로 돕니다.", xy(100, 0), { link_name: "예시길", warnings: ["경사 5도 구간 약 40m"] }), st(2, "arrive", "목적지에 도착했습니다.", xy(100, 100))], [xy(0, 0), xy(100, 0), xy(100, 100)]);
  const go = (route, e, n, acc = 5) => { I().setHere(at(e, n)); I().showRoute(route, "안양시청"); I().startGuidance(); I().setAccForTest(acc); I().updateGuideHud(); };
  const pan = () => I().panState();

  go(TURN(), 20, 0);
  check("판: 멀리 있으면 남은 거리와 다음 방향 (v2.38.0)", () => { const s = pan(); assert.equal(s.ic, "left"); assert.equal(s.big, "80m"); assert.equal(s.sub, "왼쪽, 예시길"); assert.ok(!s.near); });
  check("판: 안내 중에는 지도 위 판·버튼 줄·상황 카드가 보인다", () => { assert.equal($("turnPan").hidden, false); assert.equal($("driveBar").hidden, false); assert.equal($("situ").hidden, false); });
  I().foldPan(true);
  check("판: 멀 때는 접을 수 있다", () => { assert.equal(I().panFolded(), true); assert.ok($("turnPan").classList.contains("tp-mini")); });
  I().setHere(at(75, 0)); I().updateGuideHud();
  check("판: 30m 안에 들면 접은 판도 크게 돌아온다", () => { assert.equal(pan().big, "왼쪽으로 도세요"); assert.equal(I().panFolded(), false); assert.ok(!$("turnPan").classList.contains("tp-mini")); });
  I().foldPan(true);
  check("판: 30m 안에서는 접히지 않는다", () => assert.equal(I().panFolded(), false));
  I().setHere(at(95, 0));
  check("판: 10m 안이면 '지금'", () => assert.equal(pan().big, "지금"));
  I().setAccForTest(12);
  check("판: 위치 오차가 8m 를 넘으면 '지금' 대신 '곧'", () => assert.equal(pan().big, "곧 왼쪽입니다"));
  I().setAccForTest(30);
  check("판: 위치 오차가 15m 를 넘으면 거리를 말하지 않는다", () => { const s = pan(); assert.equal(s.big, "다음은 왼쪽"); assert.match(s.sub, /정확하지 않습니다/); });

  I().setAccForTest(5); I().setStepIdxForTest(1); I().holdTurnForTest(1);
  I().turnEvalForTest(at(100, 12), 5);
  check("돌았는지: 한 번 잡힌 것으로는 정하지 않는다", () => assert.ok(I().turnHold()));
  I().turnEvalForTest(at(100, 16), 5);
  check("돌았는지: 돈 길 위에서 두 번 이어 잡히면 돈 것으로 본다", () => assert.equal(I().turnHold(), null));
  I().holdTurnForTest(1);
  I().turnEvalForTest(at(125, 0), 30); I().turnEvalForTest(at(130, 0), 30);
  check("지나침: 부정확한 측위는 세지 않는다", () => assert.equal(I().turnHold().missed, false));
  I().turnEvalForTest(at(120, 0), 5);
  check("지나침: 한 번으로는 알리지 않는다", () => assert.equal(I().turnHold().missed, false));
  I().turnEvalForTest(at(125, 0), 5); I().setHere(at(125, 0));
  check("지나침: 두 번 이어지면 검은 판으로 알린다", () => { assert.equal(I().turnHold().missed, true); assert.match(pan().big, /지나친 것 같습니다/); assert.equal(pan().dark, true); });
  check("지나침: 벗어난 동안에는 가파른 구간이라고 단정하지 않는다", () => assert.notEqual(I().situState().k, "steep"));
  I().turnEvalForTest(at(105, 0), 5);
  check("지나침: 도는 곳 가까이로 돌아오면 화살표를 다시 보인다", () => assert.equal(I().turnHold().missed, false));

  // 상황 카드
  I().holdTurnForTest(0); I().setStepIdxForTest(0); I().setHere(at(60, 0)); I().updateGuideHud();
  check("상황 카드: 60m 안의 가파른 구간을 미리 알린다", () => { const s = I().situState(); assert.equal(s.k, "steep"); assert.match(s.t, /가파른 구간 40m 앞/); });
  I().holdReport(() => { window.__sent = (window.__sent || 0) + 1; });
  check("신고: 5초 동안 카드 아래에 '취소'가 보이고 아직 보내지 않는다", () => { assert.ok($("repUndoBtn")); assert.match($("situ").textContent, /5초 뒤 신고를 보냅니다/); assert.match($("situ").textContent, /가파른 구간/); assert.ok(!window.__sent); });
  $("repUndoBtn").click();
  check("신고: 취소하면 보내지 않는다", () => { assert.equal(I().repPending(), null); assert.ok(!window.__sent); assert.equal($("repUndoBtn"), null); });
  I().holdReport(() => { window.__sent = (window.__sent || 0) + 1; }); I().repPending().send();
  check("신고: 시간이 지나면 한 번 보낸다", () => { assert.equal(window.__sent, 1); assert.equal(I().repPending(), null); });
  I().clearRouteDisplay();
  check("안내를 끝내면 판과 카드가 사라진다", () => { assert.equal($("turnPan").hidden, true); assert.equal($("situ").hidden, true); assert.equal($("driveBar").hidden, true); });

  // 지하철에서 내려 출구까지 — 답해야 하는 질문이 주의보다 먼저
  const eg = { station: "예시역", exit: { exit_no: 3, has_elevator: true }, question: "", inside: ["승강장 앞쪽 승강기로 올라가세요."], outside: "3번 출구에서 앞으로 가세요." };
  go(mkRoute([st(0, "depart", "역으로 갑니다.", xy(0, 0)), st(1, "subway_alight", "예시역에서 내립니다.", xy(50, 0), { egress: eg, warnings: ["경사 5도 구간 약 40m"] }), st(2, "arrive", "도착", xy(150, 0))], [xy(0, 0), xy(50, 0), xy(150, 0)]), 50, 0);
  if (I().stepIdx === 0) [...$("naviSheetBody").querySelectorAll("button")].find((b) => /다음/.test(b.textContent)).dispatchEvent(new window.Event("click"));
  await sleep(10); I().updateGuideHud();
  check("상황 카드: 역 안팎 질문이 먼저이고, 가파른 구간은 한 줄로 남는다", () => {
    assert.equal(I().situState().k, "ask"); assert.match(pan().big, /3번 출구로 나가세요/);
    assert.deepEqual([...$("situ").querySelectorAll(".situ-acts button")].map((b) => b.textContent), ["역 안", "역 밖"]);
    assert.ok($("situ").querySelector(".situ-line--c"));
  });
  $("situ").querySelector(".situ-acts button").click(); await sleep(10);
  check("상황 카드: '역 안'을 누르면 승강기 순서와 '출구로 나왔어요'", () => { assert.equal(I().situState().k, "in"); assert.match($("situ").textContent, /승강장 앞쪽 승강기/); assert.match($("situ").textContent, /출구로 나왔어요/); });
  I().openSteps();
  check("전체 순서: 화면 가득 열리고 지금 순서를 표시한다", () => { assert.equal(D.querySelectorAll("#stepAll li").length, 3); assert.ok(D.querySelector("#stepAll li[aria-current]")); });
  $("stepsClose").click();
  check("전체 순서: 닫으면 안내 화면으로", () => assert.ok(!$("view-navi").classList.contains("steps-open")));
  I().clearRouteDisplay(); I().resetTrip(); I().stopSpeak();

  // 경로 화면의 출발지 바꾸기
  I().setHere(at(0, 0)); I().showRoute(mkRoute([st(0, "depart", "출발합니다.", xy(0, 0)), st(1, "arrive", "도착", xy(50, 0))], [xy(0, 0), xy(50, 0)]), "안양시청");
  check("경로 화면: 출발지를 보여 주고 바꾸는 단추가 있다", () => { assert.match($("routeFrom").textContent, /^출발: 지도에서 정한 곳/); assert.ok($("routeFromBtn")); });
  $("routeFromBtn").click();
  const opts = [...D.querySelectorAll(".spot-choice button")];
  check("출발지 바꾸기: 지도에서 정했던 출발지는 현재 위치로 되돌릴 수 있다", () => assert.deepEqual(opts.map((b) => b.textContent), ["지도에서 고르기", "현재 위치에서 출발", "취소"]));
  opts[0].click();
  check("출발지 바꾸기: 지도를 넓히고 고를 곳을 묻는다", () => assert.match($("naviStatus").textContent, /지도에서 출발할 곳을 눌러 주세요/));
  I().clearRouteDisplay(); I().resetTrip(); I().stopSpeak();
}

// ── 결과 ──
let failed = 0;
for (const [st, name] of results) {
  console.log(`${st === "PASS" ? "  ok" : "FAIL"}  ${name}`);
  if (st === "FAIL") failed++;
}
console.log(`\n${results.length - failed} passed, ${failed} failed`);
process.exit(failed ? 1 : 0);
