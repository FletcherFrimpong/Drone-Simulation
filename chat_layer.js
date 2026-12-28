// The command view's team chat and emergency (loaded after command.js, uses window.commandView):
// - a "Chat" tab in the right panel: the team's GeoChat (All Chat Rooms and direct messages), an unread count, and a
//   send box with a "To:" picker (everyone, or one person: a direct message only their phone gets). Enter sends.
// - an emergency beacon from a phone (state.alerts): a red banner across the screen with a Zoom button, and a pulsing
//   red ring on the map where they are, until they cancel it.
// - "Alert all" in the top bar: an emergency from Command to every phone (picture.py POST /alert), and Cancel alert.
// The chat, the people and the alert come from GET /team (picture.py through steer.py) every 2 seconds.
(() => {
  'use strict';
  const v = window.commandView;
  if (!v) return;
  const $ = id => document.getElementById(id);
  const esc = v.esc, ALL = 'All Chat Rooms', POLL = 2000;
  const el = (tag, props = {}, kids = []) => { const e = Object.assign(document.createElement(tag), props); kids.forEach(k => e.append(k)); return e; };
  const hm = t => new Date(t * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
  const chat = { lines: [], people: [], phones: [], alert: null, seen: +(localStorage.cmdChatSeen || 0), to: '', key: '' };

  document.head.append(el('style', { textContent: `
#chatPane{flex:1;display:flex;flex-direction:column;min-height:0;padding:0 12px 12px}
#chatPane[hidden],#sosBanner[hidden],#alertSheet[hidden]{display:none}
#chatLines{flex:1;overflow:auto;padding:2px 0 6px}
#chatLines .cl{padding:6px 2px;border-bottom:1px solid var(--line);cursor:pointer}
#chatLines .cl .who{display:flex;align-items:baseline;gap:6px;font-weight:700}
#chatLines .cl .who b{color:var(--c)}
#chatLines .cl .who time{margin-left:auto;color:var(--muted);font-size:10px;font-weight:500;font-variant-numeric:tabular-nums}
#chatLines .cl .dm{font-size:9px;letter-spacing:.08em;color:var(--amber);border:1px solid rgba(255,157,59,.4);border-radius:5px;padding:0 4px}
#chatLines .cl p{margin:3px 0 0;line-height:1.4;word-wrap:break-word}
#chatLines .cl.mine p{color:#cfeeea}
#chatForm{display:flex;flex-direction:column;gap:6px;border-top:1px solid var(--line);padding-top:8px}
#chatForm .row2 select,#chatForm input{background:rgba(255,255,255,.06);border:1px solid var(--line);border-radius:8px;color:var(--ink);padding:6px 8px;font:inherit}
#chatForm .row2 select{flex:1;min-width:0}
#chatForm input{flex:1;min-width:0;outline:none}
#chatForm input:focus{border-color:rgba(56,225,208,.5)}
#tabs .badge{display:inline-block;min-width:16px;margin-left:4px;padding:0 4px;border-radius:8px;background:var(--teal);color:#02211e;font-size:9.5px;line-height:16px}
#tabs .badge:empty{display:none}
#tabs button.chat-on{background:rgba(56,225,208,.16);color:var(--teal);border-color:rgba(56,225,208,.35)}
#sosBanner{position:fixed;left:12px;right:12px;top:72px;z-index:7;padding:8px 14px;border-radius:12px;background:rgba(200,20,20,.92);
  border:1px solid #ff8080;color:#fff;box-shadow:0 0 0 0 rgba(255,77,77,.5);animation:sosb 1.1s ease-in-out infinite alternate}
#sosBanner .al{display:flex;align-items:center;gap:10px;padding:3px 0;font-weight:700}
#sosBanner .al strong{letter-spacing:.14em;font-size:11px}
#sosBanner .al span{flex:1}
#sosBanner button{background:#fff;color:#a00;border:0;font-weight:800}
#sosBanner button.ghost{background:transparent;color:#fff;border:1px solid rgba(255,255,255,.5)}
body.sos-on #left,body.sos-on #right{top:calc(84px + var(--sosh,40px))}
@keyframes sosb{to{box-shadow:0 0 0 10px rgba(255,77,77,0)}}
.sosring{position:absolute;transform:translate(-50%,-50%);width:26px;height:26px;border-radius:50%;background:#ff2b2b;border:3px solid #fff;
  box-shadow:0 0 18px #ff2b2b;pointer-events:auto;cursor:pointer}
.sosring:before,.sosring:after{content:"";position:absolute;inset:-14px;border-radius:50%;border:3px solid #ff2b2b;animation:sosping 1.4s infinite}
.sosring:after{animation-delay:.7s}
.sosring b{position:absolute;left:30px;top:-2px;white-space:nowrap;background:rgba(160,0,0,.9);border-radius:6px;padding:2px 7px;font-size:11px;color:#fff}
@keyframes sosping{0%{transform:scale(.5);opacity:1}100%{transform:scale(2.6);opacity:0}}
#alertAll{background:rgba(255,77,77,.2);color:#ffb0b0;border-color:rgba(255,77,77,.45);font-weight:800}
#alertAll.on{background:var(--bad);color:#fff;animation:sos 1s ease-in-out infinite alternate}
#alertSheet{position:fixed;left:50%;top:120px;transform:translateX(-50%);width:400px;max-width:calc(100vw - 24px);padding:16px;z-index:10;border-color:rgba(255,77,77,.5)}
#alertSheet h2{color:#ff8080}
#alertSheet input{width:100%;background:rgba(255,255,255,.06);border:1px solid var(--line);border-radius:8px;color:var(--ink);padding:8px 9px;font:inherit;margin:8px 0 4px}
#alertSheet button.red{background:var(--bad);color:#fff;border-color:transparent}
` }));

  // ---- the Chat tab and its pane, beside command.js's Finds and Timeline (its own button: command.js's data-tab
  // buttons fill #list; this one swaps #list for the chat pane, and command.js keeps v.tab = 'chat' meanwhile)
  const badge = el('span', { className: 'badge' });
  const tab = el('button', { type: 'button', title: 'The team\'s GeoChat on iTAK / ATAK' }, ['Chat', badge]);
  $('tabs').append(tab);
  const lines = el('div', { id: 'chatLines' });
  const toPick = el('select', { title: 'Everyone, or one person (a direct message only their phone gets)' });
  const input = el('input', { placeholder: 'Message (Enter sends)', maxLength: 300, autocomplete: 'off', spellcheck: false });
  const send = el('button', { type: 'submit', className: 'go', textContent: 'Send' });
  const toRow = el('div', { className: 'row2' }, [el('label', { className: 'sub', textContent: 'To:' }), toPick]);
  const form = el('form', { id: 'chatForm' }, [toRow, el('div', { className: 'row2' }, [input, send])]);
  const pane = el('div', { id: 'chatPane', hidden: true }, [lines, form]);
  $('list').after(pane);

  const open = () => v.tab === 'chat';
  function sync() {                       // the pane shows while v.tab is 'chat'; command.js may change v.tab itself
    const on = open();
    if (pane.hidden === on) {
      pane.hidden = !on;
      $('list').hidden = on;
      if (on) { draw(true); lines.scrollTop = lines.scrollHeight; }
    }
    tab.classList.toggle('chat-on', on);
    if (on) document.querySelectorAll('#tabs button[data-tab]').forEach(b => b.classList.remove('on'));
  }
  tab.addEventListener('click', () => { v.tab = 'chat'; sync(); });
  setInterval(sync, 200);

  // keys typed here are words: stop them reaching anything listening on the page
  ['keydown', 'keyup', 'keypress'].forEach(k => form.addEventListener(k, e => e.stopPropagation()));
  input.addEventListener('keydown', e => { if (e.key === 'Escape') input.blur(); });
  toPick.addEventListener('change', () => { chat.to = toPick.value; });
  form.addEventListener('submit', async e => {
    e.preventDefault();
    const text = input.value.trim();
    if (!text) return;
    const who = chat.to && everyone().find(p => p.uid === chat.to);
    if (chat.to && !who) return v.toast('That person is no longer connected: choose again');
    send.disabled = true;
    try {
      const r = await fetch('/team/chat', { method: 'POST', headers: { 'Content-Type': 'application/json' },
                                            body: JSON.stringify({ text, ...(who ? { to: { uid: who.uid, callsign: who.callsign } } : {}) }) });
      const d = r.ok ? await r.json() : { error: `the cockpit said ${r.status}` };
      if (d.error) v.toast(`Not sent: ${d.error}`);
      else { input.value = ''; if (d.said) v.toast(d.said); poll(); }       // "confirm 2" / "look 2": what the drone side did
    } catch (x) { v.toast('Not sent: the cockpit did not answer'); }
    send.disabled = false;
    input.focus();
  });
  lines.addEventListener('click', e => {          // click a line: reply to that person directly
    const l = e.target.closest('[data-uid]');
    if (!l || !everyone().some(p => p.uid === l.dataset.uid)) return;
    chat.to = l.dataset.uid;
    pickers();
    input.focus();
  });

  // everyone who can be messaged: the people on the map, and phones connected without a position yet
  function everyone() {
    const seen = new Map();
    for (const p of [...chat.people, ...chat.phones]) if (p.uid && !seen.has(p.uid)) seen.set(p.uid, { uid: p.uid, callsign: p.callsign || p.uid, colour: p.colour });
    return [...seen.values()].sort((a, b) => a.callsign.localeCompare(b.callsign));
  }
  function pickers() {
    const all = everyone();
    if (chat.to && !all.some(p => p.uid === chat.to)) chat.to = '';
    const html = `<option value="">Everyone (All Chat Rooms)</option>` + all.map(p => `<option value="${esc(p.uid)}">${esc(p.callsign)} (direct)</option>`).join('');
    if (html !== pickers.html) { pickers.html = html; toPick.innerHTML = html; }
    toPick.value = chat.to;
  }
  function colourOf(c) {
    if (c.mine) return 'var(--teal)';
    const p = everyone().find(x => x.uid === c.from_uid);
    if (p && p.colour) return p.colour;
    let h = 0;
    for (const ch of String(c.from_uid || c.from)) h = (h * 31 + ch.charCodeAt(0)) >>> 0;
    return `hsl(${h % 360} 80% 65%)`;
  }
  function draw(force) {
    const unread = chat.lines.filter(c => !c.mine && c.time > chat.seen).length;
    if (open()) {
      const last = chat.lines.length ? chat.lines[chat.lines.length - 1].time : 0;
      if (last > chat.seen) { chat.seen = last; localStorage.cmdChatSeen = String(last); }
      badge.textContent = '';
    } else badge.textContent = unread ? String(unread) : '';
    pickers();
    const key = chat.lines.map(c => c.id).join(',') + '|' + everyone().map(p => p.uid + p.colour).join(',');
    if (!force && key === chat.key) return;
    chat.key = key;
    const atBottom = lines.scrollHeight - lines.scrollTop - lines.clientHeight < 30;
    lines.innerHTML = chat.lines.length ? chat.lines.map(c => {
      const direct = c.room && c.room !== ALL;
      return `<div class="cl${c.mine ? ' mine' : ''}" data-uid="${esc(c.mine ? (c.to_uid || '') : c.from_uid)}" style="--c:${esc(colourOf(c))}">
        <div class="who"><b>${esc(c.from)}</b>${direct ? `<span class="dm">DIRECT → ${esc(c.room)}</span>` : ''}<time>${hm(c.time)}</time></div>
        <p>${esc(c.text)}</p></div>`;
    }).join('') : '<p class="muted" style="margin:8px 2px">No messages yet. Lines sent here go to every phone, or to the one person chosen in To:.</p>';
    if (atBottom || force) lines.scrollTop = lines.scrollHeight;
  }

  // ---- emergency beacons from phones: the banner and a pulsing ring on the map, until each is cancelled
  const banner = el('div', { id: 'sosBanner', hidden: true });
  document.body.append(banner);
  const rings = new Map();            // alert key -> {html, el}
  let hiddenFor = '';                 // the alerts the operator hid the banner for (a new one shows it again)
  const keyOf = a => a.phone || a.who;
  function alerts(s) {
    const list = (s.alerts || []).filter(a => !a.cancel);
    const ids = list.map(keyOf).sort().join(',');
    banner.hidden = !list.length || ids === hiddenFor;
    document.body.classList.toggle('sos-on', !banner.hidden);
    if (!banner.hidden) {
      const html = list.map(a => `<div class="al"><strong>EMERGENCY</strong><span>${esc(a.who)} · ${esc(a.kind)}${a.time ? ` · ${hm(a.time)}` : ''}${a.lat == null ? ' · position not sent' : ''}</span>
        ${a.lat != null ? `<button data-sos-zoom="${esc(keyOf(a))}">Zoom</button>` : ''}</div>`).join('')
        + '<div class="al" style="justify-content:flex-end"><span class="sub" style="color:#ffd6d6">Shown until they cancel it on their phone.</span><button class="ghost" data-sos-hide>Hide</button></div>';
      if (html !== alerts.html) { alerts.html = html; banner.innerHTML = html; }
      document.body.style.setProperty('--sosh', `${banner.offsetHeight}px`);
    }
    if (!v.Html) return;              // no map: the banner is enough
    const live = new Set();
    for (const a of list) {
      if (a.lat == null || a.lon == null) continue;
      const k = keyOf(a);
      live.add(k);
      let r = rings.get(k);
      if (!r) {
        const e = el('div', { className: 'sosring', title: `${a.who}: ${a.kind}` });
        e.addEventListener('click', () => v.goTo(a.lat, a.lon, 19));
        r = { el: e, html: new v.Html(e) };
        rings.set(k, r);
      }
      r.el.innerHTML = `<b>SOS · ${esc(a.who)}</b>`;
      r.html.move({ lat: a.lat, lng: a.lon });
    }
    for (const [k, r] of rings) if (!live.has(k)) { r.html.setMap(null); rings.delete(k); }
  }
  banner.addEventListener('click', e => {
    const z = e.target.closest('[data-sos-zoom]');
    if (z) {
      const a = (v.last?.alerts || []).find(x => keyOf(x) === z.dataset.sosZoom);
      if (a) { v.follow = false; v.goTo(a.lat, a.lon, 19); }
      return;
    }
    if (e.target.closest('[data-sos-hide]')) {
      hiddenFor = (v.last?.alerts || []).filter(a => !a.cancel).map(keyOf).sort().join(',');
      alerts(v.last || {});
    }
  });
  v.onState(s => alerts(s));

  // ---- "Alert all": an emergency from Command to every phone, and calling it off
  const alertBtn = el('button', { id: 'alertAll', type: 'button', title: 'Send an emergency alert to every phone' }, ['Alert all']);
  $('draw').before(alertBtn);
  const said = el('input', { maxLength: 300, placeholder: 'What should everyone know? (optional)' });
  const goAlert = el('button', { type: 'button', className: 'red', textContent: 'Send to every phone' });
  const stopAlert = el('button', { type: 'button', textContent: 'Do not send' });
  const sheet = el('div', { id: 'alertSheet', className: 'glass', hidden: true }, [
    el('h2', { textContent: 'EMERGENCY TO EVERY PHONE' }),
    el('p', { className: 'sub', textContent: 'Every iTAK / ATAK phone gets a 911 Alert from "Command" at the command post, and the message in chat. It stays on until you cancel it.' }),
    said, el('div', { className: 'btns', style: 'margin-top:10px' }, [goAlert, el('span', { style: 'flex:1' }), stopAlert])]);
  document.body.append(sheet);
  ['keydown', 'keyup', 'keypress'].forEach(k => sheet.addEventListener(k, e => e.stopPropagation()));
  said.addEventListener('keydown', e => { if (e.key === 'Enter') goAlert.click(); if (e.key === 'Escape') stopAlert.click(); });
  stopAlert.addEventListener('click', () => { sheet.hidden = true; });
  async function postAlert(kind, text) {
    try {
      const r = await fetch('/command/alert', { method: 'POST', headers: { 'Content-Type': 'application/json' },
                                                body: JSON.stringify({ kind, text, by: v.by() }) });
      const d = r.ok ? await r.json() : { error: `the cockpit said ${r.status}` };
      v.toast(d.error ? `Not sent: ${d.error}` : (kind === 'cancel' ? 'Alert cancelled on every phone' : 'Alert sent to every phone'));
      return !d.error;
    } catch (x) { v.toast('Not sent: the cockpit did not answer'); return false; }
  }
  goAlert.addEventListener('click', async () => {
    goAlert.disabled = true;
    if (await postAlert('911', said.value.trim())) { sheet.hidden = true; said.value = ''; }
    goAlert.disabled = false;
    poll();
  });
  alertBtn.addEventListener('click', async () => {
    if (chat.alert) {
      if (!confirm('Cancel the alert on every phone?')) return;
      await postAlert('cancel', '');
      return poll();
    }
    sheet.hidden = false;
    said.focus();
  });
  function alertButton() {
    alertBtn.classList.toggle('on', !!chat.alert);
    alertBtn.textContent = chat.alert ? 'Cancel alert' : 'Alert all';
    alertBtn.title = chat.alert ? `Alert on since ${hm(chat.alert.time)} (${chat.alert.by}): call it off on every phone` : 'Send an emergency alert to every phone';
  }

  // ---- GET /team: the chat, the people (with and without a position) and the command view's alert
  let asking = false;
  function poll() {
    if (asking) return;
    asking = true;
    fetch('/team').then(r => r.ok ? r.json() : Promise.reject(r.status)).then(d => {
      chat.lines = d.chat || [];
      chat.people = d.people || [];
      chat.phones = d.phones || [];
      chat.alert = d.command_alert || null;
      alertButton();
      draw();
    }).catch(() => {}).finally(() => { asking = false; });
  }
  poll();
  setInterval(poll, POLL);
})();
