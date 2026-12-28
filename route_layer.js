// The command view's routes, live drone video and map layers (loaded after command.js; uses window.commandView).
//
// ROUTES: "Route" in the top bar. Click the map to add numbered waypoints (drag to move, double-click one to remove
// it), set the height, name, Loop or what to do at the end, pick a drone on AUTO and Send: POST /command/route
// (routes.py, in command.py). Each leg is a /goto to that drone's own cockpit, which checks it as always. Routes being
// flown are drawn in their drone's colour, numbered, with the leg being flown bright, and listed with a Stop button.
// VIDEO: drone 0's camera tile gets "Live" (the drone's real camera stream, HLS from mediamtx on :8888, in place of
// the 3D view) and "⤢" (the same video large over the map, with an X to close).
// LAYERS: "Layers" in the top bar: which overlays command.js draws (v.layers) and the map's style.
(() => {
  'use strict';
  const v = window.commandView;
  if (!v) return;
  const $ = id => document.getElementById(id);
  const esc = s => String(s == null ? '' : s).replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const HLS = 'http://localhost:8888/drone/index.m3u8';      // mediamtx (mediamtx.yml: hls on :8888); RTSP is unchanged
  const VIDEO_DRONE = 0;                                     // the drone whose camera video.py streams

  // ---- styles, kept here so command.html needs only this file's <script> tag
  const css = document.createElement('style');
  css.textContent = `
  #rtSheet{position:fixed;top:76px;right:334px;width:330px;max-width:calc(100vw - 24px);padding:14px;z-index:8}
  #rtSheet[hidden],#rtList[hidden],#lyPop[hidden],#vidBig[hidden]{display:none}
  #rtSheet input[type=number],#rtSheet input[type=text],#rtSheet select{background:rgba(255,255,255,.06);border:1px solid var(--line);border-radius:8px;color:var(--ink);padding:6px 8px;font:inherit}
  #rtSheet input[type=number]{width:62px}#rtSheet input[type=text]{width:130px}
  #rtSheet .row2{margin-top:8px;flex-wrap:wrap}
  #rtList{position:fixed;top:76px;right:334px;width:330px;padding:10px 12px;z-index:6}
  #rtList .rt{display:flex;align-items:center;gap:7px;padding:5px 0;border-top:1px solid var(--line)}
  #rtList .rt:first-of-type{border-top:0}
  #rtList .rt i{width:8px;height:8px;border-radius:50%;background:var(--c);box-shadow:0 0 8px var(--c);flex:none}
  #rtList .rt span{flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
  body.routing #map{cursor:crosshair}
  .rtn{width:20px;height:20px;border-radius:50%;background:#0b0c0f;border:2px solid var(--c);color:#fff;font:800 10px Inter,sans-serif;display:flex;align-items:center;justify-content:center;box-shadow:0 0 8px var(--c);pointer-events:none}
  .rtn.now{background:var(--c);color:#06100f}
  #lyPop{position:fixed;top:70px;z-index:9;padding:12px 14px;width:220px}
  #lyPop label{display:flex;align-items:center;gap:8px;padding:4px 0;cursor:pointer}
  #lyPop .seg{display:flex;border:1px solid var(--line);border-radius:8px;overflow:hidden;margin-top:6px}
  #lyPop .seg button{flex:1;border:0;border-radius:0;background:transparent;color:var(--muted)}
  #lyPop .seg button.on{background:rgba(56,225,208,.18);color:var(--teal)}
  .tile video{position:absolute;inset:0;width:100%;height:100%;object-fit:cover;background:#000;z-index:1}
  .tile .cap,.tile .foot,.tile .x{z-index:2}
  .tile .vbtns{position:absolute;right:8px;top:32px;display:flex;gap:4px;z-index:3}
  .tile .vbtns button{padding:2px 7px;font-size:10px;background:rgba(0,0,0,.6)}
  .tile .vbtns button.on{background:var(--bad);border-color:transparent;color:#fff}
  .tile .vsaid{position:absolute;left:8px;right:8px;top:56px;z-index:3;font-size:10.5px;color:#ffd9a0;background:rgba(0,0,0,.6);border-radius:6px;padding:3px 6px;pointer-events:none}
  #vidBig{position:fixed;left:max(310px,8vw);right:max(334px,8vw);top:76px;bottom:178px;z-index:7;padding:0;overflow:hidden;display:flex}
  #vidBig video{flex:1;width:100%;height:100%;object-fit:contain;background:#000}
  #vidBig .bar{position:absolute;left:10px;right:10px;top:10px;display:flex;align-items:center;gap:8px;font-weight:700}
  #vidBig .bar span{background:rgba(0,0,0,.6);border-radius:6px;padding:3px 8px}
  #vidBig .bar button{margin-left:auto;font-size:14px;padding:3px 10px}
  #vidBig .vsaid{position:absolute;left:50%;top:50%;transform:translate(-50%,-50%);color:var(--muted);text-align:center;max-width:70%}`;
  document.head.append(css);

  // ---- top-bar buttons, next to "Draw search"
  const routeBtn = Object.assign(document.createElement('button'), { id: 'route', textContent: 'Route', title: 'Draw a waypoint route on the map for one drone to fly' });
  const layersBtn = Object.assign(document.createElement('button'), { id: 'layers', textContent: 'Layers', title: 'Choose what the map shows' });
  $('draw').after(routeBtn, layersBtn);

  // ---- the route sheet
  const sheet = document.createElement('div');
  sheet.id = 'rtSheet';
  sheet.className = 'glass';
  sheet.hidden = true;
  sheet.innerHTML = `<h2>NEW ROUTE</h2>
    <p class="sub" id="rtSaid">Click the map to add waypoints. Drag one to move it; double-click it to remove it.</p>
    <div class="row2"><label class="sub">Name</label><input id="rtName" type="text" maxlength="30" value="ROUTE">
      <label class="sub">Height</label><input id="rtAlt" type="number" min="10" max="120" value="30"> m</div>
    <div class="row2"><label class="sub" style="display:flex;align-items:center;gap:5px"><input id="rtLoop" type="checkbox"> Loop</label>
      <label class="sub" style="margin-left:10px">At the end</label><select id="rtEnd"><option value="hold">Hold there</option><option value="home">Fly home</option></select></div>
    <label class="sub" style="display:block;margin-top:10px">Who flies it (on AUTO)</label>
    <div id="rtWho" class="btns" style="margin:6px 0 4px"></div>
    <div class="btns" style="margin-top:10px"><button id="rtUndo">Undo</button><button id="rtClear">Clear</button>
      <button id="rtSend" class="go">Send route</button><span style="flex:1"></span><button id="rtCancel" class="no">Cancel</button></div>`;
  document.body.append(sheet);
  const list = document.createElement('div');
  list.id = 'rtList';
  list.className = 'glass';
  list.hidden = true;
  document.body.append(list);

  const R = { on: false, pts: [], marks: [], line: null, drone: null, seen: new Map(), drawn: new Map() };
  v.routing = R;                    // so other layers can leave map clicks alone while a route is being drawn
  const alt = () => Math.max(10, Math.min(120, +$('rtAlt').value || 30));
  const autoDrones = () => (v.last?.drones || []).filter(d => d.live && d.auto !== false);

  function pickers() {
    const ds = autoDrones();
    if (!ds.some(d => d.n === R.drone)) R.drone = ds.some(d => d.n === v.selected) ? v.selected : ds[0]?.n ?? null;
    $('rtWho').innerHTML = ds.map(d => `<button class="pick${d.n === R.drone ? ' on' : ''}" data-rt="${d.n}" style="--c:${v.colour(d.n)}">${esc(d.name)}${d.in_air ? '' : ' (on the ground)'}</button>`).join('')
      || '<span class="sub">No drone is on AUTO and answering.</span>';
  }
  function said() {
    $('rtSaid').textContent = R.pts.length ? `${R.pts.length} waypoint${R.pts.length > 1 ? 's' : ''} at ${alt()} m.${$('rtLoop').checked ? ' Loops.' : ''}`
      : 'Click the map to add waypoints. Drag one to move it; double-click it to remove it.';
    $('rtEnd').disabled = $('rtLoop').checked;
  }
  function redrawDraft() {
    R.marks.forEach(m => m.setMap(null));
    const g = v.g;
    R.marks = R.pts.map((p, i) => {
      const m = new g.Marker({ map: v.map, position: p, draggable: true, label: { text: String(i + 1), color: '#06100f', fontWeight: '800', fontSize: '10px' },
                               icon: { path: g.SymbolPath.CIRCLE, scale: 10, fillColor: '#38e1d0', fillOpacity: 1, strokeColor: '#0b0c0f', strokeWeight: 2 } });
      m.addListener('drag', e => { R.pts[i] = e.latLng.toJSON(); R.line.setPath(path()); });
      m.addListener('dblclick', e => { e.stop?.(); R.pts.splice(i, 1); redrawDraft(); });
      return m;
    });
    R.line.setPath(path());
    said();
  }
  const path = () => ($('rtLoop').checked && R.pts.length > 2 ? [...R.pts, R.pts[0]] : R.pts);

  function startRoute() {
    if (!v.map) return v.toast('No map');
    if (v.drawing?.on) return v.toast('Finish or cancel the search being drawn first');
    if (v.noFly?.on || v.drawTool?.tool) return v.toast('Finish the no-fly zone or shape being drawn first');
    R.on = true;
    R.pts = [];
    document.body.classList.add('routing');
    sheet.hidden = false;
    v.map.setOptions({ disableDoubleClickZoom: true });    // quick clicks add waypoints, not zoom
    if (!R.line) R.line = new v.g.Polyline({ strokeColor: '#ffffff', strokeOpacity: .9, strokeWeight: 2, clickable: false });
    R.line.setMap(v.map);
    redrawDraft();
    pickers();
  }
  function stopRoute() {
    R.on = false;
    document.body.classList.remove('routing');
    sheet.hidden = true;
    R.pts = [];
    R.marks.forEach(m => m.setMap(null));
    R.marks = [];
    if (R.line) R.line.setMap(null);
    v.map?.setOptions({ disableDoubleClickZoom: false });
  }
  routeBtn.addEventListener('click', () => (R.on ? stopRoute() : startRoute()));
  $('rtCancel').addEventListener('click', stopRoute);
  $('rtUndo').addEventListener('click', () => { R.pts.pop(); redrawDraft(); });
  $('rtClear').addEventListener('click', () => { R.pts = []; redrawDraft(); });
  $('rtLoop').addEventListener('change', redrawDraft);
  $('rtAlt').addEventListener('input', said);
  $('rtWho').addEventListener('click', e => {
    const b = e.target.closest('[data-rt]');
    if (b) { R.drone = +b.dataset.rt; pickers(); }
  });
  $('rtSend').addEventListener('click', async () => {
    if (!R.pts.length) return v.toast('Add at least one waypoint');
    if (R.drone == null) return v.toast('Choose a drone on AUTO');
    const body = { drone: R.drone, name: $('rtName').value.trim() || 'ROUTE', loop: $('rtLoop').checked, end: $('rtEnd').value, by: v.by(),
                   waypoints: R.pts.map(p => ({ lat: p.lat, lon: p.lng, alt: alt() })) };
    try {
      const r = await fetch('/command/route', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
      const d = await r.json();
      if (d.error) return v.toast(`Refused: ${d.error}`);
      v.toast(d.said);
      stopRoute();
      v.poll();
    } catch (e) { v.toast('The cockpit did not answer'); }
  });
  async function stopFlying(n) {
    if (!confirm('Stop this route? The drone will hold where it is.')) return;
    try {
      const r = await fetch('/command/route/stop', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ drone: n, by: v.by() }) });
      const d = await r.json();
      v.toast(d.error ? `Refused: ${d.error}` : d.said);
    } catch (e) { v.toast('The cockpit did not answer'); }
    v.poll();
  }
  list.addEventListener('click', e => {
    const b = e.target.closest('[data-rtstop]');
    if (b) stopFlying(+b.dataset.rtstop);
  });

  v.onMap(() => {
    v.map.addListener('click', e => {
      if (!R.on || v.drawing?.on) return;
      R.pts.push(e.latLng.toJSON());
      redrawDraft();
    });
  });

  // ---- routes being flown, from GET /command/state (each drone's "route", routes.py)
  function drawFlying(s) {
    const now = Date.now() / 1000, rows = [];
    for (const d of s.drones) {
      const r = d.route, c = v.colour(d.n);
      const before = R.seen.get(d.n);
      if (r && before && before.id === r.id && before.state === 'flying' && r.state !== 'flying')
        v.toast(`${d.name}: route ${r.name} ${r.state}${r.reason ? `, ${r.reason}` : ''}`);
      R.seen.set(d.n, r ? { id: r.id, state: r.state } : null);
      if (r && (r.state === 'flying' || now - (r.ended || 0) < 60))
        rows.push(`<div class="rt" style="--c:${c}"><i></i><span><b>${esc(d.name)}</b> · ${esc(r.name)} · ${r.state === 'flying'
          ? `to ${r.index + 1}/${r.total}${r.loop ? ` · lap ${r.lap}` : ''}` : `${esc(r.state)}${r.reason ? ` · ${esc(r.reason)}` : ''}`}</span>${r.state === 'flying'
          ? `<button class="no" data-rtstop="${d.n}">Stop route</button>` : ''}</div>`);
      if (!v.map || !v.Html) continue;
      const key = `${d.n}:${r?.id}`;
      let it = R.drawn.get(d.n);
      if (it && (it.key !== key || r.state !== 'flying')) { it.line.setMap(null); it.leg.setMap(null); it.nums.forEach(x => x.setMap(null)); R.drawn.delete(d.n); it = null; }
      if (!r || r.state !== 'flying') continue;
      if (!it) {
        const pts = r.waypoints.map(p => v.ll(p[0], p[1]));
        it = { key,
               line: new v.g.Polyline({ map: v.map, path: r.loop && pts.length > 2 ? [...pts, pts[0]] : pts, strokeColor: c, strokeOpacity: .75, strokeWeight: 2.5, clickable: false }),
               leg: new v.g.Polyline({ map: v.map, strokeColor: c, strokeOpacity: 1, strokeWeight: 5, clickable: false }),
               nums: pts.map((p, i) => {
                 const el = document.createElement('div');
                 el.className = 'ov';
                 el.style.setProperty('--c', c);
                 el.innerHTML = `<div class="rtn">${i + 1}</div>`;
                 const h = new v.Html(el);
                 h.move(p);
                 h.el = el;
                 return h;
               }) };
        R.drawn.set(d.n, it);
      }
      const target = r.waypoints[r.index];
      it.leg.setPath(d.live ? [v.ll(d.lat, d.lon), v.ll(target[0], target[1])] : []);
      it.nums.forEach((h, i) => h.el.firstChild.classList.toggle('now', i === r.index));
    }
    for (const [n, it] of R.drawn) if (!s.drones.some(d => d.n === n)) { it.line.setMap(null); it.leg.setMap(null); it.nums.forEach(x => x.setMap(null)); R.drawn.delete(n); }
    list.innerHTML = `<h2>ROUTES</h2>${rows.join('')}`;
    list.hidden = !rows.length || R.on;
    if (R.on) pickers();
  }

  // ---- live video on drone 0's camera tile
  const V = { on: false, big: false, el: null, timer: null, said: '' };
  const big = document.createElement('div');
  big.id = 'vidBig';
  big.className = 'glass';
  big.hidden = true;
  big.innerHTML = '<div class="vsaid"></div><div class="bar"><span>LIVE · drone camera</span><button title="Close">✕</button></div>';
  document.body.append(big);
  big.querySelector('button').addEventListener('click', () => { V.big = false; placeVideo(); });

  function canPlay() {
    return !!document.createElement('video').canPlayType('application/vnd.apple.mpegurl');
  }
  function videoSaid(text) {                  // a line over the video, in the tile or the large view
    V.said = text || '';
    const tile = v.tiles.get(VIDEO_DRONE)?.el;
    tile?.querySelector('.vsaid')?.remove();
    big.querySelector('.vsaid').textContent = V.big ? V.said : '';
    if (V.said && !V.big && tile) tile.insertAdjacentHTML('beforeend', `<div class="vsaid">${esc(V.said)}</div>`);
  }
  function startVideo() {
    if (!canPlay()) { V.on = false; return videoSaid('This browser cannot play the live stream (HLS): open the command view in Safari, or watch rtsp://<this Mac>:8554/drone in iTAK.'); }
    V.el = document.createElement('video');
    Object.assign(V.el, { muted: true, autoplay: true, playsInline: true });
    V.el.addEventListener('playing', () => { clearTimeout(V.timer); videoSaid(''); });
    V.el.addEventListener('error', () => videoSaid('No live video: is mediamtx running with HLS on (port 8888) and video.py streaming?'));
    V.el.src = `${HLS}?t=${Date.now()}`;
    V.timer = setTimeout(() => { if (V.el && V.el.readyState < 2) videoSaid('Still waiting for the live video… (mediamtx on port 8888, video.py)'); }, 8000);
    videoSaid('Connecting to the live video…');
  }
  function stopVideo() {
    clearTimeout(V.timer);
    if (V.el) { V.el.pause(); V.el.removeAttribute('src'); V.el.load(); V.el.remove(); }
    V.el = null;
    videoSaid('');
  }
  function placeVideo() {
    const tile = v.tiles.get(VIDEO_DRONE)?.el;
    big.hidden = !V.big;
    if (V.on && !V.el) startVideo();
    if (!V.on && V.el) stopVideo();
    if (V.el) {
      if (V.big) big.prepend(V.el);
      else if (tile) tile.querySelector('.x').before(V.el);
      V.el.play?.().catch(() => {});
    }
    videoSaid(V.said);
    tile?.querySelector('[data-v=live]')?.classList.toggle('on', V.on);
  }
  function tileButtons() {
    const tile = v.tiles.get(VIDEO_DRONE)?.el;
    if (!tile || tile.querySelector('.vbtns')) return;
    tile.insertAdjacentHTML('beforeend', '<div class="vbtns"><button data-v="live" title="Show the drone\'s own camera (live video) instead of the 3D view">Live</button><button data-v="big" title="Show the live video large">⤢</button></div>');
    tile.querySelector('.vbtns').addEventListener('click', e => {
      e.stopPropagation();                      // not a click on the tile (which selects the drone)
      const b = e.target.closest('button');
      if (!b) return;
      if (b.dataset.v === 'live') { V.on = !V.on; if (!V.on) V.big = false; }
      else { V.big = true; V.on = true; }
      placeVideo();
    });
    if (V.on) placeVideo();                     // the tile was made again (its drone came back): put the video back
  }

  // ---- layers
  const MAP_STYLES = {
    dark: [
      { elementType: 'geometry', stylers: [{ color: '#1d2026' }] },
      { elementType: 'labels.text.stroke', stylers: [{ color: '#14161a' }] },
      { elementType: 'labels.text.fill', stylers: [{ color: '#8f98a5' }] },
      { featureType: 'administrative', elementType: 'geometry', stylers: [{ color: '#3a3f48' }] },
      { featureType: 'poi', stylers: [{ visibility: 'off' }] },
      { featureType: 'road', elementType: 'geometry', stylers: [{ color: '#2c3038' }] },
      { featureType: 'road', elementType: 'geometry.stroke', stylers: [{ color: '#1a1c21' }] },
      { featureType: 'road.highway', elementType: 'geometry', stylers: [{ color: '#3d434d' }] },
      { featureType: 'road', elementType: 'labels.icon', stylers: [{ visibility: 'off' }] },
      { featureType: 'transit', stylers: [{ visibility: 'off' }] },
      { featureType: 'landscape.natural', elementType: 'geometry', stylers: [{ color: '#1f2a24' }] },
      { featureType: 'water', elementType: 'geometry', stylers: [{ color: '#0c1a26' }] },
      { featureType: 'water', elementType: 'labels.text.fill', stylers: [{ color: '#4e6d8c' }] },
    ],
  };
  const NAMES = { trails: 'Trails', reach: 'Camera reach (rings + wedges)', searches: 'Searches', finds: 'Finds', team: 'Team', shapes: 'Markers & shapes' };
  try { Object.assign(v.layers, JSON.parse(localStorage.cmdLayers || '{}')); } catch (e) { /* a bad saved value: the defaults */ }
  let style = localStorage.cmdMapStyle || 'satellite';
  const pop = document.createElement('div');
  pop.id = 'lyPop';
  pop.className = 'glass';
  pop.hidden = true;
  document.body.append(pop);
  function drawPop() {
    pop.innerHTML = '<h2>LAYERS</h2>' + Object.entries(NAMES).map(([k, name]) => `<label><input type="checkbox" data-ly="${k}"${v.layers[k] ? ' checked' : ''}> ${name}</label>`).join('')
      + `<h2 style="margin-top:12px">MAP</h2><div class="seg">${[['satellite', 'Satellite'], ['dark', 'Dark'], ['hybrid', 'Hybrid']]
        .map(([k, name]) => `<button data-style="${k}" class="${style === k ? 'on' : ''}">${name}</button>`).join('')}</div>`;
  }
  function applyStyle() {
    if (!v.map) return;
    v.map.setOptions(style === 'dark' ? { mapTypeId: 'roadmap', styles: MAP_STYLES.dark } : { mapTypeId: style, styles: null });
  }
  layersBtn.addEventListener('click', () => {
    pop.hidden = !pop.hidden;
    if (pop.hidden) return;
    drawPop();
    const b = layersBtn.getBoundingClientRect();
    pop.style.left = `${Math.min(b.left, innerWidth - 236)}px`;
  });
  pop.addEventListener('change', e => {
    const k = e.target.dataset.ly;
    if (!k) return;
    v.layers[k] = e.target.checked;
    localStorage.cmdLayers = JSON.stringify(v.layers);
    v.redraw?.();
    document.dispatchEvent(new CustomEvent('cmd:layers', { detail: { ...v.layers } }));   // for draw_layer.js (shapes)
  });
  pop.addEventListener('click', e => {
    const b = e.target.closest('[data-style]');
    if (!b) return;
    style = b.dataset.style;
    localStorage.cmdMapStyle = style;
    applyStyle();
    drawPop();
  });
  document.addEventListener('mousedown', e => { if (!pop.hidden && !e.target.closest('#lyPop,#layers')) pop.hidden = true; });

  v.onMap(applyStyle);
  v.onState(s => { drawFlying(s); tileButtons(); });
})();
