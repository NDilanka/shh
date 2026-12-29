const mount = document.querySelector('#app');
const html = document.documentElement;
const media = matchMedia('(prefers-color-scheme: dark)');
function setTheme() {
  html.dataset.theme = localStorage.getItem('theme') || (media.matches ? 'dark' : 'light');
}
setTheme();
media.addEventListener('change', setTheme);

async function start() {
  const { instance } = await WebAssembly.instantiateStreaming(fetch('decisions.wasm'));
  const api = instance.exports;
  mount.addEventListener('click', event => {
    if (!event.target.closest('.theme')) return;
    localStorage.setItem('theme', html.dataset.theme === 'dark' ? 'light' : 'dark');
    setTheme();
  });
  if (html.hasAttribute('data-device')) {
    const {connect} = await import('./device.js');
    return connect(api, mount);
  }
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

start().catch(() => {
  mount.textContent = 'Could not open the preview. Check that the Wasm file is built and served as application/wasm.';
});
