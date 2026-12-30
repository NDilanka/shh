const enc = new TextEncoder();
const dec = new TextDecoder('utf-8', {fatal:true});
const hex = data => Array.from(new Uint8Array(data), b => b.toString(16).padStart(2, '0')).join('');

function bytes(text, size) {
  if (!text || text.length !== size*2 || !/^[0-9a-f]+$/.test(text)) throw Error('Invalid signature data');
  return Uint8Array.from(text.match(/../g), v => parseInt(v, 16));
}

async function vault() {
  const db = await new Promise((resolve, reject) => {
    const req = indexedDB.open('shh-device', 1);
    req.onupgradeneeded = () => req.result.createObjectStore('vault');
    req.onsuccess = () => resolve(req.result);
    req.onerror = () => reject(req.error);
  });
  return value => new Promise((resolve, reject) => {
    const tx = db.transaction('vault', value ? 'readwrite' : 'readonly', {durability:'strict'});
    const store = tx.objectStore('vault');
    const req = value ? store.put(value, 0) : store.get(0);
    tx.oncomplete = () => resolve(req.result);
    tx.onabort = () => reject(tx.error);
  });
}

async function sign(row, text) {
  const sig = await crypto.subtle.sign('Ed25519', row.secret, enc.encode(text));
  return text + '~' + hex(sig);
}

async function verify(pin, proof) {
  const [text, sig, ...extra] = proof.split('~');
  const pk = await crypto.subtle.importKey('raw', bytes(pin, 32), 'Ed25519', false, ['verify']);
  if (extra.length || !await crypto.subtle.verify('Ed25519', pk, bytes(sig, 64), enc.encode(text)))
    throw Error('Bad host proof');
  return text;
}

async function post(body, signal = AbortSignal.timeout(35000)) {
  const response = await fetch('/api', {
    method:'POST', headers:{'X-SHH':'1'}, body, redirect:'error', referrerPolicy:'no-referrer',
    signal,
  });
  if (!response.ok) throw Error('Not accepted');
  return response.text();
}

export async function connect(api, mount) {
  if (!navigator.serviceWorker.controller) throw Error('Offline shell unavailable');
  const fragment = location.hash.slice(1);
  history.replaceState(null, '', location.pathname);
  function storageFailed() {
    mount.textContent = 'Device storage is unavailable. Pairing was not sent. Allow site storage and reopen the invitation.';
  }
  let transfer;
  try { transfer = await vault(); }
  catch { storageFailed(); return; }
  const capacity = 2*1024*1024;
  const input = api.blood_alloc(capacity, 16);
  const output = api.blood_alloc(capacity, 16);
  let reachable = false;
  let row, selected = '', seen = '', view = 'home', pairing = fragment;
  function lastReply() {
    if (!row.verifiedAt) return 'No reply yet';
    const when = new Date(row.verifiedAt);
    const time = when.toLocaleTimeString([], {hour:'2-digit',minute:'2-digit',hour12:false});
    const stamp = when.toDateString() === new Date().toDateString() ? time : when.toLocaleDateString();
    return `Reply ${stamp}`;
  }
  function step(event, nonce, reply) {
    const data = enc.encode([event, lastReply(), row.key, row.snapshot,
      row.queued?.body, row.receipt, nonce, reply, selected, row.baseline, seen].join('\n'));
    if (data.length > capacity) throw Error('Input too long');
    new Uint8Array(api.memory.buffer, input, data.length).set(data);
    const n = api.device(input, data.length, output, capacity);
    if (!n || n > capacity) throw Error('Unverified request');
    return dec.decode(new Uint8Array(api.memory.buffer, output, n));
  }

  function unlock() {
    if (view !== 'question' || seen === selected) return;
    const end = mount.querySelector('#review-end');
    if (!end) return;
    const bar = mount.querySelector('.review-bar');
    const edge = end.getBoundingClientRect();
    const top = window.visualViewport?.offsetTop || 0;
    const height = window.visualViewport?.height || innerHeight;
    if (edge.top < top || edge.bottom > Math.min(top + height, bar.getBoundingClientRect().top)) return;
    seen = selected;
    bar.querySelector('[data-action=approve]').disabled = false;
    bar.querySelector('[role=status]').textContent = 'Ready to approve';
  }
  function draw() {
    mount.innerHTML = step(row.queued ? 'last' : view);
    if (view === 'question') requestAnimationFrame(unlock);
    const heading = mount.querySelector('h1');
    heading.tabIndex = -1;
    document.title = heading.textContent + ' · SHH';
    heading.focus({preventScroll:true});
  }
  async function save(change) {
    const value = {...row, ...change};
    await transfer(value);
    row = value;
  }
  async function refresh(invite) {
    const nonce = hex(crypto.getRandomValues(new Uint8Array(16)));
    const text = invite ? `P1!${row.key}!${invite}!${nonce}` : `S1!${row.key}!${nonce}!all`;
    const signedSnapshot = await post(await sign(row, text));
    const snapshot = await verify(row.pin, signedSnapshot);
    if (step('snapshot', nonce, snapshot) !== 'ok') throw Error('Invalid snapshot');
    await save({snapshot, signedSnapshot, pending:false, verifiedAt:Date.now()});
    pairing = '';
    reachable = true;
  }
  let checking = false, outgoing;
  async function accept(current, proof) {
    const receipt = await verify(current.pin, proof);
    if (!receipt.startsWith('R1!')) return;
    const saved = await navigator.locks.request('shh-device', async () => {
      const latest = await transfer();
      if (latest?.queued?.signed !== current.queued.signed || latest.pin !== current.pin) return false;
      row = latest;
      row.snapshot = await verify(row.pin, row.signedSnapshot);
      if (step('receipt', '', receipt) !== 'ok') throw Error('Invalid receipt');
      const receipts = [...(row.receipts || []), {proof,answer:row.queued.signed}];
      await save({proof,receipt,receipts,queued:null,verifiedAt:Date.now()});
      view = 'last';
      selected = '';
      window.scrollTo(0,0);
      draw();
      return true;
    });
    if (saved) dispatch('status').catch(()=>{});
  }
  async function answer(current) {
    const abort = new AbortController();
    let retry;
    const timer = setTimeout(function poll() {
      if (!outgoing) return;
      dispatch('recover').catch(()=>{});
      if (outgoing === abort) retry = setTimeout(poll, 4000);
    },2500);
    outgoing = abort;
    try {
      await accept(current, await post(current.queued.signed, AbortSignal.any([abort.signal, AbortSignal.timeout(35000)])));
    } catch {
      dispatch('recover').catch(()=>{});
    } finally {
      clearTimeout(timer);
      clearTimeout(retry);
      if (outgoing === abort) outgoing = null;
    }
  }
  async function recover(current) {
    if (checking) return;
    checking = true;
    try {
      const nonce = hex(crypto.getRandomValues(new Uint8Array(16)));
      const q = current.queued.body.split('!')[3];
      const id = hex(await crypto.subtle.digest('SHA-256', enc.encode(q)));
      const poll = `S1!${current.key}!${nonce}!receipt:${id}`;
      const proof = await post(await sign(current, poll), AbortSignal.timeout(3500));
      await accept(current, proof);
      if (!row.queued) outgoing?.abort();
    } finally {
      checking = false;
    }
  }
  async function dispatch(action) {
    const reviewed = selected;
    const work = await navigator.locks.request('shh-device', async () => {
      try { row = await transfer(); }
      catch { storageFailed(); return; }
      const enrolling = !row || row.pending;
      if (!row) {
        const [pin, token, baseline = '', ...extra] = pairing.split('.');
        if (extra.length) throw Error('Invalid invitation');
        if (baseline) bytes(baseline, 32);
        const invite = baseline ? token + '.' + baseline : token;
        if (!invite) throw Error('Pairing required');
        bytes(pin, 32);
        bytes(token, 24);
        const pair = await crypto.subtle.generateKey('Ed25519', false, ['sign','verify']);
        const key = hex(await crypto.subtle.exportKey('raw', pair.publicKey));
        // Persist before the host can consume the one-time invitation.
        try {
          await save({key, secret:pair.privateKey, pin, baseline, pending:true});
        } catch {
          storageFailed();
          return;
        }
        await refresh(invite);
        navigator.storage.persist().catch(()=>{});
      } else if (row.pending) {
        // Even if opened with the old fragment, only ask for status.
        pairing = '';
        await refresh();
      } else {
        pairing = '';
        row.snapshot = await verify(row.pin, row.signedSnapshot);
        if (row.proof) row.receipt = await verify(row.pin, row.proof);
      }
      if (action === 'approve' || action === 'deny') {
        // A second tab may have replaced the request while this tab was reading.
        if (!reviewed || reviewed !== selected || row.queued) return draw();
        const body = step(action);
        await save({queued:{body, signed:await sign(row, body), started:false}});
      }
      if (action === 'recover' && !row.queued) return;
      draw();
      if (row.queued) {
        // Once armed, a crash or network error cannot prove that the answer was not sent.
        if (row.queued.started === false && action !== 'status' && action !== 'recover') {
          if (!reachable) await refresh();
          await save({queued:{...row.queued, started:true}});
          return {send:row};
        }
        if (row.queued.started !== false && (!outgoing || action === 'recover' || action === 'status'))
          return {poll:row};
        return;
      }
      if (view !== 'question' && !enrolling) await refresh();
      draw();
    });
    if (work?.send) void answer(work.send);
    if (work?.poll) await recover(work.poll);
  }
  function failed() {
    if (row?.pending) {
      mount.innerHTML = step('pending');
    } else if (row?.snapshot) draw();
    else mount.textContent = 'Could not verify this device. Open a current pairing link from your computer.';
  }
  function home() {
    selected = seen = '';
    view = 'home';
    history.replaceState(null, '', location.pathname);
    dispatch('refresh').catch(failed);
  }
  mount.addEventListener('click', event => {
    const jump = event.target.closest('.picks a');
    if (jump) {
      event.preventDefault();
      const heading = document.getElementById(jump.hash.slice(1));
      heading.focus({preventScroll:true});
      heading.scrollIntoView();
      return;
    }
    const button = event.target.closest('button');
    const action = button?.dataset.action;
    if (!action) return;
    if (action === 'home') {
      if (history.state?.detail) history.back();
      else home();
      return;
    }
    if (action === 'question' || action === 'last') {
      seen = '';
      selected = button.dataset.request || '';
      view = action;
      history.pushState({detail:true}, '', '#request');
      window.scrollTo(0,0);
      draw();
    } else dispatch(action).catch(failed);
  });
  window.addEventListener('scroll', unlock, {passive:true});
  window.addEventListener('resize', unlock);
  window.visualViewport?.addEventListener('scroll', unlock, {passive:true});
  window.visualViewport?.addEventListener('resize', unlock);
  mount.addEventListener('focusin', () => requestAnimationFrame(unlock));
  window.addEventListener('popstate', home);
  window.addEventListener('offline', () => { reachable = false; });
  for (const event of ['online','focus'])
    window.addEventListener(event, () => dispatch('refresh').catch(failed));
  setInterval(() => {
    if (row?.queued && !outgoing && !checking) dispatch('refresh').catch(()=>{});
  }, 4000);
  await dispatch('pair').catch(failed);
}
