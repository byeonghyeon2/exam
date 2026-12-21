/* global self, caches, URL, fetch, Response */
const CACHE_NAME = 'hapgyeokbiseo-shell-v3';

// Intentionally ignore payload text and URLs: lock-screen content stays generic.
self.addEventListener('push', event => {
  event.waitUntil(self.registration.showNotification('합격비서 운영 알림', {
    body:'새 운영 알림이 있습니다. 관리자 화면에서 확인해주세요.',
    icon:'/icons/hapgyeokbiseo-main-192.png', tag:'admin-incident',
  }));
});
self.addEventListener('notificationclick', event => {
  event.notification.close();
  event.waitUntil(self.clients.openWindow(new URL('/admin/questions', self.location.origin).href));
});

self.addEventListener('install', event => {
  event.waitUntil(self.skipWaiting());
});

self.addEventListener('activate', event => {
  event.waitUntil(
    caches.keys()
      .then(keys => Promise.all(keys.filter(key => key !== CACHE_NAME).map(key => caches.delete(key))))
      .then(() => self.clients.claim()),
  );
});

self.addEventListener('fetch', event => {
  const request = event.request;
  const url = new URL(request.url);
  if (request.method !== 'GET' || url.origin !== self.location.origin || url.pathname.startsWith('/api/')) return;

  if (request.mode === 'navigate') {
    event.respondWith(
      fetch(request).then(response => {
        if (response.ok) caches.open(CACHE_NAME).then(cache => cache.put('/', response.clone()));
        return response;
      }).catch(() => caches.match('/').then(cached => cached || Response.error())),
    );
    return;
  }

  if (['style', 'script', 'image', 'font'].includes(request.destination)) {
    event.respondWith(
      caches.match(request).then(cached => cached || fetch(request).then(response => {
        if (response.ok) caches.open(CACHE_NAME).then(cache => cache.put(request, response.clone()));
        return response;
      })),
    );
  }
});
