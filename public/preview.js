export function preview(api, mount) {
  const capacity = 16384;
  const output = api.blood_alloc(capacity, 16);
  const decoder = new TextDecoder();
  const events = ['home', 'question', 'revised', 'deny', 'approve'];
  let state = 0;

  function draw(focus) {
    const n = api.render(state, output, capacity);
    if (!n || n > capacity) throw Error('Invalid screen size');
    mount.innerHTML = decoder.decode(new Uint8Array(api.memory.buffer, output, n));
    const heading = mount.querySelector('h1');
    heading.tabIndex = -1;
    document.title = `${heading.textContent} · ${mount.querySelector('.brand span').firstChild.textContent}`;
    if (focus) {
      window.scrollTo(0, 0);
      heading.focus({preventScroll: true});
    }
  }

  mount.addEventListener('click', event => {
    const button = event.target.closest('button');
    if (!button) return;
    if (button.classList.contains('theme')) return;
    const next = api.advance(state, events.indexOf(button.dataset.action));
    if (state === next) return;
    const entering = state === 0 || state === 6;
    state = next;
    if (entering) history.pushState({detail: true}, '', '#request');
    if (button.dataset.action === 'home') {
      history.back();
      return;
    }
    draw(true);
  });

  window.addEventListener('popstate', () => {
    state = api.advance(state, 0);
    history.replaceState(null, '', location.pathname);
    draw(true);
  });
  history.replaceState(null, '', location.pathname);
  draw(false);
}
