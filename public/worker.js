const shell = 'shh-local-4';
const assets = ['/','/browser.js','/device.js','/style.css','/decisions.wasm','/fonts/inter.woff2'];
self.addEventListener('install', e => e.waitUntil(caches.open(shell).then(c => c.addAll(assets))));
self.addEventListener('activate', e => e.waitUntil(self.clients.claim()));
self.addEventListener('fetch', e => {
  const u = new URL(e.request.url);
  if (e.request.method === 'GET' && u.origin === self.location.origin && assets.includes(u.pathname))
    e.respondWith(caches.open(shell).then(c => c.match(u.pathname)));
});
