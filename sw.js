// Lưu app vào máy để mở được khi không có internet
const KHO = 'tram-v1';
const TEP = ['./', 'index.html', 'manifest.webmanifest', 'icon-192.png', 'icon-512.png'];
self.addEventListener('install', e => e.waitUntil(caches.open(KHO).then(c => c.addAll(TEP)).then(() => self.skipWaiting())));
self.addEventListener('activate', e => e.waitUntil(self.clients.claim()));
// có mạng thì lấy bản mới, mất mạng thì dùng bản đã lưu
self.addEventListener('fetch', e => {
  if (e.request.method !== 'GET') return;
  e.respondWith(fetch(e.request).then(r => {
    if (r.ok) { const ban = r.clone(); caches.open(KHO).then(c => c.put(e.request, ban)); }
    return r;
  }).catch(() => caches.match(e.request, { ignoreSearch: true })));
});
