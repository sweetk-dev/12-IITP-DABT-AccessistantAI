/* AccessistantAI 서비스워커 — 홈 화면 설치·오프라인 최소 지원.
   API·WebSocket 응답은 캐시하지 않는다(정책·경로 정보는 항상 최신이어야 함). */
const CACHE = "accessistant-v8";
// 배포 기준 경로(v2.1.0) — 이 파일은 <기준 경로>/static/sw.js 에 있다. 루트 배포면 BASE="".
// 하위 경로(예: /iitp/accessistantai)로 열려도 같은 파일로 동작하도록 주소를 이 값 기준으로 만든다.
const BASE = self.location.pathname.replace(/\/static\/sw\.js$/, "");
const SHELL = ["/static/accessistant.html", "/static/manifest.webmanifest", "/static/logo.svg",
  "/static/icons/icon-192.png", "/static/icons/icon-512.png",
  "/static/icons/icon-maskable-192.png", "/static/icons/icon-maskable-512.png",
  "/static/icons/apple-touch-icon-180.png", "/static/walk-pair.webp", "/static/walk-ride.webp",
  "/static/fonts/pretendard.css", "/static/fonts/pretendard-core.woff2",
  "/static/fonts/blackhansans-core.woff2"].map((p) => BASE + p);

self.addEventListener("install", (e) => {
  e.waitUntil(caches.open(CACHE).then((c) => c.addAll(SHELL)).then(() => self.skipWaiting()));
});

self.addEventListener("activate", (e) => {
  e.waitUntil(
    caches.keys()
      .then((keys) => Promise.all(keys.filter((k) => k !== CACHE).map((k) => caches.delete(k))))
      .then(() => self.clients.claim())
  );
});

self.addEventListener("fetch", (e) => {
  const url = new URL(e.request.url);
  if (e.request.method !== "GET") return;
  if (url.pathname.startsWith(BASE + "/api/") || url.pathname.startsWith(BASE + "/ws/")) return;
  if (url.origin !== location.origin) return;
  // 계정 바꾸기(v2.35.0) — 로그인 창은 브라우저가 직접 받은 응답에만 뜬다. 이 요청은 가로채지 않는다
  if (url.searchParams.has("acct")) return;
  e.respondWith(
    fetch(e.request)
      .then((res) => {
        if (res.ok) {   // 401 같은 실패 응답은 담지 않는다 (v2.35.0)
          const copy = res.clone();
          caches.open(CACHE).then((c) => c.put(e.request, copy)).catch(() => {});
        }
        return res;
      })
      .catch(() => caches.match(e.request))
  );
});
