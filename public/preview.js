export function preview(api, mount) {
  document.querySelector('.sprite').insertAdjacentHTML('beforeend', `
    <symbol id="search" viewBox="0 0 24 24"><circle cx="10.5" cy="10.5" r="7"/><path d="m16 16 5 5"/></symbol>
    <symbol id="docs" viewBox="0 0 24 24"><path d="M5 21V3h9l5 5v13zm9-18v6h5M9 13h6m-6 4h4"/></symbol>
    <symbol id="check" viewBox="0 0 24 24"><circle cx="12" cy="12" r="9"/><path d="m8 12 3 3 5-6"/></symbol>
    <symbol id="branch" viewBox="0 0 24 24"><circle cx="6" cy="5" r="2"/><circle cx="18" cy="6" r="2"/><circle cx="6" cy="19" r="2"/><path d="M6 7v10M18 8q0 5-6 5t-6 4"/></symbol>`);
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
