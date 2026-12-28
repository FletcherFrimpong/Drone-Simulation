// ops_layer.js: the Fuselab-style operations add-ons for the command view.
//   - mission chip in the top bar: mission name, phase and mission clock (from the drones' own state)
//   - weather and Go / Hold for the search area (live, Open-Meteo, via steer.py /command/weather; weather.py)
//   - the selected drone's health: an attitude gauge and tiles, every figure a real reading from its autopilot
//     (command.py drone_card); "no data" when the autopilot has not said, never an invented value
//   - no-fly zones: draw them (red hatched), list and delete them; every cockpit refuses task legs into them (nofly.py)
(() => {
  const v = window.commandView;
  if (!v) return;
  const $ = id => document.getElementById(id);
  const esc = v.esc || (s => String(s ?? '').replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c])));
  const NO = '<i class="nd">no data</i>';
  const num = (x, d = 0, unit = '') => (typeof x === 'number' && isFinite(x) ? x.toFixed(d) + unit : NO);

  document.head.insertAdjacentHTML('beforeend', `<style>
  #opsMission{display:flex;gap:8px;align-items:center;padding:4px 10px;border-left:1px solid var(--line);font:600 11px/1.2 ui-monospace,Menlo,monospace;letter-spacing:.06em;text-transform:uppercase;color:var(--muted)}
  #opsMission b{color:var(--ink)} #opsMission .ph{padding:2px 7px;border-radius:9px;background:rgba(56,225,208,.14);color:var(--teal)}
  #opsMission .ph.warn{background:rgba(255,157,59,.16);color:var(--amber)} #opsMission .ph.bad{background:rgba(255,77,77,.18);color:var(--bad)}
  #nofly{background:rgba(255,77,77,.14);color:#ff8a8a;border:1px solid rgba(255,77,77,.45)}
  #ops{padding:0 0 8px} #ops h3{margin:10px 0 6px;font:700 10px/1 inherit;letter-spacing:.14em;color:var(--muted);display:flex;align-items:center;gap:6px}
  #ops h3 span{flex:1} .wx{display:grid;grid-template-columns:repeat(3,1fr);gap:6px}
  .tile{background:rgba(255,255,255,.04);border:1px solid var(--line);border-radius:8px;padding:6px 7px;min-width:0}
  .tile b{display:block;font:600 13px/1.2 ui-monospace,Menlo,monospace;color:var(--ink);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
  .tile span{font-size:9.5px;letter-spacing:.1em;text-transform:uppercase;color:var(--muted)}
  .tile .dot{display:inline-block;width:6px;height:6px;border-radius:3px;margin-right:4px;background:var(--good);box-shadow:0 0 6px var(--good)}
  .tile .dot.warn{background:var(--amber);box-shadow:0 0 6px var(--amber)} .tile .dot.bad{background:var(--bad);box-shadow:0 0 6px var(--bad)} .tile .dot.off{background:#555;box-shadow:none}
  .call{padding:2px 8px;border-radius:9px;font:800 10px/1.4 inherit;letter-spacing:.12em}
  .call.GO{background:rgba(67,209,122,.18);color:var(--good)} .call.CAUTION{background:rgba(255,157,59,.18);color:var(--amber)} .call.HOLD{background:rgba(255,77,77,.2);color:var(--bad)}
  .why{font-size:11px;color:var(--muted);margin:5px 0 0} .nd{font-style:normal;font-size:10px;color:var(--muted);font-family:inherit}
  .hl{display:grid;grid-template-columns:92px 1fr;gap:8px;align-items:start} #adi{width:92px;height:92px;border-radius:50%;border:1px solid var(--line)}
  .ht{display:grid;grid-template-columns:repeat(2,1fr);gap:6px}
  .zone{display:flex;align-items:center;gap:6px;font-size:11.5px;padding:4px 0;border-top:1px solid var(--line)} .zone span{flex:1;cursor:pointer}
  .zone button{font-size:10px;padding:2px 7px}
  body.noflying #map{cursor:crosshair}
  #nfSheet{position:fixed;top:70px;left:50%;transform:translateX(-50%);z-index:30;padding:10px 12px;display:flex;gap:8px;align-items:center;font-size:12px}
  #nfSheet input{width:150px} #nfSheet[hidden]{display:none}
  #right{overflow-y:auto}
  </style>`);

  // --- top bar: mission chip and the No-fly button ---------------------------------------------------------------
  const draw = $('draw');
  draw?.insertAdjacentHTML('beforebegin', '<button id="nofly" title="Draw an area no drone on a task may enter">No-fly zone</button>');
  $('top')?.querySelector('.brand')?.insertAdjacentHTML('afterend', '<div id="opsMission"><span>Mission</span><b id="mName">–</b><span id="mPhase" class="ph">standby</span><b id="mClock">T+00:00</b></div>');

  // --- right panel: weather, selected drone's health, no-fly zones ------------------------------------------------
  $('right')?.insertAdjacentHTML('afterbegin', `<div id="ops">
    <h3><i>WEATHER</i><span></span><em id="wxCall" class="call">…</em></h3><div class="wx" id="wx"></div><p class="why" id="wxWhy"></p>
    <div id="hBox" hidden><h3><i>HEALTH</i><span></span><em id="hName"></em></h3><div class="hl"><canvas id="adi" width="184" height="184"></canvas><div class="ht" id="ht"></div></div><p class="why" id="hWhy"></p></div>
    <div id="zBox" hidden><h3><i>NO-FLY ZONES</i><span></span><em id="zN"></em></h3><div id="zones"></div></div>
  </div>`);

  // --- mission chip -----------------------------------------------------------------------------------------------
  let missionStart = null;
  function mission(s) {
    const ds = s.drones || [];
    const st = ds.map(d => d.search?.state).filter(Boolean);
    const unchecked = (s.finds || []).filter(f => !f.confirmed && !f.false).length;
    let phase = 'standby', cls = '';
    if ((s.alerts || []).length) { phase = 'emergency'; cls = 'bad'; }
    else if (unchecked) { phase = 'finds to check'; cls = 'warn'; }
    else if (st.includes('flying')) phase = 'searching';
    else if (st.includes('pending')) { phase = 'awaiting approval'; cls = 'warn'; }
    else if (ds.some(d => d.route?.state === 'flying')) phase = 'route';
    else if (ds.some(d => d.in_air)) phase = 'airborne';
    const live = ds.find(d => d.search && ['flying', 'pending', 'paused'].includes(d.search.state));
    $('mName').textContent = (live?.search?.name || s.mission?.name || (ds.some(d => d.in_air) ? 'Patrol' : '–')).slice(0, 28);
    const p = $('mPhase'); p.textContent = phase; p.className = 'ph ' + cls;
    // the mission clock is the longest real flight time of the drones in the air (each autopilot's own arming time)
    const longest = Math.max(0, ...ds.filter(d => d.in_air).map(d => d.flight || 0));
    missionStart = longest ? Date.now() / 1000 - longest : null;
  }
  setInterval(() => {
    const t = missionStart ? Math.max(0, Date.now() / 1000 - missionStart) : 0;
    const h = Math.floor(t / 3600), m = Math.floor(t / 60) % 60, sec = Math.floor(t % 60);
    $('mClock').textContent = 'T+' + (h ? h + ':' : '') + String(m).padStart(2, '0') + ':' + String(sec).padStart(2, '0');
  }, 1000);

  // --- weather (live) -------------------------------------------------------------------------------------------------
  const compass = deg => typeof deg === 'number' ? ['N', 'NE', 'E', 'SE', 'S', 'SW', 'W', 'NW'][Math.round(deg / 45) % 8] : '';
  async function weather() {
    let w;
    try { w = await (await fetch('/command/weather')).json(); } catch { w = { error: 'no answer from the cockpit', call: 'CAUTION', why: ['no weather reading'] }; }
    const c = $('wxCall'); c.textContent = w.call || '?'; c.className = 'call ' + (w.call || '');
    if (w.error) {
      $('wx').innerHTML = `<div class="tile" style="grid-column:1/-1"><b>${NO}</b><span>${esc(w.error)}</span></div>`;
    } else {
      $('wx').innerHTML = [
        [num(w.wind, 1, ' m/s') + (w.wind_from != null ? ' ' + compass(w.wind_from) : ''), 'wind'],
        [num(w.gust, 1, ' m/s'), 'gusts'], [num(w.temp, 1, '°C'), 'air'],
        [num(w.rain, 1, ' mm'), 'rain /h'], [typeof w.visibility === 'number' ? (w.visibility / 1000).toFixed(w.visibility < 10000 ? 1 : 0) + ' km' : NO, 'visibility'],
        [esc(w.sky || '') || NO, 'sky'],
      ].map(([b, s]) => `<div class="tile"><b>${b}</b><span>${s}</span></div>`).join('');
    }
    const at = w.time ? String(w.time).slice(11, 16) : '';
    $('wxWhy').textContent = (w.why || []).join(' · ') + (w.source ? `  ·  ${w.source} live${at ? ', local ' + at : ''}` : '');
  }
  weather();
  setInterval(weather, 120000);

  // --- health of the selected drone: real autopilot readings only ---------------------------------------------------
  function adi(d) {
    const cv = $('adi'), x = cv.getContext('2d'), W = cv.width, R = W / 2;
    x.clearRect(0, 0, W, W);
    x.save(); x.beginPath(); x.arc(R, R, R - 2, 0, Math.PI * 2); x.clip();
    if (typeof d.roll !== 'number' || typeof d.pitch !== 'number') {
      x.fillStyle = '#15181d'; x.fillRect(0, 0, W, W);
      x.fillStyle = '#8f98a5'; x.font = '600 20px -apple-system,Inter,sans-serif'; x.textAlign = 'center'; x.fillText('no data', R, R + 7);
      x.restore(); return;
    }
    x.translate(R, R); x.rotate(-d.roll * Math.PI / 180);
    const off = Math.max(-R, Math.min(R, d.pitch * 3));     // 3 px a degree of pitch
    x.fillStyle = '#1d4f7a'; x.fillRect(-W, -W * 2 + off, W * 2, W * 2);          // sky
    x.fillStyle = '#5a3d22'; x.fillRect(-W, off, W * 2, W * 2);                   // ground
    x.strokeStyle = 'rgba(255,255,255,.85)'; x.lineWidth = 2; x.beginPath(); x.moveTo(-W, off); x.lineTo(W, off); x.stroke();
    x.lineWidth = 1.2; x.font = '600 13px ui-monospace,Menlo,monospace'; x.fillStyle = '#fff'; x.textAlign = 'left';
    for (const p of [-20, -10, 10, 20]) {
      const y = off - p * 3, w = p % 20 ? 18 : 30;
      x.beginPath(); x.moveTo(-w, y); x.lineTo(w, y); x.stroke(); x.fillText(String(Math.abs(p)), w + 4, y + 4);
    }
    x.restore();
    x.strokeStyle = '#ff9d3b'; x.lineWidth = 4; x.beginPath();                      // the aircraft symbol, fixed
    x.moveTo(R - 46, R); x.lineTo(R - 14, R); x.lineTo(R, R + 10); x.lineTo(R + 14, R); x.lineTo(R + 46, R); x.stroke();
    x.fillStyle = '#ff9d3b'; x.font = '700 15px ui-monospace,Menlo,monospace'; x.textAlign = 'center';
    x.fillText(typeof d.heading === 'number' ? String(Math.round(d.heading)).padStart(3, '0') + '°' : '', R, 26);
  }
  function dot(level) { return `<i class="dot ${level}"></i>`; }
  function health(s) {
    const d = (s.drones || []).find(x => x.n === v.selected) || (s.drones || []).length === 1 && s.drones[0];
    $('hBox').hidden = !d;
    if (!d) return;
    $('hName').textContent = d.name;
    adi(d);
    const bat = d.battery, sats = d.sats, faults = d.faults;
    const lv = (x, warn, bad, low = true) => typeof x !== 'number' ? 'off' : (low ? (x <= bad ? 'bad' : x <= warn ? 'warn' : '') : (x >= bad ? 'bad' : x >= warn ? 'warn' : ''));
    const fixName = { 0: 'no GPS', 1: 'no fix', 2: '2D', 3: '3D', 4: 'DGPS', 5: 'RTK float', 6: 'RTK fixed' }[d.fix];
    $('ht').innerHTML = [
      [dot(lv(bat, 30, 15)) + num(bat, 0, '%') + (typeof d.battery_v === 'number' ? ` · ${d.battery_v.toFixed(1)} V` : ''), 'battery'],
      [num(d.battery_min, 1, ' min') + (typeof d.battery_a === 'number' ? ` · ${d.battery_a.toFixed(0)} A` : ''), 'time left'],
      [dot(typeof sats !== 'number' ? 'off' : d.fix >= 3 && sats >= 8 ? '' : 'warn') + (typeof sats === 'number' ? `${sats} sats` + (fixName ? ' · ' + fixName : '') : NO), 'GPS'],
      [dot(!d.live ? 'bad' : '') + (d.live ? 'live' : 'lost'), 'link'],
      [dot(lv(d.throttle, 75, 90, false)) + num(d.throttle, 0, '%'), 'motors'],
      [dot(Array.isArray(faults) ? (faults.length ? 'bad' : '') : 'off') + (Array.isArray(faults) ? (faults.length ? esc(faults.join(', ')) : 'all healthy') : NO), 'sensors'],
      [num(d.height, 1, ' m') + (typeof d.climb === 'number' ? ` ${d.climb >= 0 ? '↑' : '↓'}${Math.abs(d.climb).toFixed(1)}` : ''), 'height · climb'],
      [num(d.speed, 1, ' m/s'), 'ground speed'],
    ].map(([b, t]) => `<div class="tile"><b>${b}</b><span>${t}</span></div>`).join('');
    $('hWhy').textContent = `${d.mode || '–'} · ${d.armed ? 'motors armed' : 'motors off'} · from the autopilot (PX4, MAVLink)`;
  }

  // --- no-fly zones ---------------------------------------------------------------------------------------------------
  const NF = { on: false, pts: [], shape: null, drawn: new Map(), zones: [] };
  v.noFly = NF;                                   // other layers: leave map clicks alone while NF.on
  function stripes(poly) {
    // the red hatching (Google polygons cannot be patterned): diagonal lines across the zone's bounding box, kept inside the polygon by sampling (every ~25 m)
    const g = v.g, lines = [];
    const lats = poly.map(p => p[0]), lons = poly.map(p => p[1]);
    const s = Math.min(...lats), n = Math.max(...lats), w = Math.min(...lons), e = Math.max(...lons);
    const k = Math.cos(s * Math.PI / 180), step = 25 / 111320;
    const inside = (la, lo) => { let c = false; for (let i = 0, j = poly.length - 1; i < poly.length; j = i++) {
      const [yi, xi] = poly[i], [yj, xj] = poly[j];
      if ((yi > la) !== (yj > la) && lo < (xj - xi) * (la - yi) / (yj - yi) + xi) c = !c; } return c; };
    const span = (n - s) + (e - w) * k;
    for (let o = step; o < span; o += step) {
      let run = [];
      const flush = () => { if (run.length > 1) lines.push(new g.Polyline({ path: run, strokeColor: '#ff4d4d', strokeOpacity: .55, strokeWeight: 1, clickable: false, map: v.map })); run = []; };
      for (let t = 0; t <= o; t += step / 4) {          // along the diagonal lat = s + t, lon = w + (o - t) / k
        const la = s + t, lo = w + (o - t) / k;
        if (la > n || lo < w || lo > e) { flush(); continue; }
        if (inside(la, lo)) run.push({ lat: la, lng: lo }); else flush();
      }
      flush();
    }
    return lines;
  }
  function drawZones(zones) {
    const g = v.g;
    if (!g) return;
    const ids = new Set(zones.map(z => z.id));
    for (const [id, o] of NF.drawn) if (!ids.has(id)) { o.poly.setMap(null); o.lines.forEach(l => l.setMap(null)); NF.drawn.delete(id); }
    for (const z of zones) {
      if (NF.drawn.has(z.id)) continue;
      const path = z.polygon.map(([lat, lng]) => ({ lat, lng }));
      const poly = new g.Polygon({ map: v.map, paths: path, strokeColor: '#ff4d4d', strokeWeight: 2, fillColor: '#ff4d4d', fillOpacity: .12, zIndex: 2 });
      poly.addListener('click', () => removeZone(z));
      NF.drawn.set(z.id, { poly, lines: stripes(z.polygon) });
    }
    const box = $('zBox'); box.hidden = !zones.length;
    $('zN').textContent = zones.length || '';
    $('zones').innerHTML = zones.map(z => `<div class="zone"><span data-zgo="${z.id}">⛔ ${esc(z.name)} <i class="nd">by ${esc(z.by)}</i></span><button data-zdel="${z.id}">Remove</button></div>`).join('');
  }
  async function zones() {
    try { NF.zones = (await (await fetch('/command/nofly')).json()).zones || []; drawZones(NF.zones); } catch { /* the cockpit is restarting */ }
  }
  async function removeZone(z) {
    if (NF.on || v.drawing?.on || v.routing?.on) return;
    if (!confirm(`Remove the no-fly zone "${z.name}"? Drones on tasks will be allowed to fly there again.`)) return;
    const r = await (await fetch('/command/nofly/delete', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ id: z.id, by: v.by() }) })).json();
    v.toast(r.ok ? `No-fly zone "${z.name}" removed` : r.error);
    zones();
  }
  $('zones').addEventListener('click', e => {
    const del = e.target.closest('[data-zdel]'), go = e.target.closest('[data-zgo]');
    const z = NF.zones.find(x => x.id === (del || go)?.dataset.zdel || x.id === (del || go)?.dataset.zgo);
    if (!z) return;
    if (del) return removeZone(z);
    const b = new v.g.LatLngBounds(); z.polygon.forEach(([lat, lng]) => b.extend({ lat, lng })); v.follow = false; v.map.fitBounds(b, 120);
  });

  document.body.insertAdjacentHTML('beforeend', `<div id="nfSheet" class="glass" hidden><b style="color:#ff8a8a">NO-FLY</b>
    <span id="nfSaid">Click the map to place corners.</span><input id="nfName" placeholder="Name (e.g. Helipad)" maxlength="40">
    <button id="nfUndo">Undo</button><button id="nfCancel">Cancel</button><button id="nfDone" class="go">Save zone</button></div>`);
  function startNoFly() {
    if (!v.map) return v.toast('No map');
    if (v.drawing?.on || v.routing?.on || v.drawTool?.tool) return v.toast('Finish what is being drawn first');
    NF.on = true; NF.pts = [];
    document.body.classList.add('noflying');
    $('nfSheet').hidden = false;
    if (!NF.shape) NF.shape = new v.g.Polygon({ strokeColor: '#ff4d4d', strokeWeight: 2, fillColor: '#ff4d4d', fillOpacity: .2, clickable: false });
    NF.shape.setPath([]); NF.shape.setMap(v.map);
    said();
  }
  function stopNoFly() { NF.on = false; NF.pts = []; document.body.classList.remove('noflying'); $('nfSheet').hidden = true; NF.shape?.setMap(null); }
  function said() { $('nfSaid').textContent = NF.pts.length < 3 ? `Click the map to place corners (${NF.pts.length} of at least 3).` : `${NF.pts.length} corners.`; }
  $('nofly').addEventListener('click', () => (NF.on ? stopNoFly() : startNoFly()));
  $('nfCancel').addEventListener('click', stopNoFly);
  $('nfUndo').addEventListener('click', () => { NF.pts.pop(); NF.shape.setPath(NF.pts.slice()); said(); });
  $('nfDone').addEventListener('click', async () => {
    if (NF.pts.length < 3) return v.toast('Place at least 3 corners');
    const body = { name: $('nfName').value.trim() || 'No-fly zone', polygon: NF.pts.map(p => [p.lat, p.lng]), by: v.by() };
    const r = await (await fetch('/command/nofly', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) })).json();
    if (r.error) return v.toast(r.error);
    v.toast(`No-fly zone "${r.zone.name}" saved and sent to the phones`);
    $('nfName').value = '';
    stopNoFly(); zones();
  });
  addEventListener('keydown', e => { if (e.key === 'Escape' && NF.on) stopNoFly(); });

  v.onMap(() => {
    v.map.addListener('click', e => { if (!NF.on) return; NF.pts.push(e.latLng.toJSON()); NF.shape.setPath(NF.pts.slice()); said(); });
    zones();
  });
  setInterval(zones, 5000);
  v.onState(s => { mission(s); health(s); });
})();
