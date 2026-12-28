// The team on the cockpit: everyone connected with iTAK / ATAK (from picture.py, through steer.py's GET /team), drawn
// on the small map and as pins in Google's 3D city, with the team's GeoChat and a line to send back to them.
// Loaded after steer_page.js, whose top-level `real` (the 3D map), `small` (the 2D map), `mapZoom` (metres across the
// small map) and `lastTel` (the drone's latest readings) it reads. With nobody connected it shows nothing at all.
(() => {
  'use strict';
  const POLL = 2000;                                 // ms between asks for the team
  const OLD = 60;                                    // seconds: a person not heard from for this long is drawn faded
  // steer_page.js's top-level let/const are shared by every classic script on the page (not window properties)
  /* global real, mapZoom, lastTel */
  const got = { real: () => typeof real !== 'undefined' ? real : undefined, mapZoom: () => typeof mapZoom !== 'undefined' ? mapZoom : undefined,
    lastTel: () => typeof lastTel !== 'undefined' ? lastTel : undefined };
  const g = name => got[name]();
  const el = (tag, props = {}, kids = []) => { const e = Object.assign(document.createElement(tag), props); e.append(...kids); return e; };
  const escHtml = s => String(s == null ? '' : s).replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const ago = s => s == null ? '' : s < 60 ? `${Math.round(s)} s` : s < 3600 ? `${Math.round(s / 60)} min` : `${Math.round(s / 3600)} h`;
  const team = { people: [], chat: [], ok: false, open: localStorage.teamOpen === '1', seen: +(localStorage.teamSeen || 0), pins: new Map(), lib: null, pinLib: null };
  window.teamLayer = team;                           // for poking at from the console

  // ---- styles, in the cockpit's own dark look
  document.head.append(el('style', { textContent: `
#team{position:absolute;right:14px;top:56px;z-index:6;width:232px;font:11px Inter,-apple-system,sans-serif;color:#f2f2f3}
#team[hidden],body.film #team{display:none}
#sos{position:absolute;left:50%;top:14px;transform:translateX(-50%);z-index:8;background:#c62828;color:#fff;border-radius:10px;padding:8px 14px;font:800 11px Inter,-apple-system,sans-serif;letter-spacing:.06em;box-shadow:0 0 0 3px rgba(198,40,40,.35);animation:sos 1s ease-in-out infinite alternate}
#sos[hidden],body.film #sos{display:none}@keyframes sos{to{box-shadow:0 0 0 8px rgba(198,40,40,.12)}}
#team .th{display:flex;align-items:center;gap:8px;background:#111;border-radius:8px;height:32px;padding:0 11px;font-weight:600;cursor:pointer;user-select:none;-webkit-user-select:none;margin-left:auto;width:max-content}
#team .th i{display:flex}#team .th i b{width:8px;height:8px;border-radius:50%;margin-left:-3px;border:1.5px solid #111}
#team .th em{font-style:normal;background:#5ee1ff;color:#06222a;border-radius:8px;padding:1px 6px;font-size:9.5px;font-weight:800}
#team .tb{margin-top:6px;background:rgba(17,17,19,.93);backdrop-filter:blur(10px);-webkit-backdrop-filter:blur(10px);border:1px solid #2a2a2e;border-radius:14px;padding:10px 10px 8px;display:flex;flex-direction:column;gap:8px}
#team .tb[hidden]{display:none}
#team small{font-size:7.5px;letter-spacing:.14em;color:#77777d}
#team .tp{display:flex;align-items:center;gap:7px;padding:3px 0}
#team .tp.old{opacity:.45}
#team .tp i{width:18px;height:18px;border-radius:50%;flex:none;display:grid;place-items:center;font:800 7px Inter,-apple-system,sans-serif;color:#111;border:1.5px solid #fff}
#team .tp b{font-weight:600;font-size:11px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
#team .tp span{margin-left:auto;color:#8b8b90;font-size:9.5px;white-space:nowrap}
#team .tc{max-height:150px;overflow:auto;display:flex;flex-direction:column;gap:5px;padding-right:2px}
#team .tc p{margin:0;line-height:1.35;color:#d9d9dc;word-wrap:break-word}
#team .tc p b{color:#fff;font-weight:700;margin-right:5px}#team .tc p.mine b{color:#5ee1ff}
#team .tc p u{text-decoration:none;color:#66666c;font-size:9px;margin-left:4px}
#team .tc .none{color:#66666c}
#team form{display:flex;gap:6px;margin:0}
#team input{flex:1;min-width:0;background:#1b1b1d;border:1px solid #2c2c30;border-radius:9px;padding:7px 9px;color:#f2f2f3;font:11px Inter,-apple-system,sans-serif;outline:none}
#team input:focus{border-color:#5ee1ff}
#team button{background:#2c2c2f;color:#fff;border:0;border-radius:9px;padding:0 10px;font:700 9px Inter,-apple-system,sans-serif;letter-spacing:.08em}
#team button:disabled{opacity:.4}
#team .err{color:#ffb02e;font-size:9.5px}` }));

  // ---- the panel: a pill with the team's colours and any unread lines; opens to the people and the chat
  const head = el('div', { className: 'th tap', title: 'The team on iTAK / ATAK' });
  const people = el('div'), chat = el('div', { className: 'tc' }), err = el('div', { className: 'err', hidden: true });
  const input = el('input', { placeholder: 'Message the team (All Chat Rooms)', maxLength: 300, autocomplete: 'off', spellcheck: false });
  const send = el('button', { type: 'submit', textContent: 'SEND' });
  const form = el('form', {}, [input, send]);
  const body = el('div', { className: 'tb', hidden: !team.open }, [el('small', { textContent: 'TEAM' }), people, el('small', { textContent: 'CHAT' }), chat, form, err]);
  const panel = el('div', { id: 'team', hidden: true }, [head, body]);
  (document.getElementById('video') || document.body).append(panel);
  head.onclick = () => {
    team.open = !team.open; localStorage.teamOpen = team.open ? '1' : '0'; body.hidden = !team.open;
    if (team.open) markRead();
    drawPanel();
  };
  // keys typed here are words, not flight commands: steer_page.js listens on window, so they stop at the panel
  ['keydown', 'keyup', 'keypress'].forEach(k => panel.addEventListener(k, e => { if (e.target === input) e.stopPropagation(); }));
  input.addEventListener('keydown', e => { if (e.key === 'Escape') input.blur(); });
  form.onsubmit = e => {
    e.preventDefault();
    const text = input.value.trim();
    if (!text) return;
    send.disabled = true; err.hidden = true;
    fetch('/team/chat', { method: 'POST', body: JSON.stringify({ text }) })
      .then(r => r.ok ? r.json() : Promise.reject(new Error(`the cockpit said ${r.status}`)))
      .then(j => { if (j.error) throw new Error(j.error); input.value = ''; poll(); })
      .catch(x => { err.textContent = `Not sent: ${x.message}`; err.hidden = false; })
      .finally(() => { send.disabled = false; });
  };
  const markRead = () => { const last = team.chat.length ? team.chat[team.chat.length - 1].time : 0; team.seen = Math.max(team.seen, last); localStorage.teamSeen = team.seen; };

  function drawPanel() {
    panel.hidden = !(team.people.length || team.chat.length);
    if (panel.hidden) return;
    const unread = team.chat.filter(c => !c.mine && c.time > team.seen).length;
    const dots = [...new Set(team.people.map(p => p.colour))].slice(0, 5).map(c => `<b style="background:${escHtml(c)}"></b>`).join('');
    head.innerHTML = `<i>${dots}</i>TEAM · ${team.people.length}${unread && !team.open ? `<em>${unread}</em>` : ''}`;
    if (!team.open) return;
    people.innerHTML = team.people.length ? team.people.map(p =>
      `<div class="tp${p.age > OLD ? ' old' : ''}" title="${escHtml([p.role, p.team, p.device].filter(Boolean).join(' · '))}">` +
      `<i style="background:${escHtml(p.colour)}">${escHtml(p.letters)}</i><b>${escHtml(p.callsign)}</b>` +
      `<span>${escHtml(p.role)}${p.battery != null ? ` · ${p.battery}%` : ''} · ${ago(p.age)}</span></div>`).join('')
      : '<div class="tc"><p class="none">Nobody connected</p></div>';
    const atBottom = chat.scrollHeight - chat.scrollTop - chat.clientHeight < 20;
    chat.innerHTML = team.chat.length ? team.chat.map(c => {
      const t = new Date(c.time * 1000), hm = `${String(t.getHours()).padStart(2, '0')}:${String(t.getMinutes()).padStart(2, '0')}`;
      const room = c.room && c.room !== 'All Chat Rooms' ? ` [${escHtml(c.room)}]` : '';
      return `<p class="${c.mine ? 'mine' : ''}"><b>${escHtml(c.from)}${room}</b>${escHtml(c.text)}<u>${hm}</u></p>`;
    }).join('') : '<p class="none">No messages yet</p>';
    if (atBottom) chat.scrollTop = chat.scrollHeight;
    markRead();
  }

  // ---- the small map: a canvas of our own over steer_page.js's #mapc, drawn with the same scale (mapZoom metres
  // across the shorter side, north up, the drone in the middle). drawMap() clears #mapc every reading, so the team has
  // its own canvas, redrawn a few times a second from the drone's latest position
  const box = document.getElementById('map'), canvas = el('canvas', { id: 'teamc' });
  if (box) box.insertBefore(canvas, document.getElementById('maplbl'));
  function drawSmall() {
    const t = g('lastTel'), span = g('mapZoom') || 260;
    if (!box || !canvas.clientWidth) return;
    const w = canvas.width = canvas.clientWidth * 2, h = canvas.height = canvas.clientHeight * 2, x = canvas.getContext('2d');
    if (!t || t.lat == null || !team.people.length) return;
    const k = Math.min(w, h) / span, mLon = 111320 * Math.cos(t.lat * Math.PI / 180);
    for (const p of team.people) {
      let a = w / 2 + (p.lon - t.lon) * mLon * k, b = h / 2 - (p.lat - t.lat) * 111320 * k;
      const off = a < 14 || b < 14 || a > w - 14 || b > h - 14;
      if (off) {                                      // beyond the edge: a small arrow at the edge, pointing at them
        const dx = a - w / 2, dy = b - h / 2, s = Math.min((w / 2 - 16) / Math.abs(dx || 1e-9), (h / 2 - 16) / Math.abs(dy || 1e-9));
        a = w / 2 + dx * s; b = h / 2 + dy * s;
        x.save(); x.translate(a, b); x.rotate(Math.atan2(dy, dx));
        x.globalAlpha = p.age > OLD ? 0.4 : 0.95; x.fillStyle = p.colour; x.strokeStyle = '#000'; x.lineWidth = 2;
        x.beginPath(); x.moveTo(12, 0); x.lineTo(-6, -8); x.lineTo(-6, 8); x.closePath(); x.fill(); x.stroke(); x.restore();
        continue;
      }
      x.globalAlpha = p.age > OLD ? 0.45 : 1;
      x.fillStyle = p.colour; x.strokeStyle = '#fff'; x.lineWidth = 3;
      x.beginPath(); x.arc(a, b, 11, 0, 7); x.fill(); x.stroke();
      if (p.letters) { x.fillStyle = '#111'; x.font = 'bold 11px -apple-system,sans-serif'; x.textAlign = 'center'; x.textBaseline = 'middle'; x.fillText(p.letters, a, b + 1); }
      x.font = '600 17px -apple-system,sans-serif'; x.textAlign = 'left'; x.textBaseline = 'middle';
      x.lineWidth = 4; x.strokeStyle = 'rgba(0,0,0,.75)'; x.strokeText(p.callsign, a + 16, b);
      x.fillStyle = '#fff'; x.fillText(p.callsign, a + 16, b);
    }
    x.globalAlpha = 1;
  }
  setInterval(drawSmall, 250);

  // ---- the 3D city: one Marker3DElement per person, standing on the ground, in their team colour. Google's map
  // redraws for every change, so a pin is only touched when it has really moved (about a metre) or changed
  const want3d = async () => {
    const real = g('real');
    if (!real || !real.map || !window.google || !google.maps || !google.maps.importLibrary) return null;
    if (!team.lib) {
      team.lib = await google.maps.importLibrary('maps3d');
      try { team.pinLib = await google.maps.importLibrary('marker'); } catch (e) { team.pinLib = null; }
    }
    return real.map;
  };
  async function drawPins() {
    let map;
    try { map = await want3d(); } catch (e) { return; }
    if (!map || !team.lib.Marker3DElement) return;
    const here = new Set();
    for (const p of team.people) {
      here.add(p.uid);
      const key = `${p.callsign}|${p.colour}|${p.letters}|${p.age > OLD}`;
      let pin = team.pins.get(p.uid);
      if (pin && pin._key !== key) { pin.remove(); team.pins.delete(p.uid); pin = null; }
      if (!pin) {
        const ground = team.lib.AltitudeMode ? team.lib.AltitudeMode.RELATIVE_TO_GROUND : 'RELATIVE_TO_GROUND';
        pin = new team.lib.Marker3DElement({ position: { lat: p.lat, lng: p.lon, altitude: 3 }, altitudeMode: ground, extruded: true, label: p.callsign });
        if (team.pinLib && team.pinLib.PinElement) {
          try {
            pin.append(new team.pinLib.PinElement({ background: p.colour, borderColor: p.age > OLD ? '#777' : '#ffffff', glyphColor: '#111', glyph: p.letters || '', scale: 1.1 }));
          } catch (e) { /* an older map: the plain red pin, still labelled with the callsign */ }
        }
        pin._key = key; pin._at = '';
        team.pins.set(p.uid, pin);
        map.append(pin);
      }
      const at = `${p.lat.toFixed(5)},${p.lon.toFixed(5)}`;        // 5 decimals: about a metre
      if (pin._at !== at) { pin._at = at; pin.position = { lat: p.lat, lng: p.lon, altitude: 3 }; }
    }
    for (const [uid, pin] of team.pins) if (!here.has(uid)) { pin.remove(); team.pins.delete(uid); }
  }

  // ---- a team member's emergency beacon (picture.py's "alerts"): a red banner over the view until they cancel it
  function drawAlerts(alerts) {
    let sos = document.getElementById('sos');
    if (!sos) {
      const view = document.getElementById('video');
      if (!view) return;
      sos = el('div', { id: 'sos', hidden: true });
      view.append(sos);
    }
    sos.hidden = !alerts.length;
    sos.textContent = alerts.map(a => `${a.kind}: ${a.who}` + (Number.isFinite(a.lat) ? ` (${a.lat.toFixed(5)}, ${a.lon.toFixed(5)})` : '')).join(' · ');
  }

  // ---- ask for the team every 2 s; one question at a time
  let asking = false;
  function poll() {
    if (asking) return;
    asking = true;
    fetch('/team').then(r => r.ok ? r.json() : Promise.reject(r.status)).then(d => {
      team.ok = true;
      team.people = (d.people || []).filter(p => Number.isFinite(p.lat) && Number.isFinite(p.lon));
      team.chat = d.chat || [];
      drawAlerts(d.alerts || []);
    }).catch(() => { team.ok = false; team.people = []; })          // keep the chat already shown; nobody on the maps
      .finally(() => { asking = false; drawPanel(); drawSmall(); drawPins(); });
  }
  setInterval(poll, POLL);
  poll();
})();
