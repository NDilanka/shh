// The host prepends a content-specific cache name and integrity values for public assets only.
self.addEventListener('install', event => {
  const requests = Object.entries(assets).map(([path, integrity]) =>
    new Request(path, {integrity, credentials:'omit', cache:'no-store', redirect:'error'}));
  event.waitUntil(caches.open(shell).then(cache => cache.addAll(requests)));
});

// Don't skip waiting: keep existing tabs on one complete version until they close.
self.addEventListener('activate', event => event.waitUntil((async () => {
  await self.clients.claim();
  for (const key of await caches.keys()) {
    if (key !== shell && (key.startsWith('shh-shell-') || /^shh-local-\d+$/.test(key)))
      await caches.delete(key);
  }
})()));

self.addEventListener('fetch', event => {
  const url = new URL(event.request.url);
  if (event.request.method !== 'GET' || url.origin !== self.location.origin || url.search) return;
  const path = url.pathname === '/' || url.pathname === '/index.html' ? '/shell.html' : url.pathname;
  if (Object.hasOwn(assets, path))
    event.respondWith(caches.open(shell).then(cache => cache.match(path)));
});
