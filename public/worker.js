// The host defines shell and assets.
addEventListener('install', event => {
  const requests = Object.entries(assets).map(([path, integrity]) =>
    new Request(path, {integrity, credentials:'omit', cache:'no-store', redirect:'error'}));
  event.waitUntil(caches.open(shell).then(cache => cache.addAll(requests)));
});

// Let open tabs keep their installed version.
addEventListener('activate', event => event.waitUntil((async () => {
  await clients.claim();
  for (const key of await caches.keys()) {
    if (key !== shell && (key.startsWith('shh-shell-') || /^shh-local-\d+$/.test(key)))
      await caches.delete(key);
  }
})()));

addEventListener('fetch', event => {
  const url = new URL(event.request.url);
  if (event.request.method !== 'GET' || url.origin !== location.origin || url.search) return;
  const path = url.pathname === '/' || url.pathname === '/index.html' ? '/shell.html' : url.pathname;
  if (Object.hasOwn(assets, path))
    event.respondWith(caches.open(shell).then(cache => cache.match(path)));
});
