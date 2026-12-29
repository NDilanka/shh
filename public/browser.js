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
  const {preview} = await import('./preview.js');
  preview(api, mount);
}

start().catch(() => {
  mount.textContent = 'Could not open the preview. Check that the Wasm file is built and served as application/wasm.';
});
