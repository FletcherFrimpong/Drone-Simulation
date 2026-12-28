// Scan to watch (tak_join.py): an INVITE pill beside SOUND / HOLD opens a small dark sheet: a name, "Make QR", then
// a big QR the newcomer scans with their iPhone's own camera, its countdown, and the people invited so far with a
// Remove button. The QR is a one-time link to their iTAK package on this Mac's port 8097 (served by picture.py).
// steer.py passes POST /join/invite, POST /join/revoke and GET /join/people to picture.py. Closed, it is one pill.
(() => {
  'use strict';
  const el = (tag, props = {}, kids = []) => { const e = Object.assign(document.createElement(tag), props); e.append(...kids); return e; };
  const left = s => s <= 0 ? 'expired' : s < 60 ? `${Math.ceil(s)} s left` : `${Math.floor(s / 60)}:${String(Math.floor(s % 60)).padStart(2, '0')} left`;
  const join = { open: false, made: null, people: [] };
  window.joinLayer = join;                           // for poking at from the console

  document.head.append(el('style', { textContent: `
#join{position:absolute;right:14px;top:56px;z-index:7;width:260px;font:11px Inter,-apple-system,sans-serif;color:#f2f2f3;background:rgba(17,17,19,.96);backdrop-filter:blur(10px);-webkit-backdrop-filter:blur(10px);border:1px solid #2a2a2e;border-radius:14px;padding:12px;display:flex;flex-direction:column;gap:9px}
#join[hidden],body.film #join{display:none}
#join small{font-size:7.5px;letter-spacing:.14em;color:#77777d}
#join form{display:flex;gap:6px;margin:0}
#join input{flex:1;min-width:0;background:#1b1b1d;border:1px solid #2c2c30;border-radius:9px;padding:8px 9px;color:#f2f2f3;font:11px Inter,-apple-system,sans-serif;outline:none}
#join input:focus{border-color:#5ee1ff}
#join button{background:#5ee1ff;color:#06222a;border:0;border-radius:9px;padding:0 11px;font:800 9.5px Inter,-apple-system,sans-serif;letter-spacing:.06em;cursor:pointer}
#join button:disabled{opacity:.4}
#join .qr{background:#fff;border-radius:10px;padding:8px;display:grid;place-items:center}
#join .qr img{width:100%;max-width:236px;display:block}
#join .cd{display:flex;justify-content:space-between;color:#d9d9dc;font-weight:600}
#join .cd span{color:#8b8b90;font-weight:500}
#join .role{color:#8b8b90;line-height:1.4}
#join .err{color:#ffb02e;font-size:9.5px;line-height:1.35}
#join .jp{display:flex;align-items:center;gap:7px;padding:2px 0}
#join .jp b{font-weight:600;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
#join .jp span{margin-left:auto;color:#8b8b90;font-size:9.5px;white-space:nowrap}
#join .jp button{background:#2c2c2f;color:#ff8a80;padding:4px 8px;font-size:8.5px}
#join .none{color:#66666c}
#topr #joinpill.on{background:#5ee1ff;color:#06222a}` }));

  const pill = el('div', { className: 'tap', id: 'joinpill', textContent: 'INVITE', title: 'Scan to watch: invite a viewer with a QR code' });
  const name = el('input', { placeholder: 'Their name or callsign', maxLength: 32, autocomplete: 'off', spellcheck: false });
  const make = el('button', { type: 'submit', textContent: 'MAKE QR' });
  const err = el('div', { className: 'err', hidden: true });
  const qrImg = el('img', { alt: 'QR code to scan with the iPhone camera' });
  const qr = el('div', { className: 'qr', hidden: true }, [qrImg]);
  const who = el('b'), count = el('span');
  const cd = el('div', { className: 'cd', hidden: true }, [who, count]);
  const role = el('div', { className: 'role', textContent: "Viewer: can watch and chat, can't task the drone" });
  const list = el('div');
  const sheet = el('div', { id: 'join', hidden: true }, [
    el('small', { textContent: 'SCAN TO WATCH' }), el('form', {}, [name, make]), err, qr, cd, role,
    el('small', { textContent: 'INVITED' }), list]);
  const topr = document.getElementById('topr');
  if (topr) topr.prepend(pill); else document.body.append(pill);
  (document.getElementById('video') || document.body).append(sheet);

  const show = open => {
    join.open = open; sheet.hidden = !open; pill.classList.toggle('on', open);
    if (open) { refresh(); name.focus(); }
  };
  pill.onclick = () => show(!join.open);
  // keys typed here are a name, not flight commands: steer_page.js listens on window
  ['keydown', 'keyup', 'keypress'].forEach(k => sheet.addEventListener(k, e => { if (e.target === name) e.stopPropagation(); }));
  name.addEventListener('keydown', e => { if (e.key === 'Escape') show(false); });

  const say = text => { err.textContent = text || ''; err.hidden = !text; };
  const post = (path, body) => fetch(path, { method: 'POST', body: JSON.stringify(body) })
    .then(r => r.json().catch(() => ({ error: `the cockpit said ${r.status}` })).then(j => (r.ok && !j.error) ? j : Promise.reject(new Error(j.error || `the cockpit said ${r.status}`))));

  sheet.querySelector('form').onsubmit = e => {
    e.preventDefault();
    const n = name.value.trim();
    if (!n) return;
    make.disabled = true; say('');
    const go = replace => post('/join/invite', { name: n, ...(replace ? { replace: true } : {}) });
    go(false)
      .catch(x => /already has a certificate/.test(x.message) && confirm(`${n} already has a certificate. Make a new one? Their old package stops being the newest, but still works until removed.`)
        ? go(true) : Promise.reject(x))
      .then(j => { join.made = j; qrImg.src = j.qr; who.textContent = j.name; name.value = ''; say(j.note || ''); draw(); refresh(); })
      .catch(x => say(`No QR: ${x.message}`))
      .finally(() => { make.disabled = false; });
  };

  function draw() {
    const m = join.made, gone = m && Date.now() / 1000 > m.expires;
    const used = m && join.people.some(p => p.name === m.name && p.state === 'used');    // a new invite for a name replaces its old link
    qr.hidden = cd.hidden = !m;
    if (m) {
      qr.style.opacity = gone || used ? '.15' : '1';
      count.textContent = used ? 'used' : left(m.expires - Date.now() / 1000);
    }
    list.replaceChildren(...(join.people.length ? join.people.map(p => {
      const rm = el('button', { type: 'button', textContent: 'REMOVE', title: `Cut ${p.name} off: certs/revoked.txt` });
      rm.onclick = () => {
        if (!confirm(`Remove ${p.name}? Their phone is disconnected now and can't connect again.`)) return;
        rm.disabled = true;
        post('/join/revoke', { name: p.name })
          .then(() => { if (join.made && join.made.name === p.name) join.made = null; refresh(); })
          .catch(x => { say(`Not removed: ${x.message}`); rm.disabled = false; });
      };
      const state = p.state === 'open' ? left(p.expires - Date.now() / 1000) : p.state;
      return el('div', { className: 'jp' }, [el('b', { textContent: p.name }), el('span', { textContent: state }), rm]);
    }) : [el('div', { className: 'none', textContent: 'Nobody yet' })]));
  }

  function refresh() {
    fetch('/join/people').then(r => r.json()).then(j => {
      join.people = j.people || [];
      if (j.error) say(j.error);
      draw();
    }).catch(() => {});
  }
  setInterval(() => { if (join.open) draw(); }, 1000);          // the countdown
  setInterval(() => { if (join.open) refresh(); }, 4000);        // a scan turns "open" into "used"
})();
