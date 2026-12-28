// "Search this area" on the cockpit (search_run.py, through steer.py's GET /search): a search drawn in iTAK waits
// here for Approve or Refuse; while it flies, a card says which pass it is on, how much is covered and how long is
// left, with Stop. The planned lines and the area covered are drawn in Google's 3D city (Polyline3DElement and
// Polygon3DElement, on the ground) and on the small map. The card also gives the line spacing and overlap and the
// probability of detection (POD, pod.py); after a search that flew, its area stays in the 3D city for 12 hours as a
// "cleared" sector shaded by that POD (green >= 0.8, amber 0.5-0.8, red below). Loaded after steer_page.js, whose
// top-level `real`, `mapZoom` and `lastTel` it reads, as team_layer.js does. With no search it shows nothing.
(() => {
  'use strict';
  const POLL = 1500;                                  // ms between asks
  const SHOW_ENDED = 60;                              // seconds a finished search stays on the card
  const KEEP_CLEARED = 12 * 3600;                     // seconds its cleared sector stays in the 3D city (as on the phones)
  const SHADE = p => p >= 0.8 ? '89,211,122' : p >= 0.5 ? '255,176,46' : '255,90,77';   // green, amber, red (pod.grade)
  const pod = p => p == null ? '' : ` · POD ${p.toFixed(2)}`;
  /* global real, mapZoom, lastTel */
  const got = { real: () => typeof real !== 'undefined' ? real : undefined, mapZoom: () => typeof mapZoom !== 'undefined' ? mapZoom : undefined,
    lastTel: () => typeof lastTel !== 'undefined' ? lastTel : undefined };
  const g = name => got[name]();
  const el = (tag, props = {}, kids = []) => { const e = Object.assign(document.createElement(tag), props); e.append(...kids); return e; };
  const esc = s => String(s == null ? '' : s).replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const LIVE = ['PENDING', 'APPROVED', 'FLYING'];
  const S = { data: null, gone: localStorage.searchGone || '', busy: false, err: '', lib: null, lines: [], patches: [], planKey: '', coverKey: '', cleared: null, clearedKey: '' };
  window.searchLayer = S;                             // for poking at from the console

  document.head.append(el('style', { textContent: `
#search{position:absolute;left:calc(max(19%,120px) + 14px);top:14px;z-index:4;width:250px;font:11px Inter,-apple-system,sans-serif;color:#f2f2f3;background:rgba(17,17,19,.93);backdrop-filter:blur(10px);-webkit-backdrop-filter:blur(10px);border:1px solid #2a2a2e;border-radius:14px;padding:11px 12px;display:flex;flex-direction:column;gap:7px}
#search[hidden],body.film #search{display:none}   /* under the battery and edge alarm (z-index 5), which matters more */
#search small{font-size:7.5px;letter-spacing:.14em;color:#77777d;display:flex;justify-content:space-between}
#search small i{font-style:normal;cursor:pointer;color:#8b8b90}
#search b{font-size:12.5px;font-weight:700}
#search p{margin:0;color:#c9c9cd;line-height:1.4}
#search .bar{height:3px;background:#2e2e33;border-radius:2px;overflow:hidden}#search .bar i{display:block;height:100%;background:#59d37a}
#search .row{display:flex;gap:7px}
#search button{flex:1;border:0;border-radius:9px;padding:8px 0;font:700 9.5px Inter,-apple-system,sans-serif;letter-spacing:.08em;color:#0b0b0c;background:#59d37a}
#search button.no{background:#2c2c2f;color:#fff}#search button.stop{background:#ff5a4d;color:#fff}
#search button:disabled{opacity:.4}
#search .err{color:#ffb02e;font-size:9.5px}` }));

  const card = el('div', { id: 'search', hidden: true });
  (document.getElementById('video') || document.body).append(card);

  function ask(what) {                                // approve, refuse or stop the search shown
    const s = S.data && S.data.search;
    if (!s || S.busy) return;
    S.busy = true; S.err = ''; draw();
    fetch(`/search/${what}`, { method: 'POST', body: JSON.stringify({ id: s.id }) })
      .then(r => r.ok ? r.json() : Promise.reject(new Error(`the cockpit said ${r.status}`)))
      .then(j => { if (j.error) throw new Error(j.error); })
      .catch(x => { S.err = x.message; })
      .finally(() => { S.busy = false; poll(); });
  }

  function draw() {
    const s = S.data && S.data.search, now = Date.now() / 1000;
    const ended = s && !LIVE.includes(s.state);
    card.hidden = !s || (ended && (S.gone === s.id || now - (s.times.ended || 0) > SHOW_ENDED));
    if (card.hidden) return;
    const p = s.progress, plan = s.plan, km = (plan.length_m / 1000).toFixed(1);
    const lines = plan.spacing_m ? `Lines ${Math.round(plan.spacing_m)} m apart` + (s.overlap != null ? ` (${Math.round(s.overlap * 100)}% overlap)` : '') : '';
    const head = `<small>SEARCH · ${esc(s.by)}${ended ? '<i title="Hide">✕</i>' : ''}</small><b>${esc(s.name)}</b>`;
    let body = '', buttons = [];
    if (s.state === 'PENDING') {
      body = `<p>${p.passes} passes · ${km} km · about ${Math.max(1, Math.round(plan.est_minutes))} min at ${Math.round(s.height)} m</p>` +
        (lines ? `<p>${lines}${s.pod_expected != null ? ` · POD at best ${s.pod_expected.toFixed(2)}` : ''}</p>` : '');
      buttons = [['approve', 'APPROVE', ''], ['refuse', 'REFUSE', 'no']];
    } else if (s.state === 'APPROVED' || s.state === 'FLYING') {
      body = `<p>Pass ${p.pass} of ${p.passes} · ${Math.round(p.covered * 100)}% covered${pod(s.pod)} · ${Math.ceil(p.minutes_left)} min left</p>` +
        `<div class="bar"><i style="width:${Math.round(p.covered * 100)}%"></i></div>` + (lines ? `<p>${lines}</p>` : '');
      buttons = [['stop', 'STOP SEARCH', 'stop']];
    } else {
      body = `<p>${esc(s.state.toLowerCase())}: ${esc(s.reason)}</p>` +
        (s.pod != null ? `<p style="color:rgb(${SHADE(s.pod)})">Cleared: POD ${s.pod.toFixed(2)}${lines ? ' · ' + lines.toLowerCase() : ''}</p>` : '');
    }
    const html = head + body + (S.err ? `<div class="err">${esc(S.err)}</div>` : ''), key = html + S.busy + buttons;
    if (card._key === key) return;                    // unchanged: left alone, so a click in progress is not lost
    card._key = key;
    card.innerHTML = html;
    if (buttons.length) {
      card.append(el('div', { className: 'row' }, buttons.map(([what, label, cls]) =>
        el('button', { className: cls, textContent: label, disabled: S.busy, onclick: () => ask(what) }))));
    }
    const hide = card.querySelector('small i');
    if (hide) hide.onclick = () => { S.gone = localStorage.searchGone = s.id; draw(); };
  }

  // ---- the small map: plan lines and covered patches on a canvas of our own over #map, at steer_page.js's scale
  const box = document.getElementById('map'), canvas = el('canvas', { id: 'searchc' });
  if (box) box.insertBefore(canvas, document.getElementById('maplbl'));
  function drawSmall() {
    const t = g('lastTel'), span = g('mapZoom') || 260, s = S.data && S.data.search;
    if (!box || !canvas.clientWidth) return;
    const w = canvas.width = canvas.clientWidth * 2, h = canvas.height = canvas.clientHeight * 2, x = canvas.getContext('2d');
    if (!t || t.lat == null || !s || !LIVE.includes(s.state)) return;
    const k = Math.min(w, h) / span, mLon = 111320 * Math.cos(t.lat * Math.PI / 180);
    const px = ([lat, lon]) => [w / 2 + (lon - t.lon) * mLon * k, h / 2 - (lat - t.lat) * 111320 * k];
    const path = (pts, close) => { x.beginPath(); pts.forEach((q, i) => { const [a, b] = px(q); i ? x.lineTo(a, b) : x.moveTo(a, b); }); if (close) x.closePath(); };
    x.fillStyle = 'rgba(89,211,122,.35)';
    for (const r of S.data.covered || []) { path(r, true); x.fill(); }
    x.strokeStyle = 'rgba(255,255,255,.7)'; x.lineWidth = 2; x.setLineDash([8, 6]); path(s.polygon, true); x.stroke(); x.setLineDash([]);
    x.strokeStyle = '#ffc800'; x.lineWidth = 2.5; path(s.plan.waypoints, false); x.stroke();
  }
  setInterval(drawSmall, 250);

  // ---- the 3D city: the plan as lines and the covered area as see-through patches, both on the ground. Google's
  // map redraws for every change, so they are only replaced when they really change
  async function draw3d() {
    const r = g('real');
    if (!r || !r.map || !window.google || !google.maps || !google.maps.importLibrary) return;
    try { if (!S.lib) S.lib = await google.maps.importLibrary('maps3d'); } catch (e) { return; }
    const lib = S.lib, s = S.data && S.data.search, live = s && LIVE.includes(s.state);
    if (!lib.Polyline3DElement || !lib.Polygon3DElement) return;
    const onGround = lib.AltitudeMode ? lib.AltitudeMode.CLAMP_TO_GROUND : 'CLAMP_TO_GROUND';
    const ll = ([lat, lon]) => ({ lat, lng: lon });
    const planKey = live ? s.id : '';
    if (planKey !== S.planKey) {
      S.lines.forEach(e => e.remove()); S.lines = []; S.planKey = planKey;
      if (live) {
        const line = new lib.Polyline3DElement({ altitudeMode: onGround, strokeColor: '#ffc800', strokeWidth: 4, outerColor: '#3a2a00', outerWidth: 0.4, drawsOccludedSegments: true });
        line.coordinates = s.plan.waypoints.map(ll);
        const edge = new lib.Polyline3DElement({ altitudeMode: onGround, strokeColor: 'rgba(255,255,255,0.8)', strokeWidth: 2, drawsOccludedSegments: true });
        edge.coordinates = [...s.polygon, s.polygon[0]].map(ll);
        S.lines = [line, edge]; S.lines.forEach(e => r.map.append(e));
      }
    }
    const patches = live ? S.data.covered || [] : [], coverKey = JSON.stringify(patches);
    if (coverKey !== S.coverKey) {
      S.patches.forEach(e => e.remove()); S.coverKey = coverKey;
      S.patches = patches.map(c => {
        const p = new lib.Polygon3DElement({ altitudeMode: onGround, fillColor: 'rgba(89,211,122,0.35)', strokeColor: 'rgba(89,211,122,0.8)', strokeWidth: 1, drawsOccludedSegments: true });
        p.outerCoordinates = c.map(ll);
        r.map.append(p);
        return p;
      });
    }
    // the last search that flew and ended: its area as a cleared sector, shaded by its POD, for 12 hours
    const ago = s && s.times.ended ? Date.now() / 1000 - s.times.ended : Infinity;
    const cleared = s && !live && s.pod != null && s.times.started && ago < KEEP_CLEARED ? s : null;
    const clearedKey = cleared ? cleared.id + cleared.pod : '';
    if (clearedKey !== S.clearedKey) {
      if (S.cleared) S.cleared.remove();
      S.cleared = null; S.clearedKey = clearedKey;
      if (cleared) {
        const rgb = SHADE(cleared.pod);
        S.cleared = new lib.Polygon3DElement({ altitudeMode: onGround, fillColor: `rgba(${rgb},0.28)`, strokeColor: `rgba(${rgb},0.9)`, strokeWidth: 2, drawsOccludedSegments: true });
        S.cleared.outerCoordinates = cleared.polygon.map(ll);
        r.map.append(S.cleared);
      }
    }
  }

  let asking = false;
  function poll() {
    if (asking) return;
    asking = true;
    fetch('/search').then(r => r.ok ? r.json() : Promise.reject(r.status)).then(d => { S.data = d; })
      .catch(() => { S.data = null; })
      .finally(() => { asking = false; draw(); draw3d(); });
  }
  setInterval(poll, POLL);
  poll();
})();
