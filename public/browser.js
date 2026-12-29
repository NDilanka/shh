const mount = document.querySelector('#app');
const html = document.documentElement;
const media = matchMedia('(prefers-color-scheme: dark)');
function setTheme() {
  html.dataset.theme = localStorage.getItem('theme') || (media.matches ? 'dark' : 'light');
}
setTheme();
document.querySelector('.sprite').innerHTML = `
    <symbol id="mark" viewBox="0 0 28 28">
      <path d="M3 13v2m5-7v12m6-17v22m6-17v12m5-7v2" stroke="currentColor" stroke-width="3.1" stroke-linejoin="round" fill="none"/>
    </symbol>
    <symbol id="moon" viewBox="0 0 24 24"><path d="M20.9 13A9 9 0 0 1 11 3a9 9 0 1 0 9.9 10Z"/></symbol>
    <symbol id="sun" viewBox="0 0 24 24"><circle cx="12" cy="12" r="4"/><path d="M12 2v2m0 16v2M2 12h2m16 0h2M5 5l1.5 1.5m11 11L19 19M19 5l-1.5 1.5m-11 11L5 19"/></symbol>
    <symbol id="checkout" viewBox="0 0 24 24"><path d="m3 7 9-5 9 5v10l-9 5-9-5zm0 0 9 5 9-5m-9 5v10M7.5 4.5l9 5"/></symbol>
    <symbol id="arrow" viewBox="0 0 24 24"><path d="M4 12h16m-7-7 7 7-7 7"/></symbol>
    <symbol id="back" viewBox="0 0 24 24"><path d="M20 12H4m7-7-7 7 7 7"/></symbol>
    <symbol id="shield" viewBox="0 0 24 24"><path d="m12 2 8 3v6q0 7-8 11-8-4-8-11V5zm-4 9 3 3 5-6"/></symbol>
    <symbol id="stop" viewBox="0 0 24 24"><path d="M8 3h8l5 5v8l-5 5H8l-5-5V8zm4 5v5m0 3v.2"/></symbol>`;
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
