// 多益 750 每日十題 — offline cache. Bump VERSION when files change.
const VERSION = "toeic750-v3";
const CORE = ["./", "./index.html", "./manifest.webmanifest", "./icon-192.png", "./icon-512.png", "./apple-touch-icon.png"];
const audioFolder = new URL("audio/", self.registration.scope).pathname;

self.addEventListener("install", (e) => {
  const requests = CORE.map((path) => new Request(path, { cache: "reload" }));
  e.waitUntil(caches.open(VERSION).then((cache) => cache.addAll(requests)).then(() => self.skipWaiting()));
});

self.addEventListener("activate", (e) => {
  e.waitUntil(
    caches.keys().then((keys) => Promise.all(keys
      .filter((key) => key.startsWith("toeic750-") && key !== VERSION)
      .map((key) => caches.delete(key))))
      .then(() => self.clients.claim())
  );
});

async function serveAudio(request, range) {
  // Cache the complete MP3 and serve byte ranges from it for browsers such as Safari.
  const cache = await caches.open(VERSION);
  let response = await cache.match(request.url);
  if (!response) {
    response = await fetch(request.url, { cache: "no-cache" });
    if (response.status !== 200) return response;
    await cache.put(request.url, response.clone()).catch(() => {});
  }
  if (!range) return response;

  const bytes = await response.arrayBuffer();
  const size = bytes.byteLength;
  const start = range[1] ? Number(range[1]) : Math.max(0, size - Number(range[2]));
  const end = range[1] && range[2] ? Math.min(size - 1, Number(range[2])) : size - 1;
  if (start > end || start >= size) {
    return new Response(null, { status: 416, headers: { "Content-Range": `bytes */${size}` } });
  }
  return new Response(bytes.slice(start, end + 1), {
    status: 206,
    headers: {
      "Content-Type": "audio/mpeg",
      "Accept-Ranges": "bytes",
      "Content-Length": end - start + 1,
      "Content-Range": `bytes ${start}-${end}/${size}`,
    },
  });
}

self.addEventListener("fetch", (e) => {
  const request = e.request;
  const url = new URL(request.url);
  if (request.method !== "GET" || url.origin !== self.location.origin) return;

  const range = request.headers.get("Range");
  if (url.pathname.startsWith(audioFolder) && url.pathname.endsWith(".mp3")) {
    const match = range && /^bytes=(\d*)-(\d*)$/i.exec(range);
    if (range && (!match || (!match[1] && !match[2]))) return;
    e.respondWith(serveAudio(request, match).catch(() => Response.error()));
    return;
  }
  if (range) return;

  e.respondWith(caches.open(VERSION).then(async (cache) => {
    const cached = await cache.match(request, { ignoreSearch: true });
    if (cached && request.mode !== "navigate") return cached;
    try {
      const response = await fetch(request);
      if (response.ok && request.mode === "navigate") {
        await cache.put(new Request(request.url), response.clone()).catch(() => {});
      }
      return response;
    } catch (error) {
      return cached || Response.error();
    }
  }));
});
